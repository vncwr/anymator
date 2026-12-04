"""Google Forms HTTP submitter and multi-signal confirmation verifier."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup

from gform.custom_nextjs import (
    DEFAULT_ROUTER_STATE_TREE,
    parse_nextjs_flight_action_result,
)
from gform.parser import DEFAULT_HEADERS, _extract_hidden_inputs
from gform.schema import FormSchema


@dataclass(slots=True)
class SubmissionResult:
    """Result of a single Google Form POST /formResponse attempt."""

    ok: bool
    status_code: int
    message: str
    errors: list[str] = field(default_factory=list)
    blocked: bool = False
    captcha_detected: bool = False
    final_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status_code": self.status_code,
            "message": self.message,
            "errors": list(self.errors),
            "blocked": self.blocked,
            "captcha_detected": self.captcha_detected,
            "final_url": self.final_url,
        }


VISIBLE_CONFIRMATION_TEXTS = (
    "your response has been recorded",
    "your response was recorded",
    "submit another response",
    "edit your response",
)

DOM_CONFIRMATION_MARKERS = (
    "freebirdformviewerviewresponseconfirmationmessage",
    "freebirdformviewerviewconfirmation",
    "vhw8eb",
)


def _extract_visible_text(soup: BeautifulSoup) -> str:
    clone = BeautifulSoup(str(soup), "html.parser")
    for tag in clone(["script", "style", "noscript"]):
        tag.decompose()
    return re.sub(r"\s+", " ", clone.get_text(" ", strip=True)).strip()


def verify_submission_response(
    status_code: int,
    final_url: str,
    response_html: str,
    expected_confirmation: str | None = None,
) -> SubmissionResult:
    """Verify whether Google Forms recorded the submission vs returning errors/gates/re-render."""
    lower_url = final_url.lower()
    lower_html = response_html.lower()

    if "accounts.google.com" in lower_url:
        return SubmissionResult(
            ok=False,
            status_code=status_code,
            message="Redirected to Google Sign-In; form requires authentication.",
            blocked=True,
            final_url=final_url,
        )

    if "g-recaptcha" in lower_html or "recaptcha/api" in lower_html:
        return SubmissionResult(
            ok=False,
            status_code=status_code,
            message="Google Forms presented a reCAPTCHA verification challenge; halting.",
            blocked=True,
            captcha_detected=True,
            final_url=final_url,
        )

    if "/closedform" in lower_url or "freebirdformviewerviewheaderformclosed" in lower_html:
        return SubmissionResult(
            ok=False,
            status_code=status_code,
            message="Form is closed and no longer accepting responses.",
            blocked=True,
            final_url=final_url,
        )

    if status_code >= 400:
        return SubmissionResult(
            ok=False,
            status_code=status_code,
            message=f"Google Forms returned HTTP {status_code}.",
            final_url=final_url,
        )

    soup = BeautifulSoup(response_html, "html.parser")
    visible_text = _extract_visible_text(soup)
    visible_lower = visible_text.lower()

    # 1. Explicit DOM validation alerts
    alerts: list[str] = []
    for node in soup.select('[role="alert"], .freebirdFormviewerViewResponseError'):
        txt = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
        if txt and txt not in alerts:
            alerts.append(txt)

    if alerts:
        return SubmissionResult(
            ok=False,
            status_code=status_code,
            message="Form validation rejected submission.",
            errors=alerts,
            final_url=final_url,
        )

    # 2. Check custom confirmation message (from FB_PUBLIC_LOAD_DATA_[1][2][0]) or default texts in visible DOM
    if expected_confirmation:
        norm_expected = re.sub(r"\s+", " ", expected_confirmation).strip().lower()
        if norm_expected and norm_expected in visible_lower:
            return SubmissionResult(
                ok=True,
                status_code=status_code,
                message=f"Confirmed: {expected_confirmation[:120]}",
                final_url=final_url,
            )

    if any(t in visible_lower for t in VISIBLE_CONFIRMATION_TEXTS) or any(
        cls in lower_html for cls in DOM_CONFIRMATION_MARKERS
    ):
        return SubmissionResult(
            ok=True,
            status_code=status_code,
            message="Confirmed: response recorded by Google Forms.",
            final_url=final_url,
        )

    # 3. Real form re-render check using visible form controls (never raw <script> tags)
    has_active_form = bool(
        soup.find("input", attrs={"name": "pageHistory"})
        or soup.find("form", action=re.compile(r"formResponse", re.I))
        or soup.select('div[role="listitem"]')
    )
    if has_active_form:
        snippet = visible_text[:240]
        return SubmissionResult(
            ok=False,
            status_code=status_code,
            message="Form re-rendered instead of showing confirmation.",
            errors=[f"Returned to form page: {snippet}"] if snippet else ["Form re-rendered without confirmation page."],
            final_url=final_url,
        )

    if status_code == 200 and "/formresponse" in lower_url:
        return SubmissionResult(
            ok=True,
            status_code=status_code,
            message="Submitted (HTTP 200 on /formResponse, no form re-rendered).",
            final_url=final_url,
        )

    return SubmissionResult(
        ok=False,
        status_code=status_code,
        message=f"Ambiguous response (HTTP {status_code}) without confirmation marker.",
        errors=[visible_text[:240]] if visible_text else [],
        final_url=final_url,
    )


def _submit_custom_nextjs_survey(
    schema: FormSchema,
    form_tuples: list[tuple[str, str]],
    timeout: float = 20.0,
) -> SubmissionResult:
    action_id = str(schema.custom_meta.get("action_id") or "").strip()
    origin = str(schema.custom_meta.get("origin") or "").strip()
    if not action_id:
        return SubmissionResult(
            ok=False,
            status_code=0,
            message="Missing Next.js Server Action ID for custom survey.",
            errors=["Missing action_id in schema.custom_meta."],
        )

    payload_json = "{}"
    for k, v in form_tuples:
        if k == "__custom_nextjs_payload__":
            payload_json = v
            break
    payload_obj = json.loads(payload_json)
    body_bytes = json.dumps([payload_obj], ensure_ascii=False).encode("utf-8")

    headers = {
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
        "Accept": "text/x-component",
        "Content-Type": "text/plain;charset=UTF-8",
        "Next-Action": action_id,
        "Next-Router-State-Tree": DEFAULT_ROUTER_STATE_TREE,
        "Origin": origin,
        "Referer": schema.view_url,
    }
    last_result: SubmissionResult | None = None
    for attempt in range(2):
        try:
            with httpx.Client(follow_redirects=True, timeout=timeout) as client:
                resp = client.post(schema.post_url, content=body_bytes, headers=headers)
            if resp.headers.get("x-nextjs-action-not-found") == "1":
                return SubmissionResult(
                    ok=False,
                    status_code=resp.status_code,
                    message="Next.js Server Action ID expired or changed; re-inspect the form URL.",
                    errors=["x-nextjs-action-not-found: 1"],
                    final_url=str(resp.url),
                )
            if resp.status_code in (429, 502, 503, 504) and attempt == 0:
                time.sleep(1.2)
                continue
            if resp.status_code >= 400:
                return SubmissionResult(
                    ok=False,
                    status_code=resp.status_code,
                    message=f"Custom Next.js survey returned HTTP {resp.status_code}.",
                    errors=[resp.text[:240]],
                    final_url=str(resp.url),
                )
            parsed = parse_nextjs_flight_action_result(resp.text)
            if parsed and parsed.get("ok") is True:
                return SubmissionResult(
                    ok=True,
                    status_code=resp.status_code,
                    message="Confirmed: Next.js submitSurvey returned ok=true.",
                    final_url=str(resp.url),
                )
            if parsed and parsed.get("ok") is False:
                err = str(parsed.get("error") or "Server action rejected submission.")
                return SubmissionResult(
                    ok=False,
                    status_code=resp.status_code,
                    message=err,
                    errors=[err],
                    final_url=str(resp.url),
                )
            return SubmissionResult(
                ok=False,
                status_code=resp.status_code,
                message="Unrecognized Next.js Server Action Flight response.",
                errors=[resp.text[:240]],
                final_url=str(resp.url),
            )
        except httpx.HTTPError as exc:
            last_result = SubmissionResult(
                ok=False,
                status_code=0,
                message=f"Network error during custom survey submission: {exc}",
                errors=[str(exc)],
            )
            if attempt == 0:
                time.sleep(1.2)
    assert last_result is not None
    return last_result


def submit_form_payload(
    schema: FormSchema,
    form_tuples: list[tuple[str, str]],
    fresh_session: bool = True,
    timeout: float = 20.0,
) -> SubmissionResult:
    """POST encoded `(key, value)` pairs to Google Forms or a custom Next.js Server Action."""
    if schema.form_kind == "custom_nextjs_survey":
        return _submit_custom_nextjs_survey(schema, form_tuples, timeout=timeout)
    headers = dict(DEFAULT_HEADERS)
    headers["Referer"] = schema.view_url
    headers["Origin"] = "https://docs.google.com"

    last_result: SubmissionResult | None = None
    for attempt in range(2):
        try:
            with httpx.Client(headers=headers, follow_redirects=True, timeout=timeout) as client:
                payload = list(form_tuples)
                if fresh_session:
                    view_resp = client.get(schema.view_url)
                    if "accounts.google.com" in str(view_resp.url).lower():
                        return SubmissionResult(
                            ok=False,
                            status_code=view_resp.status_code,
                            message="Redirected to Google Sign-In during session refresh.",
                            blocked=True,
                            final_url=str(view_resp.url),
                        )
                    hidden = _extract_hidden_inputs(view_resp.text)
                    fresh_fbzx = hidden.get("fbzx")
                    fresh_partial = hidden.get("partialResponse") or (
                        f'[null,null,"{fresh_fbzx}"]' if fresh_fbzx else None
                    )
                    if fresh_fbzx:
                        payload = [
                            (k, v)
                            for (k, v) in payload
                            if k not in ("fbzx", "partialResponse")
                        ]
                        payload.append(("fbzx", fresh_fbzx))
                        if fresh_partial:
                            payload.append(("partialResponse", fresh_partial))

                encoded_body = urlencode(payload).encode("utf-8")
                post_headers = {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}
                post_resp = client.post(schema.post_url, content=encoded_body, headers=post_headers)
                if post_resp.status_code in (429, 502, 503, 504) and attempt == 0:
                    time.sleep(1.2)
                    continue
                return verify_submission_response(
                    status_code=post_resp.status_code,
                    final_url=str(post_resp.url),
                    response_html=post_resp.text,
                    expected_confirmation=schema.confirmation_message,
                )
        except httpx.HTTPError as exc:
            last_result = SubmissionResult(
                ok=False,
                status_code=0,
                message=f"Network error during submission: {exc}",
                errors=[str(exc)],
            )
            if attempt == 0:
                time.sleep(1.2)
    assert last_result is not None
    return last_result


def should_attempt_ai_repair(res: SubmissionResult) -> bool:
    """Return True only when a rejection reflects answer validation rather than transport or action-ID config errors."""
    if res.ok or res.blocked or not res.errors:
        return False
    if res.status_code <= 0 or res.status_code >= 500:
        return False
    if "x-nextjs-action-not-found: 1" in res.errors or "Missing action_id in schema.custom_meta." in res.errors:
        return False
    return True
