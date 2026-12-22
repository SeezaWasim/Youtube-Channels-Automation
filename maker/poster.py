"""Make and schedule each channel's daily short.

For every channel switched on in channels.json ("enabled": true), each run:
  1. finds that channel's daily slot(s) in the next LOOKAHEAD_HOURS that aren't booked yet,
  2. takes the oldest topic pack from queue/<channel>/, makes the video,
  3. puts it on this repo's GitHub Pages site (v/<channel>/...), and
  4. schedules it in that channel's own Buffer account on YouTube, Instagram and TikTok.
Old hosted videos are deleted a few days after they post.

    python maker/poster.py              # normal run
    python maker/poster.py --dry-run    # only say what it would do
    python maker/poster.py --only the-better-habit
"""
import argparse
import base64
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import requests

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import make_video  # noqa: E402
import expand_long  # noqa: E402
import youtube_upload  # noqa: E402
import refill_queue  # noqa: E402

STATE_DIR = ROOT / "state"
MADE = ROOT / ".cache" / "made"
TZ = ZoneInfo("America/Chicago")
LOOKAHEAD_HOURS = 72
MIN_LEAD_MIN = 60
KEEP_MEDIA_DAYS = 3
MAX_QUEUED = 8                 # Buffer free plan holds 10 queued posts per channel
BUFFER_API = "https://api.buffer.com"
PLATFORMS = ("youtube", "instagram", "tiktok")


def log(msg):
    print(f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M}Z  {msg}", flush=True)


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


# ------------------------------------------------------------------ Buffer
class BufferFull(Exception):
    pass


def gql(key, query, variables=None):
    r = requests.post(BUFFER_API, json={"query": query, "variables": variables or {}},
                      headers={"Authorization": f"Bearer {key}"}, timeout=120)
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"])[:600])
    return data["data"]


def buffer_channels(key):
    orgs = gql(key, "query { account { organizations { id name } } }")["account"]["organizations"]
    chans = []
    for o in orgs:
        for c in gql(key, "query { channels(input: {organizationId: %s}) { id name service isQueuePaused isDisconnected } }"
                     % json.dumps(o["id"]))["channels"]:
            c["organizationId"] = o["id"]
            chans.append(c)
    return orgs, chans


def taken_slots(key, orgs):
    """dueAt of every post already scheduled in this Buffer account (guards against double booking)."""
    import posts_query
    out = set()
    for o in orgs:
        for p in posts_query.list_posts(key, o["id"], ["scheduled", "sending", "sent"]):
            if p.get("dueAt"):
                out.add((p["channelService"], iso(parse(p["dueAt"]))))
    return out


CREATE = """mutation($input: CreatePostInput!) { createPost(input: $input) { __typename
  ... on PostActionSuccess { post { id dueAt status } } ... on MutationError { message } } }"""


def create_post(key, inp):
    data = gql(key, CREATE, {"input": inp})["createPost"]
    if data["__typename"] == "PostLimitReachedError":
        raise BufferFull(data.get("message") or "Buffer queue limit reached")
    if data["__typename"] != "PostActionSuccess":
        raise RuntimeError(f"Buffer refused the post ({data['__typename']}): {data.get('message')}")
    return data["post"]["id"]


def caption(cfg, pack, platform, long_url=None):
    hook = pack["caption"].split("\n\n")[0].strip()
    tags = pack.get("hashtags") or re.findall(r"#\w+", pack["caption"])
    tags = [t if t.startswith("#") else "#" + t for t in tags if t.lower() != "#shorts"][:5]
    parts = [hook]
    if pack.get("comment_prompt") and not cfg.get("made_for_kids"):
        parts.append("💬 " + pack["comment_prompt"])
    if long_url:
        parts.append(f"Watch the full episode: {long_url}")
    parts.append(cfg.get("tagline", ""))
    if cfg.get("caption_end"):
        parts.append(cfg["caption_end"])
    parts.append(" ".join(tags))
    return "\n\n".join(p for p in parts if p)


def metadata(cfg, pack, platform):
    title = pack["youtube_title"][:100]
    if platform == "youtube":
        return {"youtube": {"title": title, "type": "short", "categoryId": cfg.get("youtube_category", "22"),
                            "isAiGenerated": True,
                            "privacy": "public", "madeForKids": bool(cfg.get("made_for_kids")),
                            "notifySubscribers": True, "embeddable": True, "license": "youtube"}}
    if platform == "instagram":
        return {"instagram": {"type": "reel", "shouldShareToFeed": True, "isAiGenerated": True}}
    if platform == "tiktok":
        return {"tiktok": {"title": re.sub(r"#\w+", "", title).strip()[:90],
                           "isAiGenerated": True}}
    return None


# ------------------------------------------------------------------ GitHub Pages hosting
class Pages:
    def __init__(self):
        repo = os.environ["GITHUB_REPOSITORY"]
        self.base = f"https://api.github.com/repos/{repo}"
        self.h = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}
        info = requests.get(self.base, headers=self.h, timeout=30).json()
        if info.get("private"):
            raise RuntimeError("The repo is private, so GitHub Pages can't host the videos. Make it public first.")
        self.branch = os.environ.get("PAGES_BRANCH") or info["default_branch"]
        owner, name = repo.split("/")
        pages = requests.get(self.base + "/pages", headers=self.h, timeout=30)
        self.url = (pages.json().get("html_url") if pages.status_code == 200 else None) or \
            f"https://{owner.lower()}.github.io/{name}/"
        if not self.url.endswith("/"):
            self.url += "/"

    def _req(self, method, path, **kw):
        for i in range(3):
            r = requests.request(method, self.base + path, headers=self.h, timeout=300, **kw)
            if r.status_code < 300:
                return r.json() if r.text else {}
            if i == 2 or r.status_code not in (401, 409, 422, 500, 502, 503):
                raise RuntimeError(f"GitHub {method} {path} -> {r.status_code}: {r.text[:300]}")
            time.sleep(15 * (i + 1))

    def commit(self, add=None, delete=None, message="update"):
        head = self._req("GET", f"/git/ref/heads/{self.branch}")["object"]["sha"]
        tree = self._req("GET", f"/git/commits/{head}")["tree"]["sha"]
        entries = []
        for rp, lf in (add or {}).items():
            data = pathlib.Path(lf).read_bytes() if lf else b""
            blob = self._req("POST", "/git/blobs", json={"content": base64.b64encode(data).decode(), "encoding": "base64"})
            entries.append({"path": rp, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        for rp in delete or []:
            entries.append({"path": rp, "mode": "100644", "type": "blob", "sha": None})
        t = self._req("POST", "/git/trees", json={"base_tree": tree, "tree": entries})
        c = self._req("POST", "/git/commits", json={"message": message, "tree": t["sha"], "parents": [head]})
        self._req("PATCH", f"/git/refs/heads/{self.branch}", json={"sha": c["sha"]})

    def wait_public(self, rp, timeout_s=900):
        url = self.url + rp
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            try:
                r = requests.head(url, timeout=30)
                if r.status_code == 200 and "video" in r.headers.get("content-type", ""):
                    return url
            except requests.RequestException:
                pass
            time.sleep(20)
        raise RuntimeError(f"Video never became public at {url}")


def shrink(mp4):
    web = mp4.with_name(mp4.stem + ".web.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "25", "-maxrate", "3500k", "-bufsize", "7000k", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(web)], check=True)
    return web


# ------------------------------------------------------------------ per channel
def upcoming_slots(cfg, now):
    out = []
    local = now.astimezone(TZ)
    for d in range(0, 5):
        day = (local + dt.timedelta(days=d)).date()
        h, m = cfg["slot"]
        s = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=TZ)
        if dt.timedelta(minutes=MIN_LEAD_MIN) <= s - local <= dt.timedelta(hours=LOOKAHEAD_HOURS):
            out.append(s.astimezone(dt.timezone.utc))
    return out


def run_channel(slug, cfg, pages, dry):
    log(f"=== {cfg['name']}")
    # Full 16:9 episodes go straight to YouTube, so they need the channel's Google sign-in.
    # Without it the channel still posts its daily short through Buffer.
    is_long_channel = slug in youtube_upload.PREFIX
    if is_long_channel and not dry:
        prefix = youtube_upload.PREFIX[slug]
        required = ("CF_ACCOUNT_ID", "CF_API_TOKEN", "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET",
                    f"{prefix}_YOUTUBE_REFRESH_TOKEN")
        missing = [name for name in required if not os.environ.get(name)]
        if missing:
            log(f"   full episodes off until these secrets exist: {', '.join(missing)} - posting shorts only")
            is_long_channel = False
    key = os.environ.get(cfg["buffer_key_env"])
    if not key:
        log(f"   {cfg['buffer_key_env']} secret is missing - skipping")
        return
    queue = ROOT / "queue" / slug
    used, failed = queue / "used", queue / "failed"
    for d in (used, failed, MADE):
        d.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(exist_ok=True)
    sp = STATE_DIR / f"{slug}.json"
    state = json.loads(sp.read_text()) if sp.exists() else {"booked": [], "long_uploaded": {}}
    state.setdefault("long_uploaded", {})
    now = dt.datetime.now(dt.timezone.utc)

    def save():
        if not dry:
            sp.write_text(json.dumps(state, indent=2, ensure_ascii=False))

    orgs, chans = buffer_channels(key)
    chans = [c for c in chans if c["service"] in PLATFORMS and not c.get("isDisconnected")]
    if cfg.get("channel_ids"):
        chans = [c for c in chans if c["id"] in cfg["channel_ids"]]
    log("   Buffer channels: " + ", ".join(f"{c['service']} {c['name']}" for c in chans))

    # clean up hosted videos that already posted
    old = [b for b in state["booked"] if b.get("repo_path") and not b.get("cleaned")
           and parse(b["slot"]) < now - dt.timedelta(days=KEEP_MEDIA_DAYS)]
    if old and not dry and pages:
        try:
            pages.commit(delete=[b["repo_path"] for b in old], message=f"{slug}: clean up posted videos")
            for b in old:
                b["cleaned"] = True
            log(f"   cleaned {len(old)} old video(s)")
        except Exception as e:
            log(f"   cleanup skipped: {e}")

    waiting = [b for b in state["booked"] if parse(b["slot"]) > now]
    # with full episodes on, keep one day ahead so pictures stay inside Cloudflare's free daily allowance
    max_queued = 1 if is_long_channel else 3
    if len(waiting) >= max_queued:
        log(f"   {len(waiting)} posts already waiting - nothing to do")
        save()
        return
    try:
        taken = taken_slots(key, orgs)
    except Exception as e:
        log(f"   (could not read Buffer posts: {e})")
        taken = set()
    booked = {b["slot"] for b in state["booked"]}
    slots = [s for s in upcoming_slots(cfg, now) if iso(s) not in booked
             and not any(t == iso(s) for _, t in taken)][:max_queued - len(waiting)]
    if not dry:
        try:
            refill_queue.refill(slug, queue)
        except Exception as e:
            log(f"   topic refill failed; using current queue: {e}")
    packs = sorted(queue.glob("*.json"))
    log(f"   open slots: {len(slots)} | topics waiting: {len(packs)}")
    for slot in slots:
        if not packs:
            log("   queue is empty - waiting for new topics")
            break
        pp = packs.pop(0)
        pack = json.loads(pp.read_text())
        log(f"   {slot.astimezone(TZ):%a %b %d %I:%M %p} CT <- {pp.stem}: {pack['youtube_title']}")
        if dry:
            continue
        try:
            long_url = None
            if is_long_channel:
                long_id = state["long_uploaded"].get(pp.stem)
                if not long_id:
                    long_pack_path = expand_long.generate(slug, pp)
                    long_pack = json.loads(long_pack_path.read_text())
                    long_mp4 = MADE / f"{slug}-{pp.stem}-full.mp4"
                    if not long_mp4.exists():
                        make_video.make(slug, long_pack_path, long_mp4, landscape=True)
                    long_id = youtube_upload.upload(
                        slug, long_mp4, long_pack["youtube_title"],
                        (pack.get("caption", "") + "\n\n" + cfg.get("caption_end", "")).strip(),
                        cfg["youtube_channel_id"],
                        category=cfg.get("youtube_category", "22"),
                        made_for_kids=bool(cfg.get("made_for_kids")),
                    )
                    state["long_uploaded"][pp.stem] = long_id
                    save()
                    log(f"   full episode uploaded: https://www.youtube.com/watch?v={long_id}")
                long_url = f"https://www.youtube.com/watch?v={long_id}"
            mp4 = MADE / f"{slug}-{pp.stem}.mp4"
            if not mp4.exists():
                make_video.make(slug, pp, mp4)
            rp = f"v/{slug}/{pp.stem}.mp4"
            pages.commit(add={rp: shrink(mp4)}, message=f"{slug}: add {pp.stem}")
            url = pages.wait_public(rp)
            log(f"   public at {url}")
            ids = {}
            for ch in chans:
                inp = {"channelId": ch["id"], "text": caption(cfg, pack, ch["service"], long_url),
                       "schedulingType": "automatic", "mode": "customScheduled", "dueAt": iso(slot),
                       "needsApproval": False,
                       "assets": [{"video": {"url": url, "metadata": {"thumbnailOffset": 0,
                                                                     "title": pack["youtube_title"][:100]}}}]}
                md = metadata(cfg, pack, ch["service"])
                if md:
                    inp["metadata"] = md
                try:
                    ids[ch["service"]] = create_post(key, inp)
                    log(f"   scheduled on {ch['service']}")
                except BufferFull:
                    raise
                except Exception as e:
                    log(f"   {ch['service']} failed: {e}")
            if not ids:
                raise RuntimeError("no platform accepted the post")
            state["booked"].append({"slot": iso(slot), "pack": pp.stem, "title": pack["youtube_title"],
                                    "repo_path": rp, "url": url, "post_ids": ids})
            shutil.move(str(pp), used / pp.name)
            save()
        except BufferFull as e:
            log(f"   Buffer queue is full ({e}) - trying again next run")
            break
        except Exception as e:
            tries = state.setdefault("tries", {})
            tries[pp.stem] = tries.get(pp.stem, 0) + 1
            log(f"   failed (try {tries[pp.stem]} of 3): {e}")
            if tries[pp.stem] >= 3:
                shutil.move(str(pp), failed / pp.name)
            save()
            break
    save()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only")
    a = ap.parse_args()
    channels = json.loads((HERE / "channels.json").read_text())
    pages = None
    if not a.dry_run:
        pages = Pages()
    for slug, cfg in channels.items():
        if a.only and slug != a.only:
            continue
        if not cfg.get("enabled") and not a.dry_run:
            log(f"=== {cfg['name']}: switched off in channels.json - skipping")
            continue
        try:
            run_channel(slug, cfg, pages, a.dry_run)
        except Exception as e:
            log(f"   {cfg['name']} stopped: {e}")


if __name__ == "__main__":
    main()
