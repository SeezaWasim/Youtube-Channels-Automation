"""Save post analytics for all 9 accounts (3 Buffer accounts) into analytics/<channel>.json,
plus public YouTube channel stats. Reads only; posts nothing. Used by the morning report to Stella."""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "maker"))
import posts_query as pq  # noqa: E402

CHANNELS = json.loads((HERE.parent / "maker" / "channels.json").read_text())


def youtube_stats(channel_id):
    try:
        out = subprocess.run(["yt-dlp", "--no-warnings", "--flat-playlist", "-J",
                              f"https://www.youtube.com/channel/{channel_id}/videos"],
                             capture_output=True, text=True, timeout=300).stdout
        j = json.loads(out)
        vids = j.get("entries") or []
        return {"subscribers": j.get("channel_follower_count"), "long_videos": len(vids),
                "long_video_views": sum(v.get("view_count") or 0 for v in vids)}
    except Exception as e:
        return {"error": str(e)[:200]}


for slug, cfg in CHANNELS.items():
    key = os.environ.get(cfg["buffer_key_env"])
    if not key:
        print(f"{slug}: no key, skipped")
        continue
    try:
        orgs = pq.gql(key, "query { account { organizations { id name } } }")["account"]["organizations"]
        chans, posts, scheduled = [], [], 0
        for o in orgs:
            for c in pq.gql(key, "query { channels(input: {organizationId: %s}) { id name service serviceId } }"
                            % json.dumps(o["id"]))["channels"]:
                chans.append(c)
            for p in pq.list_posts(key, o["id"], ["sent"]):
                posts.append({"service": p["channelService"], "sentAt": p.get("sentAt"), "link": p.get("externalLink"),
                              "text_start": (p.get("text") or "")[:80],
                              "metrics": {m["type"]: m["value"] for m in (p.get("metrics") or [])}})
            scheduled += len(pq.list_posts(key, o["id"], ["scheduled"]))
        yt = next((c for c in chans if c["service"] == "youtube"), None)
        out = {"account": cfg["name"], "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "channels": [{"id": c["id"], "name": c["name"], "service": c["service"]} for c in chans],
               "youtube": youtube_stats(yt["serviceId"]) if yt else None,
               "scheduled_posts": scheduled,
               "posts": sorted(posts, key=lambda p: p["sentAt"] or "", reverse=True)}
        (HERE / f"{slug}.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
        print(f"{slug}: {len(chans)} channels, {len(posts)} sent, {scheduled} scheduled")
    except Exception as e:
        print(f"{slug}: failed: {e}")
