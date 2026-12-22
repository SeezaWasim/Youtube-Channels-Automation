"""Replace one already-booked short: re-render it, host the new file, delete the old Buffer
posts and book the new video in the same slot.

    python maker/replace_post.py <channel> <pack-name>
"""
import datetime as dt
import json
import sys

import poster
import make_video
import posts_query as pq


def mutation_names(key):
    q = pq.gql(key, '{ __schema { mutationType { fields { name args { name type { name kind ofType { name } } } } } } }')
    return {f["name"]: f for f in q["__schema"]["mutationType"]["fields"]}


def delete_post(key, pid, muts):
    f = muts["deletePost"]
    arg = f["args"][0]
    tname = arg["type"].get("name") or (arg["type"].get("ofType") or {}).get("name")
    if arg["name"] == "input":
        q = "mutation($v: %s!) { deletePost(input: $v) { __typename } }" % tname
        return pq.gql(key, q, {"v": {"id": pid}})
    q = "mutation($v: %s!) { deletePost(%s: $v) { __typename } }" % (tname, arg["name"])
    return pq.gql(key, q, {"v": pid})


def main(slug, name):
    cfg = json.loads((poster.HERE / "channels.json").read_text())[slug]
    key = poster.os.environ[cfg["buffer_key_env"]]
    sp = poster.STATE_DIR / f"{slug}.json"
    state = json.loads(sp.read_text())
    b = next(x for x in state["booked"] if x["pack"] == name)
    pack_path = poster.ROOT / "queue" / slug / "used" / f"{name}.json"
    pack = json.loads(pack_path.read_text())
    mp4 = poster.MADE / f"{slug}-{name}-v2.mp4"
    make_video.make(slug, pack_path, mp4)
    pages = poster.Pages()
    rp = f"v/{slug}/{name}-v2.mp4"
    pages.commit(add={rp: poster.shrink(mp4)}, delete=[b["repo_path"]], message=f"{slug}: replace {name}")
    url = pages.wait_public(rp)
    muts = mutation_names(key)
    for svc, pid in b["post_ids"].items():
        try:
            print(svc, "delete", delete_post(key, pid, muts), flush=True)
        except Exception as e:
            print(svc, "delete failed", e, flush=True)
    orgs, chans = poster.buffer_channels(key)
    chans = [c for c in chans if c["id"] in cfg["channel_ids"]]
    slot = poster.parse(b["slot"])
    ids = {}
    for ch in chans:
        inp = {"channelId": ch["id"], "text": poster.caption(cfg, pack, ch["service"]),
               "schedulingType": "automatic", "mode": "customScheduled", "dueAt": poster.iso(slot),
               "needsApproval": False,
               "assets": [{"video": {"url": url, "metadata": {"thumbnailOffset": 0, "title": pack["youtube_title"][:100]}}}]}
        md = poster.metadata(cfg, pack, ch["service"])
        if md:
            inp["metadata"] = md
        ids[ch["service"]] = poster.create_post(key, inp)
        print("booked", ch["service"], flush=True)
    b.update({"repo_path": rp, "url": url, "post_ids": ids, "replaced": dt.datetime.now(dt.timezone.utc).isoformat()})
    sp.write_text(json.dumps(state, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
