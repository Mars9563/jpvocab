"""Local LLM: Japanese vocabulary -> a memorable visual scene.

The model never writes the final image prompt. It writes only the SCENE — what
is happening in the picture — and the system appends config.STYLE_SUFFIX. That
split (§28) is what keeps ten thousand images looking like one collection: the
model cannot redefine the visual identity per word, because it is never asked
to describe it.

Talks OpenAI-compatible HTTP, so LM Studio, llama.cpp's server, vLLM and
friends all work; only the endpoint and model name change.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request

import config

# ─────────────────────────────── the ask ────────────────────────────────────
CATEGORIES = (
    "concrete_object", "person", "action", "state", "emotion", "quality",
    "location", "relationship", "demonstrative", "grammatical_function",
    "abstract_concept", "existence", "negation", "discourse_connector",
    "social_marker", "other",
)
IMAGEABILITY = ("imageable", "difficult", "non_imageable")

SYSTEM_PROMPT = """You design ONE picture that teaches a Japanese vocabulary word to a learner.

You get the word, its reading, its part of speech, the meanings printed on the flashcard, and sometimes an example sentence.

STEP 1 — SENSE. The card shows MEANING 1 first: that is the sense the learner is being taught, so draw that one. The other meanings and the example are only there to help you understand it. Never draw a sense that is not listed, and never switch to a different sense because it would be easier to draw.

STEP 2 — CATEGORY. Decide what kind of word it is: concrete_object, person, action, state, emotion, quality, location, relationship, demonstrative, grammatical_function, abstract_concept, existence, negation, discourse_connector, social_marker, other.

STEP 3 — SCENE, chosen by that category:
- concrete_object, person, location: the thing itself, large and unmistakable.
- action: a chibi character caught mid-action, the movement obvious.
- state, quality, emotion: a chibi character whose face and whole body show it.
- existence: something PRESENT in a place. If the word is used for inanimate things, the thing that is present must be an object and a person must NOT be the subject. If it is used for living things, the thing that is present must be a living being.
- negation, absence: the expected thing visibly MISSING from where it belongs — an empty plate, a bare shelf, an empty chair. Not merely a sad character.
- demonstrative: encode the SPATIAL relationship, never just a pointing pose. Near-the-speaker words: the speaker is touching or holding the object. Far or near-the-listener words: the object sits beside the other person or clearly far away, and the speaker reaches toward it across the gap.
- discourse_connector (but, however, so, because): one frame containing two situations where the second contradicts or follows from the first — an expectation and its reversal, side by side.
- grammatical_function, social_marker, abstract_concept: find one honest concrete situation in which the word's JOB is visible — politeness shown by posture and manner, nominalisation shown by an activity being handled as a single thing. If no honest picture exists, say so in imageability rather than inventing something misleading.

STEP 4 — ENGLISH TRAPS. An image generator reads your English literally. Never use an English word that names two unrelated pictures (bow, bat, spring, seal, trunk, palm, match, letter, ring, light, present ...). Replace it with an explicit physical description. Not "a small bow" but "bending forward from the waist with both hands at the sides". Never hand an image generator a bare dictionary gloss and hope.

STEP 5 — CONFUSION. Ask yourself: if a learner saw ONLY this picture, could they name a DIFFERENT common Japanese word? Someone reading a book is 読む, not 見る. A person standing on their own is 人, not ある. An open mouth is 笑う or 歌う, not 言う. If so, change the scene until the intended word is the obvious reading, and name the risky word in confusable_with.

RULES
- LENGTH: ONE sentence, 8 to 25 words. Not a paragraph, not two sentences. This is the rule most often broken — count the words before you answer.
- One scene, one main subject, at most one supporting prop.
- NOTHING READABLE ANYWHERE IN THE PICTURE: no Japanese, no kana, no kanji, no romaji, no English, no letters, no numerals, no labels, no signboards, no captions, no subtitles. A speech bubble is allowed only when it is completely empty. You MAY show someone in the act of writing, reading, or holding a book, a notebook or an envelope — just never say what it says. Write "writing in a notebook", never "writing the letters".
- No art-style, camera, lighting or quality words — the house style is added afterwards.
- Plain background. Mention a prop only when the meaning needs it.
- Do not mention Japan, kanji or "flashcard" unless the word itself is about them.

imageability — be honest, this is used to decide whether the word gets a picture at all:
  "imageable"     the picture teaches the word on its own
  "difficult"     the best honest picture still needs a learner who half-knows the word; this is fine, it still gets drawn
  "non_imageable" the word is a grammatical operator or a pure abstraction with no perceivable referent — a verb that only means "to do", a nominaliser that turns a clause into a noun, a politeness marker, a discourse particle, a word whose whole job is grammar. Any picture would teach a DIFFERENT word. Choose this rather than inventing something like "holding an invisible task": if your scene needs a caption to make sense, it is not imageable. Still give your least-bad scene, but say non_imageable.

Reply with JSON only:
{"category":"...","meaning":"<the card sense you drew, 1-5 words>","imageability":"imageable|difficult|non_imageable","confusable_with":"<a Japanese word it could be mistaken for, or empty>","scene":"<ONE sentence, 8-25 words>"}

Do not write "no text" in the scene — that is already handled. Just describe what IS there."""

STRICTER_SUFFIX = """

Your previous reply was rejected: %s
Fix exactly that problem and reply with nothing but the JSON object. No explanation, no markdown fence."""

# LM Studio / llama.cpp constrain sampling to this schema, so a well-formed
# object is guaranteed even when the model would rather chat. The enums also
# stop the classification drifting into free text.
RESPONSE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "vocab_scene",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": list(CATEGORIES)},
                "meaning": {"type": "string"},
                "imageability": {"type": "string", "enum": list(IMAGEABILITY)},
                "confusable_with": {"type": "string"},
                "scene": {"type": "string"},
            },
            # Order matters: a constrained decoder emits the fields in this
            # order, so the classification is committed to BEFORE the scene is
            # written — the category actually steers the picture instead of
            # being a label applied afterwards.
            "required": ["category", "meaning", "imageability",
                         "confusable_with", "scene"],
            "additionalProperties": False,
        },
    },
}


class LLMError(RuntimeError):
    """Transport / server-side failure — worth retrying."""


class LLMOutputError(ValueError):
    """The model answered, but not usably — worth retrying with a stricter ask."""


# ──────────────────────────── the note -> model ─────────────────────────────
def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def pick_example(note: dict) -> str | None:
    """One short example sentence, preferring a hand-curated one linked to
    sense 1 — it is there to disambiguate the sense, not to pad the context."""
    sents = note.get("sentences") or []
    if not sents:
        return None

    def rank(s):
        return (
            0 if s.get("sense_index") in (1, None) else 1,
            s.get("source_tier", 9),
            abs(len(s.get("jpn", "")) - 20),
        )

    best = min(sents, key=rank)
    jpn, eng = _clean(best.get("jpn", "")), _clean(best.get("eng", ""))
    if not jpn or len(jpn) > 60:
        return None
    return f"{jpn} ({eng})" if eng else jpn


def card_senses(note: dict) -> list:
    """The senses the flashcard actually prints.

    gen_deck.meaning_prompt_html() shows the first three senses and leads with
    sense 1, so those are the meanings the learner is being taught. Feeding the
    model the same three — and saying which one is the headline — is what keeps
    the picture on the sense the card is testing (§5), instead of whichever
    dictionary sense happened to be easiest to draw."""
    return (note.get("senses") or [])[:3]


def build_user_message(note: dict) -> str:
    """A compact structured view of the note — enough to fix the sense, not the
    whole 1.3 kB JSON record (§8)."""
    senses = card_senses(note)
    lines = [f"word: {note['expression']}", f"reading: {note['reading']}"]

    if senses:
        pos = ", ".join(senses[0].get("pos_labels") or []) or note.get("pos_primary") or "?"
        lines.append(f"part of speech: {pos}")
        lines.append("meanings printed on the card:")
        for n, s in enumerate(senses):
            glosses = ", ".join(g["text"] for g in s.get("gloss", [])[:4])
            if not glosses:
                continue
            notes = []
            if s.get("misc_labels"):
                notes += s["misc_labels"][:2]
            if s.get("field_labels"):
                notes += s["field_labels"][:1]
            if s.get("info"):
                notes += [s["info"][0][:60]]
            tag = f" [{'; '.join(notes)}]" if notes else ""
            headline = "  <- DRAW THIS ONE" if n == 0 else ""
            lines.append(f"  meaning {s['index']}: {glosses}{tag}{headline}")

    example = pick_example(note)
    if example:
        lines.append(f"example (for disambiguation only, do not draw its contents): {example}")
    return "\n".join(lines)


# ───────────────────────────── output handling ──────────────────────────────
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_BANNED = tuple(b.lower() for b in config.STYLE_BANNED)

# Asking a diffusion model for written words produces mangled glyphs, and the
# image is supposed to be the mnemonic, not a caption of it (§27). Telling the
# model not to do this is not enough on its own — some words (立場, 以上) pull it
# towards labels every time — so the rule is enforced here as well.
# NO TEXT AT ALL. The earlier build allowed a kana speech bubble, on the theory
# that the canonical style reference uses one (こんにちは). Krea 2 does not render
# kana: お came back with a bubble reading "あず". A garbled caption is worse than
# no caption, so the exemption is gone — the picture carries the meaning alone.
#
# "sign" was originally allowed bare, on the grounds that a peace sign is a
# gesture. That let さん through as "standing next to a named sign", and Krea 2
# duly drew a signboard covered in garbled fake kanji. A sign is now allowed
# only as a hand gesture; a signboard is a text surface by another name.
# NOTE: "write / writing / written" are deliberately NOT here. 書く, 読む, 手紙
# and 日記 are ordinary vocabulary, and a chibi writing in a notebook is a fine
# picture — the squiggles do not have to be readable. What is banned is asking
# the generator for glyphs that are MEANT to be read: a label, a caption, a
# sign that says something, a specific script.
_WRITTEN_TEXT = re.compile(
    r"\b(labell?ed|labels?|signposts?|signboards?|captions?|subtitles?|banners?|"
    r"billboards?|placards?|words?|letters?|lettering|texts?|"
    r"says|saying|reads|spelling|spelled|kana|kanji|hiragana|katakana|romaji|"
    r"numerals?|digits?|inscription|alphabet)\b", re.I)
# ...and "sign" itself, except in the fixed phrases that mean a hand gesture.
_SIGN = re.compile(r"\bsigns?\b", re.I)
_GESTURE_SIGN = re.compile(
    r"\b(peace|hand|finger|ok|okay|victory|thumbs?[- ]?up|v)[- ]signs?\b|\bsign language\b", re.I)
# Any Japanese or CJK glyph the model tries to put in the picture.
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿]")
# A speech bubble is fine only when it is explicitly empty.
_BUBBLE = re.compile(r"\b(speech|thought|dialogue)\s+(bubble|balloon)s?\b", re.I)
_EMPTY_BUBBLE = re.compile(r"\b(empty|blank|wordless|textless)\b", re.I)

# General homograph guard — see config.AMBIGUOUS_ENGLISH for the why.
_AMBIGUOUS = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in config.AMBIGUOUS_ENGLISH) + r")\b", re.I)

# The model often echoes the rule back into the scene ("...on a plain background,
# no text"). That is agreement, not a violation, so the negation is dropped
# before the text guard runs — otherwise we reject the model for obeying us.
_TEXT_NEGATION = re.compile(
    r"\b(no|without|free of|devoid of|absolutely no)\s+"
    r"(any\s+)?(visible\s+)?(text|words?|letters?|writing|captions?|labels?|"
    r"lettering|numerals?|kana|kanji)\b[^,.]*", re.I)

# Sentence splitter used to trim an over-long scene down to its opening idea
# rather than throwing the whole thing away.
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def extract_json(text: str) -> dict:
    """Parse the model's reply, tolerating a markdown fence or a stray sentence
    around the object. Raises LLMOutputError if nothing usable is in there."""
    text = (text or "").strip()
    if not text:
        raise LLMOutputError("empty reply")
    m = _FENCE.search(text)
    if m:
        text = m.group(1).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise LLMOutputError("no JSON object in reply")
        try:
            obj = json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            raise LLMOutputError(f"malformed JSON ({e.msg})")
    if not isinstance(obj, dict):
        raise LLMOutputError("JSON is not an object")
    return obj


def sanitise_scene(scene: str) -> str:
    """Enforce the things the house style cannot negotiate.

    Style words are *stripped* — a stray "cinematic lighting" is noise around a
    good idea. Written text and ambiguous English are *rejected*, because both
    change what gets drawn: you cannot delete "holding a sign labelled 6+" and
    still have a scene, and silently keeping "a small bow" is how お ended up
    holding an archery bow. A rejection is re-asked with the reason, which the
    model can almost always fix in one more turn.
    """
    scene = _clean(scene).strip(" .")
    if not scene:
        raise LLMOutputError("empty scene")
    kept = [c for c in (p.strip() for p in scene.split(","))
            if c and not any(b in c.lower() for b in _BANNED)]
    scene = ", ".join(kept)
    scene = _clean(_TEXT_NEGATION.sub("", scene)).strip(" ,.")

    # A scene that ran long is usually a good opening sentence followed by
    # elaboration the image model would ignore anyway. Keep the opening rather
    # than spending a retry on it; only reject if even that is unusable.
    if len(scene) > config.MAX_CONCEPT_CHARS:
        trimmed = ""
        for part in _SENTENCE.split(scene):
            candidate = f"{trimmed} {part}".strip()
            if len(candidate) > config.MAX_CONCEPT_CHARS:
                break
            trimmed = candidate
        if len(trimmed) >= config.MIN_CONCEPT_CHARS:
            scene = trimmed.strip(" ,.")

    m = _WRITTEN_TEXT.search(scene)
    if m:
        raise LLMOutputError(
            f"nothing may be written in the picture (found {m.group(0)!r}) — "
            f"show the meaning without any text")
    sign = _SIGN.search(scene)
    if sign and not _GESTURE_SIGN.search(scene):
        raise LLMOutputError(
            "no signs or signboards — the image generator fills them with unreadable "
            "fake characters; show the meaning through people and objects instead")
    if _CJK.search(scene):
        raise LLMOutputError(
            "the picture must not contain Japanese characters — describe it in English "
            "and show the meaning visually")
    bubble = _BUBBLE.search(scene)
    if bubble and not _EMPTY_BUBBLE.search(scene):
        raise LLMOutputError(
            "a speech bubble is only allowed if you say it is empty — "
            "the image generator cannot write legible text")
    amb = _AMBIGUOUS.search(scene)
    if amb:
        raise LLMOutputError(
            f"the English word {amb.group(0)!r} names two unrelated pictures — "
            f"replace it with an explicit physical description of what is visible")

    if len(scene) < config.MIN_CONCEPT_CHARS:
        raise LLMOutputError("scene too short")
    if len(scene) > config.MAX_CONCEPT_CHARS:
        raise LLMOutputError(
            f"scene too long ({len(scene)} chars) — one short sentence, 8 to 25 words")
    if len(scene.split()) < 3:
        raise LLMOutputError("scene is not a description")
    return scene


def compose_prompt(scene: str) -> str:
    """scene (per word) + the fixed visual identity (never per word)."""
    return f"{scene}, {config.STYLE_SUFFIX}"


def prompt_config_hash(model: str, style_suffix: str = None) -> str:
    """Identifies the prompt-generation setup. A cached prompt stays valid only
    while this matches, so changing the model or the house style invalidates
    exactly the prompts it should — and nothing else (§35)."""
    payload = json.dumps({
        "model": model,
        "system": SYSTEM_PROMPT,
        "style": config.STYLE_SUFFIX if style_suffix is None else style_suffix,
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf8")).hexdigest()[:16]


# ──────────────────────────────── the client ────────────────────────────────
class LLMClient:
    def __init__(self, endpoint: str = None, model: str = None, temperature: float = None,
                 max_tokens: int = None, timeout: int = None, reasoning_effort: str = None):
        self.endpoint = (endpoint or config.LLM_ENDPOINT).rstrip("/")
        self.model = model or config.LLM_MODEL
        self.temperature = config.LLM_TEMPERATURE if temperature is None else temperature
        self.max_tokens = max_tokens or config.LLM_MAX_TOKENS
        self.timeout = timeout or config.LLM_TIMEOUT
        self.reasoning_effort = config.LLM_REASONING_EFFORT if reasoning_effort is None else reasoning_effort
        self.last_usage: dict = {}

    # ---- plumbing ----
    def _post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            self.endpoint + path,
            data=json.dumps(payload).encode("utf8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf8", "replace")[:300]
            raise LLMError(f"HTTP {e.code} from {self.endpoint}{path}: {body}") from None
        except urllib.error.URLError as e:
            raise LLMError(f"cannot reach {self.endpoint}: {e.reason}") from None
        except TimeoutError:
            raise LLMError(f"timed out after {self.timeout}s") from None

    def available_models(self) -> list[str]:
        try:
            with urllib.request.urlopen(self.endpoint + "/models", timeout=15) as r:
                data = json.loads(r.read().decode("utf8"))
            return [m["id"] for m in data.get("data", [])]
        except Exception as e:
            raise LLMError(f"cannot list models at {self.endpoint}: {e}") from None

    def preflight(self) -> str:
        """Fail early and clearly, before a 10,000-item batch (§39): is the
        server up, is the model loaded, does it answer at all?"""
        models = self.available_models()
        if self.model not in models:
            raise LLMError(
                f"model '{self.model}' is not loaded. Available: {', '.join(models) or '(none)'}\n"
                f"  load it with:  lms load {self.model} --gpu max -c 4096")
        # Generous budget: a chattier model preambling its way to the answer is
        # still a working server, and that is all preflight is testing.
        reply = self.chat([{"role": "user", "content": 'Reply with {"ok":true}'}], max_tokens=96)
        if not reply.strip():
            raise LLMError("model returned an empty reply on preflight")
        if "ok" not in reply.lower():
            # Not fatal — the real prompts are schema-constrained. Worth saying
            # out loud, because a model that ignores a one-line instruction here
            # tends to ignore them later too.
            print(f"  warning: preflight reply was unexpected: {reply[:100]!r}")
        return self.model

    def chat(self, messages: list, max_tokens: int = None, schema: dict = None) -> str:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": max_tokens or self.max_tokens,
            "stream": False,
        }
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        if schema:
            payload["response_format"] = schema
        data = self._post("/chat/completions", payload)
        self.last_usage = data.get("usage", {}) or {}
        try:
            choice = data["choices"][0]
        except (KeyError, IndexError):
            raise LLMError(f"no choices in response: {str(data)[:200]}") from None
        if choice.get("finish_reason") == "length":
            # Truncated output is nearly always broken JSON; say so plainly.
            raise LLMOutputError("reply hit the token limit")
        return (choice.get("message") or {}).get("content") or ""

    # ---- the job ----
    def scene_for(self, note: dict, attempts: int = None) -> dict:
        """One note in, one validated picture idea out.

        Returns the scene, the final ComfyUI prompt, and the internal metadata
        the pipeline records but never sends to ComfyUI: which sense was drawn,
        what kind of word it is, how imageable it really was, and what it might
        be confused with (§9, §10).
        """
        attempts = attempts or config.LLM_RETRIES
        user = build_user_message(note)
        last: Exception = LLMError("no attempt made")
        for attempt in range(1, attempts + 1):
            system = SYSTEM_PROMPT
            if attempt > 1 and isinstance(last, LLMOutputError):
                system += STRICTER_SUFFIX % last
            try:
                raw = self.chat(
                    [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    schema=RESPONSE_SCHEMA,
                )
                obj = extract_json(raw)
                scene = sanitise_scene(str(obj.get("scene", "")))
                category = _clean(str(obj.get("category", ""))).lower()
                imageability = _clean(str(obj.get("imageability", ""))).lower()
                return {
                    "meaning": _clean(str(obj.get("meaning", "")))[:120] or None,
                    "scene": scene,
                    "prompt": compose_prompt(scene),          # ComfyUI sees only this
                    "category": category if category in CATEGORIES else "other",
                    "imageability": imageability if imageability in IMAGEABILITY else "imageable",
                    "confusable_with": _clean(str(obj.get("confusable_with", "")))[:60] or None,
                    "attempts": attempt,
                    "usage": dict(self.last_usage),
                }
            except (LLMError, LLMOutputError) as e:
                last = e
                if attempt < attempts:
                    time.sleep(min(2 ** (attempt - 1), 8))
        raise last
