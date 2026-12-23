"""Expand a short topic into an 8–12 minute landscape episode.

The short pack remains the seed and cutdown. A generated long pack is cached in
queue/<channel>/long/ so retries never silently change the script.
"""
import json
import pathlib
import re

import llm

SCHEMA = {
    "type": "object",
    "properties": {
        "youtube_title": {"type": "string"},
        "hook_text": {"type": "string"},
        "scenes": {"type": "array", "items": {"type": "object", "properties": {
            "say": {"type": "string"}, "visual": {"type": "string"},
            "keywords": {"type": "array", "items": {"type": "string"}}},
            "required": ["say", "visual"]}},
    },
    "required": ["youtube_title", "hook_text", "scenes"],
}


def validate(pack, seed):
    scenes = pack.get("scenes")
    if not isinstance(scenes, list) or not 10 <= len(scenes) <= 14:
        raise ValueError("Long episode needs 10–14 scenes")
    words = sum(len(re.findall(r"\b[\w']+\b", s.get("say", ""))) for s in scenes)
    if not 1300 <= words <= 1900:
        raise ValueError(f"Long episode needs 1300–1900 words; got {words}")
    if any(not s.get("say") or not s.get("visual") for s in scenes):
        raise ValueError("Every scene needs narration and a visual")
    pack["youtube_title"] = re.sub(r"\s*#Shorts\b", "", pack.get("youtube_title") or
                                     seed.get("long_video") or seed["youtube_title"], flags=re.I).strip()[:100]
    pack["hook_text"] = pack.get("hook_text") or seed.get("hook_text", "")
    return pack


def generate(channel, seed_path):
    seed_path = pathlib.Path(seed_path)
    out_dir = seed_path.parent / "long"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / seed_path.name
    seed = json.loads(seed_path.read_text())
    if out.exists():
        validate(json.loads(out.read_text()), seed)
        return out
    kind = "Biblical explainer" if channel == "the-theology-lab" else "everyday food and habit explainer"
    guard = (
        "Distinguish what the Biblical text states from interpretation. Cite book and verse "
        "in the spoken narration only when certain. Avoid invented historical details."
        if channel == "the-theology-lab" else
        "Avoid medical advice, disease prevention or treatment promises, exact nutrient "
        "claims, and claims of clinical certainty. Explain the practical habit with careful "
        "language. Never claim the food is a substitute for medical care."
    )
    prompt = (
        f"Write an original {kind} video based on this approved short topic. "
        "Return JSON with keys youtube_title, hook_text, scenes. Scenes is an array of "
        "10 to 14 objects, each with say (spoken narration), visual (specific image prompt) and "
        "keywords (6 short 1-3 word search terms for stock footage or classic paintings of that scene, "
        "e.g. 'olive oil pouring', 'Moses Red Sea'). "
        "Total spoken narration must be 1400 to 1800 words, for an 8–12 minute video. "
        "Use a clear beginning, explanation, useful takeaway, and ending. "
        "Each scene should be 110–150 words and have one visually coherent subject. "
        "Use 16:9 imagery. No calls to buy, no fake quotations, no repetition to pad length. "
        f"{guard}\nSeed: {json.dumps(seed, ensure_ascii=False)}"
    )
    pack = validate(llm.generate_json(prompt, SCHEMA, max_tokens=8192), seed)
    out.write_text(json.dumps(pack, indent=2, ensure_ascii=False) + "\n")
    return out
