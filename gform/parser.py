"""Google Forms HTML fetcher and FB_PUBLIC_LOAD_DATA_ schema parser."""

from __future__ import annotations

import html as html_lib
import ipaddress
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup

from gform.custom_nextjs import fetch_custom_nextjs_survey

from gform.schema import (
    TYPE_LABELS,
    EmailMode,
    FormField,
    FormOption,
    FormPage,
    FormSchema,
    RawItemType,
    ValidationRule,
)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

ALLOWED_HOSTS = {"docs.google.com", "forms.gle"}


class FormParseError(RuntimeError):
    """Raised when a Google Form URL cannot be fetched or parsed."""


def _is_disallowed_private_host(host: str) -> bool:
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        return False


def normalize_form_url(raw_url: str) -> tuple[str, dict[str, list[str]]]:
    """Normalize a Google Form URL or custom public survey URL and extract prefill hints."""
    url = raw_url.strip()
    if not url:
        raise FormParseError("Form URL is empty.")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host or _is_disallowed_private_host(host):
        raise FormParseError(f"Unsupported or private host '{host}'.")

    prefills: dict[str, list[str]] = {}
    if parsed.query:
        for k, vals in parse_qs(parsed.query, keep_blank_values=False).items():
            if k.startswith("entry.") or k == "emailAddress":
                prefills[k] = vals

    if host not in ALLOWED_HOSTS:
        return url, prefills

    if host == "forms.gle":
        return url, prefills

    if "/forms/" not in parsed.path:
        raise FormParseError("URL does not look like a Google Form (/forms/...).")

    # Convert /edit, /formResponse, or /prefill into /viewform while preserving query prefill params
    clean_path = re.sub(r"/(edit|formResponse|prefill)(/.*)?$", "/viewform", parsed.path)
    if not clean_path.endswith("/viewform") and not clean_path.endswith("/closedform"):
        clean_path = clean_path.rstrip("/") + "/viewform"

    normalized = f"{parsed.scheme}://{parsed.netloc}{clean_path}"
    if parsed.query:
        normalized += f"?{parsed.query}"
    return normalized, prefills


def build_post_url(resolved_view_url: str) -> str:
    """Derive the /formResponse submission endpoint from a resolved viewform URL."""
    base = resolved_view_url.split("?", 1)[0].split("#", 1)[0]
    post_url = re.sub(r"/(viewform|edit|prefill|closedform)(/.*)?$", "/formResponse", base)
    if not post_url.endswith("/formResponse"):
        post_url = post_url.rstrip("/") + "/formResponse"
    return post_url


def extract_fb_public_load_data(page_html: str) -> list[Any] | None:
    """Extract and decode the FB_PUBLIC_LOAD_DATA_ JSON array from Google Form HTML."""
    marker = re.search(r"(?:var\s+)?FB_PUBLIC_LOAD_DATA_\s*=\s*", page_html)
    if not marker:
        return None
    start = page_html.find("[", marker.end())
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    try:
        parsed, _ = decoder.raw_decode(page_html, start)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, list) else None


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return html_lib.unescape(text)


def _describe_validation(rule_type: int, subtype: int, args: list[str], error_msg: str) -> str:
    base = ""
    if rule_type == 1:
        num_labels = {
            1: f"Number > {args[0]}" if args else "Number greater than",
            2: f"Number >= {args[0]}" if args else "Number >= threshold",
            3: f"Number < {args[0]}" if args else "Number less than",
            4: f"Number <= {args[0]}" if args else "Number <= threshold",
            5: f"Number == {args[0]}" if args else "Number equal to",
            6: f"Number != {args[0]}" if args else "Number not equal to",
            7: f"Number between {args[0]} and {args[1]}" if len(args) >= 2 else "Number in range",
            8: f"Number not between {args[0]} and {args[1]}" if len(args) >= 2 else "Number outside range",
            9: "Must be a valid number",
            10: "Must be a whole number (integer)",
        }
        base = num_labels.get(subtype, f"Number rule ({subtype}: {args})")
    elif rule_type == 2:
        text_labels = {
            1: "Valid email address",
            2: "Valid URL",
            3: f"Text contains '{args[0]}'" if (args and args[0]) else "Text validation",
            4: f"Text does not contain '{args[0]}'" if (args and args[0]) else "Text exclusion",
            100: f"Text contains '{args[0]}'" if (args and args[0]) else "Text validation",
            101: f"Text does not contain '{args[0]}'" if (args and args[0]) else "Text exclusion",
            102: "Valid email address",
            103: "Valid URL",
        }
        base = text_labels.get(subtype, f"Text rule ({subtype}: {args})")
    elif rule_type == 4:
        base = f"Regex rule ({subtype}): {args[0]}" if args else f"Regex rule ({subtype})"
    elif rule_type == 6:
        base = f"Length rule ({subtype}): {', '.join(args)}" if args else f"Length rule ({subtype})"
    elif rule_type == 7:
        chk_labels = {
            200: f"Select at least {args[0]}" if args else "Select at least N",
            201: f"Select at most {args[0]}" if args else "Select at most N",
            202: f"Select exactly {args[0]}" if args else "Select exact count",
        }
        base = chk_labels.get(subtype, f"Checkbox count rule ({subtype}: {args})")
    else:
        base = f"Validation type {rule_type}/{subtype}: {args}"

    if error_msg:
        return f"{base} (hint: {error_msg})"
    return base


def _parse_validation(sub_entry: list[Any]) -> ValidationRule | None:
    if len(sub_entry) <= 4 or not isinstance(sub_entry[4], list) or not sub_entry[4]:
        return None
    raw_rule = sub_entry[4][0]
    if not isinstance(raw_rule, list) or len(raw_rule) < 2:
        return None
    try:
        rule_type = int(raw_rule[0])
        subtype = int(raw_rule[1])
    except (TypeError, ValueError):
        return None
    raw_args = raw_rule[2] if len(raw_rule) > 2 and isinstance(raw_rule[2], list) else []
    args = [str(a) for a in raw_args if a is not None]
    err_msg = _clean_text(raw_rule[3]) if len(raw_rule) > 3 and raw_rule[3] else ""
    desc = _describe_validation(rule_type, subtype, args, err_msg)
    return ValidationRule(
        rule_type=rule_type,
        subtype=subtype,
        args=args,
        error_message=err_msg,
        description=desc,
    )


def _extract_hidden_inputs(page_html: str) -> dict[str, str]:
    soup = BeautifulSoup(page_html, "html.parser")
    hidden: dict[str, str] = {}
    for inp in soup.find_all("input", attrs={"type": "hidden"}):
        name = inp.get("name")
        if name:
            hidden[str(name)] = str(inp.get("value") or "")
    return hidden


def _detect_html_blockers(final_url: str, page_html: str) -> list[str]:
    blockers: list[str] = []
    lower_url = final_url.lower()
    lower_html = page_html.lower()

    if "accounts.google.com" in lower_url:
        blockers.append(
            "Form requires Google account sign-in (domain-restricted or 'Limit to 1 response')."
        )
    if "/closedform" in lower_url or "freebirdformviewerviewheaderformclosed" in lower_html:
        blockers.append("Form is closed and no longer accepting responses.")
    if "no longer accepting responses" in lower_html:
        if not any("closed" in b.lower() for b in blockers):
            blockers.append("Form is closed and no longer accepting responses.")
    if "g-recaptcha" in lower_html or "recaptcha/api" in lower_html:
        blockers.append("Form contains a CAPTCHA challenge; automated submission is disabled.")
    return blockers


def parse_form_html(
    source_url: str,
    resolved_url: str,
    page_html: str,
    prefills: dict[str, list[str]] | None = None,
) -> FormSchema:
    """Parse a Google Form schema directly from fetched HTML without network calls."""
    prefills = prefills or {}
    blockers = _detect_html_blockers(resolved_url, page_html)
    warnings: list[str] = []
    unsupported_types: list[int] = []

    raw_data = extract_fb_public_load_data(page_html)
    if not raw_data or len(raw_data) < 2 or not isinstance(raw_data[1], list):
        if blockers:
            return FormSchema(
                source_url=source_url,
                resolved_url=resolved_url,
                view_url=resolved_url,
                post_url=build_post_url(resolved_url),
                title="Blocked Google Form",
                description=None,
                confirmation_message=None,
                email_mode=EmailMode.NONE,
                fbzx="",
                fvv="1",
                partial_response="",
                pages=[],
                fields=[],
                blockers=blockers,
                warnings=warnings,
            )
        raise FormParseError(
            "Could not locate FB_PUBLIC_LOAD_DATA_ in the page. Ensure this is an accessible public Google Form."
        )

    body = raw_data[1]
    raw_items = body[1] if len(body) > 1 and isinstance(body[1], list) else []
    raw_top_title = _clean_text(raw_data[3]) if len(raw_data) > 3 and raw_data[3] else ""
    raw_header_title = _clean_text(body[8]) if len(body) > 8 and body[8] else ""
    raw_desc = _clean_text(body[0]) if body[0] else ""
    title = raw_header_title or raw_top_title or raw_desc or "Untitled Google Form"
    description = raw_desc if (raw_desc and raw_desc != title) else None
    confirmation_message: str | None = None
    if len(body) > 2 and isinstance(body[2], list) and body[2] and body[2][0]:
        confirmation_message = _clean_text(body[2][0]) or None

    email_mode = EmailMode.NONE
    if len(body) > 10 and isinstance(body[10], list) and len(body[10]) > 6 and body[10][6] is not None:
        try:
            email_mode = EmailMode(int(body[10][6]))
        except ValueError:
            email_mode = EmailMode.NONE

    hidden = _extract_hidden_inputs(page_html)
    if 'name="emailAddress"' in page_html and email_mode == EmailMode.NONE:
        email_mode = EmailMode.RESPONDER_INPUT

    if email_mode == EmailMode.VERIFIED_GOOGLE_ACCOUNT:
        blockers.append(
            "Form collects verified Google account emails (Google Sign-In required)."
        )

    fbzx = hidden.get("fbzx", "")
    fvv = hidden.get("fvv", "1") or "1"
    partial_response = hidden.get("partialResponse", f'[null,null,"{fbzx}"]' if fbzx else "")

    # Step 1: Split raw items into logical pages based on SECTION_HEADER (type 8)
    raw_pages: list[tuple[int | None, str, str | None, int | None, list[Any]]] = []
    cur_section_id: int | None = None
    cur_title = "Page 1"
    cur_desc: str | None = None
    cur_next_raw: int | None = None
    cur_items: list[Any] = []

    for item in raw_items:
        if not isinstance(item, list) or len(item) < 4:
            continue
        item_type = item[3]
        if item_type == RawItemType.SECTION_HEADER:
            # Every Google Forms SECTION_HEADER (type 8) starts a new page after Page 0 (even when Page 0
            # is an intro/cover letter with 0 questions), so always flush the preceding page to keep pageHistory exact.
            raw_pages.append((cur_section_id, cur_title, cur_desc, cur_next_raw, cur_items))
            cur_items = []
            cur_section_id = item[0] if isinstance(item[0], int) else None
            cur_title = _clean_text(item[1]) or f"Section {len(raw_pages) + 1}"
            cur_desc = _clean_text(item[2]) or None
            cur_next_raw = item[5] if len(item) > 5 and isinstance(item[5], int) else None
        else:
            cur_items.append(item)

    if raw_pages or cur_items or cur_section_id is not None:
        raw_pages.append((cur_section_id, cur_title, cur_desc, cur_next_raw, cur_items))

    if not raw_pages:
        raw_pages.append((None, "Page 1", None, None, []))

    section_id_to_page: dict[int, int] = {
        sec_id: idx for idx, (sec_id, _, _, _, _) in enumerate(raw_pages) if sec_id is not None
    }

    # Step 2: Convert each page and its items into typed FormPage / FormField objects
    pages: list[FormPage] = []
    all_fields: list[FormField] = []
    page_count = len(raw_pages)

    for page_idx, (sec_id, p_title, p_desc, raw_next, items) in enumerate(raw_pages):
        next_seq = page_idx + 1 if page_idx + 1 < page_count else -1
        # Google Forms action codes: None or -2 = continue to next section; -3 = submit form; >0 = target section ID
        if raw_next in (None, -2):
            default_next = next_seq
        elif raw_next == -3 or raw_next <= 0 or (sec_id is not None and raw_next == sec_id):
            default_next = -1
        else:
            default_next = section_id_to_page.get(raw_next, next_seq)

        page_obj = FormPage(
            index=page_idx,
            section_id=sec_id,
            title=p_title,
            description=p_desc,
            default_next_page=default_next,
        )

        # Prepend emailAddress field on page 0 when responder email input is enabled
        if page_idx == 0 and email_mode == EmailMode.RESPONDER_INPUT:
            email_field = FormField(
                entry_id="emailAddress",
                key="emailAddress",
                title="Email Address",
                description="Collected automatically by Google Forms email setting.",
                raw_type=RawItemType.SHORT_ANSWER,
                type_name="Email Address",
                page_index=0,
                section_title=p_title,
                required=True,
                validation=ValidationRule(
                    rule_type=2,
                    subtype=1,
                    args=[],
                    error_message="",
                    description="Valid email address",
                ),
                prefill_value=prefills.get("emailAddress", [None])[0],
            )
            page_obj.fields.append(email_field)
            all_fields.append(email_field)

        for item in items:
            item_title = _clean_text(item[1]) or "Untitled"
            item_desc = _clean_text(item[2]) or None
            raw_type = int(item[3]) if item[3] is not None else -1

            if raw_type in (RawItemType.TITLE_DESCRIPTION, RawItemType.IMAGE, RawItemType.VIDEO):
                snippet = f"[{TYPE_LABELS.get(raw_type, 'Info')}] {item_title}"
                if item_desc:
                    snippet += f": {item_desc}"
                page_obj.context_blocks.append(snippet)
                continue

            sub_entries = item[4] if len(item) > 4 and isinstance(item[4], list) else None
            if not sub_entries:
                continue

            if raw_type == RawItemType.FILE_UPLOAD:
                req = any(len(s) > 2 and s[2] == 1 for s in sub_entries if isinstance(s, list))
                if req:
                    blockers.append(
                        f"Question '{item_title}' is a required File Upload (requires authenticated Google Drive upload)."
                    )
                else:
                    warnings.append(
                        f"Optional File Upload question '{item_title}' will be skipped because Drive uploads require sign-in."
                    )
                continue

            if raw_type not in TYPE_LABELS and raw_type not in unsupported_types:
                unsupported_types.append(raw_type)
                warnings.append(
                    f"Question '{item_title}' uses uncatalogued Google Form type code {raw_type}; attempting best-effort handling."
                )

            # For GRID items, Google sometimes puts column options only on the first row or on every row
            shared_grid_options: list[FormOption] = []
            if raw_type == RawItemType.GRID:
                for s in sub_entries:
                    if isinstance(s, list) and len(s) > 1 and isinstance(s[1], list) and s[1]:
                        shared_grid_options = [
                            FormOption(label=_clean_text(o[0]))
                            for o in s[1]
                            if isinstance(o, list) and len(o) > 0 and o[0] is not None
                        ]
                        if shared_grid_options:
                            break

            for sub in sub_entries:
                if not isinstance(sub, list) or not sub:
                    continue
                entry_id = str(sub[0])
                entry_key = f"entry.{entry_id}"
                required = bool(len(sub) > 2 and sub[2] == 1)

                row_label: str | None = None
                scale_low: str | None = None
                scale_high: str | None = None
                is_checkbox_grid = False

                if raw_type == RawItemType.GRID:
                    if len(sub) > 3 and isinstance(sub[3], list) and sub[3]:
                        row_label = " - ".join(_clean_text(x) for x in sub[3] if x is not None) or None
                    is_checkbox_grid = bool(
                        len(sub) > 11 and isinstance(sub[11], list) and sub[11] and sub[11][0]
                    )
                elif raw_type in (RawItemType.LINEAR_SCALE, RawItemType.RATING):
                    if len(sub) > 3 and isinstance(sub[3], list):
                        if len(sub[3]) >= 1 and sub[3][0] is not None:
                            scale_low = _clean_text(sub[3][0])
                        if len(sub[3]) >= 2 and sub[3][1] is not None:
                            scale_high = _clean_text(sub[3][1])

                options: list[FormOption] = []
                has_other = False
                raw_opts = sub[1] if len(sub) > 1 else None
                if isinstance(raw_opts, list):
                    for opt in raw_opts:
                        if not isinstance(opt, list) or not opt:
                            continue
                        is_other = len(opt) > 4 and bool(opt[4] == 1)
                        if is_other:
                            has_other = True
                            opt_label = "__other_option__"
                        else:
                            opt_label = _clean_text(opt[0])
                        if not opt_label and not is_other:
                            continue
                        opt_next: int | None = None
                        if len(opt) > 2 and isinstance(opt[2], int):
                            if opt[2] == -2:
                                opt_next = next_seq
                            elif opt[2] == -3 or opt[2] <= 0:
                                opt_next = -1
                            else:
                                opt_next = section_id_to_page.get(opt[2], next_seq)
                        options.append(
                            FormOption(label=opt_label, is_other=is_other, next_page_index=opt_next)
                        )
                elif raw_type == RawItemType.RATING:
                    max_stars = raw_opts if isinstance(raw_opts, int) and 2 <= raw_opts <= 10 else 5
                    options = [FormOption(label=str(i)) for i in range(1, max_stars + 1)]

                if raw_type == RawItemType.GRID and not options and shared_grid_options:
                    options = [FormOption(label=o.label) for o in shared_grid_options]

                include_time = False
                include_year = True
                if raw_type == RawItemType.DATE and len(sub) > 7 and isinstance(sub[7], list):
                    if len(sub[7]) >= 1:
                        include_time = bool(sub[7][0])
                    if len(sub[7]) >= 2:
                        include_year = bool(sub[7][1])

                is_duration = False
                if raw_type == RawItemType.TIME and len(sub) > 6 and isinstance(sub[6], list):
                    if len(sub[6]) >= 1:
                        is_duration = bool(sub[6][0])

                type_name = TYPE_LABELS.get(raw_type, f"Unknown ({raw_type})")
                if raw_type == RawItemType.GRID:
                    type_name = "Checkbox Grid" if is_checkbox_grid else "Multiple Choice Grid"
                elif raw_type == RawItemType.DATE and include_time:
                    type_name = "Date & Time"
                elif raw_type == RawItemType.TIME and is_duration:
                    type_name = "Duration"

                prefill_vals = prefills.get(entry_key)
                prefill_val = prefill_vals[0] if prefill_vals else None

                field_obj = FormField(
                    entry_id=entry_id,
                    key=entry_key,
                    title=item_title,
                    row_label=row_label,
                    description=item_desc,
                    raw_type=raw_type,
                    type_name=type_name,
                    page_index=page_idx,
                    section_title=p_title,
                    required=required,
                    options=options,
                    has_other=has_other,
                    is_checkbox_grid=is_checkbox_grid,
                    scale_low_label=scale_low,
                    scale_high_label=scale_high,
                    include_year=include_year,
                    include_time=include_time,
                    is_duration=is_duration,
                    validation=_parse_validation(sub),
                    prefill_value=prefill_val,
                )
                page_obj.fields.append(field_obj)
                all_fields.append(field_obj)

        pages.append(page_obj)

    return FormSchema(
        source_url=source_url,
        resolved_url=resolved_url,
        view_url=resolved_url.split("#", 1)[0],
        post_url=build_post_url(resolved_url),
        title=title,
        description=description,
        confirmation_message=confirmation_message,
        email_mode=email_mode,
        fbzx=fbzx,
        fvv=fvv,
        partial_response=partial_response,
        pages=pages,
        fields=all_fields,
        blockers=blockers,
        warnings=warnings,
        unsupported_types=unsupported_types,
    )


def fetch_and_parse_form(url: str, timeout: float = 20.0) -> tuple[FormSchema, httpx.Cookies]:
    """Fetch a Google Form or custom Next.js survey URL and return its parsed schema and cookies."""
    view_url, prefills = normalize_form_url(url)
    host = (urlparse(view_url).hostname or "").lower()
    try:
        with httpx.Client(
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
            timeout=timeout,
        ) as client:
            resp = client.get(view_url)
            resolved_url = str(resp.url)
            resolved_host = (urlparse(resolved_url).hostname or "").lower()
            if resp.status_code >= 400 and "accounts.google.com" not in resolved_url:
                raise FormParseError(
                    f"Target returned HTTP {resp.status_code} for {resolved_url}."
                )
            if resolved_host in ALLOWED_HOSTS or "accounts.google.com" in resolved_url:
                schema = parse_form_html(url, resolved_url, resp.text, prefills=prefills)
                return schema, resp.cookies

            custom_schema = fetch_custom_nextjs_survey(url, resolved_url, resp.text, client)
            if custom_schema is not None:
                return custom_schema, resp.cookies

            raise FormParseError(
                f"Unsupported target at {resolved_url}: neither a public Google Form nor a recognized Next.js submitSurvey form."
            )
    except httpx.HTTPError as exc:
        raise FormParseError(f"Network error while fetching form: {exc}") from exc
