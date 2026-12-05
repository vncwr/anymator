"""Free AI model router and compact context-aware Google Form answer generator."""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
import threading
import time
import unicodedata
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx

from gform.roster_names import ROSTER_IDENTITIES
from gform.schema import FormField, FormSchema, RawItemType
from gform.validator import (
    NEMSU_CANTILAN_DEPARTMENTS,
    NEMSU_CANTILAN_PROGRAMS,
    is_department_field,
    is_program_field,
)


class AIProviderError(RuntimeError):
    """Raised when an AI provider fails or returns unusable output."""

    def __init__(self, message: str, retry_after: float = 0.0, rate_limited: bool = False) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.rate_limited = rate_limited


PROVIDER_CATALOG: list[dict[str, Any]] = [
    {
        "id": "azure",
        "name": "Azure OpenAI (Default)",
        "requires_key": False,
        "default_model": "gpt-4o",
        "description": "Server-configured Azure AI Foundry endpoint (key set via GFORM_AI_API_KEY).",
    },
    {
        "id": "auto",
        "name": "Auto Free Cascade (Zero Key)",
        "requires_key": False,
        "default_model": "auto",
        "description": (
            "Tries zero-key Pollinations, DevToolbox Workers AI (Llama 3.2 3B), "
            "and local Ollama automatically with batching and rate-limit failover."
        ),
    },
    {
        "id": "pool",
        "name": "Multi-API Pool (Parallel)",
        "requires_key": False,
        "default_model": "pool",
        "description": (
            "Distributes parallel workers across multiple API keys/models/providers with independent 429 cooldowns."
        ),
    },
    {
        "id": "pollinations",
        "name": "Pollinations AI (Free)",
        "requires_key": False,
        "default_model": "openai-fast",
        "description": (
            "Zero-key anonymous inference on text.pollinations.ai (~45s cooldown per IP), "
            "or unlimited with a free enter.pollinations.ai API key."
        ),
    },
    {
        "id": "devtoolbox",
        "name": "DevToolbox Workers AI (Zero Key)",
        "requires_key": False,
        "default_model": "llama-3.2-3b-instruct",
        "description": "Unauthenticated Cloudflare Workers AI endpoint running Llama 3.2 3B.",
    },
    {
        "id": "ollama",
        "name": "Local Ollama (Zero Key, Offline)",
        "requires_key": False,
        "default_model": "llama3.2",
        "description": "Connects to local Ollama at http://localhost:11434.",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter (:free Tier)",
        "requires_key": True,
        "default_model": "openrouter/free",
        "description": "Free-tier open-weight models via OpenRouter API key.",
    },
    {
        "id": "groq",
        "name": "Groq (Free Tier)",
        "requires_key": True,
        "default_model": "llama-3.1-8b-instant",
        "description": "High-speed free-tier inference via Groq API key (use llama-3.1-8b-instant for high throughput).",
    },
    {
        "id": "gemini",
        "name": "Google Gemini (Free AI Studio)",
        "requires_key": True,
        "default_model": "gemini-2.5-flash",
        "description": "Google AI Studio free-tier Gemini Flash API.",
    },
    {
        "id": "custom",
        "name": "Custom OpenAI-Compatible",
        "requires_key": False,
        "default_model": "gpt-4o-mini",
        "description": "Any OpenAI /v1/chat/completions or /v1/responses endpoint (including Azure AI Foundry).",
    },
]

# Default server-side AI endpoint. Only the key must be supplied via environment variables.
DEFAULT_AI_BASE_URL = "https://ttsfacelessyt-resource.services.ai.azure.com/openai/v1/responses"
DEFAULT_AI_MODEL = "gpt-4o"


def default_ai_settings() -> dict[str, str]:
    """Resolve the server-configured default AI endpoint from environment variables."""
    return {
        "base_url": (os.environ.get("GFORM_AI_BASE_URL") or "").strip() or DEFAULT_AI_BASE_URL,
        "model": (os.environ.get("GFORM_AI_MODEL") or "").strip() or DEFAULT_AI_MODEL,
        "api_key": (os.environ.get("GFORM_AI_API_KEY") or "").strip(),
    }


@dataclass(slots=True)
class APIProfile:
    """Single endpoint entry inside a Multi-API Pool."""

    provider: str
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    enabled: bool = True
    label: str = ""

    def fingerprint(self) -> str:
        key_hash = hashlib.sha256(self.api_key.strip().encode("utf-8")).hexdigest()[:10] if self.api_key.strip() else "nokey"
        return f"{self.provider}|{self.model.strip()}|{key_hash}|{self.base_url.strip()}"

    def display_name(self) -> str:
        if self.label.strip():
            return self.label.strip()
        return f"{self.provider}/{self.model or 'default'}"


@dataclass(slots=True)
class AIConfig:
    """User-selected AI provider configuration."""

    provider: str = "auto"
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    diversity: str = "varied"  # "varied" | "consistent"
    batch_size: int = 4
    allow_heuristic_fallback: bool = False
    hybrid_mode: bool = False
    identity_source: str = "roster"  # "roster" | "ai"
    api_pool: list[APIProfile] = field(default_factory=list)


@dataclass(slots=True)
class AIGenerationResult:
    """Generated answer sets plus exact provider provenance."""

    answers_list: list[dict[str, Any]]
    provider_used: str
    model_used: str
    is_ai: bool = True
    notes: list[str] = field(default_factory=list)


_POLLINATIONS_LOCK = threading.Lock()
_POLLINATIONS_NEXT_READY_AT = 0.0

# Per-API-profile cooldown registry for parallel multi-API pools
_POOL_LOCK = threading.Lock()
_POOL_COOLDOWNS: dict[str, float] = {}
_POOL_RR_COUNTER = 0


def _get_pool_wait(profile: APIProfile) -> float:
    if profile.provider == "pollinations" and not profile.api_key.strip():
        return _get_pollinations_wait()
    fp = profile.fingerprint()
    with _POOL_LOCK:
        return max(0.0, _POOL_COOLDOWNS.get(fp, 0.0) - time.monotonic())


def _set_pool_cooldown(profile: APIProfile, seconds: float) -> None:
    if profile.provider == "pollinations" and not profile.api_key.strip():
        _set_pollinations_cooldown(seconds)
        return
    fp = profile.fingerprint()
    with _POOL_LOCK:
        _POOL_COOLDOWNS[fp] = max(_POOL_COOLDOWNS.get(fp, 0.0), time.monotonic() + max(0.0, seconds))


def _next_pool_cursor(pool_len: int) -> int:
    global _POOL_RR_COUNTER
    with _POOL_LOCK:
        idx = _POOL_RR_COUNTER % max(1, pool_len)
        _POOL_RR_COUNTER += 1
        return idx


def _set_pollinations_cooldown(seconds: float) -> None:
    global _POLLINATIONS_NEXT_READY_AT
    with _POLLINATIONS_LOCK:
        _POLLINATIONS_NEXT_READY_AT = max(_POLLINATIONS_NEXT_READY_AT, time.monotonic() + max(0.0, seconds))


def _get_pollinations_wait() -> float:
    with _POLLINATIONS_LOCK:
        return max(0.0, _POLLINATIONS_NEXT_READY_AT - time.monotonic())


def _repair_json_object(fragment: str) -> dict[str, Any] | None:
    """Recover a JSON object when small models drop a closing quote/brace or truncate trailing entries."""
    s = fragment.strip()
    if not s.startswith("{"):
        return None

    def _try_load(cand: str) -> dict[str, Any] | None:
        cleaned = re.sub(r",(\s*[}\]])", r"\1", cand.strip())
        try:
            obj = json.loads(cleaned)
            if isinstance(obj, dict) and obj:
                return obj
        except json.JSONDecodeError:
            pass
        return None

    # Pass 1: Walk string/container state to detect missing EOF string/brace closure or truncation point
    stack: list[str] = []
    in_str = False
    escape = False
    str_start = -1
    last_top_kv_end = -1

    for i, ch in enumerate(s):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue

        if ch == '"':
            in_str = True
            str_start = i
        elif ch == "{":
            stack.append("{")
        elif ch == "[":
            stack.append("[")
        elif ch == "}" and stack and stack[-1] == "{":
            stack.pop()
            if not stack:
                # Reached end of balanced top-level object
                res = _try_load(s[: i + 1])
                if res is not None:
                    return res
                break
            elif len(stack) == 1:
                last_top_kv_end = i + 1
        elif ch == "]" and stack and stack[-1] == "[":
            stack.pop()
            if len(stack) == 1:
                last_top_kv_end = i + 1
        elif ch == "," and len(stack) == 1:
            last_top_kv_end = i

    closer = "".join("}" if c == "{" else "]" for c in reversed(stack))

    # Case A: Unclosed string reached EOF (e.g., `{"f0": "4", ..., "f9": "2}` or `"f9": "2`)
    if in_str and str_start >= 0:
        tail = s[str_start + 1 :]
        m_brace = re.match(r'^([^\r\n{}[\]"]*?)(\s*[}\]]+\s*)$', tail)
        if m_brace:
            insert_at = str_start + 1 + len(m_brace.group(1))
            res = _try_load(s[:insert_at] + '"' + s[insert_at:])
            if res is not None:
                return res
        # Close trailing backslash escape if cut mid-escape, then close string + open containers
        base = s[:-1] if escape else s
        res = _try_load(base + '"' + closer)
        if res is not None:
            return res

    # Case B: Missing closing quote before comma + next quoted key (e.g., `"f5": "2, "f6": "3"`)
    fixed_mid = re.sub(
        r'(:\s*"[^"\r\n\\,{}[\]]*?)(\s*,\s*"[A-Za-z0-9_.-]+"\s*:)',
        r'\1"\2',
        s,
    )
    fixed_end = re.sub(r'(:\s*"[^"\r\n\\{}[\]]*?)(\s*[}\]]\s*)$', r'\1"\2', fixed_mid)
    for cand in (fixed_end, fixed_mid):
        res = _try_load(cand)
        if res is not None:
            return res
        if closer:
            res = _try_load(cand + closer)
            if res is not None:
                return res

    # Case C: Balanced container missing outer closing brace/bracket or trailing comma (`{"f0": "4", `)
    if stack:
        res = _try_load(re.sub(r",\s*$", "", s) + closer)
        if res is not None:
            return res

    # Case D: Truncated mid-key or mid-value — keep all complete top-level key-value pairs before cut
    if last_top_kv_end > 0:
        res = _try_load(s[:last_top_kv_end].rstrip().rstrip(",") + "}")
        if res is not None:
            return res

    return None


def extract_json_payload(raw_text: Any) -> Any:
    """Extract JSON object/array from LLM text, recovering complete objects from truncated arrays or objects."""
    if isinstance(raw_text, (dict, list)):
        return raw_text
    if not isinstance(raw_text, str):
        raise AIProviderError("AI response is not text or JSON.")

    text = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch in "{[":
            try:
                parsed, _ = decoder.raw_decode(text, idx)
                if isinstance(parsed, (dict, list)):
                    return parsed
            except json.JSONDecodeError:
                if ch == "[":
                    recovered: list[dict[str, Any]] = []
                    pos = idx + 1
                    while pos < len(text):
                        obj_start = text.find("{", pos)
                        if obj_start < 0:
                            break
                        try:
                            obj, end_pos = decoder.raw_decode(text, obj_start)
                            if isinstance(obj, dict):
                                recovered.append(obj)
                            pos = end_pos
                        except json.JSONDecodeError:
                            break
                    if recovered:
                        return recovered
                if ch == "{":
                    repaired = _repair_json_object(text[idx:])
                    if repaired is not None:
                        return repaired
                    break
    raise AIProviderError(f"Could not parse JSON from AI output: {text[:240]}")


_SHORT_TYPES: dict[int, str] = {
    RawItemType.SHORT_ANSWER: "short",
    RawItemType.PARAGRAPH: "para",
    RawItemType.MULTIPLE_CHOICE: "mc",
    RawItemType.DROPDOWN: "drop",
    RawItemType.CHECKBOXES: "chk",
    RawItemType.LINEAR_SCALE: "scale",
    RawItemType.GRID: "grid",
    RawItemType.DATE: "date",
    RawItemType.TIME: "time",
    RawItemType.RATING: "rate",
}


def _compact_fields_payload(
    schema: FormSchema,
    fields_subset: list[FormField],
    dedupe_options: bool = True,
) -> tuple[dict[str, list[str]], list[dict[str, Any]], dict[str, str]]:
    """
    Build a token-efficient schema representation using short aliases (`f0`, `f1`, ...),
    optionally deduplicating repeated option sets (`S1`, `S2`, ...) for larger models.
    """
    option_counts: dict[tuple[str, ...], int] = {}
    if dedupe_options:
        for f in fields_subset:
            if f.options:
                labels = tuple(o.label for o in f.options if not o.is_other)
                if labels:
                    option_counts[labels] = option_counts.get(labels, 0) + 1

    option_sets: dict[str, list[str]] = {}
    tuple_to_set_id: dict[tuple[str, ...], str] = {}
    set_idx = 1
    for labels_tuple, freq in option_counts.items():
        if freq >= 2:
            sid = f"S{set_idx}"
            set_idx += 1
            option_sets[sid] = list(labels_tuple)
            tuple_to_set_id[labels_tuple] = sid

    alias_to_key: dict[str, str] = {}
    compact_fields: list[dict[str, Any]] = []

    for idx, f in enumerate(fields_subset):
        alias = f"f{idx}"
        alias_to_key[alias] = f.key
        short_t = "email" if f.key == "emailAddress" else _SHORT_TYPES.get(f.raw_type, "text")
        if f.raw_type == RawItemType.GRID:
            short_t = "grid_chk" if f.is_checkbox_grid else "grid_mc"
        elif f.raw_type == RawItemType.TIME and f.is_duration:
            short_t = "dur"

        if f.row_label:
            raw_t = (f.title or "").strip()
            sec_t = (f.section_title or "").strip()
            if not raw_t or raw_t == sec_t or raw_t.lower().startswith("untitled"):
                q_text = f.row_label
            elif len(raw_t) > 48:
                q_text = f"{raw_t[:36].rstrip()} — {f.row_label}"
            else:
                q_text = f.display_title
        else:
            q_text = f.display_title
        spec: dict[str, Any] = {
            "k": alias,
            "q": q_text[:160],
            "t": short_t,
        }
        if f.required:
            spec["req"] = 1

        if f.options:
            labels = [o.label for o in f.options if not o.is_other]
            t_labels = tuple(labels)
            if t_labels in tuple_to_set_id:
                spec["os"] = tuple_to_set_id[t_labels]
            else:
                spec["opts"] = labels
            if f.has_other:
                spec["other"] = 1

            # Hint to avoid dead-end early-exit consent/branch options when completing the full survey
            early_exit = [o.label for o in f.options if o.next_page_index == -1]
            continuing = [o.label for o in f.options if o.next_page_index is not None and o.next_page_index >= 0]
            if early_exit and continuing:
                spec["note"] = f"Pick '{continuing[0]}' to proceed through the survey."

        if f.raw_type in (RawItemType.LINEAR_SCALE, RawItemType.RATING):
            if f.scale_low_label or f.scale_high_label:
                spec["scale"] = [f.scale_low_label or "", f.scale_high_label or ""]

        if f.raw_type == RawItemType.DATE:
            spec["fmt"] = (
                "YYYY-MM-DD HH:MM"
                if (f.include_year and f.include_time)
                else "YYYY-MM-DD"
                if f.include_year
                else "MM-DD"
            )
        elif f.raw_type == RawItemType.TIME:
            spec["fmt"] = "H:MM:SS" if f.is_duration else "HH:MM"

        if f.validation and f.validation.description and f.validation.description != "Text validation":
            spec["val"] = f.validation.description[:100]

        compact_fields.append(spec)

    return option_sets, compact_fields, alias_to_key


_FIRST_NAMES: tuple[str, ...] = (
    "Adrian", "Althea", "Angelo", "Bea", "Bianca", "Caleb", "Camille", "Cedric",
    "Clarisse", "Danica", "Daryl", "Denise", "Diana", "Elaine", "Enzo", "Erica",
    "Ethan", "Faith", "Francis", "Gabriel", "Giselle", "Hannah", "Hector", "Ivan",
    "Jasmine", "Jericho", "Joshua", "Jude", "Katrina", "Kenji", "Kristine", "Lawrence",
    "Lorraine", "Marco", "Megan", "Miguel", "Nadine", "Nathan", "Nicole", "Noel",
    "Olivia", "Paolo", "Patricia", "Patrick", "Queenie", "Rachel", "Rafael", "Renz",
    "Shaira", "Sofia", "Tessa", "Tristan", "Vanessa",
)

_LAST_NAMES: tuple[str, ...] = (
    "Abad", "Agustin", "Alvarez", "Aquino", "Barrios", "Bautista", "Briones", "Castillo",
    "Castro", "Cordero", "Corpuz", "David", "Dizon", "Domingo", "Enriquez", "Espinoza",
    "Estrella", "Fajardo", "Fernandez", "Ferrer", "Flores", "Galvez", "Gomez", "Gonzales",
    "Guevara", "Hernandez", "Hidalgo", "Ibarra", "Ignacio", "Ilagan", "Jacinto", "Javier",
    "Jimenez", "Labrador", "Lacson", "Lim", "Lopez", "Lozano", "Magno", "Manalo",
    "Mendoza", "Miranda", "Morales", "Navarro", "Nolasco", "Ocampo", "Ortega", "Padilla",
    "Panganiban", "Pascual", "Peralta", "Quinto", "Quizon", "Ramos", "Rivera", "Robles",
    "Salazar", "Sarmiento", "Soriano",
)

_CLICHE_IDENTITY_TOKENS: frozenset[str] = frozenset(
    {
        "mika", "juan", "alex", "sam", "pedro", "santos", "reyes", "cruz",
        "dela", "delacruz", "garcia", "doe", "smith", "user", "student",
        "respondent", "sample", "test", "admin", "demo", "example",
    }
)
_CLICHE_FULL_NAMES: frozenset[str] = frozenset({"maria santos", "john doe", "jane doe"})

_ROSTER_LEN = max(1, len(ROSTER_IDENTITIES))
_ROSTER_STRIDE = next((s for s in (17, 19, 23, 29, 31, 37) if math.gcd(s, _ROSTER_LEN) == 1), 1)
_IDENTITY_LOCK = threading.Lock()
_IDENTITY_SALT = random.SystemRandom().randint(0, _ROSTER_LEN - 1)
_IDENTITY_SEQ = 0
_RECENT_FIRSTS: deque[str] = deque(maxlen=45)
_RECENT_LASTS: deque[str] = deque(maxlen=45)
_RECENT_FULL_NAMES: deque[str] = deque(maxlen=1000)
_RECENT_EMAILS: deque[str] = deque(maxlen=1000)


def _reset_identity_history() -> None:
    """Clear tracked recent identities (used by isolated unit tests)."""
    global _IDENTITY_SEQ
    with _IDENTITY_LOCK:
        _RECENT_FIRSTS.clear()
        _RECENT_LASTS.clear()
        _RECENT_FULL_NAMES.clear()
        _RECENT_EMAILS.clear()
        _IDENTITY_SEQ = 0


def _is_email_field(f: FormField) -> bool:
    if f.key in ("emailAddress", "email"):
        return True
    if f.validation is not None and f.validation.rule_type == 2 and f.validation.subtype in (1, 102):
        return True
    return "email" in f.title.lower() and not f.options


def _is_name_field(f: FormField) -> bool:
    if f.options or _is_email_field(f):
        return False
    if f.key == "name":
        return True
    tl = f.title.lower()
    if any(
        skip in tl
        for skip in (
            "username",
            "filename",
            "hostname",
            "company",
            "organization",
            "school",
            "course",
            "program",
            "department",
            "dept",
            "college",
            "faculty",
            "institute",
        )
    ):
        return False
    return bool(re.search(r"\b(?:full\s*name|your\s*name|respondent\s*name|student\s*name|name)\b", tl))


def _ascii_slug(raw: str) -> str:
    norm = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z]", "", norm.lower())


def _format_gmail_handle(first: str, last: str, seq: int, suffix_num: int | None = None) -> str:
    fn = _ascii_slug(first) or "member"
    ln = _ascii_slug(last) or "user"
    tag = str(suffix_num if suffix_num is not None else (11 + ((seq * 13 + 5) % 88)))
    mode = seq % 5
    if mode == 0 and suffix_num is None:
        local = f"{fn}.{ln}"
    elif mode == 1:
        local = f"{fn}.{ln}{tag}"
    elif mode == 2:
        local = f"{fn}{ln}{tag}"
    elif mode == 3:
        local = f"{fn[0]}{ln}{tag}"
    else:
        local = f"{fn}_{ln}{tag if suffix_num is not None else ''}"
    return f"{local}@gmail.com"


def _preview_identity_hint(run_index: int, salt: int = 0) -> tuple[str, str, str]:
    """Return a salted distinct (first, last, gmail) suggestion from the roster without mutating state."""
    idx = max(0, run_index - 1) + abs(salt)
    first, last = ROSTER_IDENTITIES[(idx * _ROSTER_STRIDE) % _ROSTER_LEN]
    return first, last, _format_gmail_handle(first, last, idx + 1)


def _allocate_unique_identity() -> tuple[str, str, str]:
    """Allocate a fresh non-similar (first, last, gmail) from the roster avoiding recent reuse."""
    global _IDENTITY_SEQ
    with _IDENTITY_LOCK:
        recent_f = set(_RECENT_FIRSTS)
        recent_l = set(_RECENT_LASTS)
        recent_full = set(_RECENT_FULL_NAMES)
        recent_em = set(_RECENT_EMAILS)

        chosen_pair: tuple[str, str, int] | None = None
        for step in range(_ROSTER_LEN):
            idx = _IDENTITY_SEQ + step
            first, last = ROSTER_IDENTITIES[(idx * _ROSTER_STRIDE + _IDENTITY_SALT) % _ROSTER_LEN]
            fn_tok = (_name_tokens(first) or [first.lower()])[0]
            ln_low = last.lower()
            full_low = f"{first.lower()} {ln_low}"
            if fn_tok not in recent_f and ln_low not in recent_l and full_low not in recent_full:
                chosen_pair = (first, last, idx)
                _IDENTITY_SEQ = idx + 1
                break

        if chosen_pair is None:
            for step in range(_ROSTER_LEN):
                idx = _IDENTITY_SEQ + step
                first, last = ROSTER_IDENTITIES[(idx * _ROSTER_STRIDE + _IDENTITY_SALT) % _ROSTER_LEN]
                full_low = f"{first.lower()} {last.lower()}"
                if full_low not in recent_full:
                    chosen_pair = (first, last, idx)
                    _IDENTITY_SEQ = idx + 1
                    break

        if chosen_pair is None:
            idx = _IDENTITY_SEQ
            _IDENTITY_SEQ += 1
            first, last = ROSTER_IDENTITIES[(idx * _ROSTER_STRIDE + _IDENTITY_SALT) % _ROSTER_LEN]
            chosen_pair = (first, last, idx)

        first, last, seq = chosen_pair
        email = _format_gmail_handle(first, last, seq)
        bump = 101 + (seq % 800)
        while email.lower() in recent_em:
            email = _format_gmail_handle(first, last, seq, suffix_num=bump)
            bump += 1

        fn_tok = (_name_tokens(first) or [first.lower()])[0]
        _RECENT_FIRSTS.append(fn_tok)
        _RECENT_LASTS.append(last.lower())
        _RECENT_FULL_NAMES.append(f"{first.lower()} {last.lower()}")
        _RECENT_EMAILS.append(email.lower())
        return first, last, email


def _name_tokens(raw: str) -> list[str]:
    norm = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    return re.findall(r"[a-z]{2,}", norm.lower())


def _is_similar_or_cliche_identity(tokens: list[str], full_norm: str, email_low: str = "") -> bool:
    if not tokens or full_norm in _CLICHE_FULL_NAMES or any(t in _CLICHE_IDENTITY_TOKENS for t in tokens):
        return True
    with _IDENTITY_LOCK:
        if full_norm and full_norm in _RECENT_FULL_NAMES:
            return True
        if email_low and email_low in _RECENT_EMAILS:
            return True
        if tokens[0] in _RECENT_FIRSTS or tokens[0] in _RECENT_LASTS:
            return True
        if len(tokens) > 1 and (tokens[-1] in _RECENT_LASTS or tokens[-1] in _RECENT_FIRSTS):
            return True
    return False


def _record_identity_tokens(tokens: list[str], full_norm: str, email_low: str = "") -> None:
    with _IDENTITY_LOCK:
        if tokens:
            _RECENT_FIRSTS.append(tokens[0])
            if len(tokens) > 1:
                _RECENT_LASTS.append(tokens[-1])
        if full_norm:
            _RECENT_FULL_NAMES.append(full_norm)
        if email_low:
            _RECENT_EMAILS.append(email_low)


_NEMSU_PROGRAM_TO_DEPARTMENT: dict[str, str] = {
    "BSCS": "DCS",
    "BSIT": "DCS",
    "BSCpE": "DCS",
    "BIndTech": "DIT",
    "BSTM": "DBM",
    "BSHM": "DBM",
    "BSBA": "DBM",
    "BTLEd": "DGTT",
    "BTVTEd": "DGTT",
    "BSCrim": "CCJE",
}

_NEMSU_DEPARTMENT_PHRASES: tuple[tuple[str, str], ...] = (
    ("computer studies", "DCS"),
    ("business management", "DBM"),
    ("business administration", "DBM"),
    ("hospitality", "DBM"),
    ("tourism", "DBM"),
    ("criminal justice", "CCJE"),
    ("criminology", "CCJE"),
    ("general teacher", "DGTT"),
    ("teacher training", "DGTT"),
    ("teacher education", "DGTT"),
    ("industrial technology", "DIT"),
)

_ACADEMIC_PLACEHOLDERS: frozenset[str] = frozenset(
    {"", "n/a", "na", "none", "null", "unknown", "realistic value", "sample", "placeholder", "-"}
)


def _normalize_nemsu_department(raw: str) -> str:
    low = raw.strip().lower()
    for code in NEMSU_CANTILAN_DEPARTMENTS:
        if low == code.lower() or f"({code.lower()})" in low:
            return code
    for phrase, code in _NEMSU_DEPARTMENT_PHRASES:
        if phrase in low:
            return code
    return raw.strip()


def _pick_coherent_nemsu_academic_pair(seed: int) -> tuple[str, str]:
    prog = NEMSU_CANTILAN_PROGRAMS[abs(seed) % len(NEMSU_CANTILAN_PROGRAMS)]
    dept = _NEMSU_PROGRAM_TO_DEPARTMENT.get(prog, NEMSU_CANTILAN_DEPARTMENTS[0])
    return prog, dept


def _is_pinned_value(val: Any) -> bool:
    return val not in (None, "") and not (isinstance(val, list) and len(val) == 0)


def _effective_overrides_per_run(
    overrides: dict[str, Any] | None,
    overrides_list: list[dict[str, Any]] | None,
    count: int,
) -> list[dict[str, Any]]:
    base = dict(overrides or {})
    if not overrides_list:
        return [dict(base) for _ in range(max(0, count))]
    out: list[dict[str, Any]] = []
    for i in range(max(0, count)):
        merged = dict(base)
        if i < len(overrides_list) and isinstance(overrides_list[i], dict):
            for k, v in overrides_list[i].items():
                if _is_pinned_value(v):
                    merged[k] = v
        out.append(merged)
    return out


def _always_pinned_keys(
    schema: FormSchema,
    overrides: dict[str, Any] | None,
    overrides_list: list[dict[str, Any]] | None,
    count: int,
) -> set[str]:
    if not overrides_list:
        return {k for k, v in (overrides or {}).items() if _is_pinned_value(v)}
    per_run = _effective_overrides_per_run(overrides, overrides_list, count)
    if not per_run:
        return set()
    always: set[str] = set()
    for f in schema.fields:
        if all(_is_pinned_value(r.get(f.key) if f.key in r else r.get(f.entry_id)) for r in per_run):
            always.add(f.key)
            always.add(f.entry_id)
    return always


def _format_pinned_overrides_context(
    schema: FormSchema,
    overrides: dict[str, Any] | None,
    overrides_list: list[dict[str, Any]] | None,
    start_run_index: int,
    count: int,
) -> str:
    title_by_key: dict[str, str] = {}
    for f in schema.fields:
        label = (f.display_title or f.key).strip()[:60]
        title_by_key[f.key] = label
        title_by_key[f.entry_id] = label

    if overrides_list:
        per_run = _effective_overrides_per_run(overrides, overrides_list, count)
        run_parts: list[str] = []
        for idx, row_ovr in enumerate(per_run):
            items = [
                f"{title_by_key.get(k, k)}={json.dumps(v, ensure_ascii=False)}"
                for k, v in row_ovr.items()
                if _is_pinned_value(v)
            ]
            if items:
                run_parts.append(f"#{start_run_index + idx}: " + ", ".join(items))
        if run_parts:
            return (
                "Pinned Per-Run Context (align open-ended/related answers with each respondent's pinned values): "
                + "; ".join(run_parts)
            )
        return ""

    base_items = [
        f"{title_by_key.get(k, k)} ({k})={json.dumps(v, ensure_ascii=False)}"
        for k, v in (overrides or {}).items()
        if _is_pinned_value(v)
    ]
    if base_items:
        return (
            "Pinned Overrides (align open-ended/related answers with these fixed values): "
            + ", ".join(base_items)
        )
    return ""


def _apply_nemsu_academic_fallbacks(
    schema: FormSchema,
    rows: list[dict[str, Any]],
    overrides: dict[str, Any] | None = None,
    start_run_index: int = 1,
    overrides_list: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Fill missing/placeholder free-text department or program/course fields (no options list) with NEMSU-Cantilan defaults."""
    prog_fields = [f for f in schema.fields if is_program_field(f)]
    dept_fields = [f for f in schema.fields if is_department_field(f)]
    if not prog_fields and not dept_fields:
        return rows

    per_run = _effective_overrides_per_run(overrides, overrides_list, len(rows))
    for offset, row in enumerate(rows):
        row_ovr = per_run[offset] if offset < len(per_run) else {}
        row_pinned = {k for k, v in row_ovr.items() if _is_pinned_value(v)}
        prog_default, dept_default = _pick_coherent_nemsu_academic_pair(start_run_index - 1 + offset)
        chosen_prog: str | None = None

        for pf in prog_fields:
            if pf.key in row_pinned or pf.entry_id in row_pinned:
                chosen_prog = str(row_ovr.get(pf.key) or row_ovr.get(pf.entry_id) or "").strip() or chosen_prog
                continue
            raw_val = str(row.get(pf.key) or "").strip()
            if raw_val.lower() in _ACADEMIC_PLACEHOLDERS:
                row[pf.key] = prog_default
                chosen_prog = prog_default
            else:
                chosen_prog = raw_val

        paired_dept = _NEMSU_PROGRAM_TO_DEPARTMENT.get(chosen_prog or "", dept_default)
        for df in dept_fields:
            if df.key in row_pinned or df.entry_id in row_pinned:
                continue
            raw_val = str(row.get(df.key) or "").strip()
            if raw_val.lower() in _ACADEMIC_PLACEHOLDERS:
                row[df.key] = paired_dept
            else:
                row[df.key] = _normalize_nemsu_department(raw_val)

    return rows


def _enforce_gmail_and_unique_identities(
    schema: FormSchema,
    rows: list[dict[str, Any]],
    overrides: dict[str, Any] | None = None,
    overrides_list: list[dict[str, Any]] | None = None,
    identity_source: str = "roster",
) -> list[dict[str, Any]]:
    """Ensure every generated/unpinned email uses @gmail.com and enforce roster uniqueness when identity_source='roster'."""
    name_fields = [f for f in schema.fields if _is_name_field(f)]
    email_fields = [f for f in schema.fields if _is_email_field(f)]
    if not name_fields and not email_fields:
        return rows

    use_ai_identities = (identity_source or "roster").strip().lower() == "ai"
    per_run = _effective_overrides_per_run(overrides, overrides_list, len(rows))
    for offset, row in enumerate(rows):
        row_ovr = per_run[offset] if offset < len(per_run) else {}
        row_pinned = {k for k, v in row_ovr.items() if _is_pinned_value(v)}
        allocated: tuple[str, str, str] | None = None

        for nf in name_fields:
            if nf.key in row_pinned or nf.entry_id in row_pinned:
                continue
            raw_name = str(row.get(nf.key) or "").strip()
            if not raw_name and not nf.required:
                continue
            if use_ai_identities and raw_name:
                continue
            tokens = _name_tokens(raw_name)
            full_norm = " ".join(tokens)
            if _is_similar_or_cliche_identity(tokens, full_norm):
                allocated = allocated or _allocate_unique_identity()
                row[nf.key] = f"{allocated[0]} {allocated[1]}"
            else:
                _record_identity_tokens(tokens, full_norm)

        for ef in email_fields:
            if ef.key in row_pinned or ef.entry_id in row_pinned:
                continue
            if allocated is not None:
                row[ef.key] = allocated[2]
                continue

            raw_email = str(row.get(ef.key) or "").strip()
            local_part, at_sign, domain = raw_email.partition("@")
            local_tokens = _name_tokens(local_part) if at_sign else []
            local_slug = re.sub(r"[^a-z0-9._-]", "", local_part.lower()).strip("._-")
            cand_gmail = f"{local_slug}@gmail.com" if (at_sign and local_slug) else ""
            full_norm = " ".join(local_tokens)

            if use_ai_identities and cand_gmail:
                row[ef.key] = cand_gmail
                continue

            if not cand_gmail or not local_tokens or _is_similar_or_cliche_identity(local_tokens, full_norm, cand_gmail.lower()):
                allocated = _allocate_unique_identity()
                row[ef.key] = allocated[2]
            else:
                # Valid, unique, non-similar identity -> enforce @gmail.com domain cleanly
                if domain.lower() != "gmail.com":
                    with _IDENTITY_LOCK:
                        taken = set(_RECENT_EMAILS)
                    if cand_gmail.lower() in taken:
                        allocated = _allocate_unique_identity()
                        row[ef.key] = allocated[2]
                        continue
                row[ef.key] = cand_gmail
                _record_identity_tokens(local_tokens, full_norm, cand_gmail.lower())

    return rows


def build_generation_prompts(
    schema: FormSchema,
    user_input: str,
    count: int,
    diversity: str = "varied",
    overrides: dict[str, Any] | None = None,
    start_run_index: int = 1,
    fields_subset: list[FormField] | None = None,
    dedupe_options: bool = True,
    overrides_list: list[dict[str, Any]] | None = None,
    identity_source: str = "roster",
) -> tuple[str, str, dict[str, str]]:
    """Build compact system/user prompts and return (system_msg, user_msg, alias_to_key)."""
    overrides = overrides or {}
    always_pinned = _always_pinned_keys(schema, overrides, overrides_list, count)
    target_fields = [
        f
        for f in (fields_subset if fields_subset is not None else schema.fields)
        if f.key not in always_pinned and f.entry_id not in always_pinned
    ]

    option_sets, compact_fields, alias_to_key = _compact_fields_payload(
        schema, target_fields, dedupe_options=dedupe_options
    )

    system_msg = (
        "Generate realistic Google Form answer JSON matching the user's persona/instructions. "
        "Keep answers internally coherent across questions. "
        "Output ONLY valid raw JSON (never Python/JS code or markdown)."
    )

    sample_salt = _IDENTITY_SALT + random.randint(0, 97)
    sample_first, sample_last, sample_gmail = _preview_identity_hint(start_run_index, salt=sample_salt)
    sample_prog, sample_dept = _pick_coherent_nemsu_academic_pair(start_run_index - 1 + sample_salt)
    sample_obj = {}
    for idx, spec in enumerate(compact_fields[:4]):
        fld = target_fields[idx]
        q_low = spec["q"].lower()
        if spec.get("t") in ("chk", "grid_chk"):
            opts = option_sets.get(spec.get("os", ""), spec.get("opts", ["Option 1"]))
            sample_obj[spec["k"]] = [opts[0]] if opts else ["Option 1"]
        elif spec.get("os"):
            sample_obj[spec["k"]] = option_sets[spec["os"]][0]
        elif spec.get("opts"):
            sample_obj[spec["k"]] = spec["opts"][0]
        elif "email" in q_low:
            sample_obj[spec["k"]] = sample_gmail
        elif "age" in q_low:
            sample_obj[spec["k"]] = "20"
        elif is_program_field(fld):
            sample_obj[spec["k"]] = sample_prog
        elif is_department_field(fld):
            sample_obj[spec["k"]] = sample_dept
        elif _is_name_field(fld) and not spec.get("req"):
            sample_obj[spec["k"]] = ""
        elif _is_name_field(fld):
            sample_obj[spec["k"]] = f"{sample_first} {sample_last}"
        else:
            sample_obj[spec["k"]] = "Realistic value"

    if count == 1:
        shape_rule = (
            f"Return ONE JSON object mapping every key 'k' ({compact_fields[0]['k']}..{compact_fields[-1]['k']}) to its answer.\n"
            f"Format: {json.dumps(sample_obj, ensure_ascii=False)}"
        )
    else:
        shape_rule = (
            f"Return a JSON array of exactly {count} distinct objects (runs #{start_run_index}..#{start_run_index + count - 1}), "
            f"each mapping every key 'k' ({compact_fields[0]['k']}..{compact_fields[-1]['k']}) to its answer.\n"
            f"Format: [{json.dumps(sample_obj, ensure_ascii=False)}, ...]"
        )

    diversity_line = (
        "Make each profile distinct and natural while following the prompt."
        if (diversity == "varied" and count > 1)
        else "Keep answers closely aligned with the prompt."
    )

    has_identity_fields = any(_is_email_field(f) or _is_name_field(f) for f in target_fields)
    identity_hints = ""
    if has_identity_fields and (identity_source or "roster").strip().lower() != "ai":
        hints = [
            f"#{start_run_index + i}: {fn} {ln} <{em}>"
            for i in range(count)
            for (fn, ln, em) in [_preview_identity_hint(start_run_index + i, salt=sample_salt)]
        ]
        identity_hints = "Suggested distinct identities (use @gmail.com, avoid repeating first or last names): " + "; ".join(hints)

    has_freetext_prog = any(is_program_field(f) for f in target_fields)
    has_freetext_dept = any(is_department_field(f) for f in target_fields)
    academic_hint = ""
    if has_freetext_prog or has_freetext_dept:
        academic_parts: list[str] = []
        if has_freetext_prog:
            academic_parts.append("Programs: " + ", ".join(NEMSU_CANTILAN_PROGRAMS))
        if has_freetext_dept:
            academic_parts.append("Departments: " + ", ".join(NEMSU_CANTILAN_DEPARTMENTS))
        academic_hint = (
            "Fallback NEMSU-Cantilan defaults for free-text program/department fields with no options list "
            "(vary naturally across respondents unless User Input requests a specific one): "
            + " | ".join(academic_parts)
        )

    desc_snippet = (schema.description or "")[:360]
    parts = [
        f"Title: {schema.title[:180]}",
        f"Summary: {desc_snippet}" if desc_snippet else "",
        f"User Input: {user_input.strip() or 'Generate realistic balanced responses.'}",
        identity_hints,
        academic_hint,
        _format_pinned_overrides_context(schema, overrides, overrides_list, start_run_index, count),
        f"Shared Option Sets: {json.dumps(option_sets, ensure_ascii=False)}" if option_sets else "",
        f"Fields: {json.dumps(compact_fields, ensure_ascii=False)}",
        (
            "Rules: Pick exact strings from 'opts' or referenced Shared Option Set 'os'. "
            "For numbered scale/Likert options (like '4 - Always'), you may output just the leading number ('4') to save tokens. "
            "For 'chk'/'grid_chk' return an array of strings. Respect 'req' and 'val'. "
            "For required short-text fields (e.g. age, program/course, department), give realistic domain-fit values (never 'N/A' or blank). "
            "For ALL email fields, ALWAYS output a realistic '@gmail.com' address (never '@example.com'). "
            "Give each respondent a unique full name with different first AND last names from other respondents (never repeat Maria, Mika, Santos, Juan, Dela Cruz, Alex, or Sam). "
            "For free-text course/program fields without an options list, use abbreviated codes (e.g., BSCS, BSIT, BSCpE, BIndTech, BSTM, BSHM, BTLEd, BTVTEd, BSBA, BSCrim). "
            "For free-text department fields without an options list, use exact codes: DCS, DBM, CCJE, DGTT, or DIT. "
            "If the form asks not to enter a real name or a name field is optional, leave it blank ''. "
            + diversity_line
        ),
        shape_rule,
    ]
    user_msg = "\n".join(p for p in parts if p)
    return system_msg, user_msg, alias_to_key


def _normalize_batch_response(
    parsed: Any,
    expected_count: int,
    fields: list[FormField],
    alias_to_key: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Coerce parsed JSON into list[dict[str, Any]] keyed by canonical `entry.<id>` / `emailAddress`."""
    alias_to_key = alias_to_key or {}
    if isinstance(parsed, dict):
        for wrapper_key in ("responses", "answers", "profiles", "items", "data"):
            if isinstance(parsed.get(wrapper_key), list):
                parsed = parsed[wrapper_key]
                break

    if isinstance(parsed, dict):
        items = [parsed]
    elif isinstance(parsed, list):
        items = [x for x in parsed if isinstance(x, dict)]
    else:
        raise AIProviderError("AI JSON payload is neither an object nor an array of objects.")

    if not items:
        raise AIProviderError("AI returned an empty JSON response.")

    bare_to_key = {f.entry_id: f.key for f in fields}
    title_to_key = {f.display_title.lower(): f.key for f in fields}
    normalized_items: list[dict[str, Any]] = []

    for item in items:
        remapped: dict[str, Any] = {}
        for k, v in item.items():
            ks = str(k).strip()
            if ks in alias_to_key:
                remapped[alias_to_key[ks]] = v
            elif ks in bare_to_key:
                remapped[bare_to_key[ks]] = v
            elif ks.lower() in title_to_key:
                remapped[title_to_key[ks.lower()]] = v
            else:
                remapped[ks] = v
        normalized_items.append(remapped)

    while len(normalized_items) < expected_count:
        normalized_items.append(dict(normalized_items[len(normalized_items) % len(items)]))
    return normalized_items[:expected_count]


_POLLINATIONS_ANON_MAX_BYTES = 3300
_DEVTOOLBOX_SLICE_SIZE = 12


def _call_pollinations(
    system_msg: str,
    user_msg: str,
    model: str,
    api_key: str,
    wait_for_cooldown: bool = True,
    stop_check: Callable[[], bool] | None = None,
) -> tuple[str, str]:
    chosen_model = model or "openai-fast"
    if api_key.strip():
        url = "https://gen.pollinations.ai/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": chosen_model,
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.85,
        }
        try:
            with httpx.Client(timeout=40.0) as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise AIProviderError(f"Pollinations network/timeout error: {exc}", rate_limited=False) from exc
        if resp.status_code in (402, 429):
            raise AIProviderError(
                f"Pollinations API returned HTTP {resp.status_code}: {resp.text[:200]}",
                rate_limited=True,
            )
        if resp.status_code >= 400:
            raise AIProviderError(f"Pollinations HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        return data["choices"][0]["message"]["content"], chosen_model

    approx_bytes = len(system_msg.encode("utf-8")) + len(user_msg.encode("utf-8"))
    if approx_bytes > _POLLINATIONS_ANON_MAX_BYTES:
        raise AIProviderError(
            f"Pollinations anonymous prompt exceeded payload size limit (~{approx_bytes}B > {_POLLINATIONS_ANON_MAX_BYTES}B).",
            rate_limited=False,
        )

    wait_s = _get_pollinations_wait()
    if wait_s > 0:
        if not wait_for_cooldown or (os.environ.get("VERCEL") and wait_s > 4.0):
            raise AIProviderError(
                f"Pollinations free IP cooldown active ({wait_s:.0f}s remaining).",
                retry_after=wait_s,
                rate_limited=True,
            )
        deadline = time.monotonic() + wait_s + 0.5
        while time.monotonic() < deadline:
            if stop_check and stop_check():
                raise AIProviderError("Cancelled while waiting for Pollinations cooldown.")
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))

    payload = {
        "model": chosen_model if chosen_model != "auto" else "openai-fast",
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ],
        "seed": random.randint(1, 999_999),
    }
    try:
        with httpx.Client(timeout=35.0) as client:
            resp = client.post("https://text.pollinations.ai/", json=payload)
    except httpx.HTTPError as exc:
        raise AIProviderError(f"Pollinations network/timeout error: {exc}", rate_limited=False) from exc
    if resp.status_code == 413:
        raise AIProviderError(
            "Pollinations anonymous prompt exceeded payload size limit (413).",
            rate_limited=False,
        )
    if resp.status_code in (402, 429):
        retry_after = 45.0
        try:
            err = resp.json().get("error", {})
            msg = str(err.get("message", resp.text))
            m = re.search(r"(\d+)\s*s", msg)
            if m:
                retry_after = float(m.group(1)) + 1.0
        except Exception:
            msg = resp.text[:200]
        _set_pollinations_cooldown(retry_after)
        raise AIProviderError(
            f"Pollinations free limit reached: {msg[:180]}",
            retry_after=retry_after,
            rate_limited=True,
        )
    if resp.status_code >= 400:
        raise AIProviderError(f"Pollinations HTTP {resp.status_code}: {resp.text[:180]}")
    _set_pollinations_cooldown(46.0)
    return resp.text, payload["model"]


def _call_devtoolbox(system_msg: str, user_msg: str, model: str) -> tuple[Any, str]:
    chosen_model = model or "llama-3.2-3b-instruct"
    combined_prompt = (
        f"{system_msg}\n\n{user_msg}\n\n"
        "CRITICAL: Output ONLY raw JSON ({...} or [...]). Never write Python, JS, or markdown."
    )
    try:
        with httpx.Client(timeout=25.0) as client:
            resp = client.post(
                "https://devtoolbox-api.devtoolbox-api.workers.dev/ai/generate",
                json={"prompt": combined_prompt},
            )
    except httpx.HTTPError as exc:
        raise AIProviderError(f"DevToolbox network/timeout error: {exc}", rate_limited=False) from exc
    if resp.status_code == 429:
        wait_s = _parse_retry_after(resp, resp.text, default_wait=3.0)
        raise AIProviderError("DevToolbox AI rate limit reached.", retry_after=wait_s, rate_limited=True)
    if resp.status_code >= 500:
        raise AIProviderError(f"DevToolbox temporary server error ({resp.status_code}).", retry_after=2.0)
    if resp.status_code >= 400:
        raise AIProviderError(f"DevToolbox HTTP {resp.status_code}: {resp.text[:180]}")
    data = resp.json()
    return data.get("response", ""), str(data.get("model") or chosen_model)


def _parse_retry_after(resp: httpx.Response, body_text: str, default_wait: float = 10.0) -> float:
    """Extract wait duration in seconds from HTTP Retry-After headers or provider error text."""
    ra = resp.headers.get("retry-after") or resp.headers.get("x-ratelimit-reset-tokens")
    if ra:
        ra_s = ra.strip().lower()
        if re.fullmatch(r"\d+(?:\.\d+)?", ra_s):
            return min(65.0, max(1.0, float(ra_s) + 0.5))
        m_dur = re.match(r"^(?:(\d+)m)?(\d+(?:\.\d+)?)(ms|s)$", ra_s)
        if m_dur:
            mins = int(m_dur.group(1) or 0)
            val = float(m_dur.group(2))
            secs = (val / 1000.0) if m_dur.group(3) == "ms" else val
            return min(65.0, max(1.0, mins * 60.0 + secs + 0.5))

    m_body = re.search(
        r"try again in\s+(?:(\d+)m)?(\d+(?:\.\d+)?)\s*(ms|s)",
        body_text,
        re.IGNORECASE,
    )
    if m_body:
        mins = int(m_body.group(1) or 0)
        val = float(m_body.group(2))
        secs = (val / 1000.0) if m_body.group(3).lower() == "ms" else val
        return min(65.0, max(1.0, mins * 60.0 + secs + 0.5))

    return default_wait


def _sleep_cooperative(seconds: float, stop_check: Callable[[], bool] | None = None) -> None:
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if stop_check and stop_check():
            raise AIProviderError("Cancelled while waiting for AI provider rate limit.")
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))


def _resolve_openai_endpoint(base_url: str) -> tuple[str, bool, str]:
    """Resolve base, `/chat/completions`, or `/responses` URL cleanly with query params preserved."""
    raw = base_url.strip()
    split = urlsplit(raw)
    if not split.scheme and not split.netloc:
        raw = "https://" + raw.lstrip("/")
        split = urlsplit(raw)
    path = split.path.rstrip("/")
    host = (split.hostname or "").lower()
    if path.endswith("/responses"):
        return urlunsplit((split.scheme, split.netloc, path, split.query, "")), True, host
    if path.endswith("/chat/completions"):
        return urlunsplit((split.scheme, split.netloc, path, split.query, "")), False, host
    return urlunsplit((split.scheme, split.netloc, f"{path}/chat/completions", split.query, "")), False, host


def _is_azure_host(host: str) -> bool:
    return host.endswith(".azure.com") or host.endswith(".azure-api.net") or host.endswith(".microsoft.com")


def _extract_openai_response_text(
    data: dict[str, Any], is_responses_api: bool, fallback_model: str
) -> tuple[str, str]:
    used_model = str(data.get("model") or fallback_model)
    if not is_responses_api:
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message") or {}
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                return content, used_model
            if isinstance(content, list):
                parts = [str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("text")]
                if parts:
                    return "\n".join(parts), used_model

    top_text = data.get("output_text")
    if isinstance(top_text, str) and top_text.strip():
        return top_text, used_model

    output_items = data.get("output")
    if isinstance(output_items, list):
        texts: list[str] = []
        for item in output_items:
            if not isinstance(item, dict):
                continue
            content_list = item.get("content")
            if isinstance(content_list, list):
                for part in content_list:
                    if isinstance(part, dict) and part.get("type") in ("output_text", "text", None):
                        t = part.get("text")
                        if isinstance(t, str) and t:
                            texts.append(t)
            elif isinstance(item.get("text"), str) and item["text"]:
                texts.append(item["text"])
        if texts:
            return "\n".join(texts), used_model

    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") or {}
        if isinstance(msg.get("content"), str) and msg["content"].strip():
            return msg["content"], used_model

    raise AIProviderError(f"OpenAI-compatible endpoint returned empty/unrecognized JSON: {str(data)[:220]}")


def _call_openai_compatible(
    base_url: str,
    system_msg: str,
    user_msg: str,
    model: str,
    api_key: str,
    extra_headers: dict[str, str] | None = None,
) -> tuple[str, str]:
    endpoint, is_responses_api, host = _resolve_openai_endpoint(base_url)
    base_headers = {"Content-Type": "application/json"}
    if extra_headers:
        base_headers.update(extra_headers)

    key = api_key.strip()
    is_azure = _is_azure_host(host)
    looks_jwt = key.startswith("eyJ") and key.count(".") >= 2
    if key:
        if is_azure and not looks_jwt:
            auth_mode = ("api-key", {"api-key": key})
            alt_auth = {"Authorization": f"Bearer {key}"}
        else:
            auth_mode = ("bearer", {"Authorization": f"Bearer {key}"})
            alt_auth = {"api-key": key} if is_azure else None
    else:
        auth_mode = ("none", {})
        alt_auth = None

    if is_responses_api:
        payload: dict[str, Any] = {
            "model": model,
            "instructions": system_msg,
            "input": user_msg,
        }
    else:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": user_msg},
            ],
        }
    if not re.match(r"^(?:o[1-9]|gpt-5)", model.strip().lower()):
        payload["temperature"] = 0.85

    cur_auth = auth_mode[1]
    switched_auth = False
    stripped_temp = False

    for _ in range(3):
        headers = {**base_headers, **cur_auth}
        try:
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(endpoint, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise AIProviderError(f"Provider network/timeout error: {exc}", retry_after=2.0) from exc

        if resp.status_code == 401 and alt_auth and not switched_auth:
            cur_auth = alt_auth
            switched_auth = True
            continue
        if (
            resp.status_code == 400
            and "temperature" in payload
            and not stripped_temp
            and "temperature" in resp.text.lower()
        ):
            payload.pop("temperature", None)
            stripped_temp = True
            continue
        if resp.status_code in (402, 429):
            wait_s = _parse_retry_after(resp, resp.text, default_wait=12.0)
            raise AIProviderError(
                f"Provider rate-limited/quota ({resp.status_code}): {resp.text[:220]}",
                retry_after=wait_s,
                rate_limited=True,
            )
        if resp.status_code >= 400:
            raise AIProviderError(f"HTTP {resp.status_code}: {resp.text[:240]}")
        data = resp.json()
        return _extract_openai_response_text(data, is_responses_api=is_responses_api, fallback_model=model)

    raise AIProviderError("OpenAI-compatible endpoint failed after auth/parameter fallback.")


def _call_gemini(system_msg: str, user_msg: str, model: str, api_key: str) -> tuple[str, str]:
    if not api_key.strip():
        raise AIProviderError("Google Gemini requires a free AI Studio API key.")
    chosen_model = model or "gemini-2.5-flash"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{chosen_model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system_msg}]},
        "contents": [{"role": "user", "parts": [{"text": user_msg}]}],
        "generationConfig": {
            "temperature": 0.85,
            "responseMimeType": "application/json",
        },
    }
    try:
        with httpx.Client(timeout=45.0) as client:
            resp = client.post(url, params={"key": api_key.strip()}, json=payload)
    except httpx.HTTPError as exc:
        raise AIProviderError(f"Gemini network/timeout error: {exc}", retry_after=2.0) from exc
    if resp.status_code == 429:
        wait_s = _parse_retry_after(resp, resp.text, default_wait=15.0)
        raise AIProviderError(
            f"Gemini free-tier rate limit: {resp.text[:200]}",
            retry_after=wait_s,
            rate_limited=True,
        )
    if resp.status_code >= 400:
        raise AIProviderError(f"Gemini HTTP {resp.status_code}: {resp.text[:240]}")
    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise AIProviderError(f"Gemini returned no candidates: {data}")
    parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts)
    return text, chosen_model


def list_ollama_models(base_url: str = "http://localhost:11434") -> list[str]:
    """Query local Ollama for installed models; returns empty list if Ollama is not running."""
    target = base_url.rstrip("/").replace("://localhost:", "://127.0.0.1:")
    try:
        with httpx.Client(timeout=httpx.Timeout(0.5, connect=0.2)) as client:
            resp = client.get(f"{target}/api/tags")
            if resp.status_code == 200:
                models = resp.json().get("models") or []
                return [str(m.get("name")) for m in models if m.get("name")]
    except Exception:
        return []
    return []


def _call_ollama(system_msg: str, user_msg: str, model: str, base_url: str) -> tuple[str, str]:
    root = (base_url or "http://localhost:11434").rstrip("/")
    chosen_model = model
    if not chosen_model or chosen_model == "auto":
        installed = list_ollama_models(root)
        if not installed:
            raise AIProviderError("Ollama is not running or has no models installed.")
        chosen_model = installed[0]
    payload = {
        "model": chosen_model,
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ],
        "stream": False,
        "format": "json",
    }
    try:
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(f"{root}/api/chat", json=payload)
            if resp.status_code >= 400:
                raise AIProviderError(f"Ollama HTTP {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            return data["message"]["content"], chosen_model
    except httpx.HTTPError as exc:
        raise AIProviderError(f"Cannot reach Ollama at {root}: {exc}") from exc


def heuristic_fallback_answers(schema: FormSchema, count: int, start_index: int = 1) -> list[dict[str, Any]]:
    """Explicit offline fallback used only when the user opts into allow_heuristic_fallback."""
    out: list[dict[str, Any]] = []
    for offset in range(count):
        idx = start_index + offset
        row: dict[str, Any] = {}
        first, last, gmail = _allocate_unique_identity()
        prog_default, dept_default = _pick_coherent_nemsu_academic_pair(idx - 1)
        for f in schema.fields:
            if _is_email_field(f):
                row[f.key] = gmail
                continue
            continuing = [o.label for o in f.options if not o.is_other and o.next_page_index != -1]
            selectable = continuing or [o.label for o in f.options if not o.is_other]
            if f.raw_type in (
                RawItemType.MULTIPLE_CHOICE,
                RawItemType.DROPDOWN,
                RawItemType.LINEAR_SCALE,
                RawItemType.RATING,
            ) or (f.raw_type == RawItemType.GRID and not f.is_checkbox_grid):
                if selectable:
                    row[f.key] = random.choice(selectable)
            elif f.raw_type == RawItemType.CHECKBOXES or (
                f.raw_type == RawItemType.GRID and f.is_checkbox_grid
            ):
                if selectable:
                    k = min(len(selectable), random.randint(1, min(3, len(selectable))))
                    row[f.key] = random.sample(selectable, k)
            elif f.raw_type == RawItemType.DATE:
                row[f.key] = "2026-05-15"
            elif f.raw_type == RawItemType.TIME:
                row[f.key] = "01:15:00" if f.is_duration else "10:30"
            else:
                t = f.display_title.lower()
                if _is_name_field(f) and not f.required:
                    row[f.key] = ""
                elif _is_name_field(f):
                    row[f.key] = f"{first} {last}"
                elif "age" in t:
                    row[f.key] = str(random.randint(19, 24))
                elif is_program_field(f):
                    row[f.key] = prog_default
                elif is_department_field(f):
                    row[f.key] = dept_default
                else:
                    row[f.key] = f"Sample response {idx} for {f.title}"
        out.append(row)
    return out


def _invoke_single_provider(
    provider_id: str,
    system_msg: str,
    user_msg: str,
    config: AIConfig,
    wait_for_cooldown: bool = True,
    stop_check: Callable[[], bool] | None = None,
) -> tuple[Any, str, str]:
    if provider_id == "azure":
        settings = default_ai_settings()
        if not settings["api_key"]:
            raise AIProviderError(
                "AI API key is not configured. Set GFORM_AI_API_KEY in your Vercel environment variables."
            )
        raw, model_used = _call_openai_compatible(
            settings["base_url"],
            system_msg,
            user_msg,
            settings["model"],
            settings["api_key"],
        )
        return raw, "azure", model_used

    if provider_id == "pollinations":
        raw, model_used = _call_pollinations(
            system_msg,
            user_msg,
            config.model,
            config.api_key,
            wait_for_cooldown=wait_for_cooldown,
            stop_check=stop_check,
        )
        return raw, "pollinations", model_used

    if provider_id == "devtoolbox":
        raw, model_used = _call_devtoolbox(system_msg, user_msg, config.model)
        return raw, "devtoolbox", model_used

    if provider_id == "ollama":
        raw, model_used = _call_ollama(system_msg, user_msg, config.model, config.base_url)
        return raw, "ollama", model_used

    if provider_id == "openrouter":
        if not config.api_key.strip():
            raise AIProviderError("OpenRouter requires an API key (free tier available at openrouter.ai).")
        model_name = config.model or "openrouter/free"
        raw, model_used = _call_openai_compatible(
            "https://openrouter.ai/api/v1",
            system_msg,
            user_msg,
            model_name,
            config.api_key,
            extra_headers={"X-Title": "GForm AI Automator"},
        )
        return raw, "openrouter", model_used

    if provider_id == "groq":
        if not config.api_key.strip():
            raise AIProviderError("Groq requires an API key (free tier available at console.groq.com).")
        model_name = config.model or "llama-3.1-8b-instant"
        raw, model_used = _call_openai_compatible(
            "https://api.groq.com/openai/v1",
            system_msg,
            user_msg,
            model_name,
            config.api_key,
        )
        return raw, "groq", model_used

    if provider_id == "gemini":
        raw, model_used = _call_gemini(system_msg, user_msg, config.model, config.api_key)
        return raw, "gemini", model_used

    if provider_id == "custom":
        if not config.base_url.strip():
            raise AIProviderError("Custom provider requires a base_url.")
        raw, model_used = _call_openai_compatible(
            config.base_url,
            system_msg,
            user_msg,
            config.model or "gpt-4o-mini",
            config.api_key,
        )
        return raw, "custom", model_used

    raise AIProviderError(f"Unknown AI provider: {provider_id}")


_LIKERT_OPTION_RE = re.compile(
    r"^(?:\d+(?:\s*[-–:.]\s*.*)?|always|often|sometimes|seldom|rarely|never|"
    r"strongly\s+agree|agree|neutral|undecided|disagree|strongly\s+disagree|"
    r"very\s+satisfied|satisfied|dissatisfied|very\s+dissatisfied|"
    r"excellent|good|fair|poor|very\s+good|high|medium|low|moderate|"
    r"yes|no|maybe|true|false)$",
    re.IGNORECASE,
)

_POS_SCALE_RE = re.compile(
    r"\b(?:always|strongly\s+agree|very\s+satisfied|satisfied|excellent|very\s+good|very\s+high|high)\b",
    re.IGNORECASE,
)
_NEG_SCALE_RE = re.compile(
    r"\b(?:never|strongly\s+disagree|very\s+dissatisfied|dissatisfied|poor|very\s+low|low)\b",
    re.IGNORECASE,
)


def is_hybrid_local_field(field: FormField) -> bool:
    """True when a field is a non-branching scale/rating/grid or pure Likert MC suited for local persona sampling."""
    if not field.options:
        return False
    if any(o.next_page_index is not None for o in field.options):
        return False
    selectable = [o.label for o in field.options if not o.is_other]
    if not selectable:
        return False
    if field.raw_type in (RawItemType.LINEAR_SCALE, RawItemType.RATING, RawItemType.GRID):
        return True
    if field.raw_type == RawItemType.MULTIPLE_CHOICE and len(selectable) >= 2:
        return all(_LIKERT_OPTION_RE.match(lbl.strip()) for lbl in selectable)
    return False


def _ordered_scale_labels(selectable: list[str]) -> list[str]:
    """Order scale labels from lowest/negative (index 0) to highest/positive (index -1)."""
    if len(selectable) < 2:
        return list(selectable)
    m_first = re.match(r"^\s*(\d+)", selectable[0])
    m_last = re.match(r"^\s*(\d+)", selectable[-1])
    if m_first and m_last:
        n0, n1 = int(m_first.group(1)), int(m_last.group(1))
        if n0 > n1:
            return list(reversed(selectable))
        return list(selectable)
    if _POS_SCALE_RE.search(selectable[0]) and _NEG_SCALE_RE.search(selectable[-1]):
        return list(reversed(selectable))
    return list(selectable)


def _detect_prompt_polarity(user_input: str) -> str:
    low = (user_input or "").lower()
    if any(w in low for w in ("negative", "dissatisfied", "poor", "very low", "1-2", "1–2", "critical")):
        if "mixed" not in low and "balanced" not in low:
            return "negative"
    if any(w in low for w in ("positive", "satisfied", "favorable", "4-5", "4–5", "high rating")):
        if "mixed" not in low and "balanced" not in low:
            return "positive"
    return "balanced"


def _generate_hybrid_local_answers(
    local_fields: list[FormField],
    user_input: str,
    count: int,
    diversity: str,
    start_run_index: int,
) -> tuple[list[dict[str, Any]], str]:
    """Generate persona-coherent local answers for scales, ratings, and grids aligned with prompt tone."""
    polarity = _detect_prompt_polarity(user_input)
    rng = random.Random()
    rows: list[dict[str, Any]] = []
    moods: list[str] = []

    for offset in range(count):
        if polarity == "positive":
            mood = rng.uniform(0.68, 0.90)
        elif polarity == "negative":
            mood = rng.uniform(0.14, 0.36)
        elif diversity == "varied":
            center = (0.38, 0.56, 0.72, 0.84)[(start_run_index + offset + rng.randint(0, 3)) % 4]
            mood = min(0.92, max(0.15, center + rng.uniform(-0.08, 0.08)))
        else:
            mood = rng.uniform(0.55, 0.72)

        mood_label = (
            f"Run #{start_run_index + offset}: positive"
            if mood >= 0.67
            else f"Run #{start_run_index + offset}: critical"
            if mood <= 0.38
            else f"Run #{start_run_index + offset}: moderate"
        )
        moods.append(mood_label)

        row: dict[str, Any] = {}
        for f in local_fields:
            selectable = [o.label for o in f.options if not o.is_other]
            if not selectable:
                continue
            low_set = {lbl.strip().lower() for lbl in selectable}
            if f.is_checkbox_grid or f.raw_type == RawItemType.CHECKBOXES:
                k = min(len(selectable), rng.randint(1, min(3, len(selectable))))
                ordered = _ordered_scale_labels(selectable)
                # Bias checkbox choices lightly toward persona mood while keeping variety
                weighted_pool = ordered[max(0, len(ordered) // 2) :] if (mood >= 0.68 and len(ordered) >= 3) else ordered
                if len(weighted_pool) < k:
                    weighted_pool = ordered
                row[f.key] = rng.sample(weighted_pool, k)
            elif len(selectable) == 2 and low_set == {"yes", "no"}:
                yes_lbl = next(lbl for lbl in selectable if lbl.strip().lower() == "yes")
                no_lbl = next(lbl for lbl in selectable if lbl.strip().lower() == "no")
                p_yes = 0.62 if polarity == "positive" else 0.35 if polarity == "negative" else rng.uniform(0.28, 0.58)
                row[f.key] = yes_lbl if rng.random() < p_yes else no_lbl
            else:
                ordered = _ordered_scale_labels(selectable)
                score = min(0.999, max(0.0, rng.gauss(mood, 0.19)))
                idx = min(len(ordered) - 1, max(0, int(score * len(ordered))))
                row[f.key] = ordered[idx]
        rows.append(row)

    return rows, "; ".join(moods)


def recommended_batch_size(schema: FormSchema, config: AIConfig) -> int:
    """Adapt profiles-per-call to field count so free models do not hit payload/output truncation."""
    requested = max(1, min(8, config.batch_size))
    n_fields = (
        max(1, sum(1 for f in schema.fields if not is_hybrid_local_field(f)))
        if config.hybrid_mode
        else len(schema.fields)
    )
    if config.provider == "pool":
        active = [p for p in config.api_pool if p.enabled]
        if active and all(p.provider in ("azure", "groq", "gemini", "openrouter", "custom") for p in active):
            return requested if n_fields <= 25 else min(requested, 3)
        if active and all(p.provider == "devtoolbox" for p in active) and n_fields > 20:
            return 1
        return min(requested, 2) if n_fields > 12 else requested
    if config.provider in ("azure", "groq", "gemini", "openrouter", "custom"):
        return requested if n_fields <= 25 else min(requested, 3)
    if n_fields > 20:
        return 1
    if n_fields > 12:
        return min(requested, 2)
    return requested


def _generate_devtoolbox_sliced(
    schema: FormSchema,
    fields_subset: list[FormField],
    user_input: str,
    count: int,
    config: AIConfig,
    overrides: dict[str, Any],
    start_run_index: int,
    status_cb: Callable[[str], None] | None,
    stop_check: Callable[[], bool] | None,
    allow_rate_limit_wait: bool = True,
    max_budget_seconds: float | None = None,
    overrides_list: list[dict[str, Any]] | None = None,
) -> AIGenerationResult:
    """Generate answers across compact slices for small 3B DevToolbox models with per-slice retry."""
    if max_budget_seconds is None and os.environ.get("VERCEL"):
        max_budget_seconds = 36.0
    deadline = (time.monotonic() + max_budget_seconds) if max_budget_seconds else None

    slice_size = _DEVTOOLBOX_SLICE_SIZE if count <= 1 else max(5, 10 // count)
    slices = [
        fields_subset[start : start + slice_size]
        for start in range(0, len(fields_subset), slice_size)
    ]

    def _run_slice(slice_fields: list[FormField]) -> tuple[list[dict[str, Any]], str]:
        s_msg, u_msg, a_map = build_generation_prompts(
            schema=schema,
            user_input=user_input,
            count=count,
            diversity=config.diversity,
            overrides=overrides,
            start_run_index=start_run_index,
            fields_subset=slice_fields,
            dedupe_options=False,
            overrides_list=overrides_list,
            identity_source=config.identity_source,
        )
        max_attempts = 3 if allow_rate_limit_wait else 2
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            if stop_check and stop_check():
                raise AIProviderError("Cancelled by user.")
            if deadline is not None and time.monotonic() >= deadline:
                raise AIProviderError("AI time budget exceeded while slicing form fields.")
            try:
                raw, _, model_used = _invoke_single_provider(
                    "devtoolbox", s_msg, u_msg, config, wait_for_cooldown=False, stop_check=stop_check
                )
                parsed = extract_json_payload(raw)
                sub_answers = _normalize_batch_response(parsed, count, slice_fields, a_map)
                return sub_answers, model_used
            except AIProviderError as exc:
                last_exc = exc
                if attempt >= max_attempts or (exc.rate_limited and not allow_rate_limit_wait):
                    raise
                wait_s = (
                    min(5.0, max(1.2, (exc.retry_after or 2.5) * 0.6 + random.uniform(0.2, 0.8)))
                    if exc.rate_limited
                    else random.uniform(0.3, 0.9)
                )
                if deadline is not None and (time.monotonic() + wait_s + 2.0) >= deadline:
                    raise
                if status_cb and exc.rate_limited:
                    status_cb(f"DevToolbox slice retry {attempt}/{max_attempts - 1} in {wait_s:.1f}s...")
                _sleep_cooperative(wait_s, stop_check)
        assert last_exc is not None
        raise last_exc

    merged_runs: list[dict[str, Any]] = [{} for _ in range(count)]
    used_model = config.model or "llama-3.2-3b-instruct"

    if len(slices) <= 1:
        if slices:
            sub_answers, used_model = _run_slice(slices[0])
            for i in range(count):
                merged_runs[i].update(sub_answers[i])
    else:
        max_workers = min(2, len(slices))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_run_slice, sl) for sl in slices]
            slice_results: list[tuple[list[dict[str, Any]], str] | None] = [None] * len(futs)
            fut_to_idx = {fut: idx for idx, fut in enumerate(futs)}
            try:
                for fut in as_completed(futs):
                    slice_results[fut_to_idx[fut]] = fut.result()
            except Exception:
                for pending in futs:
                    pending.cancel()
                raise
            for item in slice_results:
                assert item is not None
                sub_answers, used_model = item
                for i in range(count):
                    merged_runs[i].update(sub_answers[i])

    return AIGenerationResult(
        answers_list=merged_runs,
        provider_used="devtoolbox",
        model_used=used_model,
        is_ai=True,
        notes=[],
    )


def _generate_with_pool(
    schema: FormSchema,
    fields_subset: list[FormField],
    user_input: str,
    count: int,
    config: AIConfig,
    overrides: dict[str, Any],
    start_run_index: int,
    status_cb: Callable[[str], None] | None,
    stop_check: Callable[[], bool] | None,
    overrides_list: list[dict[str, Any]] | None = None,
) -> AIGenerationResult:
    """Round-robin across enabled APIProfile entries with independent per-endpoint cooldowns."""
    active = [p for p in config.api_pool if p.enabled]
    if not active:
        raise AIProviderError("Multi-API Pool has no enabled API entries.")

    notes: list[str] = []
    errors: list[str] = []
    max_attempts = max(len(active) * 3, 6)
    cooldown_waits = 0

    for _ in range(max_attempts):
        if stop_check and stop_check():
            raise AIProviderError("Cancelled by user.")

        cursor = _next_pool_cursor(len(active))
        ordered = [active[(cursor + offset) % len(active)] for offset in range(len(active))]

        chosen: APIProfile | None = None
        for cand in ordered:
            if _get_pool_wait(cand) <= 0.25:
                chosen = cand
                break

        if chosen is None:
            cooldown_waits += 1
            if cooldown_waits > 4:
                break
            waits = [(_get_pool_wait(p), p) for p in active]
            waits.sort(key=lambda item: item[0])
            min_wait, chosen = waits[0]
            if min_wait > 0.2:
                if status_cb:
                    status_cb(
                        f"[Pool] All {len(active)} API(s) cooling down; waiting {min_wait:.1f}s for {chosen.display_name()}..."
                    )
                _sleep_cooperative(min_wait, stop_check)

        temp_cfg = AIConfig(
            provider=chosen.provider,
            model=chosen.model,
            api_key=chosen.api_key,
            base_url=chosen.base_url,
            diversity=config.diversity,
            batch_size=config.batch_size,
            identity_source=config.identity_source,
        )
        try:
            if chosen.provider == "devtoolbox":
                res = _generate_devtoolbox_sliced(
                    schema=schema,
                    fields_subset=fields_subset,
                    user_input=user_input,
                    count=count,
                    config=temp_cfg,
                    overrides=overrides,
                    start_run_index=start_run_index,
                    status_cb=status_cb,
                    stop_check=stop_check,
                    allow_rate_limit_wait=False,
                    overrides_list=overrides_list,
                )
                res.notes.extend(notes)
                return res

            system_msg, user_msg, alias_to_key = build_generation_prompts(
                schema=schema,
                user_input=user_input,
                count=count,
                diversity=config.diversity,
                overrides=overrides,
                start_run_index=start_run_index,
                fields_subset=fields_subset,
                dedupe_options=True,
                overrides_list=overrides_list,
                identity_source=config.identity_source,
            )
            raw, used_prov, used_model = _invoke_single_provider(
                chosen.provider,
                system_msg,
                user_msg,
                temp_cfg,
                wait_for_cooldown=False,
                stop_check=stop_check,
            )
            parsed = extract_json_payload(raw)
            answers = _normalize_batch_response(parsed, count, fields_subset, alias_to_key)
            return AIGenerationResult(
                answers_list=answers,
                provider_used=used_prov,
                model_used=used_model,
                is_ai=True,
                notes=notes,
            )
        except AIProviderError as exc:
            if exc.rate_limited:
                cd = max(1.5, exc.retry_after or 10.0)
                _set_pool_cooldown(chosen, cd)
                msg = f"[Pool] {chosen.display_name()} hit rate limit ({cd:.0f}s cooldown); rotating."
            else:
                _set_pool_cooldown(chosen, 2.5)
                msg = f"[Pool] {chosen.display_name()} error: {exc}"
            errors.append(msg)
            notes.append(msg)
        except Exception as exc:
            _set_pool_cooldown(chosen, 2.5)
            msg = f"[Pool] {chosen.display_name()} unexpected error: {exc}"
            errors.append(msg)
            notes.append(msg)

    raise AIProviderError("All API pool entries failed or stayed rate-limited: " + " | ".join(errors[-4:]))


def _generate_chunk_for_fields(
    schema: FormSchema,
    fields_subset: list[FormField],
    user_input: str,
    count: int,
    config: AIConfig,
    overrides: dict[str, Any],
    start_run_index: int,
    status_cb: Callable[[str], None] | None,
    stop_check: Callable[[], bool] | None,
    overrides_list: list[dict[str, Any]] | None = None,
) -> AIGenerationResult:
    notes: list[str] = []

    if config.provider == "pool":
        return _generate_with_pool(
            schema=schema,
            fields_subset=fields_subset,
            user_input=user_input,
            count=count,
            config=config,
            overrides=overrides,
            start_run_index=start_run_index,
            status_cb=status_cb,
            stop_check=stop_check,
            overrides_list=overrides_list,
        )

    if config.provider != "auto":
        # Small 3B DevToolbox model needs direct `opts` (no `os` indirection) and <=12 fields per slice
        if config.provider == "devtoolbox":
            res = _generate_devtoolbox_sliced(
                schema=schema,
                fields_subset=fields_subset,
                user_input=user_input,
                count=count,
                config=config,
                overrides=overrides,
                start_run_index=start_run_index,
                status_cb=status_cb,
                stop_check=stop_check,
                allow_rate_limit_wait=True,
                overrides_list=overrides_list,
            )
            res.notes.extend(notes)
            return res

        system_msg, user_msg, alias_to_key = build_generation_prompts(
            schema=schema,
            user_input=user_input,
            count=count,
            diversity=config.diversity,
            overrides=overrides,
            start_run_index=start_run_index,
            fields_subset=fields_subset,
            dedupe_options=True,
            overrides_list=overrides_list,
        )
        max_attempts = 4
        for attempt in range(1, max_attempts + 1):
            try:
                raw, prov, model_used = _invoke_single_provider(
                    config.provider,
                    system_msg,
                    user_msg,
                    config,
                    wait_for_cooldown=True,
                    stop_check=stop_check,
                )
                parsed = extract_json_payload(raw)
                answers = _normalize_batch_response(parsed, count, fields_subset, alias_to_key)
                return AIGenerationResult(
                    answers_list=answers,
                    provider_used=prov,
                    model_used=model_used,
                    is_ai=True,
                    notes=notes,
                )
            except AIProviderError as exc:
                if exc.rate_limited and attempt < max_attempts:
                    wait_s = max(1.5, exc.retry_after or 10.0)
                    if status_cb:
                        status_cb(
                            f"{config.provider} rate-limited (429); waiting {wait_s:.1f}s before retry {attempt}/{max_attempts - 1}..."
                        )
                    _sleep_cooperative(wait_s, stop_check)
                    continue
                raise

    is_vercel = bool(os.environ.get("VERCEL"))
    has_pollinations_key = bool(config.api_key.strip())
    cascade: list[tuple[str, bool]] = []
    if not is_vercel and list_ollama_models(config.base_url or "http://localhost:11434"):
        cascade.append(("ollama", False))

    # Anonymous Pollinations enforces ~3.3 KB payload limits and 45s IP cooldowns; route larger forms to sliced DevToolbox first.
    if not has_pollinations_key and len(fields_subset) > _DEVTOOLBOX_SLICE_SIZE:
        cascade.append(("devtoolbox", False))
        if _get_pollinations_wait() <= 0.5 and len(fields_subset) <= 16:
            cascade.append(("pollinations", False))
    elif _get_pollinations_wait() <= 0.5 or has_pollinations_key:
        cascade.append(("pollinations", False))
        cascade.append(("devtoolbox", False))
    else:
        cascade.append(("devtoolbox", False))
        if not is_vercel:
            cascade.append(("pollinations", True))

    errors: list[str] = []
    for prov_id, allow_wait in cascade:
        if stop_check and stop_check():
            raise AIProviderError("Cancelled by user.")
        if prov_id == "pollinations" and allow_wait:
            wait_s = _get_pollinations_wait()
            if wait_s > 1.0 and status_cb:
                status_cb(f"Waiting {wait_s:.0f}s for Pollinations free rate-limit window...")
        try:
            temp_cfg = AIConfig(
                provider=prov_id,
                model="" if prov_id in ("pollinations", "devtoolbox", "ollama") else config.model,
                api_key=config.api_key if prov_id == "pollinations" else "",
                base_url=config.base_url,
                diversity=config.diversity,
                batch_size=config.batch_size,
                identity_source=config.identity_source,
            )
            if prov_id == "devtoolbox":
                res = _generate_devtoolbox_sliced(
                    schema=schema,
                    fields_subset=fields_subset,
                    user_input=user_input,
                    count=count,
                    config=temp_cfg,
                    overrides=overrides,
                    start_run_index=start_run_index,
                    status_cb=status_cb,
                    stop_check=stop_check,
                    allow_rate_limit_wait=True,
                    overrides_list=overrides_list,
                )
                res.notes.extend(notes)
                return res

            system_msg, user_msg, alias_to_key = build_generation_prompts(
                schema=schema,
                user_input=user_input,
                count=count,
                diversity=config.diversity,
                overrides=overrides,
                start_run_index=start_run_index,
                fields_subset=fields_subset,
                dedupe_options=True,
                overrides_list=overrides_list,
                identity_source=config.identity_source,
            )
            raw, used_prov, used_model = _invoke_single_provider(
                prov_id,
                system_msg,
                user_msg,
                temp_cfg,
                wait_for_cooldown=allow_wait,
                stop_check=stop_check,
            )
            parsed = extract_json_payload(raw)
            answers = _normalize_batch_response(parsed, count, fields_subset, alias_to_key)
            return AIGenerationResult(
                answers_list=answers,
                provider_used=used_prov,
                model_used=used_model,
                is_ai=True,
                notes=notes,
            )
        except Exception as exc:
            msg = f"{prov_id}: {exc}"
            errors.append(msg)
            notes.append(msg)

    raise AIProviderError("All free AI providers failed: " + " | ".join(errors))


def generate_answer_batch(
    schema: FormSchema,
    user_input: str,
    count: int,
    config: AIConfig,
    overrides: dict[str, Any] | None = None,
    start_run_index: int = 1,
    status_cb: Callable[[str], None] | None = None,
    stop_check: Callable[[], bool] | None = None,
    overrides_list: list[dict[str, Any]] | None = None,
) -> AIGenerationResult:
    """Generate `count` context-coherent answer dicts using the configured free AI provider."""
    overrides = overrides or {}
    always_pinned = _always_pinned_keys(schema, overrides, overrides_list, count)
    active_fields = [
        f for f in schema.fields if f.key not in always_pinned and f.entry_id not in always_pinned
    ]
    if not active_fields:
        return AIGenerationResult(
            answers_list=[{} for _ in range(count)],
            provider_used="overrides_only",
            model_used="none",
            is_ai=True,
            notes=[],
        )

    notes: list[str] = []
    local_rows: list[dict[str, Any]] | None = None
    ai_fields = active_fields
    effective_user_input = user_input
    hybrid_suffix = ""

    if config.hybrid_mode:
        local_fields = [f for f in active_fields if is_hybrid_local_field(f)]
        ai_fields = [f for f in active_fields if not is_hybrid_local_field(f)]
        if local_fields:
            local_rows, mood_summary = _generate_hybrid_local_answers(
                local_fields=local_fields,
                user_input=user_input,
                count=count,
                diversity=config.diversity,
                start_run_index=start_run_index,
            )
            hybrid_suffix = "+hybrid"
            notes.append(f"Hybrid mode sampled {len(local_fields)} scale/grid field(s) locally.")
            if mood_summary:
                base_instr = user_input.strip() or "Generate realistic balanced responses."
                effective_user_input = f"{base_instr}\n[Hybrid scale/grid alignment: {mood_summary}]"
            if not ai_fields:
                fallback_seed = start_run_index + random.randint(0, 999)
                _enforce_gmail_and_unique_identities(
                    schema,
                    local_rows,
                    overrides=overrides,
                    overrides_list=overrides_list,
                    identity_source=config.identity_source,
                )
                _apply_nemsu_academic_fallbacks(
                    schema,
                    local_rows,
                    overrides=overrides,
                    start_run_index=fallback_seed,
                    overrides_list=overrides_list,
                )
                return AIGenerationResult(
                    answers_list=local_rows,
                    provider_used="hybrid_local",
                    model_used="persona_scales",
                    is_ai=False,
                    notes=notes,
                )

    def _merge_with_hybrid(ai_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if local_rows is None:
            return ai_rows
        merged: list[dict[str, Any]] = []
        for i in range(count):
            combined = dict(local_rows[i])
            if i < len(ai_rows):
                combined.update(ai_rows[i])
            merged.append(combined)
        return merged

    # First try generating all AI fields together (or via sliced DevToolbox); for monolithic providers,
    # fall back to 15-field section chunks when >15 fields hits output truncation.
    try:
        res = _generate_chunk_for_fields(
            schema=schema,
            fields_subset=ai_fields,
            user_input=effective_user_input,
            count=count,
            config=config,
            overrides=overrides,
            start_run_index=start_run_index,
            status_cb=status_cb,
            stop_check=stop_check,
            overrides_list=overrides_list,
        )
        res.answers_list = _merge_with_hybrid(res.answers_list)
        if hybrid_suffix:
            res.provider_used = f"{res.provider_used}{hybrid_suffix}"
        res.notes = notes + res.notes
        fallback_seed = start_run_index + random.randint(0, 999)
        _enforce_gmail_and_unique_identities(
            schema,
            res.answers_list,
            overrides=overrides,
            overrides_list=overrides_list,
            identity_source=config.identity_source,
        )
        _apply_nemsu_academic_fallbacks(
            schema,
            res.answers_list,
            overrides=overrides,
            start_run_index=fallback_seed,
            overrides_list=overrides_list,
        )
        return res
    except AIProviderError as first_err:
        notes.append(str(first_err))
        already_sliced_devtoolbox = (
            config.provider == "devtoolbox"
            or (config.provider == "auto" and not config.api_key.strip() and len(ai_fields) > _DEVTOOLBOX_SLICE_SIZE)
        )
        if len(ai_fields) > 15 and not first_err.rate_limited and not already_sliced_devtoolbox:
            # Split large forms into 15-field slices so monolithic models never truncate output
            try:
                merged_runs: list[dict[str, Any]] = [{} for _ in range(count)]
                last_prov, last_model = config.provider, "auto"
                for start in range(0, len(ai_fields), 15):
                    sub_fields = ai_fields[start : start + 15]
                    sub_res = _generate_chunk_for_fields(
                        schema=schema,
                        fields_subset=sub_fields,
                        user_input=effective_user_input,
                        count=count,
                        config=config,
                        overrides=overrides,
                        start_run_index=start_run_index,
                        status_cb=status_cb,
                        stop_check=stop_check,
                        overrides_list=overrides_list,
                    )
                    last_prov, last_model = sub_res.provider_used, sub_res.model_used
                    for i in range(count):
                        merged_runs[i].update(sub_res.answers_list[i])
                merged_runs = _merge_with_hybrid(merged_runs)
                fallback_seed = start_run_index + random.randint(0, 999)
                _enforce_gmail_and_unique_identities(
                    schema,
                    merged_runs,
                    overrides=overrides,
                    overrides_list=overrides_list,
                    identity_source=config.identity_source,
                )
                _apply_nemsu_academic_fallbacks(
                    schema,
                    merged_runs,
                    overrides=overrides,
                    start_run_index=fallback_seed,
                    overrides_list=overrides_list,
                )
                return AIGenerationResult(
                    answers_list=merged_runs,
                    provider_used=f"{last_prov}{hybrid_suffix}" if hybrid_suffix else last_prov,
                    model_used=last_model,
                    is_ai=True,
                    notes=notes,
                )
            except AIProviderError as split_err:
                notes.append(str(split_err))

        if config.allow_heuristic_fallback:
            notes.append("All AI providers failed/rate-limited; used explicit offline heuristic fallback.")
            fb_rows = _merge_with_hybrid(heuristic_fallback_answers(schema, count, start_run_index + random.randint(0, 999)))
            return AIGenerationResult(
                answers_list=fb_rows,
                provider_used="heuristic_fallback",
                model_used="local_rules",
                is_ai=False,
                notes=notes,
            )

        raise AIProviderError(" | ".join(notes))


def repair_answers_with_ai(
    schema: FormSchema,
    previous_answers: dict[str, Any],
    google_errors: list[str],
    user_input: str,
    config: AIConfig,
    stop_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Ask the AI model to repair answers after Google Forms returned validation errors."""
    if config.provider == "pool":
        active = [p for p in config.api_pool if p.enabled]
        if active:
            chosen = min(active, key=lambda p: _get_pool_wait(p))
            repair_cfg = AIConfig(
                provider=chosen.provider,
                model=chosen.model,
                api_key=chosen.api_key,
                base_url=chosen.base_url,
            )
            return repair_answers_with_ai(
                schema, previous_answers, google_errors, user_input, repair_cfg, stop_check=stop_check
            )

    prov_to_use = config.provider if config.provider not in ("auto", "pool") else "devtoolbox"
    merged = dict(previous_answers)
    # Chunk repair fields for DevToolbox so 30+ field forms never truncate JSON output
    step_size = _DEVTOOLBOX_SLICE_SIZE if prov_to_use == "devtoolbox" else len(schema.fields) or 1
    for start in range(0, len(schema.fields), step_size):
        slice_fields = schema.fields[start : start + step_size]
        _, compact_fields, alias_to_key = _compact_fields_payload(
            schema, slice_fields, dedupe_options=False
        )
        key_to_alias = {v: k for k, v in alias_to_key.items()}
        prev_aliased = {
            key_to_alias[f.key]: previous_answers[f.key]
            for f in slice_fields
            if f.key in previous_answers
        }
        system_msg = (
            "You fix Google Form answer JSON objects after a server validation error. "
            "Output ONLY valid raw JSON mapping each field key 'k' to corrected values."
        )
        user_msg = (
            f"User input: {user_input[:240]}\n"
            f"Validation errors: {json.dumps(google_errors, ensure_ascii=False)}\n"
            f"Fields: {json.dumps(compact_fields, ensure_ascii=False)}\n"
            f"Previous answers: {json.dumps(prev_aliased, ensure_ascii=False)}\n"
            "Return ONLY the corrected JSON object."
        )
        raw, _, _ = _invoke_single_provider(
            prov_to_use,
            system_msg,
            user_msg,
            AIConfig(
                provider=prov_to_use,
                model="" if config.provider == "auto" else config.model,
                api_key=config.api_key,
                base_url=config.base_url,
            ),
            wait_for_cooldown=True,
            stop_check=stop_check,
        )
        parsed = extract_json_payload(raw)
        repaired_slice = _normalize_batch_response(parsed, 1, slice_fields, alias_to_key)[0]
        merged.update(repaired_slice)
    _enforce_gmail_and_unique_identities(schema, [merged])
    _apply_nemsu_academic_fallbacks(schema, [merged])
    return merged


def test_ai_provider(config: AIConfig) -> dict[str, Any]:
    """Run a quick connectivity and JSON generation check against the selected AI provider or pool."""
    sys_msg = 'Output ONLY valid JSON: {"ok": true, "greeting": "hello"}.'
    usr_msg = 'Return {"ok": true, "greeting": "hello"}.'
    if config.provider == "pool":
        active = [p for p in config.api_pool if p.enabled]
        if not active:
            raise AIProviderError("Add and enable at least one API entry in the pool.")
        results: list[dict[str, Any]] = []
        ok_count = 0
        for p in active:
            sub_cfg = AIConfig(
                provider=p.provider,
                model=p.model,
                api_key=p.api_key,
                base_url=p.base_url,
            )
            try:
                raw, prov, model_used = _invoke_single_provider(
                    p.provider, sys_msg, usr_msg, sub_cfg, wait_for_cooldown=False
                )
                extract_json_payload(raw)
                ok_count += 1
                results.append({"name": p.display_name(), "ok": True, "provider": prov, "model": model_used})
            except Exception as exc:
                results.append({"name": p.display_name(), "ok": False, "error": str(exc)})
        if ok_count == 0:
            summary = " | ".join(f"{r['name']}: {r['error']}" for r in results)
            raise AIProviderError(summary)
        return {
            "ok": True,
            "provider": "pool",
            "model": f"{ok_count}/{len(active)} ready",
            "results": results,
        }

    if config.provider == "auto":
        candidates: list[str] = []
        if not os.environ.get("VERCEL") and list_ollama_models(config.base_url or "http://localhost:11434"):
            candidates.append("ollama")
        if _get_pollinations_wait() <= 0.5:
            candidates.append("pollinations")
        candidates.append("devtoolbox")
        errors: list[str] = []
        for prov_id in candidates:
            try:
                raw, prov, model_used = _invoke_single_provider(
                    prov_id, sys_msg, usr_msg, config, wait_for_cooldown=False
                )
                parsed = extract_json_payload(raw)
                return {
                    "ok": True,
                    "provider": prov,
                    "model": model_used,
                    "sample": parsed,
                }
            except Exception as exc:
                errors.append(f"{prov_id}: {exc}")
        raise AIProviderError(" | ".join(errors))

    raw, prov, model_used = _invoke_single_provider(
        config.provider, sys_msg, usr_msg, config, wait_for_cooldown=False
    )
    parsed = extract_json_payload(raw)
    return {
        "ok": True,
        "provider": prov,
        "model": model_used,
        "sample": parsed,
    }
