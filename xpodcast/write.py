"""Stage 2: turn the day's digest into a two-host dialogue script (JSON)."""

from __future__ import annotations

import json
import os
import re
from datetime import date
from typing import Any


from .common import PROMPTS_DIR, ROOT, gemini_generate, log
from .style import max_words_for, used_up_tics

WORDS_PER_MINUTE = 148  # measured: Kokoro voices, including pauses
SPEAKING_RATE = {"kokoro": 148, "gemini": 167}  # measured words per minute for each voice engine
GEMINI_MODEL_RATE = {"gemini-3.8": 165}           # measured on two full episodes (162 and 169 wpm)


def words_per_minute(config: dict[str, Any]) -> int:
    tcfg = config.get("tts", {})
    engine = os.environ.get("XPODCAST_TTS") or tcfg.get("engine", "kokoro")
    if engine == "gemini":
        model = tcfg.get("gemini_model", "")
        for prefix, rate in GEMINI_MODEL_RATE.items():
            if model.startswith(prefix):
                return rate
    return SPEAKING_RATE.get(engine, WORDS_PER_MINUTE)


def _lines_prop(host_names: list[str]) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "speaker": {"type": "string", "enum": host_names},
                "text": {"type": "string"},
            },
            "required": ["speaker", "text"],
            "additionalProperties": False,
        },
    }


def plan_schema(host_names: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "segments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "items": {"type": "array", "items": {"type": "integer"}},
                        "headline": {"type": "string"},
                        "angle": {"type": "string"},
                        "product_takeaway": {"type": "boolean"},
                    },
                    "required": ["items", "headline", "angle", "product_takeaway"],
                    "additionalProperties": False,
                },
            },
            "intro_lines": _lines_prop(host_names),
            "outro_lines": _lines_prop(host_names),
        },
        "required": ["title", "summary", "segments", "intro_lines", "outro_lines"],
        "additionalProperties": False,
    }


def segment_schema(host_names: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"lines": _lines_prop(host_names)},
        "required": ["lines"],
        "additionalProperties": False,
    }


PLAN_TASK = """

---

TASK (part 1 of the episode): plan today's show.
- "segments": the {seg_lo} to {seg_hi} stories to cover, most important first. Pick fewer if the material is thin: a weak story is worse than a shorter show. Each has "items" (the Item numbers it draws on), a short "headline" of 3-8 words that works as a chapter title (e.g. "Seagate sells out its hard drives"), an "angle": one sentence on what the hosts should dig into, and "product_takeaway": true for at most two segments where there's a genuinely useful lesson for someone who builds products, false for the rest.
- "intro_lines": the opening, about {intro_words} words: welcome, the date, and a teaser of the top 2-3 segments.
- "outro_lines": the close, about {outro_words} words: one thing to watch, then a short sign-off. The thing to watch must be about something none of the segments cover (an upcoming date, decision or release), so it adds something new instead of retelling a story. It must come from the source material above: say who reported it, and never make up or assume an upcoming event. A company's free trial, discount, sign-up deadline or product promotion is an ad, not something to watch. If nothing in the material fits, close on one open question from today's stories instead. Don't reuse a closing item listed as already covered.
- "title": a short, specific episode title. "summary": 2-3 sentence show notes.
"""

SEGMENT_TASK = """

---

TASK: write segment {num} of {total} of today's episode, about this story only:
Headline: {headline}
Angle: {angle}

Length: {words} words of dialogue (between {lo} and {hi}). Cover what happened and why it matters. {ending} Make it a lively back-and-forth: mostly short turns, at least two quick reaction lines, and one moment of humor or friendly disagreement.
The previous line of the show was ({prev_speaker}): "{prev_text}"
{introduced}{overused}{opening} Never use the phrase "speaking of", and don't build a wordplay bridge from the last line. Do not welcome listeners, recap other stories, or sign off. Return only "lines".
"""


ENDING_TAKEAWAY = ("End with one concrete, practical takeaway for someone who builds products "
                   "(not a generic 'ask your vendor' line).")
ENDING_OTHER = ("Do not add a takeaway for product managers. End on whatever fits this story best: the open question, "
                "where the hosts disagree, what would prove it wrong, or what happens next.")
OPENING_CLEAN = ("Start straight in with the news or the person, like a newsreader turning to a new "
                 "headline (a chime already marks the change). Don't open with 'Next', 'Moving on' or a bridge "
                 "from the last story.")
OPENING_LINKED = ("This story has a real link to an earlier one: you may open by naming that connection "
                  "in one short line, then go straight in.")


def length_range(config: dict[str, Any]) -> tuple[int, int]:
    ep = config["episode"]
    return ep.get("min_minutes", 15), ep.get("max_minutes", 20)


def segment_range(config: dict[str, Any]) -> tuple[int, int]:
    """How many stories an episode covers (episode.min_segments / max_segments; default 6-9)."""
    ep = config["episode"]
    return ep.get("min_segments", 6), ep.get("max_segments", 9)


def prompt_file(config: dict[str, Any]):
    """The writer's instructions: `paths.prompt` (relative to the repo root) or prompts/script_writer.md."""
    custom = (config.get("paths") or {}).get("prompt")
    return ROOT / custom if custom else PROMPTS_DIR / "script_writer.md"


def build_system_prompt(config: dict[str, Any], day: date) -> str:
    hosts = config["hosts"]
    lo, hi = length_range(config)
    template = prompt_file(config).read_text(encoding="utf-8")
    return template.format(
        show_title=config["show"]["title"],
        date_long=day.strftime("%A, %B %-d, %Y"),
        host_a=hosts[0]["name"], persona_a=hosts[0]["persona"],
        host_b=hosts[1]["name"], persona_b=hosts[1]["persona"],
        interests="\n".join(f"- {i}" for i in config.get("interests", [])),
        min_minutes=lo,
        max_minutes=hi,
    )


def _clip(text: str, limit: int | None) -> str:
    return text if limit is None or len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " […]"


PLAN_CHARS = 1800  # text shown per story when planning; each segment then gets its stories' full text


def build_material(digest: dict[str, Any], only: list[int] | None = None) -> str:
    """Render the digest (or only the given 1-based item numbers) as plain text the model can read."""
    blocks = []
    for n, it in enumerate(digest["items"], 1):
        if only is not None and n not in only:
            continue
        meta = [f"Source: {it['source']}"]
        if it.get("handle"):
            meta.append(f"(followed on X as @{it['handle']})")
        if it.get("who"):
            meta.append(f"\nWho: {it['who']}")
        if it.get("kind") == "paper":
            meta.append(f"(research paper, arXiv preprint, not yet peer reviewed; "
                        f"{it.get('upvotes', 0)} upvotes on Hugging Face Daily Papers)")
            if it.get("author"):
                meta.append(f"Authors: {it['author']}")
        elif it.get("kind") == "newsletter":
            meta.append("(newsletter)")
        elif it.get("kind") == "social":
            meta.append("(short posts on Bluesky: their own words, so brief quotes are fine)")
        elif it.get("kind") == "official":
            meta.append("(official announcement from the company itself)")
        if it.get("points"):
            meta.append(f"Hacker News: {it['points']} points")
        if it.get("coverage"):
            meta.append(f"\nWho's covering it ({len(it['coverage'])}): {', '.join(it['coverage'][:10])}")
        if it.get("related"):
            meta.append("\nOther headlines on this story: " + " | ".join(
                f"{r.get('source', '')}: {r.get('title', '')}" for r in it["related"][:5]))
        blocks.append(
            f"### Item {n}: {it['title']}\n"
            f"{' '.join(meta)}\nPublished: {it['published']}\nURL: {it['url']}\n\n"
            f"{_clip(it.get('text') or '', None if only is not None else PLAN_CHARS) or '(no article text available — use the title only, do not guess details)'}"
        )
    text = "Today's source material:\n\n" + "\n\n---\n\n".join(blocks)
    if only is None and digest.get("recently_covered"):
        text += ("\n\n---\n\nAlready covered in the last few episodes (skip these unless the material above has a "
                 "genuinely new development, and then present it as an update):\n"
                 + "\n".join(f"- {t}" for t in digest["recently_covered"]))
    return text


# ---------------------------------------------------------------- backends

def write_with_gemini(system: str, material: str, schema: dict, model: str) -> dict[str, Any]:
    # Gemini's responseSchema accepts an OpenAPI subset: strip keys it doesn't understand.
    def clean(s: Any) -> Any:
        if isinstance(s, dict):
            return {k: clean(v) for k, v in s.items() if k != "additionalProperties"}
        if isinstance(s, list):
            return [clean(v) for v in s]
        return s

    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": material}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": clean(schema),
            "temperature": 0.8,
            "maxOutputTokens": 8000,
        },
    }
    data = gemini_generate(model, body)
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError) as exc:
        raise RuntimeError(f"Unexpected Gemini response: {json.dumps(data)[:500]}") from exc
    return parse_json(text)


def write_with_anthropic(system: str, material: str, schema: dict, model: str) -> dict[str, Any]:
    import anthropic

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    with client.beta.messages.stream(
        model=model,
        max_tokens=32000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # re-run on a fallback model if a safety classifier declines
        system=system,
        messages=[{"role": "user", "content": material}],
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": schema}},
    ) as stream:
        message = stream.get_final_message()
    if message.stop_reason == "refusal":
        raise RuntimeError(f"Claude declined the request: {message.stop_details}")
    if message.stop_reason == "max_tokens":
        raise RuntimeError("Claude hit max_tokens before finishing the script")
    text = next(b.text for b in message.content if b.type == "text")
    return json.loads(text)


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0}  # running totals for OpenRouter calls
SERVED: list[str] = []  # models that really answered on OpenRouter (it may use a second choice without an error)


def write_with_openrouter(system: str, material: str, schema: dict, model: str,
                          fallbacks: list[str] | None = None) -> dict[str, Any]:
    """Any model on OpenRouter (one key, many providers). `fallbacks` are tried by OpenRouter
    in order if the main model is down or rate-limited."""
    import time

    import requests

    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is not set (create one at https://openrouter.ai/keys)")
    # Not every model supports structured output, so the schema also goes in the prompt.
    hint = "\n\nReturn ONLY a JSON object (no prose, no code fences) matching this JSON Schema:\n" + json.dumps(schema)
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": material + hint}],
        "temperature": 0.8,
        "max_tokens": 8000,
        "usage": {"include": True},  # ask OpenRouter to report the real cost of each call
        "response_format": {"type": "json_schema", "json_schema": {"name": "xpodcast", "strict": True, "schema": schema}},
    }
    if fallbacks:
        body["models"] = [model, *[m for m in fallbacks if m != model]]
    headers = {"Authorization": f"Bearer {key}", "X-Title": "Xpodcast"}
    last = ""
    for attempt in range(6):
        resp = requests.post(OPENROUTER_URL, json=body, headers=headers, timeout=300)
        data: dict[str, Any] = {}
        try:
            data = resp.json()
        except ValueError:
            pass
        err = data.get("error") if isinstance(data, dict) else None
        if resp.status_code == 200 and not err and data.get("choices"):
            content = (data["choices"][0].get("message") or {}).get("content") or ""
            u = data.get("usage") or {}
            USAGE["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            USAGE["completion_tokens"] += int(u.get("completion_tokens") or 0)
            USAGE["cost"] += float(u.get("cost") or 0)
            try:
                out = parse_json(content)
                log.debug("openrouter served by %s", data.get("model"))
                SERVED.append(str(data.get("model") or model))
                return out
            except ValueError as exc:
                last = f"unparseable JSON from {data.get('model')}: {exc}; starts {content[:120]!r}"
        else:
            last = f"HTTP {resp.status_code}: {json.dumps(err) if err else resp.text[:300]}"
            if resp.status_code == 400 and "response_format" in body and any(
                    k in last.lower() for k in ("response_format", "json_schema", "structured")):
                body.pop("response_format")  # model can't do structured output: rely on the prompt
                continue
            if resp.status_code in (401, 402, 403):
                raise RuntimeError(f"OpenRouter refused the request ({last}). Check the key / credits.")
        wait = 10 * (attempt + 1)
        log.warning("OpenRouter attempt %d failed (%s); retrying in %ss", attempt + 1, last, wait)
        time.sleep(wait)
    raise RuntimeError(f"OpenRouter failed after retries: {last}")


def parse_json(text: str) -> dict[str, Any]:
    """Parse model output as JSON, tolerating code fences or a sentence before/after the object."""
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.S)
    if fence:
        text = fence.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


def validate_script(script: dict[str, Any], host_names: list[str]) -> dict[str, Any]:
    lines = [
        {"speaker": ln["speaker"], "text": ln["text"].strip()}
        for ln in script.get("lines", [])
        if ln.get("text", "").strip()
    ]
    if len(lines) < 6:
        raise ValueError(f"Script too short ({len(lines)} lines)")
    bad = {ln["speaker"] for ln in lines} - set(host_names)
    if bad:
        raise ValueError(f"Unknown speakers in script: {bad}")
    script["lines"] = lines
    script["word_count"] = sum(len(ln["text"].split()) for ln in lines)
    return script


def normalize_lines(lines: list[dict], host_names: list[str]) -> list[dict]:
    """Keep non-empty lines and map speaker names to the hosts (case/extra words tolerated);
    an unrecognised speaker is assumed to be the other host from the previous line."""
    out: list[dict] = []
    for ln in lines or []:
        text = str(ln.get("text", "")).strip()
        if not text:
            continue
        raw = str(ln.get("speaker", "")).strip().lower()
        speaker = next((h for h in host_names if raw == h.lower() or raw.startswith(h.lower())), None)
        if speaker is None:
            prev = out[-1]["speaker"] if out else host_names[1]
            speaker = host_names[1] if prev == host_names[0] else host_names[0]
        out.append({"speaker": speaker, "text": text})
    return out


def _words(lines: list[dict]) -> int:
    return sum(len(ln["text"].split()) for ln in lines)


def run_write(config: dict[str, Any], digest: dict[str, Any], day: date,
              allow_fallback: bool = True) -> dict[str, Any]:
    """Write the script with the configured writer. If that writer fails outright (service down,
    out of credit), retry once with writer.fallback_engine so the day's episode isn't skipped."""
    if not digest["items"]:
        raise RuntimeError("Nothing new in the last day — no episode today.")
    wcfg = config.get("writer", {})
    engine = os.environ.get("XPODCAST_WRITER") or wcfg.get("engine", "gemini")
    model_override = os.environ.get("XPODCAST_WRITER_MODEL") or None
    fallback = wcfg.get("fallback_engine")
    try:
        return _write_once(config, digest, day, engine, model_override)
    except Exception as exc:
        if not allow_fallback or not fallback or fallback == engine:
            raise
        log.warning("writer %s failed (%s); falling back to %s for today's episode", engine, exc, fallback)
        script = _write_once(config, digest, day, fallback, None)
        # The repo is public: keep the reason, drop links and ids from the provider's message.
        script["writer_fallback_reason"] = re.sub(r"https?://\S+", "[link]", str(exc))[:300]
        return script


def _write_once(config: dict[str, Any], digest: dict[str, Any], day: date, engine: str,
                model_override: str | None) -> dict[str, Any]:
    """Plan the show, then write each story segment to a word budget so the episode lands in range."""
    host_names = [h["name"] for h in config["hosts"][:2]]
    wcfg = config.get("writer", {})
    SERVED.clear()

    def call(user: str, schema: dict[str, Any]) -> dict[str, Any]:
        if engine == "gemini":
            return write_with_gemini(system, user, schema,
                                     model_override or wcfg.get("gemini_model", "gemini-3.5-flash-lite"))
        if engine == "anthropic":
            return write_with_anthropic(system, user, schema,
                                        model_override or wcfg.get("anthropic_model", "claude-opus-5-5"))
        if engine == "openrouter":
            model = model_override or wcfg.get("openrouter_model")
            if not model:
                raise RuntimeError("Set writer.openrouter_model in config.yaml (see `python -m xpodcast openrouter-models`)")
            return write_with_openrouter(system, user, schema, model, wcfg.get("openrouter_fallbacks") or [])
        raise ValueError(f"Unknown writer engine: {engine}")

    system = build_system_prompt(config, day)
    lo, hi = length_range(config)
    wpm = words_per_minute(config)
    min_words, max_words = lo * wpm, hi * wpm
    target = (min_words + max_words) // 2
    log.info("writing with %s%s from %d items (aim %d words, range %d-%d)", engine,
             f" ({model_override})" if model_override else "", len(digest["items"]), target, min_words, max_words)

    # Part 1: plan + intro/outro
    seg_lo, seg_hi = segment_range(config)
    plan = call(build_material(digest) + PLAN_TASK.format(intro_words=90, outro_words=80, seg_lo=seg_lo, seg_hi=seg_hi),
                plan_schema(host_names))
    n_items = len(digest["items"])
    segments = []
    for seg in plan.get("segments", [])[:seg_hi]:
        nums = [int(i) for i in seg.get("items", []) if str(i).isdigit() and 1 <= int(i) <= n_items]
        if nums:
            segments.append({**seg, "items": nums})
    if not segments:
        raise RuntimeError("The plan picked no usable stories")
    intro = normalize_lines(plan.get("intro_lines", []), host_names)
    outro = normalize_lines(plan.get("outro_lines", []), host_names)
    # Fewer stories than usual means a thin day: keep each story at its normal length (a bit more at most)
    # and let the episode run short, rather than padding every story to fill the time.
    per_story = (target - 170) / max(seg_lo, 1)
    if len(segments) < seg_lo:
        target = min(target, int(170 + len(segments) * per_story * 1.25))
        log.info("thin day: %d stories planned (normally %d+), aiming for %d words", len(segments), seg_lo, target)
    takeaways = 0
    for seg in segments:  # models over-use this; keep the "if you build products..." beat to two stories
        seg["product_takeaway"] = bool(seg.get("product_takeaway")) and takeaways < 2
        takeaways += seg["product_takeaway"]
    # Segments that share a source item with an earlier one are genuinely connected.
    linked = {k for k in range(2, len(segments) + 1)
              if set(segments[k - 1]["items"]) & {i for s in segments[:k - 1] for i in s["items"]}}

    # Part 2: one call per segment. Models rarely hit a word count exactly, so after each segment
    # we measure how much of the request it delivered and scale the next request to stay on target.
    seg_lines: list[list[dict]] = []
    prev = intro[-1] if intro else {"speaker": host_names[0], "text": "Welcome to the show."}
    asked_total = got_total = 0
    introduced: list[str] = []
    for k, seg in enumerate(segments, 1):
        remaining = target - _words(intro) - _words(outro) - got_total
        need = max(150, remaining // (len(segments) - k + 1))
        ratio = (got_total / asked_total) if asked_total else 1.0
        ask = int(min(700, need / max(ratio, 0.4)))
        chars = sum(len(digest["items"][i - 1].get("text") or "") for i in seg["items"])
        per_char = config["episode"].get("words_per_source_char", 0)
        if per_char and ask > max_words_for(chars, per_char):
            ask = max_words_for(chars, per_char)
            log.info("  segment %d: only %d characters of source text, so at most %d words", k, chars, ask)
        overused = used_up_tics([ln["text"] for part in (intro, *seg_lines) for ln in part])
        user = build_material(digest, only=seg["items"]) + SEGMENT_TASK.format(
            num=k, total=len(segments), headline=seg["headline"], angle=seg["angle"],
            words=ask, lo=int(ask * 0.85), hi=int(ask * 1.15),
            prev_speaker=prev["speaker"], prev_text=prev["text"][-300:],
            ending=ENDING_TAKEAWAY if seg.get("product_takeaway") else ENDING_OTHER,
            introduced=(f"Already introduced earlier in the show, so don't repeat who they are: "
                        f"{', '.join(introduced)}.\n" if introduced else ""),
            overused=("These habits are used up for this episode, so don't use them again in any form: "
                      f"{'; '.join(overused)}.\n" if overused else ""),
            opening=OPENING_LINKED if k in linked else OPENING_CLEAN,
        )
        lines = normalize_lines(call(user, segment_schema(host_names)).get("lines", []), host_names)
        got = _words(lines)
        asked_total += ask
        got_total += got
        log.info("  segment %d/%d: asked %d, got %d words — %s", k, len(segments), ask, got, seg["headline"])
        for i in seg["items"]:  # people/sources this segment introduced
            it = digest["items"][i - 1]
            name = it.get("author") if it.get("kind") == "social" else it.get("source")
            if name and it.get("who") and name not in introduced:
                introduced.append(name)
        seg_lines.append(lines)
        if lines:
            prev = lines[-1]

    # Hard cap: drop the least important (last) segments until we're under the maximum length.
    while len(seg_lines) > 3 and _words(intro) + sum(map(_words, seg_lines)) + _words(outro) > max_words:
        dropped = segments.pop()
        seg_lines.pop()
        log.info("  over %d words: dropped segment '%s'", max_words, dropped["headline"])

    items = digest["items"]
    stories = []
    all_lines: list[dict] = list(intro)
    # Chapters: where each part of the show starts (line index), so the audio step can timestamp them.
    chapters = [{"title": "Intro", "line": 0, "links": []}] if intro else []
    for seg, lines in zip(segments, seg_lines):
        links = []
        for i in seg["items"]:
            it = items[i - 1]
            link = {"headline": it["title"], "source": it["source"], "url": it["url"]}
            links.append(link)
            if not any(s["url"] == it["url"] for s in stories):
                stories.append(link)
        if lines:
            chapters.append({"title": seg["headline"], "line": len(all_lines), "links": links})
            all_lines += lines
    if outro:
        chapters.append({"title": "One thing to watch", "line": len(all_lines), "links": []})
    all_lines += outro
    script = {
        "title": plan.get("title") or config["show"]["title"],
        "summary": plan.get("summary", ""),
        "lines": all_lines,
        "stories": stories,
        "chapters": chapters,
    }
    script = validate_script(script, host_names)
    if script["word_count"] < min_words:
        log.warning("episode is %d words (< %d): slow news day, keeping it short rather than padding",
                    script["word_count"], min_words)
    script["date"] = day.isoformat()
    model_used = model_override or (wcfg.get("openrouter_model") if engine == "openrouter" else None)
    script["writer"] = engine + (f":{model_used}" if model_used else "")
    if engine == "openrouter":
        script["writer_models"] = sorted(set(SERVED))
    log.info("script: %d lines, %d words (~%.0f min), %d segments",
             len(script["lines"]), script["word_count"], script["word_count"] / wpm, len(segments))
    return script


def list_openrouter_models(free_only: bool = False) -> list[dict[str, Any]]:
    """Public model catalogue from OpenRouter (no key needed), with prices per million tokens."""
    import requests

    data = requests.get("https://openrouter.ai/api/v1/models", timeout=60).json()["data"]
    rows = []
    for m in data:
        p = m.get("pricing") or {}
        try:
            pin, pout = float(p.get("prompt", 0)) * 1e6, float(p.get("completion", 0)) * 1e6
        except (TypeError, ValueError):
            continue
        if pin < 0 or pout < 0 or (free_only and (pin or pout)):
            continue
        params = m.get("supported_parameters") or []
        rows.append({
            "id": m["id"], "name": m.get("name", ""), "context": m.get("context_length") or 0,
            "in_per_m": round(pin, 3), "out_per_m": round(pout, 3),
            "structured": "structured_outputs" in params or "response_format" in params,
            "created": m.get("created") or 0,
        })
    return rows


def episode_cost(row: dict[str, Any], calls: int = 9, in_tokens: int = 6000, out_tokens: int = 700) -> float:
    """Rough dollars per episode: ~9 calls (plan + segments) of ~6k tokens in, ~700 out."""
    return calls * (in_tokens * row["in_per_m"] + out_tokens * row["out_per_m"]) / 1e6
