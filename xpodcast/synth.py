"""Stage 3: turn the dialogue script into an MP3 with two distinct voices."""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from typing import Any

import numpy as np
import requests

from .common import CACHE_DIR, log

SAMPLE_RATE = 24000
KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
KOKORO_FILES = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")


def _silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32)


def speakable(text: str) -> str:
    """Light clean-up so TTS doesn't read junk aloud."""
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


def synth_kokoro(lines: list[dict], voices: dict[str, str], speed: float) -> np.ndarray:
    from kokoro_onnx import Kokoro

    model, voice_bin = ensure_kokoro_models()
    kokoro = Kokoro(str(model), str(voice_bin))
    chunks: list[np.ndarray] = [_silence(0.4)]
    prev = None
    for i, line in enumerate(lines, 1):
        text = speakable(line["text"])
        if not text:
            continue
        audio, sr = kokoro.create(text, voice=voices[line["speaker"]], speed=speed, lang="en-us")
        assert sr == SAMPLE_RATE, sr
        # slightly longer pause when the speaker changes: sounds more like a conversation
        chunks.append(_silence(0.35 if line["speaker"] != prev else 0.2))
        chunks.append(audio.astype(np.float32))
        prev = line["speaker"]
        if i % 10 == 0:
            log.info("  voiced %d/%d lines", i, len(lines))
    chunks.append(_silence(0.8))
    return np.concatenate(chunks)


# ---------------------------------------------------------------- Gemini multi-speaker TTS

def synth_gemini(lines: list[dict], voices: dict[str, str], model: str, max_chars: int = 3500) -> np.ndarray:
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    speakers = list(voices)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    # Gemini TTS handles a limited amount of text per request: send the dialogue in batches.
    batches, cur, size = [], [], 0
    for line in lines:
        row = f"{line['speaker']}: {speakable(line['text'])}"
        if cur and size + len(row) > max_chars:
            batches.append(cur)
            cur, size = [], 0
        cur.append(row)
        size += len(row) + 1
    if cur:
        batches.append(cur)

    out: list[np.ndarray] = []
    for n, batch in enumerate(batches, 1):
        prompt = (f"Read this as a lively, natural podcast conversation between {speakers[0]} "
                  f"and {speakers[1]}:\n\n" + "\n".join(batch))
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"multiSpeakerVoiceConfig": {"speakerVoiceConfigs": [
                    {"speaker": s, "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voices[s]}}}
                    for s in speakers
                ]}},
            },
        }
        resp = requests.post(url, json=body, headers={"x-goog-api-key": key}, timeout=600)
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini TTS error {resp.status_code}: {resp.text[:500]}")
        part = resp.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
        pcm = np.frombuffer(base64.b64decode(part["data"]), dtype="<i2").astype(np.float32) / 32768.0
        out += [pcm, _silence(0.3)]
        log.info("  gemini tts batch %d/%d", n, len(batches))
    return np.concatenate(out)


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


def run_synth(config: dict[str, Any], script: dict[str, Any], out_path: Path) -> dict[str, Any]:
    tcfg = config.get("tts", {})
    engine = os.environ.get("XPODCAST_TTS") or tcfg.get("engine", "kokoro")
    hosts = config["hosts"][:2]
    log.info("voicing %d lines with %s", len(script["lines"]), engine)
    if engine == "kokoro":
        audio = synth_kokoro(script["lines"], {h["name"]: h["kokoro_voice"] for h in hosts}, tcfg.get("speed", 1.0))
    elif engine == "gemini":
        audio = synth_gemini(script["lines"], {h["name"]: h["gemini_voice"] for h in hosts},
                             tcfg.get("gemini_model", "gemini-2.5-flash-preview-tts"))
    else:
        raise ValueError(f"Unknown TTS engine: {engine}")
    to_mp3(audio, out_path, tcfg.get("mp3_bitrate_kbps", 64))
    info = {"duration_s": round(len(audio) / SAMPLE_RATE, 1), "bytes": out_path.stat().st_size, "tts": engine}
    log.info("audio: %.1f min, %.1f MB -> %s", info["duration_s"] / 60, info["bytes"] / 1e6, out_path)
    return info
