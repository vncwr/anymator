"""Answer normalization, validation, branching traversal, and form payload encoding."""

from __future__ import annotations

import datetime as dt
import json
import random
import re
from typing import Any

from gform.custom_nextjs import build_custom_nextjs_payload
from gform.schema import FormField, FormSchema, RawItemType, ValidationRule


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


def _match_option(candidate: str, selectable: list[str]) -> str | None:
    if not selectable:
        return None
    cand = candidate.strip()
    if cand in selectable:
        return cand
    norm_map = {_norm(opt): opt for opt in selectable}
    c_norm = _norm(cand)
    if c_norm in norm_map:
        return norm_map[c_norm]
    # Exact prefix match (e.g. "1" -> "1 - Never", never "10 - ...")
    for opt in selectable:
        o_norm = _norm(opt)
        if o_norm.startswith(c_norm + " ") or o_norm.startswith(c_norm + "-") or o_norm.startswith(c_norm + "–"):
            return opt
    # Substring fallback when AI adds extra context around a short option
    for opt in selectable:
        o_norm = _norm(opt)
        if o_norm and (o_norm in c_norm or c_norm in o_norm):
            return opt
    return None


_PROGRAM_ABBREVIATIONS: list[tuple[str, str]] = [
    ("computer science", "BSCS"),
    ("information technology", "BSIT"),
    ("information systems", "BSIS"),
    ("computer engineering", "BSCpE"),
    ("industrial technology", "BIndTech"),
    ("electronics engineering", "BSECE"),
    ("electrical engineering", "BSEE"),
    ("civil engineering", "BSCE"),
    ("mechanical engineering", "BSME"),
    ("industrial engineering", "BSIE"),
    ("software engineering", "BSSE"),
    ("data science", "BSDS"),
    ("business administration", "BSBA"),
    ("accountancy", "BSA"),
    ("hospitality management", "BSHM"),
    ("tourism management", "BSTM"),
    ("technical-vocational teacher education", "BTVTEd"),
    ("technical vocational teacher education", "BTVTEd"),
    ("technology and livelihood education", "BTLEd"),
    ("teaching technology education", "MTTE"),
    ("secondary education", "BSEd"),
    ("elementary education", "BEEd"),
    ("criminology", "BSCrim"),
    ("psychology", "BSPsych"),
    ("nursing", "BSN"),
    ("architecture", "BSArch"),
]

# Verified against official nemsu.edu.ph Cantilan Campus academic units & offerings.
# Used only as fallback when a form asks for department or program/course without a selectable option list.
NEMSU_CANTILAN_DEPARTMENTS: tuple[str, ...] = (
    "Department of Computer Studies (DCS)",
    "Department of Industrial Technology (DIT)",
    "Department of Teacher Education (DTE)",
    "Department of Business Management (DBM)",
    "Department of Criminal Justice Education (DCJE)",
)

NEMSU_CANTILAN_PROGRAMS: tuple[str, ...] = (
    "BSCS",
    "BSIT",
    "BSCpE",
    "BIndTech",
    "BSEd",
    "BTLEd",
    "BTVTEd",
    "BSBA",
    "BSHM",
    "BSTM",
    "BSCrim",
)

_PLACEHOLDER_TEXT_VALUES: frozenset[str] = frozenset(
    {"", "n/a", "na", "none", "null", "unknown", "realistic value", "sample", "placeholder", "-"}
)


def is_program_field(field: FormField) -> bool:
    """True when a free-text field (no option list) asks for a program, course, degree, or major."""
    if field.options or field.raw_type not in (RawItemType.SHORT_ANSWER, RawItemType.PARAGRAPH):
        return False
    if field.key == "program":
        return True
    tl = field.display_title.lower()
    return bool(re.search(r"\b(?:program|course|degree|major|strand)\b", tl))


def is_department_field(field: FormField) -> bool:
    """True when a free-text field (no option list) asks for a department or college unit."""
    if field.options or field.raw_type not in (RawItemType.SHORT_ANSWER, RawItemType.PARAGRAPH):
        return False
    if is_program_field(field):
        return False
    if field.key in ("department", "college"):
        return True
    tl = field.display_title.lower()
    return bool(re.search(r"\b(?:department|dept|college|academic\s+unit|faculty|institute)\b", tl))


def fallback_academic_value(field: FormField, seed: int | None = None) -> str | None:
    """Pick a hardcoded NEMSU-Cantilan department or program fallback only when the field has no option list."""
    if field.options:
        return None
    if is_program_field(field):
        return (
            NEMSU_CANTILAN_PROGRAMS[abs(seed) % len(NEMSU_CANTILAN_PROGRAMS)]
            if seed is not None
            else random.choice(NEMSU_CANTILAN_PROGRAMS)
        )
    if is_department_field(field):
        return (
            NEMSU_CANTILAN_DEPARTMENTS[abs(seed) % len(NEMSU_CANTILAN_DEPARTMENTS)]
            if seed is not None
            else random.choice(NEMSU_CANTILAN_DEPARTMENTS)
        )
    return None


def abbreviate_program_name(raw: str) -> str:
    """Abbreviate verbose course/program names (e.g. 'BS Computer Science' -> 'BSCS')."""
    text = re.sub(r"\s+", " ", raw.strip())
    if not text:
        return text
    # Already abbreviated (e.g., BSCS, BSIT, BSCpE, IT, CS)
    if len(text) <= 10 and " " not in text and any(ch.isupper() for ch in text):
        return text

    lower = text.lower()
    for phrase, code in _PROGRAM_ABBREVIATIONS:
        if phrase in lower:
            return code

    m = re.match(r"^(?:bachelor\s+of\s+(science|arts)|b\.?\s*([sa])\.?|bs|ba)\s+(?:in\s+)?(.+)$", lower)
    if m:
        deg = "BA" if (m.group(1) == "arts" or m.group(2) == "a" or lower.startswith("ba ")) else "BS"
        words = [w for w in re.split(r"[\s/&,-]+", m.group(3)) if w and w not in ("of", "and", "in", "the", "for")]
        if words:
            return deg + "".join(w[0].upper() for w in words[:4])

    return text


def _repair_text_for_rule(value: str, rule: ValidationRule | None, field: FormField) -> str:
    text = value.strip()
    if not rule:
        return text

    rtype, sub, args = rule.rule_type, rule.subtype, rule.args

    if rtype == 1:  # Number validation
        num_match = re.search(r"-?\d+(?:\.\d+)?", text)
        num = float(num_match.group(0)) if num_match else None
        if sub == 7 and len(args) >= 2:
            lo, hi = float(args[0]), float(args[1])
            if num is None or not (lo <= num <= hi):
                num = round(random.uniform(lo, hi), 2) if (lo % 1 or hi % 1) else random.randint(int(lo), int(hi))
        elif sub in (1, 2) and args:
            lo = float(args[0])
            if num is None or (sub == 1 and num <= lo) or (sub == 2 and num < lo):
                num = lo + (1 if sub == 1 else 0)
        elif sub in (3, 4) and args:
            hi = float(args[0])
            if num is None or (sub == 3 and num >= hi) or (sub == 4 and num > hi):
                num = hi - (1 if sub == 3 else 0)
        elif sub == 5 and args:
            num = float(args[0])
        elif sub == 10:
            num = int(round(num)) if num is not None else random.randint(1, 10)
        elif num is None:
            num = random.randint(1, 10)
        if sub == 10 or (isinstance(num, float) and num.is_integer()):
            return str(int(num))
        return str(num)

    if rtype == 2:  # Text validation
        if sub in (1, 102):  # Email
            if "@" not in text or "." not in text.split("@")[-1]:
                slug = re.sub(r"[^a-z0-9]+", ".", text.lower()).strip(".") or "respondent"
                return f"{slug[:24]}@gmail.com"
        elif sub in (2, 103):  # URL
            if not re.match(r"^https?://[^\s]+\.[^\s]+", text, re.IGNORECASE):
                return "https://example.com"
        elif sub in (3, 100) and args:  # Contains
            if args[0].lower() not in text.lower():
                return f"{text} {args[0]}".strip()

    if rtype == 6 and args and args[0].isdigit():
        limit = int(args[0])
        # Heuristic check for min vs max length: if hint mentions 'minimum'/'at least', pad; else clamp if > limit
        hint = (rule.error_message + " " + field.title).lower()
        if ("min" in hint or "at least" in hint) and len(text) < limit:
            while len(text) < limit:
                text = (text + " Additional supporting details included for completeness.").strip()
        elif len(text) > limit > 0:
            text = text[:limit].rstrip()

    return text


def _parse_date_parts(raw: Any, include_year: bool, include_time: bool) -> dict[str, str]:
    now = dt.datetime.now()
    year, month, day = now.year, now.month, now.day
    hour, minute = now.hour, now.minute

    s = str(raw or "").strip()
    m_ymd = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    m_md = re.search(r"(?:^|\s)(\d{1,2})[-/](\d{1,2})(?:\s|$)", s)
    if m_ymd:
        year, month, day = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
    elif m_md:
        month, day = int(m_md.group(1)), int(m_md.group(2))

    m_hm = re.search(r"(\d{1,2}):(\d{2})(?:\s*(am|pm))?", s, re.IGNORECASE)
    if m_hm:
        hour, minute = int(m_hm.group(1)), int(m_hm.group(2))
        ampm = (m_hm.group(3) or "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0

    month = max(1, min(12, month))
    day = max(1, min(28 if month == 2 else 30 if month in (4, 6, 9, 11) else 31, day))
    hour = max(0, min(23, hour))
    minute = max(0, min(59, minute))

    out = {"month": f"{month:02d}", "day": f"{day:02d}"}
    if include_year:
        out["year"] = f"{year:04d}"
    if include_time:
        out["hour"] = f"{hour:02d}"
        out["minute"] = f"{minute:02d}"
    return out


def _parse_time_parts(raw: Any, is_duration: bool) -> dict[str, str]:
    s = str(raw or "").strip()
    hour, minute, second = 9, 30, 0
    if is_duration:
        m3 = re.search(r"(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?", s)
        if m3:
            hour = int(m3.group(1))
            minute = int(m3.group(2))
            second = int(m3.group(3) or 0)
        return {
            "hour": str(max(0, min(72, hour))),
            "minute": f"{max(0, min(59, minute)):02d}",
            "second": f"{max(0, min(59, second)):02d}",
        }

    m2 = re.search(r"(\d{1,2}):(\d{2})(?:\s*(am|pm))?", s, re.IGNORECASE)
    if m2:
        hour, minute = int(m2.group(1)), int(m2.group(2))
        ampm = (m2.group(3) or "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
    return {
        "hour": f"{max(0, min(23, hour)):02d}",
        "minute": f"{max(0, min(59, minute)):02d}",
    }


def _checkbox_bounds(field: FormField, selectable_count: int) -> tuple[int, int]:
    min_k = 1 if field.required else 0
    max_k = max(1, selectable_count)
    if field.validation and field.validation.rule_type == 7 and field.validation.args:
        arg = field.validation.args[0]
        if arg.isdigit():
            n = int(arg)
            sub = field.validation.subtype
            if sub == 200:
                min_k = max(min_k, n)
            elif sub == 201:
                max_k = min(max_k, n)
            elif sub == 202:
                min_k = max_k = n
    min_k = min(min_k, selectable_count)
    max_k = max(min_k, min(max_k, selectable_count))
    return min_k, max_k


def normalize_field_value(field: FormField, raw_value: Any) -> Any:
    """Normalize an AI-generated or user-overridden value into canonical field representation."""
    if raw_value is None or raw_value == "" or raw_value == []:
        if not field.required:
            return None
        # Required field must not remain empty
        raw_value = ""

    # Date and Time return structured parts dicts
    if field.raw_type == RawItemType.DATE:
        return _parse_date_parts(raw_value, field.include_year, field.include_time)
    if field.raw_type == RawItemType.TIME:
        return _parse_time_parts(raw_value, field.is_duration)

    selectable = [o.label for o in field.options if not o.is_other]

    # Multi-select: Checkboxes or Checkbox Grid
    if field.raw_type == RawItemType.CHECKBOXES or (
        field.raw_type == RawItemType.GRID and field.is_checkbox_grid
    ):
        if isinstance(raw_value, (list, tuple)):
            items = [str(v).strip() for v in raw_value if str(v).strip()]
        else:
            items = [p.strip() for p in re.split(r"[;\n]|,\s*", str(raw_value)) if p.strip()]

        matched: list[str] = []
        other_texts: list[str] = []
        for item in items:
            m = _match_option(item, selectable)
            if m and m not in matched:
                matched.append(m)
            elif field.has_other and item not in ("__other_option__",):
                other_texts.append(item)

        min_k, max_k = _checkbox_bounds(field, len(selectable) + (1 if field.has_other else 0))
        while len(matched) + (1 if other_texts else 0) < min_k and selectable:
            remaining = [s for s in selectable if s not in matched]
            if not remaining:
                break
            matched.append(remaining[0])
        if len(matched) > max_k:
            matched = matched[:max_k]

        if not matched and not other_texts and field.required and selectable:
            matched = [selectable[0]]

        if other_texts and field.has_other:
            return {"choices": matched, "other_text": ", ".join(other_texts)}
        return matched

    # Single-select: Radio, Dropdown, Linear Scale, Rating, Multiple Choice Grid
    if field.raw_type in (
        RawItemType.MULTIPLE_CHOICE,
        RawItemType.DROPDOWN,
        RawItemType.LINEAR_SCALE,
        RawItemType.RATING,
        RawItemType.GRID,
    ):
        cand = str(raw_value[0] if isinstance(raw_value, (list, tuple)) and raw_value else raw_value).strip()
        if isinstance(raw_value, dict) and "other_text" in raw_value:
            return {"choice": "__other_option__", "other_text": str(raw_value["other_text"]).strip()}
        matched = _match_option(cand, selectable)
        if matched is not None:
            return matched
        if field.has_other and cand:
            other_text = "Other" if cand == "__other_option__" else cand
            return {"choice": "__other_option__", "other_text": other_text}
        if selectable:
            return selectable[0]
        return cand

    # Free-text: Short Answer, Paragraph, Email
    text_val = str(raw_value[0] if isinstance(raw_value, list) and raw_value else raw_value).strip()
    is_placeholder = text_val.lower() in _PLACEHOLDER_TEXT_VALUES
    if is_placeholder and (field.required or is_program_field(field) or is_department_field(field)):
        academic_fb = fallback_academic_value(field)
        if academic_fb is not None:
            text_val = academic_fb
        elif not text_val and field.required:
            text_val = f"user.{random.randint(1000, 9999)}@gmail.com" if field.key == "emailAddress" else "N/A"
    elif not text_val and field.required:
        text_val = f"user.{random.randint(1000, 9999)}@gmail.com" if field.key == "emailAddress" else "N/A"
    repaired = _repair_text_for_rule(text_val, field.validation, field)
    if is_program_field(field):
        return abbreviate_program_name(repaired)
    return repaired


def build_submission_payload(
    schema: FormSchema,
    raw_answers: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> tuple[list[tuple[str, str]], dict[str, Any], list[int]]:
    """
    Walk the form's page graph using normalized answers, compute exact pageHistory,
    and return (form_tuples, human_readable_summary, visited_page_indices).
    """
    overrides = overrides or {}
    merged = dict(raw_answers)
    for k, v in overrides.items():
        if v is not None and v != "":
            merged[k] = v

    # Allow lookup by "entry.123", "123", or "emailAddress"
    def lookup_raw(field: FormField) -> Any:
        for candidate_key in (field.key, field.entry_id):
            if candidate_key in merged:
                return merged[candidate_key]
        if field.prefill_value is not None:
            return field.prefill_value
        return None

    if schema.form_kind == "custom_nextjs_survey":
        normalized_by_key: dict[str, Any] = {}
        for field in schema.fields:
            raw_val = lookup_raw(field)
            if raw_val == "__SKIP__" and not field.required:
                continue
            norm_val = normalize_field_value(field, raw_val)
            if norm_val is not None:
                normalized_by_key[field.key] = norm_val
        payload_dict, readable = build_custom_nextjs_payload(schema, normalized_by_key)
        visited_pages = [p.index for p in schema.pages]
        return [
            ("__custom_nextjs_payload__", json.dumps(payload_dict, ensure_ascii=False))
        ], readable, visited_pages

    form_tuples: list[tuple[str, str]] = []
    readable: dict[str, Any] = {}
    visited_pages: list[int] = []
    seen_pages: set[int] = set()

    current_page_idx = 0
    while 0 <= current_page_idx < len(schema.pages) and current_page_idx not in seen_pages:
        seen_pages.add(current_page_idx)
        visited_pages.append(current_page_idx)
        page = schema.pages[current_page_idx]
        next_page = page.default_next_page

        for field in page.fields:
            raw_val = lookup_raw(field)
            # Explicit "__SKIP__" override skips optional field
            if raw_val == "__SKIP__" and not field.required:
                continue

            norm_val = normalize_field_value(field, raw_val)
            if norm_val is None:
                continue

            if field.raw_type == RawItemType.DATE and isinstance(norm_val, dict):
                for part in ("year", "month", "day", "hour", "minute"):
                    if part in norm_val:
                        form_tuples.append((f"{field.key}_{part}", norm_val[part]))
                date_str = (
                    f"{norm_val['year']}-{norm_val['month']}-{norm_val['day']}"
                    if "year" in norm_val
                    else f"{norm_val['month']}-{norm_val['day']}"
                )
                if "hour" in norm_val:
                    date_str += f" {norm_val['hour']}:{norm_val['minute']}"
                readable[field.display_title] = date_str

            elif field.raw_type == RawItemType.TIME and isinstance(norm_val, dict):
                for part in ("hour", "minute", "second"):
                    if part in norm_val:
                        form_tuples.append((f"{field.key}_{part}", norm_val[part]))
                time_str = f"{norm_val['hour']}:{norm_val['minute']}"
                if "second" in norm_val:
                    time_str += f":{norm_val['second']}"
                readable[field.display_title] = time_str

            elif isinstance(norm_val, dict) and "choices" in norm_val:
                # Checkbox with Other
                for ch in norm_val["choices"]:
                    form_tuples.append((field.key, ch))
                form_tuples.append((field.key, "__other_option__"))
                form_tuples.append((f"{field.key}.other_option_response", norm_val["other_text"]))
                readable[field.display_title] = norm_val["choices"] + [
                    f"Other: {norm_val['other_text']}"
                ]

            elif isinstance(norm_val, dict) and norm_val.get("choice") == "__other_option__":
                # Multiple choice with Other
                form_tuples.append((field.key, "__other_option__"))
                form_tuples.append((f"{field.key}.other_option_response", norm_val["other_text"]))
                readable[field.display_title] = f"Other: {norm_val['other_text']}"

            elif isinstance(norm_val, list):
                for ch in norm_val:
                    form_tuples.append((field.key, str(ch)))
                readable[field.display_title] = norm_val

            else:
                val_str = str(norm_val)
                form_tuples.append((field.key, val_str))
                readable[field.display_title] = val_str

                # Check section branching rule on Multiple Choice or Dropdown
                for opt in field.options:
                    if opt.label == val_str and opt.next_page_index is not None:
                        next_page = opt.next_page_index
                        break

        if next_page < 0:
            break
        current_page_idx = next_page

    # Hidden Google Forms control fields
    if schema.fvv:
        form_tuples.append(("fvv", schema.fvv))
    if schema.fbzx:
        form_tuples.append(("fbzx", schema.fbzx))
    if schema.partial_response:
        form_tuples.append(("partialResponse", schema.partial_response))
    if visited_pages:
        form_tuples.append(("pageHistory", ",".join(str(p) for p in visited_pages)))

    return form_tuples, readable, visited_pages
