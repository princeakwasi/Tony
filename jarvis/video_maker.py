"""Tony's video studio: topic -> script -> pictures -> voice-over -> finished MP4 (+ thumbnail, title, description).

Pipeline (each step has a fallback so a video always comes out):
  1. script   : the writer model returns JSON scenes (narration + picture description), with fixed character
                descriptions repeated in every picture prompt so cartoon characters stay recognisable.
  2. pictures : Gemini image model (your GEMINI_API_KEY) -> Pollinations (free, no key) -> a plain title card.
  3. voice    : Microsoft neural voices via edge-tts (free; the same voices Edge reads aloud with) -> the computer's
                built-in voice.
  4. assembly : ffmpeg (bundled via imageio-ffmpeg): slow zoom/pan on each picture, word-timed captions, the
                voice-over, quiet background music, then one MP4. 1920x1080 for normal videos, 1080x1920 for Shorts.

Output: ~/Videos/Tony/<date>-<title>/ with video.mp4, thumbnail.jpg, script.json and youtube.txt.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import os
import random
import re
import shutil
import subprocess
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

STYLES = {
    "cartoon": "colourful 2D cartoon illustration, clean bold outlines, flat bright colours, friendly expressive "
               "characters, children's animated series look, no text, no letters, no watermark",
    "anime": "anime illustration, vibrant colours, detailed background, cinematic lighting, no text, no watermark",
    "3d": "3D animated movie still, Pixar-like soft lighting, cute stylised characters, no text, no watermark",
    "realistic": "cinematic photograph, natural light, sharp focus, documentary style, no text, no watermark",
    "documentary": "documentary b-roll still, cinematic, realistic, shallow depth of field, no text, no watermark",
}
SIZES = {"landscape": (1920, 1080), "short": (1080, 1920)}
FPS = 30
MUSIC = Path(__file__).parent / "integrations" / "static" / "sounds" / "ambient.mp3"
MUSIC_CREDIT = ('Music: "Ossuary 6 - Air" by Kevin MacLeod (incompetech.com), licensed under Creative Commons: '
                "By Attribution 4.0 License, http://creativecommons.org/licenses/by/4.0/")


class VideoError(RuntimeError):
    pass


# ---- helpers -------------------------------------------------------------------------------

def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        exe = shutil.which("ffmpeg")
        if exe:
            return exe
    raise VideoError("ffmpeg isn't available: run  pip install imageio-ffmpeg")


def _run(args: list[str], timeout: float = 900) -> None:
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, **kw)
    if p.returncode != 0:
        raise VideoError("ffmpeg failed: " + (p.stderr or "")[-600:])


def media_seconds(path: Path) -> float:
    """Duration of an audio/video file (parsed from ffmpeg's own report; no ffprobe needed)."""
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    p = subprocess.run([ffmpeg_exe(), "-i", str(path)], capture_output=True, text=True, **kw)
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", p.stderr or "")
    if not m:
        raise VideoError(f"couldn't read the length of {path.name}")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def slug(text: str, n: int = 50) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return (s[:n].rstrip("-") or "video")


def _font(size: int):
    from PIL import ImageFont
    for f in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"):
        if Path(f).is_file():
            return ImageFont.truetype(f, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


# ---- 1. script -------------------------------------------------------------------------------

SCRIPT_PROMPT = """You write scripts for short YouTube videos that are narrated over a sequence of pictures.
Topic: {topic}
Picture style: {style}
Target length: about {seconds} seconds of narration ({words} words in total), in {n} scenes.
Format: {fmt}
{extra}
Rules:
- Original, accurate and worth watching: a strong hook in the first scene, a clear story or useful points, a short
  ending line that invites people to subscribe or comment. Simple spoken English, short sentences.
- If the video has recurring characters, invent them once in "characters" with a FIXED visual description
  (age, skin tone, hair, clothes, colours) and refer to them by name in image prompts.
- Each image_prompt describes ONE picture in under 40 words, MAIN SUBJECT FIRST (who, what they're doing), then
  the setting and time of day, then the camera angle. No text in pictures.
- No real people's likenesses, no copyrighted characters or brands, nothing misleading.
Reply with JSON only:
{{"title": "catchy YouTube title under 70 characters",
  "description": "2-4 sentence YouTube description",
  "tags": ["8 to 12 tags"],
  "characters": {{"Name": "fixed visual description"}},
  "scenes": [{{"narration": "what the narrator says in this scene", "image_prompt": "the picture"}}]}}"""


def write_script(router, topic: str, style: str, seconds: int, fmt: str, extra: str = "") -> dict:
    n = max(3, min(24, round(seconds / 8)))
    words = int(seconds * 2.4)
    msg = SCRIPT_PROMPT.format(topic=topic, style=style, seconds=seconds, words=words, n=n,
                               fmt="vertical YouTube Short" if fmt == "short" else "normal landscape YouTube video",
                               extra=("Extra instructions: " + extra) if extra else "")
    last = ""
    for role in ("writer", "chat"):
        if not getattr(router, "chains", {}).get(role):
            continue
        try:
            r = router.chat(role, [{"role": "user", "content": msg}], json_mode=True, temperature=0.8)
            data = parse_script(r.content or "")
            if data:
                return data
            last = "the model didn't return usable scenes"
        except Exception as e:
            last = str(e)
    raise VideoError(f"couldn't write the script: {last or 'no writer model available'}")


def parse_script(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    scenes = [s for s in d.get("scenes") or [] if isinstance(s, dict) and str(s.get("narration", "")).strip()]
    if not scenes:
        return None
    for s in scenes:
        s["narration"] = " ".join(str(s["narration"]).split())
        s["image_prompt"] = " ".join(str(s.get("image_prompt") or s["narration"]).split())
    d["scenes"] = scenes
    d["title"] = str(d.get("title") or "Untitled").strip()[:100]
    d["tags"] = [str(t)[:30] for t in (d.get("tags") or [])][:15]
    d["characters"] = d.get("characters") if isinstance(d.get("characters"), dict) else {}
    return d


def full_image_prompt(scene: dict, characters: dict, style_text: str) -> str:
    p = scene["image_prompt"]
    cast = [f"{k}: {v}" for k, v in characters.items() if k.lower() in p.lower()]
    head = style_text.split(",")[0].strip()     # style FIRST: small offline models only read ~77 words
    return f"{head}, {p}" + (". Characters: " + "; ".join(cast) if cast else "") + ". Style: " + style_text


# ---- 2. pictures -----------------------------------------------------------------------------

GEMINI_ASPECTS = {"1:1": 1.0, "2:3": 2 / 3, "3:2": 1.5, "3:4": 0.75, "4:3": 4 / 3, "4:5": 0.8, "5:4": 1.25,
                  "9:16": 9 / 16, "16:9": 16 / 9}


def image_gemini(prompt: str, w: int, h: int, model: str, http=httpx, ref: bytes | None = None) -> bytes:
    """A picture from Gemini. `ref`: an example picture to copy the STYLE of (a new picture is drawn)."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise VideoError("no GEMINI_API_KEY")
    aspect = min(GEMINI_ASPECTS, key=lambda a: abs(GEMINI_ASPECTS[a] - w / h))
    parts = [{"text": f"{prompt}. Aspect ratio {aspect}."}]
    if ref:
        mime = "image/png" if ref[:4] == b"\x89PNG" else "image/jpeg"
        parts = [{"inline_data": {"mime_type": mime, "data": base64.b64encode(ref).decode()}},
                 {"text": "Use the attached picture ONLY as a style example (its line weight, cute cartoon look and "
                          "full-page layout). Draw a completely NEW picture, don't copy its subject. " + parts[0]["text"]}]
    r = http.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                  params={"key": key}, timeout=120,
                  json={"contents": [{"parts": parts}],
                        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": aspect}}})
    if r.status_code != 200:
        raise VideoError(f"Gemini image {r.status_code}: {r.text[:200]}")
    for c in r.json().get("candidates", []):
        for part in (c.get("content") or {}).get("parts", []):
            data = (part.get("inlineData") or part.get("inline_data") or {}).get("data")
            if data:
                return base64.b64decode(data)
    raise VideoError("Gemini returned no image")


def image_pollinations(prompt: str, w: int, h: int, seed: int, http=httpx, sleep=time.sleep, tries: int = 4) -> bytes:
    """Free, no key. The free tier allows about one picture every 45 seconds, so wait and retry when told to."""
    key = os.environ.get("POLLINATIONS_TOKEN")
    url = (f"https://image.pollinations.ai/prompt/{quote(prompt[:900])}"
           f"?width={w}&height={h}&seed={seed}&nologo=true&model=flux")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    last = ""
    for _ in range(tries):
        r = http.get(url, timeout=180, follow_redirects=True, headers=headers)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
            return r.content
        last = f"Pollinations {r.status_code}"
        m = re.search(r"[Rr]etry after (\d+)", r.text or "")
        if r.status_code in (402, 429) or m:
            sleep(min(90, int(m.group(1)) + 2) if m else 46)
            continue
        break
    raise VideoError(last)


def title_card(text: str, w: int, h: int, seed: int = 0) -> bytes:
    """Last resort: a clean coloured card with the scene's words, so the video still comes out."""
    import io

    from PIL import Image, ImageDraw
    rnd = random.Random(seed)
    top = tuple(rnd.randint(20, 90) for _ in range(3))
    bot = tuple(min(255, c + rnd.randint(60, 120)) for c in top)
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bot)))
    font = _font(int(min(w, h) * 0.06))
    lines = textwrap.wrap(text, width=28 if w > h else 20)[:6]
    lh = int(min(w, h) * 0.08)
    y0 = (h - lh * len(lines)) // 2
    for i, ln in enumerate(lines):
        tw = d.textlength(ln, font=font)
        d.text(((w - tw) / 2, y0 + i * lh), ln, font=font, fill="white")
    b = io.BytesIO()
    img.save(b, "JPEG", quality=92)
    return b.getvalue()


_LOCAL = {}


def local_ready() -> bool:
    """Is the offline picture model installed (jarvis video-offline-setup)?"""
    try:
        import diffusers  # noqa: F401
        import torch  # noqa: F401
        return True
    except Exception:
        return False


def image_local(prompt: str, w: int, h: int, seed: int, cfg: dict) -> bytes:
    """Offline pictures on this computer's processor: LCM-Dreamshaper (MIT licence, 4 steps). ~30-60 s a picture on
    a laptop CPU; the ~4 GB model downloads once on first use (or with  jarvis video-offline-setup)."""
    import io
    if not local_ready():
        raise VideoError("offline pictures aren't installed: run  jarvis video-offline-setup")
    import torch
    from diffusers import DiffusionPipeline
    model = cfg.get("local_image_model", "SimianLuo/LCM_Dreamshaper_v7")
    pipe = _LOCAL.get(model)
    if pipe is None:
        torch.set_num_threads(max(1, os.cpu_count() or 4))
        pipe = DiffusionPipeline.from_pretrained(model, torch_dtype=torch.float32, safety_checker=None,
                                                 use_safetensors=True)
        _LOCAL.clear()
        _LOCAL[model] = pipe
    lw, lh = (768, 432) if w >= h else (432, 768)      # small for speed; upscaled when the video is made
    img = pipe(prompt=prompt[:600], num_inference_steps=int(cfg.get("local_steps", 4)), guidance_scale=8.0,
               width=lw, height=lh, generator=torch.Generator().manual_seed(seed)).images[0]
    b = io.BytesIO()
    img.save(b, "JPEG", quality=95)
    return b.getvalue()


def picture_order(cfg: dict) -> list[str]:
    mode = str(cfg.get("mode", "auto")).lower()
    if mode == "offline":
        return ["local"]
    order = list(cfg.get("image_providers") or ["gemini", "pollinations"])
    if mode == "auto" and "local" not in order and local_ready():
        order.append("local")          # no internet / services down: draw them here
    return order


def make_picture(prompt: str, fallback_text: str, w: int, h: int, seed: int, cfg: dict, http=httpx) -> tuple[bytes, str]:
    order = picture_order(cfg)
    errors = []
    for prov in order:
        try:
            if prov == "gemini":
                return image_gemini(prompt, w, h, cfg.get("gemini_image_model", "gemini-2.5-flash-image"), http), prov
            if prov == "pollinations":
                return image_pollinations(prompt, w, h, seed, http), prov
            if prov == "local":
                return image_local(prompt, w, h, seed, cfg), prov
        except Exception as e:
            errors.append(f"{prov}: {e}")
    log.warning("pictures fell back to a title card: %s", "; ".join(errors)[:300])
    return title_card(fallback_text, w, h, seed), "card"


def fit_image(data: bytes, out: Path, w: int, h: int) -> None:
    """Crop/scale to exactly w x h (cover), saved as JPEG."""
    import io

    from PIL import Image, ImageOps
    img = Image.open(io.BytesIO(data)).convert("RGB")
    ImageOps.fit(img, (w, h), Image.LANCZOS).save(out, "JPEG", quality=93)


# ---- 2b. movement: image -> short animated clip (free GPU time on Hugging Face) --------------------

class QuotaUsed(VideoError):
    pass


def animate_ltx(img: Path, motion: str, fmt: str, cfg: dict, out: Path, seconds: float = 3.0) -> Path:
    """Animate one picture with LTX-Video on Hugging Face (free ZeroGPU time; your HF_TOKEN gives you your own
    daily allowance). Returns the clip path, or raises QuotaUsed when today's free GPU time is spent."""
    try:
        from gradio_client import Client, handle_file
    except ImportError as e:
        raise VideoError("gradio_client isn't installed: pip install gradio_client") from e
    space = cfg.get("animate_space", "Lightricks/ltx-video-distilled")
    h, w = (512, 896) if fmt == "landscape" else (896, 512)
    try:
        tok = os.environ.get("HF_TOKEN") or None
        try:
            client = Client(space, token=tok, verbose=False)        # gradio_client 1.x+
        except TypeError:
            client = Client(space, hf_token=tok, verbose=False)     # older versions
        r = client.predict(motion, "worst quality, inconsistent motion, blurry, jittery, distorted, text, watermark",
                           handle_file(str(img)), None, h, w, "image-to-video", float(seconds), 9,
                           random.randint(1, 10**6), True, 1, True, api_name="/image_to_video")
    except Exception as e:
        msg = str(e)
        if "quota" in msg.lower():
            raise QuotaUsed("today's free Hugging Face GPU time is used up") from e
        raise VideoError(f"animation failed: {msg[:200]}") from e
    src = r[0]["video"] if isinstance(r, (list, tuple)) and isinstance(r[0], dict) else r[0] if isinstance(r, (list, tuple)) else r
    shutil.copy(src, out)
    return out


def motion_prompt(scene: dict, style_text: str) -> str:
    return (f"{scene['image_prompt']}. Gentle natural animation: characters move and react, hair and clothes "
            f"sway, background has subtle motion, smooth slow camera push in. {style_text.split(',')[0]}")


# ---- 3. voice ----------------------------------------------------------------------------------

def voice_edge(text: str, out: Path, voice: str, rate: str) -> None:
    import asyncio

    import edge_tts

    async def go():
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or None
        await edge_tts.Communicate(text, voice, rate=rate, proxy=proxy).save(str(out))
    asyncio.run(go())
    if not out.is_file() or out.stat().st_size < 1000:
        raise VideoError("edge-tts produced no audio")


def voice_system(text: str, out: Path) -> None:
    import platform

    from jarvis.speech_out import build_tts_file_command
    system = platform.system()
    raw = out.with_suffix(".aiff" if system == "Darwin" else ".wav")
    cmd = build_tts_file_command(text, str(raw), system)
    if not cmd:
        raise VideoError("no built-in voice on this computer")
    subprocess.run(cmd, capture_output=True, timeout=300)
    if not raw.is_file():
        raise VideoError("the built-in voice produced no audio")
    _run([ffmpeg_exe(), "-y", "-i", str(raw), "-ar", "44100", "-ac", "1", str(out)])


PIPER_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/{lang}/{loc}/{name}/{q}/{voice}{ext}"


def piper_model(voice: str, http=httpx) -> Path:
    """The Piper voice file (~60-120 MB, MIT), downloaded once to ~/.jarvis/piper/."""
    folder = Path(os.path.expanduser("~/.jarvis/piper"))
    onnx = folder / f"{voice}.onnx"
    if onnx.is_file() and (folder / f"{voice}.onnx.json").is_file():
        return onnx
    try:
        loc, name, q = voice.split("-", 2)
    except ValueError as e:
        raise VideoError(f"bad Piper voice name '{voice}' (like en_US-ryan-high)") from e
    folder.mkdir(parents=True, exist_ok=True)
    for ext in (".onnx.json", ".onnx"):
        url = PIPER_URL.format(lang=loc.split("_")[0], loc=loc, name=name, q=q, voice=voice, ext=ext)
        r = http.get(url, timeout=600, follow_redirects=True)
        if r.status_code != 200:
            raise VideoError(f"couldn't download the Piper voice {voice} ({r.status_code})")
        (folder / f"{voice}{ext}").write_bytes(r.content)
    return onnx


def voice_piper(text: str, out: Path, voice: str) -> None:
    import wave
    try:
        from piper import PiperVoice
    except ImportError as e:
        raise VideoError("Piper isn't installed: pip install piper-tts") from e
    v = PiperVoice.load(str(piper_model(voice)))
    wav = out.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        (v.synthesize_wav if hasattr(v, "synthesize_wav") else v.synthesize)(text, w)
    _run([ffmpeg_exe(), "-y", "-i", str(wav), "-ar", "44100", "-ac", "1", str(out)])


def make_voice(text: str, out: Path, cfg: dict) -> str:
    offline = str(cfg.get("mode", "auto")).lower() == "offline"
    if not offline:
        try:
            voice_edge(text, out, cfg.get("voice", "en-US-ChristopherNeural"), cfg.get("voice_rate", "+0%"))
            return "edge"
        except Exception as e:
            log.warning("edge-tts failed (%s); trying the offline voice", e)
    try:
        voice_piper(text, out, cfg.get("offline_voice", "en_US-ryan-high"))
        return "piper"
    except Exception as e:
        log.warning("Piper failed (%s); using the computer's voice", e)
    voice_system(text, out)
    return "system"


# ---- 4. assembly -----------------------------------------------------------------------------

def caption_chunks(text: str, seconds: float, words_per: int = 6) -> list[tuple[str, float, float]]:
    """Split narration into short captions timed in proportion to their length."""
    words = text.split()
    chunks = [" ".join(words[i:i + words_per]) for i in range(0, len(words), words_per)] or [""]
    total = sum(len(c) + 3 for c in chunks)
    out, t = [], 0.0
    for c in chunks:
        d = seconds * (len(c) + 3) / total
        out.append((c, t, t + d))
        t += d
    return out


def caption_png(text: str, w: int, h: int, out: Path) -> None:
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = int(min(w, h) * (0.055 if w > h else 0.06))
    font = _font(size)
    lines = textwrap.wrap(text, width=34 if w > h else 22)[:3]
    lh = int(size * 1.25)
    y = int(h * (0.80 if w > h else 0.70)) - lh * len(lines) // 2
    for ln in lines:
        tw = d.textlength(ln, font=font)
        x = (w - tw) / 2
        d.rounded_rectangle([x - size * 0.4, y - size * 0.15, x + tw + size * 0.4, y + lh - size * 0.05],
                            radius=int(size * 0.3), fill=(0, 0, 0, 150))
        d.text((x, y), ln, font=font, fill="white", stroke_width=max(1, size // 18), stroke_fill="black")
        y += lh
    img.save(out)


def pingpong(clip: Path, out: Path) -> Path:
    """Clip forwards then backwards, so it can loop smoothly under a longer narration."""
    _run([ffmpeg_exe(), "-y", "-i", str(clip), "-filter_complex", "[0:v]split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]",
          "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(out)])
    return out


def render_scene(img: Path, audio: Path, out: Path, w: int, h: int, idx: int, captions: list[tuple[str, float, float]],
                 work: Path, clip: Path | None = None) -> float:
    dur = media_seconds(audio) + 0.5
    frames = int(dur * FPS) + 1
    if clip is not None:      # animated scene: loop the moving clip, cover the frame
        loop = pingpong(clip, work / f"loop_{idx:02d}.mp4")
        args = [ffmpeg_exe(), "-y", "-stream_loop", "-1", "-i", str(loop), "-i", str(audio)]
        chain = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={FPS},setsar=1,"
                 f"format=yuv420p[v0]")
    else:
        zin = idx % 2 == 0
        z = f"min(1+0.12*on/{frames},1.12)" if zin else f"max(1.12-0.12*on/{frames},1.0)"
        pans = ["iw/2-(iw/zoom/2)", "(iw-iw/zoom)*on/{f}", "(iw-iw/zoom)*(1-on/{f})"]
        x = pans[idx % 3].format(f=frames)
        vf = (f"scale={w * 2}:{h * 2},zoompan=z='{z}':x='{x}':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={FPS},"
              f"format=yuv420p")
        args = [ffmpeg_exe(), "-y", "-loop", "1", "-i", str(img), "-i", str(audio)]
        chain = f"[0:v]{vf}[v0]"
    last = "v0"
    for i, (text, a, b) in enumerate(captions):
        png = work / f"cap_{idx:02d}_{i:02d}.png"
        caption_png(text, w, h, png)
        args += ["-i", str(png)]
        chain += f";[{last}][{i + 2}:v]overlay=0:0:enable='between(t,{a:.2f},{b:.2f})'[v{i + 1}]"
        last = f"v{i + 1}"
    args += ["-filter_complex", chain, "-map", f"[{last}]", "-map", "1:a", "-t", f"{dur:.2f}",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS), "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-af", "apad", str(out)]
    _run(args)
    return dur


def join_scenes(parts: list[Path], out: Path, music: Path | None, music_volume: float, work: Path) -> None:
    listing = work / "parts.txt"
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    joined = work / "joined.mp4"
    _run([ffmpeg_exe(), "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)])
    if music and music.is_file() and music_volume > 0:
        total = media_seconds(joined)
        _run([ffmpeg_exe(), "-y", "-i", str(joined), "-stream_loop", "-1", "-i", str(music), "-filter_complex",
              f"[1:a]volume={music_volume},afade=t=out:st={max(0, total - 2):.2f}:d=2[m];"
              "[0:a][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]",
              "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.2f}", str(out)])
    else:
        shutil.move(str(joined), out)


def thumbnail(first_image: Path, title: str, out: Path) -> None:
    from PIL import Image, ImageDraw, ImageEnhance
    with Image.open(first_image) as src:   # opened once and closed (an open handle blocks moving the file on Windows)
        img = src.convert("RGB").resize((1280, 720) if src.width >= src.height else (720, 1280))
    img = ImageEnhance.Brightness(img).enhance(0.8)
    d = ImageDraw.Draw(img)
    w, h = img.size
    font = _font(int(min(w, h) * 0.11))
    lines = textwrap.wrap(title.upper(), width=16)[:3]
    lh = int(min(w, h) * 0.13)
    y = h - lh * len(lines) - int(h * 0.07)
    for ln in lines:
        d.text((int(w * 0.05), y), ln, font=font, fill="#FFE14D", stroke_width=6, stroke_fill="black")
        y += lh
    img.save(out, "JPEG", quality=92)


# ---- the whole thing ---------------------------------------------------------------------------

def make_video(topic: str, router, cfg: dict, style: str = "cartoon", fmt: str = "landscape", seconds: int = 60,
               extra: str = "", progress: Callable[[str], None] | None = None, script: dict | None = None,
               out_root: Path | None = None, http=httpx) -> dict[str, Any]:
    say = progress or (lambda m: None)
    vcfg = cfg.get("video", {}) or {}
    fmt = "short" if str(fmt).lower() in ("short", "shorts", "vertical", "portrait", "9:16") else "landscape"
    if fmt == "short":
        seconds = min(seconds, 58)
    style_key = style.lower() if style.lower() in STYLES else "cartoon"
    style_text = STYLES[style_key] if style.lower() in STYLES else f"{style}, no text, no watermark"
    w, h = SIZES[fmt]
    t0 = time.time()
    say("Writing the script…")
    data = script or write_script(router, topic, style_text, int(seconds), fmt, extra)
    root = out_root or Path(os.path.expanduser(vcfg.get("folder", "~/Videos/Tony")))
    folder = root / f"{dt.date.today().isoformat()}-{slug(data['title'])}"
    n = 2
    while folder.exists():
        folder = root / f"{dt.date.today().isoformat()}-{slug(data['title'])}-{n}"
        n += 1
    folder.mkdir(parents=True)
    work = Path(tempfile.mkdtemp(prefix="tony-video-"))
    sources, voices, parts = set(), set(), []
    offline = str(vcfg.get("mode", "auto")).lower() == "offline"
    animate_left = int(vcfg.get("animate_scenes", 3)) if vcfg.get("animate", True) and not offline else 0
    animated, anim_note = 0, ""
    try:
        base_seed = random.randint(1, 10_000_000)
        for i, sc in enumerate(data["scenes"]):
            say(f"Scene {i + 1}/{len(data['scenes'])}: picture and voice…")
            raw, src = make_picture(full_image_prompt(sc, data["characters"], style_text), sc["narration"], w, h,
                                    base_seed + i, vcfg, http)
            sources.add(src)
            img = folder / f"scene_{i + 1:02d}.jpg"
            fit_image(raw, img, w, h)
            audio = work / f"voice_{i:02d}.mp3"
            voices.add(make_voice(sc["narration"], audio, vcfg))
            dur = media_seconds(audio) + 0.5
            clip = None
            if animate_left > 0:
                say(f"Scene {i + 1}: animating (free Hugging Face GPU)…")
                try:
                    clip = animate_ltx(img, motion_prompt(sc, style_text), fmt, vcfg, work / f"clip_{i:02d}.mp4")
                    animate_left -= 1
                    animated += 1
                    shutil.copy(clip, folder / f"scene_{i + 1:02d}_moving.mp4")
                except QuotaUsed as e:
                    animate_left, anim_note = 0, str(e)
                except Exception as e:
                    anim_note = str(e)
                    log.warning("animation failed for scene %d: %s", i + 1, e)
            part = work / f"part_{i:02d}.mp4"
            render_scene(img, audio, part, w, h, i, caption_chunks(sc["narration"], dur - 0.5) if vcfg.get("captions", True) else [], work, clip)
            parts.append(part)
        say("Putting the video together…")
        video = folder / "video.mp4"
        music = Path(os.path.expanduser(vcfg["music"])) if vcfg.get("music") else MUSIC
        join_scenes(parts, video, music, float(vcfg.get("music_volume", 0.12)), work)
        thumb = folder / "thumbnail.jpg"
        thumbnail(folder / "scene_01.jpg", data["title"], thumb)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    desc = data.get("description", "").strip()
    if music == MUSIC and float(vcfg.get("music_volume", 0.12)) > 0:
        desc += "\n\n" + MUSIC_CREDIT
    tags = data.get("tags") or []
    (folder / "script.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    (folder / "youtube.txt").write_text(f"TITLE:\n{data['title']}\n\nDESCRIPTION:\n{desc}\n\nTAGS:\n{', '.join(tags)}\n",
                                        encoding="utf-8")
    info = {"folder": str(folder), "video": str(folder / "video.mp4"), "thumbnail": str(folder / "thumbnail.jpg"),
            "title": data["title"], "description": desc, "tags": tags, "scenes": len(data["scenes"]),
            "seconds": round(media_seconds(folder / "video.mp4")), "format": fmt, "pictures": sorted(sources),
            "voice": sorted(voices), "animated_scenes": animated, "animation_note": anim_note,
            "minutes_taken": round((time.time() - t0) / 60, 1)}
    (folder / "info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    return info


# ---- YouTube upload ------------------------------------------------------------------------------

def youtube_upload(info: dict, headers: dict, privacy: str = "private", made_for_kids: bool = False,
                   http=httpx) -> str:
    """Resumable upload; returns the video's link. Starts PRIVATE by default so you review it in YouTube Studio."""
    meta = {"snippet": {"title": info["title"][:100], "description": info.get("description", "")[:4900],
                        "tags": info.get("tags", [])[:15], "categoryId": "24"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(made_for_kids),
                       "containsSyntheticMedia": True}}
    path = Path(info["video"])
    size = path.stat().st_size
    r = http.post("https://www.googleapis.com/upload/youtube/v3/videos",
                  params={"uploadType": "resumable", "part": "snippet,status"}, timeout=60,
                  headers={**headers, "Content-Type": "application/json; charset=UTF-8",
                           "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)}, json=meta)
    if r.status_code != 200 or not r.headers.get("location"):
        raise VideoError(_yt_error(r))
    with open(path, "rb") as f:
        up = http.put(r.headers["location"], content=f.read(), timeout=1800,
                      headers={**headers, "Content-Type": "video/mp4"})
    if up.status_code not in (200, 201):
        raise VideoError(_yt_error(up))
    vid = up.json()["id"]
    thumb = Path(info.get("thumbnail") or "")
    if thumb.is_file():   # needs a verified YouTube account; skipped quietly otherwise
        try:
            http.post("https://www.googleapis.com/upload/youtube/v3/thumbnails/set", params={"videoId": vid},
                      headers={**headers, "Content-Type": "image/jpeg"}, content=thumb.read_bytes(), timeout=120)
        except Exception:
            pass
    return f"https://youtu.be/{vid}"


def _yt_error(r) -> str:
    try:
        err = r.json().get("error", {})
        msg, reason = err.get("message", ""), ((err.get("errors") or [{}])[0]).get("reason", "")
    except ValueError:
        msg, reason = r.text[:200], ""
    if r.status_code == 403 and ("scope" in msg.lower() or reason in ("insufficientPermissions", "forbidden")):
        return ("YouTube said no permission. Turn on 'YouTube Data API v3' in your Google Cloud project, then say "
                "'connect my Google account' (Tony sends a sign-in link) and allow YouTube.")
    if reason == "youtubeSignupRequired":
        return "this Google account has no YouTube channel yet: create one at youtube.com, then try again."
    if reason in ("quotaExceeded", "uploadLimitExceeded"):
        return "YouTube's daily upload limit for this project is reached; try again tomorrow."
    return f"YouTube upload failed ({r.status_code}): {msg or reason}"
