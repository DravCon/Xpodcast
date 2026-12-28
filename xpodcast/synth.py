"""Stage 3: turn the dialogue script into an MP3 with two distinct voices."""

from __future__ import annotations

import base64
import io
import os
import re
from pathlib import Path
from typing import Any

import numpy as np
import requests
import soundfile as sf

from .common import CACHE_DIR, gemini_generate, log
from .note import update_voices

SAMPLE_RATE = 24000
KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
KOKORO_FILES = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")


def _silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32)


CONTRACTIONS = {
    "i am": "I'm", "you are": "you're", "we are": "we're", "they are": "they're", "it is": "it's",
    "that is": "that's", "there is": "there's", "here is": "here's", "what is": "what's", "who is": "who's",
    "let us": "let's", "do not": "don't", "does not": "doesn't", "did not": "didn't", "is not": "isn't",
    "are not": "aren't", "was not": "wasn't", "can not": "can't", "cannot": "can't", "will not": "won't",
    "would not": "wouldn't", "should not": "shouldn't", "could not": "couldn't", "have not": "haven't",
    "has not": "hasn't", "i have": "I've", "we have": "we've", "you have": "you've", "i will": "I'll",
    "we will": "we'll", "you will": "you'll", "it will": "it'll", "i would": "I'd", "that will": "that'll",
}
_CONTRACT_RE = re.compile(r"\b(" + "|".join(sorted(CONTRACTIONS, key=len, reverse=True)) + r")\b(?=\s+[A-Za-z])",
                          re.IGNORECASE)


def contract(text: str) -> str:
    """Spoken English uses contractions; written-sounding "I am", "let us", "it is" make TTS feel robotic.
    Only contracts mid-sentence (followed by a word), so "that's what it is." stays correct."""
    def repl(m: re.Match) -> str:
        out = CONTRACTIONS[m.group(1).lower()]
        return out[0].upper() + out[1:] if m.group(1)[0].isupper() else out
    return _CONTRACT_RE.sub(repl, text)


PRONOUNCE: dict[str, str] = {}  # word -> spelling that makes the voices say it right (config `pronunciations`)


def set_pronunciations(config: dict[str, Any], engine: str = "gemini") -> None:
    """A spelling can differ per voice engine: Gemini reads Hindi script, Kokoro's English voices can't."""
    PRONOUNCE.clear()
    for word, spoken in (config.get("pronunciations") or {}).items():
        spoken = spoken.get(engine) if isinstance(spoken, dict) else spoken
        if spoken:
            PRONOUNCE[word] = spoken


def speakable(text: str) -> str:
    """Light clean-up so TTS doesn't read junk aloud, and sounds spoken rather than written.
    Only what the voices receive changes: transcripts and show notes keep the normal spelling."""
    text = contract(text)
    for word, spoken in PRONOUNCE.items():
        text = re.sub(rf"\b{re.escape(word)}\b", spoken, text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_#`>\[\]]", "", text)
    text = text.replace("&", " and ").replace("%", " percent")
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------- Kokoro (free, local)

def ensure_kokoro_models(model_dir: Path = CACHE_DIR / "models") -> tuple[Path, Path]:
    model_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in KOKORO_FILES:
        path = model_dir / name
        if not path.exists():
            log.info("downloading %s ...", name)
            tmp = path.with_suffix(path.suffix + ".part")
            with requests.get(f"{KOKORO_RELEASE}/{name}", stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(1 << 20):
                        fh.write(chunk)
            tmp.rename(path)
        paths.append(path)
    return paths[0], paths[1]


def _tone(freqs: list[float], seconds: float, decay: float, amp: float) -> np.ndarray:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    wave = sum(np.sin(2 * np.pi * f * t) / (i + 1) for i, f in enumerate(freqs))
    attack = np.minimum(1.0, t / 0.01)  # 10 ms fade-in avoids clicks
    return (amp * attack * np.exp(-t * decay) * wave / len(freqs)).astype(np.float32)


def intro_sting() -> np.ndarray:
    """A short, bright three-note rise to open the show (generated, so no licensing issues)."""
    notes = [523.25, 659.25, 783.99, 1046.5]  # C5 E5 G5 C6
    out = np.zeros(int(SAMPLE_RATE * 2.2), dtype=np.float32)
    for k, f in enumerate(notes):
        tone = _tone([f, f * 2, f * 3], 1.6, 3.0, 0.32)
        i = int(SAMPLE_RATE * 0.14 * k)
        out[i:i + len(tone)] += tone[: len(out) - i]
    return np.concatenate([out, _silence(0.3)])


def chapter_chime() -> np.ndarray:
    """A soft two-note chime that marks the move to a new topic."""
    a, b = _tone([783.99, 1567.98], 0.9, 4.5, 0.22), _tone([1046.5, 2093.0], 0.9, 4.5, 0.22)
    out = np.zeros(int(SAMPLE_RATE * 1.0), dtype=np.float32)
    out[: len(a)] += a
    i = int(SAMPLE_RATE * 0.12)
    out[i:i + len(b)] += b[: len(out) - i]
    return np.concatenate([_silence(0.25), out, _silence(0.15)])


def synth_kokoro(lines: list[dict], voices: dict[str, str], speeds: dict[str, float],
                 breaks: set[int] = frozenset(), langs: dict[str, str] | None = None) -> tuple[np.ndarray, list[float]]:
    """Return the audio and the start time (seconds) of every line.
    A chime is played before every line index in `breaks` (new chapter); that line's start is the chime."""
    from kokoro_onnx import Kokoro

    model, voice_bin = ensure_kokoro_models()
    kokoro = Kokoro(str(model), str(voice_bin))
    chunks: list[np.ndarray] = [intro_sting()]
    pos = len(chunks[0])
    starts: list[float] = []
    prev = None
    for i, line in enumerate(lines):
        if i in breaks:
            chime = chapter_chime()
            starts.append(pos / SAMPLE_RATE)
            chunks.append(chime)
            pos += len(chime)
            prev = None
        text = speakable(line["text"])
        if not text:
            if i not in breaks:
                starts.append(pos / SAMPLE_RATE)
            continue
        audio, sr = kokoro.create(text, voice=voices[line["speaker"]], speed=speeds[line["speaker"]],
                                  lang=(langs or {}).get(line["speaker"], "en-us"))
        assert sr == SAMPLE_RATE, sr
        # short replies follow quickly; a change of speaker gets a slightly longer, natural beat
        short = len(text.split()) <= 4
        gap = _silence(0.12 if short else (0.32 if line["speaker"] != prev else 0.2))
        if prev is None:
            gap = _silence(0.05)
        chunks += [gap, audio.astype(np.float32)]
        if i not in breaks:
            starts.append((pos + len(gap)) / SAMPLE_RATE)
        pos += len(gap) + len(audio)
        prev = line["speaker"]
        if (i + 1) % 10 == 0:
            log.info("  voiced %d/%d lines", i + 1, len(lines))
    chunks.append(_silence(0.8))
    return np.concatenate(chunks), starts


# ---------------------------------------------------------------- Gemini multi-speaker TTS

GEMINI_STYLE = (
    "Perform this as a warm, energetic tech podcast between two friends who enjoy each other. "
    "{a} is curious and upbeat; {b} is dry, witty and a little skeptical. Natural pacing, real reactions, "
    "emphasis on the surprising bits, light laughs where it fits. Never sound like you're reading."
)


def _decode_audio(data: bytes, mime: str) -> np.ndarray:
    """Gemini TTS returns raw 16-bit PCM at 24 kHz (older models) or a WAV file (3.8 and later)."""
    if data[:4] == b"RIFF":
        audio, rate = sf.read(io.BytesIO(data), dtype="float32")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if rate != SAMPLE_RATE:  # resample to the rest of the pipeline's rate
            n = int(len(audio) * SAMPLE_RATE / rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
        return audio
    rate = int(re.search(r"rate=(\d+)", mime).group(1)) if re.search(r"rate=(\d+)", mime) else SAMPLE_RATE
    pcm = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    if rate != SAMPLE_RATE:
        n = int(len(pcm) * SAMPLE_RATE / rate)
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


def synth_gemini(lines: list[dict], voices: dict[str, str], model: str, breaks: set[int] = frozenset(),
                 max_chars: int = 3500, styles: dict[str, str] | None = None,
                 structured: bool | None = None) -> tuple[np.ndarray, list[float]]:
    """Return the audio and start time of every line. Batches never cross a chapter break, so chapter
    times are exact; times of other lines inside a batch are estimated from their share of the text."""
    speakers = list(voices)
    if structured is None:  # Gemini 3.8+ TTS takes speaker labels and style as metadata on each line
        structured = bool(re.match(r"gemini-(3\.[89]|[4-9])", model))

    batches: list[list[tuple[int, str]]] = []
    cur: list[tuple[int, str]] = []
    size = 0
    for i, line in enumerate(lines):
        row = f"{line['speaker']}: {speakable(line['text'])}"
        if cur and (i in breaks or size + len(row) > max_chars):
            batches.append(cur)
            cur, size = [], 0
        cur.append((i, row))
        size += len(row) + 1
    if cur:
        batches.append(cur)

    out: list[np.ndarray] = [intro_sting()]
    pos = len(out[0])
    starts: list[float] = []
    for n, batch in enumerate(batches, 1):
        if batch[0][0] in breaks:
            chime = chapter_chime()
            out.append(chime)
            chapter_start = pos
            pos += len(chime)
        else:
            chapter_start = None
        speech_config = {"multiSpeakerVoiceConfig": {"speakerVoiceConfigs": [
            {"speaker": sp, "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voices[sp]}}} for sp in speakers
        ]}}
        if structured:
            body = {"contents": [{"parts": [
                {"text": speakable(lines[i]["text"]),
                 "speechMetadata": {"speaker": lines[i]["speaker"],
                                    "style": (styles or {}).get(lines[i]["speaker"], "")}}
                for i, _ in batch]}],
                "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": speech_config}}
        else:
            prompt = GEMINI_STYLE.format(a=speakers[0], b=speakers[1]) + "\n\n" + "\n".join(r for _, r in batch)
            body = {"contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": speech_config}}
        try:
            resp = gemini_generate(model, body, timeout=600, attempts=9)  # patience beats robot voices
        except RuntimeError as exc:
            if structured or "speech_metadata" not in str(exc):
                raise
            structured = True  # newer models want each line as its own part, labelled with its speaker
            log.info("  %s uses per-line speaker metadata; retrying batch %d", model, n)
            return synth_gemini(lines, voices, model, breaks, max_chars, styles, structured=True)
        part = resp["candidates"][0]["content"]["parts"][0]["inlineData"]
        pcm = _decode_audio(base64.b64decode(part["data"]), part.get("mimeType", ""))
        total_chars = sum(len(r) for _, r in batch) or 1
        done = 0
        for k, (_, r) in enumerate(batch):
            if k == 0 and chapter_start is not None:
                starts.append(chapter_start / SAMPLE_RATE)
            else:
                starts.append((pos + len(pcm) * done / total_chars) / SAMPLE_RATE)
            done += len(r)
        gap = _silence(0.25)
        out += [pcm, gap]
        pos += len(pcm) + len(gap)
        log.info("  gemini tts batch %d/%d", n, len(batches))
    return np.concatenate(out), starts


# ---------------------------------------------------------------- encode

def to_mp3(audio: np.ndarray, path: Path, bitrate_kbps: int = 64) -> None:
    import lameenc

    peak = float(np.max(np.abs(audio))) or 1.0
    audio = audio * min(1.0, 0.95 / peak)  # normalise without clipping
    pcm16 = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
    enc = lameenc.Encoder()
    enc.set_bit_rate(bitrate_kbps)
    enc.set_in_sample_rate(SAMPLE_RATE)
    enc.set_channels(1)
    enc.set_quality(2)
    path.write_bytes(enc.encode(pcm16) + enc.flush())


def chapter_times(script: dict[str, Any], starts: list[float], duration: float) -> list[dict[str, Any]]:
    """Turn the script's chapter line indices into start/end times in seconds."""
    chapters = [c for c in script.get("chapters", []) if 0 <= c["line"] < len(starts)]
    out = []
    for n, ch in enumerate(chapters):
        start = 0.0 if n == 0 else round(starts[ch["line"]], 2)
        end = round(starts[chapters[n + 1]["line"]], 2) if n + 1 < len(chapters) else round(duration, 2)
        out.append({"title": ch["title"], "start_s": start, "end_s": end, "links": ch.get("links", [])})
    return out


def tag_mp3(path: Path, title: str, album: str, chapters: list[dict[str, Any]]) -> None:
    """Write ID3 title/album and chapter markers (CHAP + CTOC), which Apple Podcasts, Overcast,
    Pocket Casts and Castro show as a tappable chapter list."""
    from mutagen.id3 import CHAP, CTOC, ID3, TALB, TIT2, CTOCFlags

    tags = ID3()
    tags.add(TIT2(encoding=3, text=title))
    tags.add(TALB(encoding=3, text=album))
    if chapters:
        ids = [f"chp{n}" for n in range(len(chapters))]
        tags.add(CTOC(element_id="toc", flags=CTOCFlags.TOP_LEVEL | CTOCFlags.ORDERED,
                      child_element_ids=ids, sub_frames=[TIT2(encoding=3, text="Chapters")]))
        for cid, ch in zip(ids, chapters):
            tags.add(CHAP(element_id=cid, start_time=int(ch["start_s"] * 1000), end_time=int(ch["end_s"] * 1000),
                          sub_frames=[TIT2(encoding=3, text=ch["title"])]))
    tags.save(path, v2_version=3)


def host_styles(hosts: list[dict[str, Any]]) -> dict[str, str]:
    """Delivery direction per host for Gemini 3.8+ TTS (`tts_style` in config, else a default)."""
    return {h["name"]: h.get("tts_style") or "Natural, relaxed podcast conversation; real reactions; never sounds read."
            for h in hosts}


def run_synth(config: dict[str, Any], script: dict[str, Any], out_path: Path) -> dict[str, Any]:
    tcfg = config.get("tts", {})
    engine = os.environ.get("XPODCAST_TTS") or tcfg.get("engine", "kokoro")
    hosts = config["hosts"][:2]
    breaks = {c["line"] for c in script.get("chapters", []) if c["line"] > 0}
    log.info("voicing %d lines with %s (%d chapter breaks)", len(script["lines"]), engine, len(breaks))

    def kokoro():
        set_pronunciations(config, "kokoro")
        speeds = {h["name"]: h.get("kokoro_speed", tcfg.get("speed", 1.0)) for h in hosts}
        langs = {h["name"]: h.get("kokoro_lang", "en-us") for h in hosts}  # en-gb for the British (bf_/bm_) voices
        return synth_kokoro(script["lines"], {h["name"]: h["kokoro_voice"] for h in hosts}, speeds, breaks, langs)

    if engine == "kokoro":
        audio, starts = kokoro()
    elif engine == "gemini":
        set_pronunciations(config, "gemini")
        try:
            audio, starts = synth_gemini(script["lines"], {h["name"]: h["gemini_voice"] for h in hosts},
                                         tcfg.get("gemini_model", "gemini-2.5-flash-preview-tts"), breaks,
                                         styles=host_styles(hosts))
        except Exception as exc:  # free-tier limits, retired model, etc. — never miss an episode
            log.warning("Gemini TTS failed (%s); falling back to Kokoro voices", exc)
            engine = "kokoro"
            update_voices(config, script, engine)
            audio, starts = kokoro()
    else:
        raise ValueError(f"Unknown TTS engine: {engine}")
    to_mp3(audio, out_path, tcfg.get("mp3_bitrate_kbps", 64))
    duration = len(audio) / SAMPLE_RATE
    chapters = chapter_times(script, starts, duration)
    tag_mp3(out_path, script.get("title", ""), config["show"]["title"], chapters)
    info = {"duration_s": round(duration, 1), "bytes": out_path.stat().st_size, "tts": engine, "chapters": chapters}
    log.info("audio: %.1f min, %.1f MB, %d chapters -> %s",
             info["duration_s"] / 60, info["bytes"] / 1e6, len(chapters), out_path)
    return info
