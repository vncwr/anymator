"""Adapter for custom Next.js App Router survey sites using `submitSurvey` Server Actions."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from bs4 import BeautifulSoup

from gform.schema import (
    EmailMode,
    FormField,
    FormOption,
    FormPage,
    FormSchema,
    RawItemType,
    ValidationRule,
)

DEFAULT_ROUTER_STATE_TREE = quote('["",{"children":["__PAGE__",{}]},null,null,true]', safe="")


def _extract_js_literal(source: str, start_idx: int) -> tuple[str, int] | None:
    """Extract a balanced `[...]` or `{...}` JS literal starting at `start_idx`."""
    if start_idx < 0 or start_idx >= len(source):
        return None
    open_ch = source[start_idx]
    close_ch = "]" if open_ch == "[" else "}" if open_ch == "{" else ""
    if not close_ch:
        return None

    depth = 0
    in_str: str | None = None
    escaped = False
    for idx in range(start_idx, len(source)):
        ch = source[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return source[start_idx : idx + 1], idx + 1
    return None


def _js_object_to_json(js_literal: str) -> Any:
    """Convert a simple minified JS object/array literal (unquoted keys, !0/!1) to Python data."""
    text = js_literal
    # Convert JS booleans !0 / !1 outside strings
    out: list[str] = []
    i = 0
    in_str: str | None = None
    escaped = False
    while i < len(text):
        ch = text[i]
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = ch
            out.append('"')
            i += 1
            continue
        if text[i : i + 2] == "!0":
            out.append("true")
            i += 2
            continue
        if text[i : i + 2] == "!1":
            out.append("false")
            i += 2
            continue
        out.append(ch)
        i += 1

    normalized = "".join(out)
    # Quote unquoted JS identifier object keys like `{key:"yearLevel",number:5}`
    normalized = re.sub(r'([{\[,]\s*)([A-Za-z_$][A-Za-z0-9_$]*)\s*:', r'\1"\2":', normalized)
    return json.loads(normalized)


def _find_survey_chunk_and_action(
    base_url: str, page_html: str, client: httpx.Client
) -> tuple[str, str] | None:
    """Locate the Next.js chunk defining the `submitSurvey` Server Action."""
    scripts = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', page_html)
    for src in scripts:
        if "/_next/static/chunks/" not in src:
            continue
        chunk_url = str(httpx.URL(base_url).join(src))
        resp = client.get(chunk_url)
        if resp.status_code != 200:
            continue
        m = re.search(
            r'createServerReference\)\(\s*["\']([0-9a-fA-F]{32,})["\']\s*,[^,]+,[^,]+,[^,]+,\s*["\']submitSurvey["\']\s*\)',
            resp.text,
        )
        if m:
            return resp.text, m.group(1)
    return None


def parse_custom_nextjs_survey(
    source_url: str,
    resolved_url: str,
    page_html: str,
    chunk_text: str,
    action_id: str,
) -> FormSchema:
    """Parse a custom Next.js `submitSurvey` survey into a unified FormSchema."""
    soup = BeautifulSoup(page_html, "html.parser")
    title_tag = soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else "Custom Next.js Survey"
    meta_desc = soup.find("meta", attrs={"name": "description"})
    description = meta_desc.get("content", "").strip() if meta_desc else None

    # Extract profile choice array: `[{key:"yearLevel",number:5,label:"Year Level",options:[...]},...]`
    profile_choices: list[dict[str, Any]] = []
    m_prof = re.search(r'(\[\{\s*key\s*:\s*["\']yearLevel["\'])', chunk_text)
    if m_prof:
        extracted = _extract_js_literal(chunk_text, m_prof.start(1))
        if extracted:
            profile_choices = _js_object_to_json(extracted[0])

    # Extract rating scale array: `[{value:4,label:"Always"},...]`
    scale_defs: list[dict[str, Any]] = []
    m_scale = re.search(r'(\[\{\s*value\s*:\s*\d+\s*,\s*label\s*:)', chunk_text)
    if m_scale:
        extracted = _extract_js_literal(chunk_text, m_scale.start(1))
        if extracted:
            scale_defs = _js_object_to_json(extracted[0])
    if not scale_defs:
        scale_defs = [
            {"value": 4, "label": "Always"},
            {"value": 3, "label": "Often"},
            {"value": 2, "label": "Seldom"},
            {"value": 1, "label": "Never"},
        ]

    scale_options = [f"{s['value']} - {s['label']}" for s in scale_defs]

    # Extract rating sections: `[{id:"s1",roman:"I",title:"...",items:[...]}]`
    sections: list[dict[str, Any]] = []
    m_sec = re.search(r'(\[\{\s*id\s*:\s*["\']s1["\']\s*,\s*roman\s*:)', chunk_text)
    if m_sec:
        extracted = _extract_js_literal(chunk_text, m_sec.start(1))
        if extracted:
            sections = _js_object_to_json(extracted[0])

    pages: list[FormPage] = []
    all_fields: list[FormField] = []

    # Page 0: Profile of the Respondents
    profile_fields: list[FormField] = [
        FormField(
            entry_id="name",
            key="name",
            title="1. Name (Optional)",
            description="Writing your name is optional.",
            raw_type=RawItemType.SHORT_ANSWER,
            type_name="Short Answer",
            page_index=0,
            section_title="Profile of the Respondents",
            required=False,
        ),
        FormField(
            entry_id="email",
            key="email",
            title="2. Email",
            raw_type=RawItemType.SHORT_ANSWER,
            type_name="Email Address",
            page_index=0,
            section_title="Profile of the Respondents",
            required=True,
            validation=ValidationRule(
                rule_type=2,
                subtype=1,
                args=[],
                description="Valid email address",
            ),
        ),
        FormField(
            entry_id="age",
            key="age",
            title="3. Age",
            raw_type=RawItemType.SHORT_ANSWER,
            type_name="Short Answer",
            page_index=0,
            section_title="Profile of the Respondents",
            required=True,
            validation=ValidationRule(
                rule_type=1,
                subtype=7,
                args=["10", "99"],
                description="Two-digit age (10..99)",
            ),
        ),
        FormField(
            entry_id="program",
            key="program",
            title="4. Program / Course",
            raw_type=RawItemType.SHORT_ANSWER,
            type_name="Short Answer",
            page_index=0,
            section_title="Profile of the Respondents",
            required=True,
        ),
    ]

    for ch in profile_choices:
        profile_fields.append(
            FormField(
                entry_id=str(ch["key"]),
                key=str(ch["key"]),
                title=f"{ch['number']}. {ch['label']}",
                raw_type=RawItemType.MULTIPLE_CHOICE,
                type_name="Multiple Choice",
                page_index=0,
                section_title="Profile of the Respondents",
                required=True,
                options=[FormOption(label=str(o)) for o in ch.get("options", [])],
            )
        )

    pages.append(
        FormPage(
            index=0,
            section_id=0,
            title="Profile of the Respondents",
            default_next_page=1 if sections else -1,
            fields=profile_fields,
        )
    )
    all_fields.extend(profile_fields)

    # Pages 1..N: Rating Sections
    for idx, sec in enumerate(sections, start=1):
        sec_title = f"{sec.get('roman', idx)}. {sec.get('title', 'Section')}"
        sec_fields: list[FormField] = []
        for item in sec.get("items", []):
            item_id = str(item["id"])
            sec_fields.append(
                FormField(
                    entry_id=f"rating:{item_id}",
                    key=f"rating:{item_id}",
                    title=sec_title,
                    row_label=f"{item_id} {item['text']}",
                    raw_type=RawItemType.GRID,
                    type_name="Likert Rating (1-4)",
                    page_index=idx,
                    section_title=sec_title,
                    required=True,
                    options=[FormOption(label=lbl) for lbl in scale_options],
                )
            )
        pages.append(
            FormPage(
                index=idx,
                section_id=idx,
                title=sec_title,
                default_next_page=idx + 1,
                fields=sec_fields,
            )
        )
        all_fields.extend(sec_fields)

    # Final Page: Comments / Suggestions
    comments_idx = len(pages)
    comments_field = FormField(
        entry_id="comments",
        key="comments",
        title="Comments / Suggestions (Optional)",
        raw_type=RawItemType.PARAGRAPH,
        type_name="Paragraph",
        page_index=comments_idx,
        section_title="Comments / Suggestions",
        required=False,
    )
    pages.append(
        FormPage(
            index=comments_idx,
            section_id=comments_idx,
            title="Comments / Suggestions",
            default_next_page=-1,
            fields=[comments_field],
        )
    )
    all_fields.append(comments_field)

    parsed_url = urlparse(resolved_url)
    origin = f"{parsed_url.scheme}://{parsed_url.netloc}"
    post_url = f"{origin}{parsed_url.path or '/'}"

    return FormSchema(
        source_url=source_url,
        resolved_url=resolved_url,
        view_url=resolved_url,
        post_url=post_url,
        title=title,
        description=description,
        confirmation_message="Thank you very much for your time and cooperation.",
        email_mode=EmailMode.NONE,
        fbzx="",
        fvv="",
        partial_response="",
        pages=pages,
        fields=all_fields,
        form_kind="custom_nextjs_survey",
        custom_meta={
            "action_id": action_id,
            "action_name": "submitSurvey",
            "origin": origin,
            "scale_map": {f"{s['value']} - {s['label']}": int(s["value"]) for s in scale_defs},
            "valid_scale_values": [int(s["value"]) for s in scale_defs],
        },
        warnings=[
            f"Detected custom Next.js Server Action survey (submitSurvey: {action_id[:12]}...); using direct HTTP Server Action transport."
        ],
    )


def fetch_custom_nextjs_survey(
    url: str,
    resolved_url: str,
    page_html: str,
    client: httpx.Client,
) -> FormSchema | None:
    """Detect and parse a custom Next.js `submitSurvey` web form; returns None if not matched."""
    found = _find_survey_chunk_and_action(resolved_url, page_html, client)
    if not found:
        return None
    chunk_text, action_id = found
    return parse_custom_nextjs_survey(url, resolved_url, page_html, chunk_text, action_id)


def build_custom_nextjs_payload(
    schema: FormSchema,
    normalized_by_key: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the exact `submitSurvey` JSON payload and human-readable summary."""
    scale_map: dict[str, int] = schema.custom_meta.get("scale_map", {})
    ratings: dict[str, int] = {}

    age_raw = str(normalized_by_key.get("age") or "20")
    m_age = re.search(r"\d{2}", age_raw)
    age_num = int(m_age.group(0)) if m_age else 20

    payload: dict[str, Any] = {
        "name": str(normalized_by_key.get("name") or ""),
        "email": str(normalized_by_key.get("email") or "respondent@gmail.com"),
        "age": age_num,
        "program": str(normalized_by_key.get("program") or "BSCS"),
        "yearLevel": str(normalized_by_key.get("yearLevel") or "1st Year"),
        "device": str(normalized_by_key.get("device") or "Laptop"),
        "os": str(normalized_by_key.get("os") or "Windows"),
        "days": str(normalized_by_key.get("days") or "3–4 days"),
        "ratings": ratings,
        "comments": str(normalized_by_key.get("comments") or ""),
    }

    readable: dict[str, Any] = {}
    for f in schema.fields:
        val = normalized_by_key.get(f.key)
        if f.key.startswith("rating:"):
            item_id = f.key.split(":", 1)[1]
            label_str = str(val or "")
            if label_str in scale_map:
                ratings[item_id] = scale_map[label_str]
                readable[f.display_title] = label_str
            else:
                m_num = re.search(r"[1-4]", label_str)
                num_val = int(m_num.group(0)) if m_num else 3
                ratings[item_id] = num_val
                readable[f.display_title] = label_str or str(num_val)
        elif val not in (None, ""):
            readable[f.display_title] = val

    return payload, readable


def parse_nextjs_flight_action_result(body_text: str) -> dict[str, Any] | None:
    """Extract the returned JSON object (e.g. `{'ok': true}`) from Next.js Flight response text."""
    for line in body_text.splitlines():
        if ":" not in line:
            continue
        _, rest = line.split(":", 1)
        rest = rest.strip()
        if not rest.startswith("{"):
            continue
        try:
            obj = json.loads(rest)
            if isinstance(obj, dict) and ("ok" in obj or "error" in obj):
                return obj
        except json.JSONDecodeError:
            continue
    return None
