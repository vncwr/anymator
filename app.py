"""Flask web application server with access key auth, admin portal, and Vercel support."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from flask import Flask, Response, jsonify, make_response, request, send_from_directory, stream_with_context
from werkzeug.exceptions import HTTPException

from gform.admin_rag import answer_admin_rag
from gform.ai_engine import (
    PROVIDER_CATALOG,
    AIConfig,
    AIProviderError,
    default_ai_settings,
    generate_answer_batch,
    list_ollama_models,
    repair_answers_with_ai,
    test_ai_provider,
)
from gform.auth import (
    AuthError,
    AuthManager,
    KeyRecord,
    extract_access_key_from_request,
    extract_client_ip,
    extract_user_agent,
)
from gform.parser import FormParseError, _is_disallowed_private_host, fetch_and_parse_form
from gform.runner import JobManager, export_records_csv
from gform.schema import FormSchema
from gform.storage import SQLStore
from gform.submitter import should_attempt_ai_repair, submit_form_payload
from gform.validator import build_submission_payload

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def _load_dotenv(env_path: Path) -> None:
    """Populate unset os.environ values from a local .env file without extra dependencies."""
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            if key:
                os.environ.setdefault(key, val)
    except OSError:
        pass


_load_dotenv(BASE_DIR / ".env")

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
job_manager = JobManager()
sql_store = SQLStore()
auth_manager = AuthManager(sql_store)

ADMIN_COOKIE_NAME = "gform_admin_session"


@app.errorhandler(Exception)
def handle_api_exception(exc: Exception) -> tuple[Response, int] | Exception:
    """Ensure API routes always return structured JSON rather than HTML/text error pages."""
    if not request.path.startswith("/api/"):
        if isinstance(exc, HTTPException):
            return exc
        raise exc
    if isinstance(exc, HTTPException):
        return jsonify({"ok": False, "error": exc.description or str(exc)}), exc.code or 500
    return jsonify({"ok": False, "error": f"Server error: {exc}"}), 500


def _parse_ai_config(payload: dict[str, Any]) -> AIConfig:
    ai_raw = payload.get("ai") if isinstance(payload.get("ai"), dict) else {}
    raw_id_src = str(ai_raw.get("identity_source") or "roster").strip().lower()
    identity_source = "ai" if raw_id_src == "ai" else "roster"
    # The AI provider is fixed server-side (Azure endpoint + GFORM_AI_API_KEY); client provider fields are ignored.
    return AIConfig(
        provider="azure",
        diversity=str(ai_raw.get("diversity") or "varied").strip().lower(),
        batch_size=max(1, min(8, int(ai_raw.get("batch_size") or 4))),
        allow_heuristic_fallback=bool(ai_raw.get("allow_heuristic_fallback", False)),
        hybrid_mode=bool(ai_raw.get("hybrid_mode", False)),
        identity_source=identity_source,
    )


def _authorize_key(
    action: str,
    requested_runs: int = 0,
    target_url: str = "",
) -> KeyRecord:
    raw_key = extract_access_key_from_request(request)
    client_ip = extract_client_ip(request)
    user_agent = extract_user_agent(request)
    return auth_manager.authorize_request(
        raw_key=raw_key,
        client_ip=client_ip,
        user_agent=user_agent,
        action=action,
        requested_runs=requested_runs,
        target_url=target_url,
    )


def _require_admin() -> tuple[Response, int] | None:
    if not auth_manager.admin_configured:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "Admin password is not configured. Set GFORM_ADMIN_PASSWORD in environment variables.",
                }
            ),
            503,
        )
    token = request.cookies.get(ADMIN_COOKIE_NAME, "")
    if not auth_manager.verify_admin_cookie(token):
        return jsonify({"ok": False, "error": "Admin authentication required."}), 401
    return None


def _validate_client_schema(schema: FormSchema) -> None:
    """Prevent SSRF when a client supplies cached FormSchema JSON to /api/run-chunk."""
    origin = str(schema.custom_meta.get("origin") or "").strip() if isinstance(schema.custom_meta, dict) else ""
    for u in (schema.view_url, schema.post_url, origin):
        if not u:
            continue
        parsed = urlparse(u)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or not host or _is_disallowed_private_host(host):
            raise FormParseError(f"Disallowed target host in schema: {host}")


@app.get("/")
def index() -> Response:
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/admin")
def admin_page() -> Response:
    return send_from_directory(STATIC_DIR, "admin.html")


@app.get("/favicon.ico")
def favicon() -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="8" fill="#18181b"/>'
        '<path d="M9 11h14M9 16h10M9 21h14" stroke="#fafafa" stroke-width="2.4" stroke-linecap="round"/>'
        "</svg>"
    )
    return Response(svg, mimetype="image/svg+xml")


@app.get("/api/health")
def health() -> Response:
    return jsonify(
        {
            "ok": True,
            "vercel": bool(os.environ.get("VERCEL")),
            "storage": sql_store.backend_name,
            "ephemeral_warning": sql_store.is_ephemeral_vercel,
            "admin_configured": auth_manager.admin_configured,
            "ai_configured": bool(default_ai_settings()["api_key"]),
            "ai_model": default_ai_settings()["model"],
            "ollama_models": [] if os.environ.get("VERCEL") else list_ollama_models(),
        }
    )


@app.get("/api/providers")
def get_providers() -> Response:
    return jsonify(
        {
            "providers": PROVIDER_CATALOG,
            "ollama_models": [] if os.environ.get("VERCEL") else list_ollama_models(),
        }
    )


# ---------- Public Access-Key Request & Status ----------


@app.post("/api/keys/request")
def api_request_key() -> tuple[Response, int] | Response:
    body = request.get_json(silent=True) or {}
    label = str(body.get("label") or "").strip()
    client_ip = extract_client_ip(request)
    user_agent = extract_user_agent(request)
    try:
        raw_key, rec = auth_manager.request_new_key(label=label, client_ip=client_ip, user_agent=user_agent)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Storage error: {exc}"}), 500
    return jsonify(
        {
            "ok": True,
            "key": raw_key,
            "record": rec.to_dict(),
            "client_ip": client_ip,
        }
    ), 201


@app.get("/api/keys/status")
def api_key_status() -> tuple[Response, int] | Response:
    raw_key = extract_access_key_from_request(request)
    if not raw_key:
        return jsonify({"ok": False, "error": "Missing access key."}), 401
    rec = auth_manager.get_key_by_raw(raw_key)
    if not rec:
        return jsonify({"ok": False, "error": "Invalid access key."}), 401
    return jsonify(
        {
            "ok": True,
            "authorized": rec.status == "active",
            "record": rec.to_dict(),
            "client_ip": extract_client_ip(request),
        }
    )


_VISITOR_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


@app.post("/api/presence")
def api_presence() -> tuple[Response, int] | Response:
    """Heartbeat from an open app page, used for the admin live-user monitor."""
    body = request.get_json(silent=True) or {}
    visitor_id = str(body.get("visitor_id") or "").strip()
    if not _VISITOR_ID_RE.match(visitor_id):
        return jsonify({"ok": False, "error": "Invalid visitor id."}), 400
    raw_state = str(body.get("state") or "").strip().lower()
    state = raw_state if raw_state in ("running", "offline") else "idle"
    raw_key = extract_access_key_from_request(request)
    rec = auth_manager.get_key_by_raw(raw_key) if raw_key else None
    try:
        auth_manager.touch_presence(
            visitor_id, rec, extract_client_ip(request), extract_user_agent(request), state
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Storage error: {exc}"}), 500
    return jsonify({"ok": True})


# ---------- Protected Operational Endpoints ----------


@app.post("/api/providers/test")
def api_test_provider() -> tuple[Response, int] | Response:
    try:
        rec = _authorize_key("test_provider")
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    body = request.get_json(silent=True) or {}
    cfg = _parse_ai_config({"ai": body})
    try:
        result = test_ai_provider(cfg)
        auth_manager.log_usage(
            rec.key_id,
            rec.key_prefix,
            rec.label,
            extract_client_ip(request),
            extract_user_agent(request),
            "test_provider",
            "",
            0,
            1,
            0,
            "ok",
            f"provider={result.get('provider')}",
        )
        return jsonify(result)
    except AIProviderError as exc:
        auth_manager.log_usage(
            rec.key_id,
            rec.key_prefix,
            rec.label,
            extract_client_ip(request),
            extract_user_agent(request),
            "test_provider",
            "",
            0,
            0,
            1,
            "error",
            f"provider={cfg.provider}: {str(exc)[:220]}",
        )
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        auth_manager.log_usage(
            rec.key_id,
            rec.key_prefix,
            rec.label,
            extract_client_ip(request),
            extract_user_agent(request),
            "test_provider",
            "",
            0,
            0,
            1,
            "error",
            f"provider={cfg.provider}: {str(exc)[:220]}",
        )
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.post("/api/inspect")
def api_inspect() -> tuple[Response, int] | Response:
    body = request.get_json(silent=True) or {}
    urls = body.get("urls")
    if isinstance(urls, str):
        urls = [line.strip() for line in urls.splitlines() if line.strip()]
    elif not isinstance(urls, list):
        single = str(body.get("url") or "").strip()
        urls = [single] if single else []

    if not urls:
        return jsonify({"ok": False, "error": "Provide at least one Form URL."}), 400

    try:
        rec = _authorize_key("inspect", target_url=urls[0])
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    results: list[dict[str, Any]] = []
    ok_cnt = 0
    titles: list[str] = []
    first_err = ""
    for raw_url in urls:
        try:
            schema, _ = fetch_and_parse_form(raw_url)
            results.append({"ok": True, "url": raw_url, "schema": schema.to_dict()})
            ok_cnt += 1
            if schema.title:
                titles.append(schema.title[:40])
        except FormParseError as exc:
            first_err = first_err or str(exc)
            results.append({"ok": False, "url": raw_url, "error": str(exc)})
        except Exception as exc:
            first_err = first_err or str(exc)
            results.append({"ok": False, "url": raw_url, "error": str(exc)})

    fail_cnt = len(urls) - ok_cnt
    insp_status = "ok" if fail_cnt == 0 else ("partial" if ok_cnt > 0 else "error")
    insp_detail = f"Inspected {ok_cnt}/{len(urls)} form(s)"
    if titles:
        insp_detail += f" ({', '.join(titles[:2])})"
    if first_err:
        insp_detail += f" · err: {first_err[:140]}"
    auth_manager.log_usage(
        rec.key_id,
        rec.key_prefix,
        rec.label,
        extract_client_ip(request),
        extract_user_agent(request),
        "inspect",
        urls[0],
        len(urls),
        ok_cnt,
        fail_cnt,
        insp_status,
        insp_detail,
    )
    return jsonify({"ok": True, "forms": results, "key": rec.to_dict()})


@app.post("/api/preview")
def api_preview() -> tuple[Response, int] | Response:
    body = request.get_json(silent=True) or {}
    url = str(body.get("url") or "").strip()
    user_input = str(body.get("user_input") or "")
    overrides = body.get("overrides") if isinstance(body.get("overrides"), dict) else {}
    count = max(1, min(5, int(body.get("count") or 1)))
    raw_ovr_list = body.get("overrides_list")
    overrides_list = (
        [
            {**overrides, **(item if isinstance(item, dict) else {})}
            for item in raw_ovr_list[:count]
        ]
        if isinstance(raw_ovr_list, list) and raw_ovr_list
        else None
    )
    if overrides_list is not None:
        while len(overrides_list) < count:
            overrides_list.append(dict(overrides))
    cfg = _parse_ai_config(body)

    if not url:
        return jsonify({"ok": False, "error": "Missing form URL."}), 400

    try:
        rec = _authorize_key("preview", target_url=url)
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    try:
        schema, _ = fetch_and_parse_form(url)
    except FormParseError as exc:
        auth_manager.log_usage(
            rec.key_id,
            rec.key_prefix,
            rec.label,
            extract_client_ip(request),
            extract_user_agent(request),
            "preview",
            url,
            0,
            0,
            1,
            "error",
            f"Parse failed: {str(exc)[:220]}",
        )
        return jsonify({"ok": False, "error": str(exc)}), 400

    if schema.is_blocked:
        reason = "; ".join(schema.blockers)
        auth_manager.log_usage(
            rec.key_id,
            rec.key_prefix,
            rec.label,
            extract_client_ip(request),
            extract_user_agent(request),
            "preview",
            url,
            0,
            0,
            1,
            "blocked",
            f"Form blocked: {reason[:220]}",
        )
        return jsonify(
            {
                "ok": False,
                "error": reason,
                "schema": schema.to_dict(),
            }
        ), 400

    try:
        ai_res = generate_answer_batch(
            schema=schema,
            user_input=user_input,
            count=count,
            config=cfg,
            overrides=overrides,
            overrides_list=overrides_list,
        )
    except AIProviderError as exc:
        auth_manager.log_usage(
            rec.key_id,
            rec.key_prefix,
            rec.label,
            extract_client_ip(request),
            extract_user_agent(request),
            "preview",
            url,
            count,
            0,
            count,
            "error",
            f"AI error ({cfg.provider}): {str(exc)[:200]}",
        )
        return jsonify({"ok": False, "error": str(exc)}), 502

    previews = []
    for idx, raw_ans in enumerate(ai_res.answers_list):
        run_ovr = overrides_list[idx] if (overrides_list and idx < len(overrides_list)) else overrides
        tuples, readable, visited = build_submission_payload(schema, raw_ans, overrides=run_ovr)
        previews.append(
            {
                "page_history": visited,
                "readable_answers": readable,
                "raw_tuples": [[k, v] for k, v in tuples],
            }
        )

    auth_manager.log_usage(
        rec.key_id,
        rec.key_prefix,
        rec.label,
        extract_client_ip(request),
        extract_user_agent(request),
        "preview",
        url,
        0,
        len(previews),
        0,
        "ok",
        f"provider={ai_res.provider_used}/{ai_res.model_used}",
    )

    return jsonify(
        {
            "ok": True,
            "provider": ai_res.provider_used,
            "model": ai_res.model_used,
            "is_ai": ai_res.is_ai,
            "notes": ai_res.notes,
            "schema": schema.to_dict(),
            "previews": previews,
            "key": rec.to_dict(),
        }
    )


@app.post("/api/run-chunk")
def api_run_chunk() -> tuple[Response, int] | Response:
    """Stateless Vercel-friendly execution endpoint running one AI + submission batch."""
    chunk_started_at = time.monotonic()
    body = request.get_json(silent=True) or {}
    raw_url = str(body.get("url") or "").strip()
    schema_dict = body.get("schema") if isinstance(body.get("schema"), dict) else None
    count = max(1, min(8, int(body.get("count") or 1)))
    start_run_index = max(1, int(body.get("start_run_index") or 1))
    form_index = max(1, int(body.get("form_index") or 1))
    dry_run = bool(body.get("dry_run", False))
    user_input = str(body.get("user_input") or "")
    overrides = body.get("overrides") if isinstance(body.get("overrides"), dict) else {}
    raw_ovr_list = body.get("overrides_list")
    cfg = _parse_ai_config(body)

    if not raw_url and not schema_dict:
        return jsonify({"ok": False, "error": "Provide 'url' or cached 'schema'."}), 400

    target_url = raw_url or str(schema_dict.get("source_url") or schema_dict.get("resolved_url") or "")
    client_ip = extract_client_ip(request)
    user_agent = extract_user_agent(request)

    try:
        key_rec = _authorize_key(
            action="run_chunk_dry" if dry_run else "run_chunk",
            requested_runs=0 if dry_run else count,
            target_url=target_url,
        )
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    try:
        if schema_dict:
            schema = FormSchema.from_dict(schema_dict)
            _validate_client_schema(schema)
            if schema.form_kind == "custom_nextjs_survey" and not schema.custom_meta.get("action_id") and raw_url:
                schema, _ = fetch_and_parse_form(raw_url)
        else:
            schema, _ = fetch_and_parse_form(raw_url)
    except FormParseError as exc:
        auth_manager.log_usage(
            key_rec.key_id,
            key_rec.key_prefix,
            key_rec.label,
            client_ip,
            user_agent,
            "run_chunk_dry" if dry_run else "run_chunk",
            target_url,
            0 if dry_run else count,
            0,
            count,
            "error",
            f"Form parse error: {str(exc)[:200]}",
        )
        return jsonify({"ok": False, "error": str(exc)}), 400

    if schema.is_blocked:
        reason = "; ".join(schema.blockers)
        auth_manager.log_usage(
            key_rec.key_id,
            key_rec.key_prefix,
            key_rec.label,
            client_ip,
            user_agent,
            "run_chunk_dry" if dry_run else "run_chunk",
            target_url,
            0 if dry_run else count,
            0,
            count,
            "blocked",
            f"Form blocked: {reason[:200]}",
        )
        records = [
            {
                "run_index": start_run_index + idx,
                "form_index": form_index,
                "form_url": target_url,
                "form_title": schema.title,
                "status": "blocked",
                "provider": "none",
                "model": "none",
                "is_ai": False,
                "page_history": [],
                "readable_answers": {},
                "raw_tuples": [],
                "message": reason,
                "errors": list(schema.blockers),
            }
            for idx in range(count)
        ]
        return jsonify({"ok": True, "halted": True, "records": records, "key": key_rec.to_dict()})

    try:
        overrides_list = (
            [
                {**overrides, **(item if isinstance(item, dict) else {})}
                for item in raw_ovr_list[:count]
            ]
            if isinstance(raw_ovr_list, list) and raw_ovr_list
            else None
        )
        if overrides_list is not None:
            while len(overrides_list) < count:
                overrides_list.append(dict(overrides))
        ai_res = generate_answer_batch(
            schema=schema,
            user_input=user_input,
            count=count,
            config=cfg,
            overrides=overrides,
            start_run_index=start_run_index,
            overrides_list=overrides_list,
        )
    except AIProviderError as exc:
        records = [
            {
                "run_index": start_run_index + idx,
                "form_index": form_index,
                "form_url": target_url,
                "form_title": schema.title,
                "status": "failed",
                "provider": cfg.provider,
                "model": cfg.model or "auto",
                "is_ai": False,
                "page_history": [],
                "readable_answers": {},
                "raw_tuples": [],
                "message": str(exc),
                "errors": [str(exc)],
            }
            for idx in range(count)
        ]
        auth_manager.record_run_usage(
            key_rec,
            client_ip,
            user_agent,
            "run_chunk_dry" if dry_run else "run_chunk",
            target_url,
            requested_runs=0 if dry_run else count,
            succeeded_runs=0,
            failed_runs=count,
            detail=f"AI error ({cfg.provider}): {str(exc)[:180]}",
            status="error",
            consume_runs=0,
        )
        updated = auth_manager.get_key_by_id(key_rec.key_id)
        return jsonify(
            {
                "ok": True,
                "halted": False,
                "records": records,
                "notes": [str(exc)],
                "key": (updated or key_rec).to_dict(),
            }
        )

    records: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    halted = False

    for idx, raw_answers in enumerate(ai_res.answers_list):
        run_num = start_run_index + idx
        run_overrides = overrides_list[idx] if (overrides_list and idx < len(overrides_list)) else overrides
        tuples, readable, visited = build_submission_payload(schema, raw_answers, overrides=run_overrides)
        if dry_run:
            succeeded += 1
            records.append(
                {
                    "run_index": run_num,
                    "form_index": form_index,
                    "form_url": target_url,
                    "form_title": schema.title,
                    "status": "preview",
                    "provider": ai_res.provider_used,
                    "model": ai_res.model_used,
                    "is_ai": ai_res.is_ai,
                    "page_history": visited,
                    "readable_answers": readable,
                    "raw_tuples": [[k, v] for k, v in tuples],
                    "message": "Dry-run preview generated (not submitted).",
                    "errors": [],
                }
            )
            continue

        sub_res = submit_form_payload(schema, tuples, fresh_session=True)
        if should_attempt_ai_repair(sub_res):
            within_budget = not os.environ.get("VERCEL") or (time.monotonic() - chunk_started_at) < 38.0
            if within_budget:
                try:
                    repaired = repair_answers_with_ai(
                        schema=schema,
                        previous_answers=raw_answers,
                        google_errors=sub_res.errors,
                        user_input=user_input,
                        config=cfg,
                    )
                    tuples, readable, visited = build_submission_payload(schema, repaired, overrides=run_overrides)
                    sub_res = submit_form_payload(schema, tuples, fresh_session=True)
                except Exception as repair_exc:
                    sub_res.errors.append(f"AI repair skipped: {repair_exc}")
            else:
                sub_res.errors.append("AI repair skipped: Vercel runtime budget reached.")

        status_str = "submitted" if sub_res.ok else "blocked" if sub_res.blocked else "failed"
        if sub_res.ok:
            succeeded += 1
        else:
            failed += 1
        records.append(
            {
                "run_index": run_num,
                "form_index": form_index,
                "form_url": target_url,
                "form_title": schema.title,
                "status": status_str,
                "provider": ai_res.provider_used,
                "model": ai_res.model_used,
                "is_ai": ai_res.is_ai,
                "page_history": visited,
                "readable_answers": readable,
                "raw_tuples": [[k, v] for k, v in tuples],
                "message": sub_res.message,
                "errors": sub_res.errors,
            }
        )
        if sub_res.blocked:
            halted = True
            break

    chunk_status = (
        "blocked"
        if halted
        else ("ok" if failed == 0 and succeeded > 0 else ("partial" if succeeded > 0 and failed > 0 else "error"))
    )
    first_err = ""
    for rec_item in records:
        errs = rec_item.get("errors") or []
        if errs:
            first_err = str(errs[0])
            break
        if rec_item.get("status") in ("failed", "blocked") and rec_item.get("message"):
            first_err = str(rec_item["message"])
            break
    chunk_detail = f"{ai_res.provider_used}/{ai_res.model_used} · {succeeded}/{len(records)} ok"
    if first_err:
        chunk_detail += f" · err: {first_err[:150]}"
    auth_manager.record_run_usage(
        key_rec,
        client_ip,
        user_agent,
        "run_chunk_dry" if dry_run else "run_chunk",
        target_url,
        requested_runs=0 if dry_run else len(records),
        succeeded_runs=succeeded,
        failed_runs=failed,
        detail=chunk_detail,
        status=chunk_status,
        consume_runs=0 if dry_run else succeeded,
    )
    updated = auth_manager.get_key_by_id(key_rec.key_id)

    return jsonify(
        {
            "ok": True,
            "halted": halted,
            "records": records,
            "notes": ai_res.notes,
            "key": (updated or key_rec).to_dict(),
        }
    )


@app.post("/api/jobs")
def api_start_job() -> tuple[Response, int] | Response:
    if os.environ.get("VERCEL"):
        return jsonify(
            {
                "ok": False,
                "error": "Background jobs are disabled on Vercel serverless; use POST /api/run-chunk.",
            }
        ), 400

    body = request.get_json(silent=True) or {}
    urls = body.get("urls")
    if isinstance(urls, str):
        urls = [line.strip() for line in urls.splitlines() if line.strip()]
    elif not isinstance(urls, list):
        urls = []

    if not urls:
        return jsonify({"ok": False, "error": "Provide at least one Form URL."}), 400

    runs_per_form = max(1, min(2000, int(body.get("runs_per_form") or 1)))
    dry_run = bool(body.get("dry_run", False))
    total_requested = 0 if dry_run else (len(urls) * runs_per_form)

    try:
        key_rec = _authorize_key("start_job", requested_runs=total_requested, target_url=urls[0])
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    concurrency = max(1, min(8, int(body.get("concurrency") or 1)))
    delay_seconds = max(0.0, min(120.0, float(body.get("delay_seconds") if body.get("delay_seconds") is not None else 1.5)))
    jitter_seconds = max(0.0, min(30.0, float(body.get("jitter_seconds") if body.get("jitter_seconds") is not None else 0.8)))
    user_input = str(body.get("user_input") or "")
    overrides_by_url = body.get("overrides_by_url") if isinstance(body.get("overrides_by_url"), dict) else {}
    cfg = _parse_ai_config(body)

    if total_requested > 0:
        auth_manager.record_run_usage(
            key_rec,
            extract_client_ip(request),
            extract_user_agent(request),
            "start_job",
            urls[0],
            requested_runs=total_requested,
            succeeded_runs=total_requested,
            failed_runs=0,
            detail=f"Local background job ({runs_per_form}x{len(urls)})",
        )

    job = job_manager.start_job(
        urls=urls,
        runs_per_form=runs_per_form,
        user_input=user_input,
        ai_config=cfg,
        overrides_by_url=overrides_by_url,
        delay_seconds=delay_seconds,
        jitter_seconds=jitter_seconds,
        dry_run=dry_run,
        concurrency=concurrency,
    )
    return jsonify({"ok": True, "job_id": job.job_id, "summary": job.summary()}), 201


@app.get("/api/jobs/<job_id>")
def api_get_job(job_id: str) -> tuple[Response, int] | Response:
    try:
        _authorize_key("get_job")
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    job = job_manager.get(job_id)
    if not job:
        return jsonify({"ok": False, "error": "Job not found."}), 404
    return jsonify({"ok": True, "summary": job.summary()})


@app.post("/api/jobs/<job_id>/stop")
def api_stop_job(job_id: str) -> tuple[Response, int] | Response:
    try:
        _authorize_key("stop_job")
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    job = job_manager.get(job_id)
    if not job:
        return jsonify({"ok": False, "error": "Job not found."}), 404
    job.request_stop()
    return jsonify({"ok": True, "message": "Stop requested."})


@app.get("/api/jobs/<job_id>/stream")
def api_stream_job(job_id: str) -> tuple[Response, int] | Response:
    try:
        _authorize_key("stream_job")
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    job = job_manager.get(job_id)
    if not job:
        return jsonify({"ok": False, "error": "Job not found."}), 404

    q = job.subscribe()

    @stream_with_context
    def event_stream():
        try:
            while True:
                try:
                    evt = q.get(timeout=15.0)
                except Exception:
                    yield ": keepalive\n\n"
                    continue
                if evt is None:
                    break
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
        finally:
            job.unsubscribe(q)

    return Response(
        event_stream(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/jobs/<job_id>/export")
def api_export_job(job_id: str) -> tuple[Response, int] | Response:
    try:
        _authorize_key("export_job")
    except AuthError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), exc.status_code

    job = job_manager.get(job_id)
    if not job:
        return jsonify({"ok": False, "error": "Job not found."}), 404
    fmt = (request.args.get("format") or "json").lower()
    if fmt == "csv":
        csv_text = export_records_csv(job)
        return Response(
            csv_text,
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="gform-job-{job_id}.csv"'},
        )
    return Response(
        json.dumps(job.summary(), indent=2, ensure_ascii=False),
        mimetype="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="gform-job-{job_id}.json"'},
    )


# ---------- Dedicated Admin Endpoints ----------


@app.get("/api/admin/session")
def api_admin_session() -> Response:
    token = request.cookies.get(ADMIN_COOKIE_NAME, "")
    return jsonify(
        {
            "ok": True,
            "authenticated": auth_manager.verify_admin_cookie(token),
            "admin_configured": auth_manager.admin_configured,
            "storage": sql_store.backend_name,
            "ephemeral_warning": sql_store.is_ephemeral_vercel,
        }
    )


@app.post("/api/admin/login")
def api_admin_login() -> tuple[Response, int] | Response:
    if not auth_manager.admin_configured:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "GFORM_ADMIN_PASSWORD is not configured in Vercel environment variables.",
                }
            ),
            503,
        )
    body = request.get_json(silent=True) or {}
    password = str(body.get("password") or "")
    if not auth_manager.verify_admin_password(password):
        return jsonify({"ok": False, "error": "Invalid admin password."}), 401

    resp = make_response(jsonify({"ok": True}))
    is_https = request.is_secure or request.headers.get("x-forwarded-proto", "").lower() == "https"
    resp.set_cookie(
        ADMIN_COOKIE_NAME,
        auth_manager.sign_admin_cookie(),
        httponly=True,
        samesite="Lax",
        secure=is_https,
        max_age=86400,
    )
    return resp


@app.post("/api/admin/logout")
def api_admin_logout() -> Response:
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie(ADMIN_COOKIE_NAME)
    return resp


@app.get("/api/admin/overview")
def api_admin_overview() -> tuple[Response, int] | Response:
    guard = _require_admin()
    if guard:
        return guard
    key_filter = str(request.args.get("key_id") or "")
    keys = [k.to_dict() for k in auth_manager.list_keys()]
    logs = auth_manager.list_usage_logs(limit=150, key_id=key_filter)
    stats = {
        "total_keys": len(keys),
        "pending_keys": sum(1 for k in keys if k["status"] == "pending"),
        "active_keys": sum(1 for k in keys if k["status"] == "active"),
        "revoked_keys": sum(1 for k in keys if k["status"] == "revoked"),
        "total_runs_used": sum(int(k["runs_used"]) for k in keys),
        "ip_violations": auth_manager.count_ip_violations(key_filter),
    }
    try:
        presence = auth_manager.presence_overview()
    except Exception as exc:
        presence = {"error": str(exc)}
    return jsonify(
        {
            "ok": True,
            "storage": sql_store.backend_name,
            "ephemeral_warning": sql_store.is_ephemeral_vercel,
            "stats": stats,
            "keys": keys,
            "logs": logs,
            "presence": presence,
        }
    )


@app.post("/api/admin/keys")
def api_admin_create_key() -> tuple[Response, int] | Response:
    guard = _require_admin()
    if guard:
        return guard
    body = request.get_json(silent=True) or {}
    label = str(body.get("label") or "").strip() or "Admin Issued Key"
    max_ips = max(0, int(body.get("max_ips") if body.get("max_ips") is not None else 1))
    max_runs = max(0, int(body.get("max_runs") if body.get("max_runs") is not None else 0))
    raw_key, rec = auth_manager.request_new_key(
        label=label,
        client_ip=extract_client_ip(request),
        user_agent="admin-issued",
    )
    updated = auth_manager.update_key(
        rec.key_id,
        status="active",
        max_ips=max_ips,
        max_runs=max_runs,
        admin_note=str(body.get("admin_note") or ""),
    )
    return jsonify({"ok": True, "key": raw_key, "record": (updated or rec).to_dict()}), 201


@app.patch("/api/admin/keys/<key_id>")
def api_admin_update_key(key_id: str) -> tuple[Response, int] | Response:
    guard = _require_admin()
    if guard:
        return guard
    body = request.get_json(silent=True) or {}
    updated = auth_manager.update_key(
        key_id=key_id,
        status=body.get("status"),
        max_ips=body.get("max_ips"),
        max_runs=body.get("max_runs"),
        clear_bound_ips=bool(body.get("clear_bound_ips", False)),
        label=body.get("label"),
        admin_note=body.get("admin_note"),
    )
    if not updated:
        return jsonify({"ok": False, "error": "Key not found."}), 404
    return jsonify({"ok": True, "record": updated.to_dict()})


@app.delete("/api/admin/keys/<key_id>")
def api_admin_delete_key(key_id: str) -> tuple[Response, int] | Response:
    guard = _require_admin()
    if guard:
        return guard
    deleted = auth_manager.delete_key(key_id)
    if not deleted:
        return jsonify({"ok": False, "error": "Key not found."}), 404
    return jsonify({"ok": True})


@app.post("/api/admin/assistant")
def api_admin_assistant() -> tuple[Response, int] | Response:
    guard = _require_admin()
    if guard:
        return guard
    body = request.get_json(silent=True) or {}
    question = str(body.get("question") or "").strip()
    scope = str(body.get("scope") or "all").strip().lower()
    if scope not in ("all", "keys", "audit", "live", "code"):
        scope = "all"
    raw_history = body.get("history")
    history = (
        [m for m in raw_history[-8:] if isinstance(m, dict)]
        if isinstance(raw_history, list)
        else []
    )
    if not question:
        return jsonify({"ok": False, "error": "Enter a question for the RAG assistant."}), 400
    try:
        result = answer_admin_rag(
            question=question,
            auth_manager=auth_manager,
            sql_store=sql_store,
            project_root=BASE_DIR,
            job_manager=job_manager,
            history=history,
            scope=scope,
        )
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Assistant error: {exc}"}), 500


if __name__ == "__main__":
    host = os.environ.get("GFORM_HOST", "127.0.0.1")
    port = int(os.environ.get("GFORM_PORT", "8787"))
    sql_store.ensure_schema()
    print(f"GForm Automator running at http://{host}:{port}")
    print(f"Admin portal at http://{host}:{port}/admin (storage={sql_store.backend_name})")
    if auth_manager.local_generated_password:
        print(f"Local admin password (auto-generated): {auth_manager.local_generated_password}")
    app.run(host=host, port=port, debug=False, threaded=True)
