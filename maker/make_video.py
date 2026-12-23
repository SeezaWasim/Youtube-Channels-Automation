"""Turn one topic pack into a finished 1080x1920 short.

    python maker/make_video.py <channel> <pack.json> <out.mp4>

A pack has a list of scenes ({"say": narration, "visual": what to show}). The narration is
read by Microsoft Edge's free neural voices (edge-tts), and each scene gets its visual from
the channel's source:
  paintings   - public-domain paintings from Wikimedia Commons (The Theology Lab)
  pixabay     - Pixabay stock video (The Better Habit; needs PIXABAY_API_KEY)
  ai_pictures - free AI pictures from Pollinations (Tinkle Town Tales)
Captions are burned in word by word, with the current word highlighted, plus a hook title
for the first seconds.
"""
import asyncio
import hashlib
import json
import os
import pathlib
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.parse

import requests

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
CACHE = ROOT / ".cache"
FONTS = CACHE / "fonts"
W, H, FPS = 1080, 1920, 30
UA = {"User-Agent": "ChannelShortsMaker/1.1 (https://github.com/SeezaWasim/Youtube-Channels-Automation) python-requests"}

FONT_FILES = {
    "Anton": "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
    "Luckiest Guy": "https://raw.githubusercontent.com/google/fonts/main/apache/luckiestguy/LuckiestGuy-Regular.ttf",
}


def log(*a):
    print(*a, flush=True)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {r.stderr[-1500:]}")
    return r.stdout


def get(url, dest, tries=3, timeout=120, **kw):
    for i in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=timeout, stream=True, **kw)
            if r.status_code == 200:
                with open(dest, "wb") as f:
                    for chunk in r.iter_content(1 << 16):
                        f.write(chunk)
                if pathlib.Path(dest).stat().st_size > 5000:
                    return True
            else:
                log(f"   {r.status_code} from {url[:90]}")
        except requests.RequestException as e:
            log(f"   download error ({e.__class__.__name__}) {url[:90]}")
        time.sleep(4 * (i + 1))
    return False


def fonts():
    FONTS.mkdir(parents=True, exist_ok=True)
    for name, url in FONT_FILES.items():
        dest = FONTS / url.rsplit("/", 1)[1]
        if not dest.exists():
            get(url, dest)


# ------------------------------------------------------------------ voice
async def _tts(text, voice, rate, mp3):
    import edge_tts
    try:
        com = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
    except TypeError:  # older edge-tts
        com = edge_tts.Communicate(text, voice, rate=rate)
    words = []
    with open(mp3, "wb") as f:
        async for chunk in com.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append({"w": chunk["text"], "start": chunk["offset"] / 1e7,
                              "end": (chunk["offset"] + chunk["duration"]) / 1e7})
    return words


def duration(path):
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)]))


def narrate(scenes, voice, rate, work):
    """One voice track for the whole short; returns word timings and each scene's start time."""
    text = " ".join(s["say"].strip() for s in scenes)
    mp3 = work / "voice.mp3"
    for i in range(4):
        try:
            words = asyncio.run(_tts(text, voice, rate, mp3))
            break
        except Exception as e:
            if i == 3:
                raise
            log(f"   voice retry ({e})")
            time.sleep(10)
    total = duration(mp3)
    # edge-tts can report a word twice; keep one per start time, in order
    seen, clean = set(), []
    for w in sorted(words, key=lambda w: w["start"]):
        k = round(w["start"], 2)
        if k in seen:
            continue
        seen.add(k)
        clean.append(w)
    words = clean
    # map scenes onto word timings by word count
    starts, idx = [], 0
    for s in scenes:
        starts.append(words[min(idx, len(words) - 1)]["start"] if words else 0)
        idx += len(re.findall(r"[\w']+", s["say"]))
    starts[0] = 0.0
    return mp3, words, starts, total


# ------------------------------------------------------------------ visuals
def wikimedia_painting(query, work, n, used):
    api = "https://commons.wikimedia.org/w/api.php"
    params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
              "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": 25, "prop": "imageinfo",
              "iiprop": "url|size|mime", "iiurlwidth": 1920}
    try:
        pages = requests.get(api, params=params, headers=UA, timeout=60).json().get("query", {}).get("pages", {})
    except Exception as e:
        log(f"   Wikimedia search failed: {e}")
        return None
    cands = []
    for p in sorted(pages.values(), key=lambda p: p.get("index", 99)):
        ii = (p.get("imageinfo") or [{}])[0]
        if ii.get("mime") not in ("image/jpeg", "image/png") or ii.get("width", 0) < 900:
            continue
        title = p.get("title", "").lower()
        if any(b in title for b in ("logo", "map", "diagram", "icon", "coat of arms", "stamp", "photo")):
            continue
        url = ii.get("thumburl") or ii.get("url")
        if url in used:
            continue
        cands.append(url)
    for url in cands[:4]:
        dest = work / f"v{n}.jpg"
        time.sleep(1)
        if get(url, dest):
            used.add(url)
            return dest
    return None


STOP = {"with", "from", "into", "over", "under", "that", "this", "your", "close", "shot", "macro", "bright",
        "fresh", "small", "big", "dramatic", "lighting", "table", "wooden", "kitchen", "healthy"}


def tags_match(query, tags):
    """Pixabay ranks by popularity, so keep only hits whose tags share a real word with the search."""
    words = [w.rstrip("s") for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 3 and w not in STOP]
    if not words:
        return True
    t = tags.lower()
    return any(w[:5] in t for w in words)


def pixabay_video(query, work, n, used):
    key = os.environ.get("PIXABAY_API_KEY")
    if not key:
        raise RuntimeError("PIXABAY_API_KEY is not set")
    try:
        hits = requests.get("https://pixabay.com/api/videos/", params={"key": key, "q": query, "per_page": 20,
                            "safesearch": "true"}, timeout=60).json().get("hits", [])
    except Exception as e:
        log(f"   Pixabay search failed: {e}")
        return None
    random.Random(query).shuffle(hits)
    for h in sorted(hits, key=lambda h: h.get("duration", 0) < 6):
        if h["id"] in used or not tags_match(query, h.get("tags", "")):
            continue
        vids = h.get("videos", {})
        v = vids.get("large") if vids.get("large", {}).get("url") else vids.get("medium")
        if not v or not v.get("url"):
            continue
        dest = work / f"v{n}.mp4"
        if get(v["url"], dest, timeout=300):
            used.add(h["id"])
            return dest
    return None


def pixabay_image(query, work, n, used):
    key = os.environ.get("PIXABAY_API_KEY")
    if not key:
        return None
    try:
        hits = requests.get("https://pixabay.com/api/", params={"key": key, "q": query, "per_page": 20, "image_type": "photo",
                            "safesearch": "true", "orientation": "horizontal" if W > H else "vertical"}, timeout=60).json().get("hits", [])
    except Exception:
        return None
    for h in hits:
        if h["id"] in used or not tags_match(query, h.get("tags", "")):
            continue
        dest = work / f"v{n}.jpg"
        if get(h["largeImageURL"], dest):
            used.add(h["id"])
            return dest
    return None


CF_EXHAUSTED = False   # set once Cloudflare says the free daily allowance is used up


def ai_picture(prompt, work, n, seed):
    """Free AI picture: Cloudflare Workers AI (free 10k neurons/day) if its keys are set, else Pollinations."""
    import base64
    dest = work / f"v{n}.jpg"
    global CF_EXHAUSTED
    acct, tok = os.environ.get("CF_ACCOUNT_ID"), os.environ.get("CF_API_TOKEN")
    if acct and tok and not CF_EXHAUSTED:
        base = f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/@cf/black-forest-labs/"
        h = {"Authorization": f"Bearer {tok}"}
        attempts = [
            ("flux-2-klein-4b", dict(files={"prompt": (None, prompt[:2000]), "width": (None, "1344" if W > H else "768"),
                                            "height": (None, "768" if W > H else "1344"), "seed": (None, str(seed))})),
            ("flux-1-schnell", dict(json={"prompt": prompt[:2000], "steps": 6, "seed": seed})),
        ]
        for model, kw in attempts:
            if CF_EXHAUSTED:
                break
            for i in range(3):
                try:
                    r = requests.post(base + model, headers=h, timeout=180, **kw)
                    img = (r.json().get("result") or {}).get("image") if r.headers.get("content-type", "").startswith("application/json") else None
                    if r.status_code == 200 and img:
                        dest.write_bytes(base64.b64decode(img))
                        return dest
                    if r.status_code == 200 and r.content[:3] == b"\xff\xd8\xff":
                        dest.write_bytes(r.content)
                        return dest
                    log(f"   Cloudflare {model}: {r.status_code} {r.text[:200]}")
                    if r.status_code == 429 and "daily free allocation" in r.text:
                        CF_EXHAUSTED = True
                        log("   Cloudflare's free daily allowance is used up - using free stock pictures for the rest of this run")
                        break
                    if r.status_code in (400, 404, 422):
                        break
                except requests.RequestException as e:
                    log(f"   Cloudflare {model} error: {e.__class__.__name__}")
                time.sleep(5 * (i + 1))
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt) +
           f"?width={W}&height={H}&model=flux&nologo=true&seed={seed}")
    params = {}
    if os.environ.get("POLLINATIONS_TOKEN"):
        params["token"] = os.environ["POLLINATIONS_TOKEN"]
    if get(url, dest, tries=3, timeout=240, params=params):
        return dest
    return None


def make_visual(cfg, pack, scene, work, n, used):
    src = cfg["visuals"]
    q = scene["visual"]
    path = None
    if q.startswith("ai:"):
        src, q = "ai_pictures", q[3:].strip()
    if src == "paintings":
        path = wikimedia_painting(q, work, n, used) or wikimedia_painting(" ".join(q.split()[:2]) + " painting", work, n, used)
    elif src == "pixabay":
        path = pixabay_video(q, work, n, used) or pixabay_video(q.split()[0], work, n, used)
    elif src == "ai_pictures":
        orientation = "Horizontal 16:9 composition" if W > H else "Vertical composition"
        prompt = f"{cfg.get('style', '')}. {pack.get('character', '')}. Scene: {q}. {orientation}. No text, no words, no letters, no labels, no signs, no packaging print."
        seed = int(hashlib.md5(pack["youtube_title"].encode()).hexdigest()[:6], 16) + n
        path = ai_picture(prompt, work, n, seed)
    if not path and src == "ai_pictures":
        # free fallbacks when no AI picture could be made (e.g. Cloudflare's daily allowance is used up)
        terms = stock_terms({"visual": q})
        if cfg.get("name") == "The Theology Lab":
            for t in terms[:3]:
                path = wikimedia_painting(f"{t} painting", work, n, used)
                if path:
                    break
        elif cfg.get("made_for_kids"):
            for t in terms[:3]:
                path = pixabay_image(f"{t} cartoon", work, n, used) or pixabay_image(t, work, n, used)
                if path:
                    break
        else:
            for t in terms[:3]:
                path = pixabay_video(t, work, n, used)
                if path:
                    break
    if not path:
        path = pixabay_image(q, work, n, used)
    if not path:
        raise RuntimeError(f"no visual found for scene {n}: {q}")
    return path


def clip_from(path, dur, work, n, motion):
    """Turn a picture or video into a dur-second 1080x1920 clip with gentle movement."""
    out = work / f"c{n}.mp4"
    frames = max(int(dur * FPS) + 2, 2)
    if path.suffix == ".mp4":
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},"
              f"setsar=1,format=yuv420p")
        run(["ffmpeg", "-v", "error", "-y", "-stream_loop", "-1", "-i", str(path), "-t", f"{dur:.3f}",
             "-vf", vf, "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(out)])
        return out
    # picture: cover the frame (scaled up 20%) and pan / zoom across it
    big_w, big_h = int(W * 1.2), int(H * 1.2)
    if motion == "pan":     # wide paintings: drift sideways
        expr_x = f"(iw-ow)*min(n/{frames},1)" if n % 2 == 0 else f"(iw-ow)*(1-min(n/{frames},1))"
        vf = (f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase,crop=iw:{big_h},"
              f"crop={W}:{H}:x='{expr_x}':y=(ih-oh)/2,fps={FPS}")
    else:                   # zoom in slowly
        vf = (f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase,crop={big_w}:{big_h},"
              f"zoompan=z='min(1+0.0009*on,1.18)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:"
              f"s={W}x{H}:fps={FPS}")
    vf += ",setsar=1,format=yuv420p"
    run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(path), "-t", f"{dur:.3f}", "-vf", vf,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS), str(out)])
    return out


# ------------------------------------------------------------------ captions
def ts(t):
    t = max(t, 0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def ass_escape(s):
    return s.replace("{", "(").replace("}", ")").replace("\n", " ")


def captions(cfg, pack, words, total, path):
    font = "Luckiest Guy" if cfg.get("font") == "Baloo" else cfg.get("font", "Anton")
    landscape = W > H
    cap_size, hook_size = (74, 92) if landscape else (92, 112)
    cap_y, hook_y = (H - 115, 105) if landscape else (H - 560, 260)
    hl = cfg.get("highlight", "&H0000E5FF").rstrip("&") + "&"
    hook_col = cfg.get("hook_color", "&H0000E5FF")
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{cap_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,1,0,1,7,3,2,80,80,115,1
Style: Hook,{font},{hook_size},{hook_col},&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,1,0,1,9,4,8,70,70,105,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    hook = pack.get("hook_text", "").strip()
    if hook:
        ev.append(f"Dialogue: 1,{ts(0)},{ts(min(3.2, total))},Hook,,0,0,0,,{{\\an8\\pos({W // 2},{hook_y})\\fad(150,250)}}{ass_escape(hook.upper() if font == 'Anton' else hook)}")
    n = max(int(cfg.get("words_per_line", 3)), 1)
    groups = [words[i:i + n] for i in range(0, len(words), n)]
    for gi, g in enumerate(groups):
        g_end = groups[gi + 1][0]["start"] if gi + 1 < len(groups) else total
        for wi, w in enumerate(g):
            start = w["start"]
            end = g[wi + 1]["start"] if wi + 1 < len(g) else g_end
            parts = []
            for wj, x in enumerate(g):
                t = ass_escape(x["w"]).upper()
                if wj == wi:
                    parts.append(f"{{\\c{hl}\\fscx112\\fscy112}}{t}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}")
                else:
                    parts.append(t)
            ev.append(f"Dialogue: 0,{ts(start)},{ts(end)},Cap,,0,0,0,,{{\\an2\\pos({W // 2},{cap_y})}}{' '.join(parts)}")
    pathlib.Path(path).write_text(head + "\n".join(ev) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ long episodes
SHOT_SECONDS = 12   # a new visual about this often in full-length episodes
STOP = set("a an the of and or in on at to with for from by into over under near its his her their this that "
           "is are be showing shows show while as very small large big close up shot scene image photo picture "
           "realistic cinematic dramatic beautiful soft warm bright light lighting background".split())


def stock_terms(scene):
    """Short search terms for free stock/painting libraries: the pack's own keywords, else words from the prompt."""
    terms = [k for k in scene.get("keywords") or [] if isinstance(k, str) and k.strip()]
    if terms:
        return terms
    words = [w for w in re.findall(r"[A-Za-z']+", scene["visual"].replace("ai:", "").lower()) if w not in STOP]
    out = [" ".join(words[i:i + 2]) for i in range(0, min(len(words), 10), 2)]
    return [t for t in out if t] or ["nature"]


def free_visual(cfg, channel_paintings, term, work, n, used):
    if channel_paintings:
        return (wikimedia_painting(f"{term} painting", work, n, used)
                or wikimedia_painting(term, work, n, used) or pixabay_image(term, work, n, used))
    if cfg.get("long_stock") == "photos":   # food footage on Pixabay is hit and miss; photos match far better
        return pixabay_image(term, work, n, used) or pixabay_video(term, work, n, used)
    return pixabay_video(term, work, n, used) or pixabay_image(term, work, n, used)


def long_scene_clips(cfg, pack, scene, dur, work, i, used):
    """One AI picture for the scene's key moment, then free stock video (Better Habit) or classic
    paintings (Theology Lab) so the picture changes every ~SHOT_SECONDS."""
    shots = max(2, round(dur / SHOT_SECONDS))
    per = dur / shots
    paintings = cfg.get("name") == "The Theology Lab" or cfg.get("long_visuals") == "paintings"
    terms = stock_terms(scene)
    clips, first = [], None
    for j in range(shots):
        n = i * 100 + j
        src = None
        if j == 0 and (i % 2 == 0 or cfg.get("long_ai_every_scene")):   # AI picture on every other scene keeps two episodes a day inside Cloudflare's free allowance
            try:
                src = make_visual(cfg, pack, scene, work, n, used)
            except Exception as e:
                log(f"   AI picture skipped ({e})")
        if src is None:
            src = free_visual(cfg, paintings, terms[j % len(terms)], work, n, used)
        if src is None:
            src = first
        if src is None:
            raise RuntimeError(f"no visual found for scene {i}")
        first = first or src
        motion = "pan" if paintings and src.suffix != ".mp4" else "zoom"
        clips.append(clip_from(src, per, work, n, motion))
    log(f"   {shots} shots")
    return clips


# ------------------------------------------------------------------ main
def make(channel, pack_path, out, landscape=False):
    global W, H
    W, H = (1920, 1080) if landscape else (1080, 1920)
    cfg = json.loads((HERE / "channels.json").read_text())[channel]
    pack = json.loads(pathlib.Path(pack_path).read_text())
    work = CACHE / "work" / (pathlib.Path(pack_path).stem + ("-landscape" if landscape else "-portrait"))
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    fonts()
    log(f"Voice ({cfg['voice']})...")
    mp3, words, starts, total = narrate(pack["scenes"], cfg["voice"], cfg.get("rate", "+0%"), work)
    total += 0.6
    log(f"   {total:.1f}s, {len(words)} words")
    used, clips = set(), []
    for i, scene in enumerate(pack["scenes"]):
        end = starts[i + 1] if i + 1 < len(starts) else total
        dur = max(end - starts[i], 0.8)
        log(f"Scene {i + 1}/{len(pack['scenes'])} ({dur:.1f}s): {scene['visual']}")
        if landscape and dur > SHOT_SECONDS * 1.5:
            clips += long_scene_clips(cfg, pack, scene, dur, work, i, used)
            continue
        src = make_visual(cfg, pack, scene, work, i, used)
        motion = "pan" if cfg["visuals"] == "paintings" else "zoom"
        clips.append(clip_from(src, dur, work, i, motion))
    lst = work / "list.txt"
    lst.write_text("".join(f"file '{c}'\n" for c in clips))
    joined = work / "joined.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)])
    ass = work / "cap.ass"
    captions(cfg, pack, words, total, ass)
    music = sorted((ROOT / "music" / channel).glob("*.mp3")) if (ROOT / "music" / channel).exists() else []
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    vf = f"ass={ass}:fontsdir={FONTS}"
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(joined), "-i", str(mp3)]
    if music:
        track = random.Random(pack["youtube_title"]).choice(music)
        cmd += ["-stream_loop", "-1", "-i", str(track), "-filter_complex",
                f"[0:v]{vf}[v];[2:a]volume=0.10[m];[1:a][m]amix=inputs=2:duration=first:dropout_transition=0[a]",
                "-map", "[v]", "-map", "[a]"]
    else:
        cmd += ["-vf", vf, "-map", "0:v", "-map", "1:a"]
    # cap the bitrate so a 12-minute 1080p episode stays well under GitHub Pages' 100 MB file limit
    cap = ["-maxrate", "6M", "-bufsize", "12M"] if W > H else ["-maxrate", "8M", "-bufsize", "16M"]
    cmd += ["-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "21", *cap, "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
    run(cmd)
    log(f"Done: {out} ({out.stat().st_size / 1e6:.1f} MB, {duration(out):.1f}s)")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    make(sys.argv[1], sys.argv[2], sys.argv[3])
