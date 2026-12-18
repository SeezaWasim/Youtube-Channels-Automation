"""Read-only study of the three channels: lists each Buffer account's channels and the
existing YouTube videos (titles, views, length, tags, thumbnails). Posts nothing."""
import json, os, pathlib, subprocess, urllib.request
import requests

OUT = pathlib.Path(__file__).resolve().parent / "out"
OUT.mkdir(exist_ok=True)
API = "https://api.buffer.com"
ACCOUNTS = {"the-theology-lab": "TTL_BUFFER_API", "the-better-habit": "TBH_BUFFER_API",
            "tinkle-town-tales": "TTT_BUFFER_API"}


def gql(key, q, v=None):
    d = requests.post(API, json={"query": q, "variables": v or {}},
                      headers={"Authorization": f"Bearer {key}"}, timeout=90).json()
    if d.get("errors"):
        raise RuntimeError(json.dumps(d["errors"])[:600])
    return d["data"]


def scalar_fields(key, typename):
    t = gql(key, 'query($n:String!){__type(name:$n){fields{name type{kind name ofType{kind name}}}}}', {"n": typename})["__type"]
    out = []
    for f in t["fields"]:
        ty = f["type"]
        k = ty["kind"] if ty["kind"] != "NON_NULL" else ty["ofType"]["kind"]
        if k in ("SCALAR", "ENUM"):
            out.append(f["name"])
    return out


def ytdlp(*args):
    r = subprocess.run(["yt-dlp", "--no-warnings", *args], capture_output=True, text=True, timeout=600)
    return r.stdout, r.stderr[-800:]


report = {}
for name, env in ACCOUNTS.items():
    key = os.environ.get(env)
    rep = report[name] = {}
    if not key:
        rep["error"] = f"{env} missing"
        continue
    try:
        orgs = gql(key, "query { account { organizations { id name } } }")["account"]["organizations"]
        fields = scalar_fields(key, "Channel")
        rep["channel_fields"] = fields
        chans = []
        for o in orgs:
            chans += gql(key, "query { channels(input: {organizationId: %s}) { %s } }" % (json.dumps(o["id"]), " ".join(fields)))["channels"]
        rep["orgs"] = orgs
        rep["channels"] = chans
    except Exception as e:
        rep["error"] = str(e)
        continue
    for ch in chans:
        if ch.get("service") != "youtube":
            continue
        cands = []
        for k in ("serviceId", "externalId"):
            if ch.get(k):
                cands.append(f"https://www.youtube.com/channel/{ch[k]}")
        for k in ("url", "serviceUrl", "link", "externalLink"):
            if ch.get(k):
                cands.append(ch[k])
        vids = []
        for base in cands:
            for tab in ("videos", "shorts"):
                out, err = ytdlp("--flat-playlist", "-J", f"{base.rstrip('/')}/{tab}")
                try:
                    j = json.loads(out)
                    assert isinstance(j, dict)
                    rep.setdefault("yt_channel", {k: j.get(k) for k in ("channel", "channel_id", "uploader_id", "channel_follower_count", "description", "channel_url")})
                    for e in j.get("entries") or []:
                        vids.append({"tab": tab, "id": e.get("id"), "title": e.get("title"), "views": e.get("view_count"), "duration": e.get("duration")})
                except Exception:
                    rep.setdefault("yt_errors", []).append(f"{base}/{tab}: {err}")
            if vids:
                break
        rep["videos"] = vids
        top = sorted(vids, key=lambda v: v.get("views") or 0, reverse=True)[:8]
        details = []
        for v in top + [x for x in vids[:4] if x not in top]:
            out, err = ytdlp("-J", "--skip-download", f"https://www.youtube.com/watch?v={v['id']}")
            try:
                j = json.loads(out)
                assert isinstance(j, dict)
            except Exception:
                details.append({"id": v["id"], "error": err})
                continue
            details.append({k: j.get(k) for k in ("id", "title", "description", "tags", "categories", "duration", "view_count",
                                                  "like_count", "comment_count", "upload_date", "width", "height")})
            thumb = j.get("thumbnail")
            if thumb:
                try:
                    urllib.request.urlretrieve(thumb, OUT / f"{name}-{v['id']}.jpg")
                except Exception:
                    pass
        rep["video_details"] = details

(OUT / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
for n, r in report.items():
    print(n, r.get("error") or f"{len(r.get('channels', []))} channels, {len(r.get('videos', []))} videos")
