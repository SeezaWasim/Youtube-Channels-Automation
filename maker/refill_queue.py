"""Keep at least three unused short topic packs per channel."""
import datetime as dt
import json
import pathlib
import re

import os
import llm

SCHEMA = {
    "type": "object",
    "properties": {
        "youtube_title": {"type": "string"},
        "caption": {"type": "string"},
        "hook_text": {"type": "string"},
        "character": {"type": "string"},
        "scenes": {"type": "array", "items": {"type": "object", "properties": {
            "say": {"type": "string"}, "visual": {"type": "string"}},
            "required": ["say", "visual"]}},
    },
    "required": ["youtube_title", "caption", "hook_text", "scenes"],
}


def refill(channel, queue, minimum=3):
    queue = pathlib.Path(queue)
    pending = list(queue.glob("*.json"))
    if len(pending) >= minimum:
        return 0
    if not (os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN")):
        print(f"{channel}: Cloudflare AI credentials missing; {len(pending)} topics remain", flush=True)
        return 0
    titles = []
    for folder in (queue, queue / "used", queue / "failed"):
        for path in sorted(folder.glob("*.json"))[-60:]:
            try:
                titles.append(json.loads(path.read_text())["youtube_title"])
            except (ValueError, KeyError):
                pass
    if channel == "the-theology-lab":
        topic = ("A faithful, accessible Bible explainer. Distinguish text from interpretation; "
                 "use a specific passage; avoid invented historical claims.")
    elif channel == "the-better-habit":
        topic = ("A practical food or daily habit explainer. Avoid medical advice, disease claims, "
                 "dramatic health promises, and exact statistics. Keep it useful and cautious.")
    else:
        topic = ("An original, gentle Tinkletown bedtime tale for young children, told in rhyming "
                 "couplets (each scene's say is one couplet), with one named animal character, a small "
                 "relatable challenge, a comforting resolution and one clear lesson (sharing, patience, "
                 "saying sorry, courage, kindness). Also return 'character': a one-line visual "
                 "description of the main character (species, colour, one clothing item) so every "
                 "picture shows the same character. youtube_title style: 'Toby Tortoise Keeps Going "
                 "🐢🏁 #Perseverance #TinkletownTales'. No scary content, audience comments, or calls to follow.")
    prompt = (
        f"Create one NEW video topic pack for {channel}: {topic} "
        "Return JSON with youtube_title (under 90 chars), caption, hook_text, and scenes. "
        "Scenes must be 7 to 10 objects, each with say (one to two spoken sentences) and "
        "visual (one specific image prompt). Spoken text should total 100–160 words. "
        "No copyrighted characters or brand names. No duplicate of these prior titles: "
        + json.dumps(titles[-60:], ensure_ascii=False)
    )
    pack = llm.generate_json(prompt, SCHEMA, max_tokens=1000)
    scenes = pack.get("scenes", [])
    count = sum(len(re.findall(r"\b[\w']+\b", s.get("say", ""))) for s in scenes)
    if not 7 <= len(scenes) <= 10 or not 100 <= count <= 160:
        raise ValueError(f"Rejected generated topic: {len(scenes)} scenes, {count} words")
    if any(not s.get("say") or not s.get("visual") for s in scenes):
        raise ValueError("Rejected generated topic with an incomplete scene")
    if pack["youtube_title"] in titles:
        raise ValueError("Rejected duplicate topic")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-z0-9]+", "-", pack["youtube_title"].lower()).strip("-")[:45]
    path = queue / f"{stamp}-{slug}.json"
    path.write_text(json.dumps(pack, indent=2, ensure_ascii=False) + "\n")
    print(f"{channel}: added {path.name}", flush=True)
    return 1
