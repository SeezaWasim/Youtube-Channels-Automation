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
        "comment_prompt": {"type": "string"},
        "character": {"type": "string"},
        "scenes": {"type": "array", "items": {"type": "object", "properties": {
            "say": {"type": "string"}, "visual": {"type": "string"}},
            "required": ["say", "visual"]}},
    },
    "required": ["youtube_title", "caption", "hook_text", "scenes"],
}
MIN_WORDS, MAX_WORDS = 95, 160
ATTEMPTS = 4


def words(pack):
    return sum(len(re.findall(r"\b[\w']+\b", s.get("say", ""))) for s in pack.get("scenes", []))


def problems(pack, titles):
    """What is wrong with a draft, in words the model can act on. Empty when it is usable."""
    scenes, count, bad = pack.get("scenes") or [], words(pack), []
    if not 7 <= len(scenes) <= 10:
        bad.append(f"It has {len(scenes)} scenes; write exactly 8.")
    if count < MIN_WORDS:
        bad.append(f"The spoken text is only {count} words; write about 120. Add one concrete detail "
                   "or example to each scene. Do not pad sentences with filler words.")
    if count > MAX_WORDS:
        bad.append(f"The spoken text is {count} words; cut it to about 130.")
    if any(not s.get("say") or not s.get("visual") for s in scenes):
        bad.append("Every scene needs both say and visual.")
    if not all(pack.get(k) for k in ("youtube_title", "caption", "hook_text")):
        bad.append("youtube_title, caption and hook_text must all be filled in.")
    elif len(pack["youtube_title"]) > 100:
        bad.append("youtube_title must be under 90 characters.")
    elif pack["youtube_title"].casefold() in {t.casefold() for t in titles}:
        bad.append("That title was already used; pick a different subject.")
    return bad


def example(queue):
    """The newest posted topic, so the model copies its length and format."""
    for path in sorted((queue / "used").glob("*.json"), reverse=True):
        try:
            pack = json.loads(path.read_text())
        except ValueError:
            continue
        if not problems(pack, []):
            return {k: pack[k] for k in SCHEMA["properties"] if k in pack}
    return None


def write_pack(prompt, titles):
    """Ask for a topic, and send a draft that breaks a rule back with the reason."""
    ask = prompt
    for attempt in range(1, ATTEMPTS + 1):
        try:
            pack = llm.generate_json(ask, SCHEMA, max_tokens=2000)
        except ValueError as e:         # cut-off or broken JSON; an outage raises RuntimeError and stops here
            bad = [f"The JSON was not valid ({e})."]
            draft = ""
        else:
            bad = problems(pack, titles)
            if not bad:
                return pack
            draft = "\nYour last draft:\n" + json.dumps(pack, ensure_ascii=False)
        print(f"   topic draft {attempt} of {ATTEMPTS} rejected: {' '.join(bad)}", flush=True)
        ask = prompt + draft + "\nRewrite it in full and fix this: " + " ".join(bad)
    raise ValueError(f"no usable topic after {ATTEMPTS} drafts: {' '.join(bad)}")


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
    sample = example(queue)
    added = 0
    while len(pending) + added < minimum:
        prompt = (
            f"Create one NEW video topic pack for {channel}: {topic} "
            "Return JSON with youtube_title (under 90 chars), caption, hook_text (2 to 5 words), "
            "comment_prompt (one short question for viewers; empty for a children's tale) and scenes. "
            "Write exactly 8 scenes, each with say (one or two spoken sentences, 14 to 18 words) and "
            "visual (one specific image prompt, with no text or labels in the picture). "
            "The spoken text must total 110 to 140 words. "
            "Scene 1 opens with a surprising question or claim. Every scene adds a new, true, specific point, "
            "in plain spoken English with no filler words and no repeated ideas. "
            "Pictures must fit the time and place of the story, with nothing modern in ancient scenes. "
            "No copyrighted characters or brand names. No duplicate of these prior titles: "
            + json.dumps(titles[-60:], ensure_ascii=False)
            + ("\nCopy the format, tone and length of this example, but not its subject:\n"
               + json.dumps(sample, ensure_ascii=False) if sample else "")
        )
        pack = write_pack(prompt, titles)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^a-z0-9]+", "-", pack["youtube_title"].lower()).strip("-")[:45].strip("-")
        path = queue / f"{stamp}-{slug}.json"
        path.write_text(json.dumps(pack, indent=2, ensure_ascii=False) + "\n")
        titles.append(pack["youtube_title"])
        added += 1
        print(f"{channel}: added {path.name}", flush=True)
    return added
