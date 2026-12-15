"""Technical RAG assistant for the GForm Automator admin portal.

Indexes live SQL telemetry (access keys, audit/usage logs, presence sessions,
aggregates) and repository source files per query so the admin can diagnose
errors, inspect IP alerts/quotas, and ask technical architecture questions.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gform.ai_engine import (
    AIConfig,
    AIProviderError,
    _invoke_single_provider,
    default_ai_settings,
)
from gform.auth import AuthManager
from gform.runner import JobManager
from gform.storage import SQLStore

_TOKEN_RE = re.compile(r"[a-z0-9_.:/-]{2,}", re.IGNORECASE)

_CODE_FILES: tuple[str, ...] = (
    "app.py",
    "vercel.json",
    "gform/auth.py",
    "gform/storage.py",
    "gform/ai_engine.py",
    "gform/parser.py",
    "gform/validator.py",
    "gform/submitter.py",
    "gform/runner.py",
    "gform/schema.py",
    "static/app.js",
    "static/admin.js",
)


@dataclass(slots=True)
class RagChunk:
    """Single retrievable unit of live admin telemetry or source documentation."""

    chunk_id: str
    kind: str  # "telemetry" | "key" | "audit" | "presence" | "code"
    title: str
    text: str
    pinned: bool = False


def _fmt_ts(ts: float | None) -> str:
    if not ts:
        return "never"
    try:
        dt = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:
        return str(ts)


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text or "")]


def _build_telemetry_and_rollup_chunks(
    auth_manager: AuthManager,
    sql_store: SQLStore,
    job_manager: JobManager | None,
) -> tuple[list[RagChunk], dict[str, Any]]:
    """Build pinned global system health, SQL audit rollups, and runtime config chunks."""
    keys = auth_manager.list_keys()
    logs = auth_manager.list_usage_logs(limit=400)
    try:
        presence = auth_manager.presence_overview()
    except Exception as exc:
        presence = {"online": 0, "running": 0, "online_keys": 0, "today": 0, "sessions": [], "error": str(exc)}

    ip_alerts = auth_manager.count_ip_violations()
    ai_cfg = default_ai_settings()
    list_jobs_fn = getattr(job_manager, "list_jobs", None)
    active_jobs = list_jobs_fn() if callable(list_jobs_fn) else []

    total_runs_used = sum(int(k.runs_used) for k in keys)
    total_cap = sum(int(k.max_runs) for k in keys if k.max_runs > 0)
    pending_cnt = sum(1 for k in keys if k.status == "pending")
    active_cnt = sum(1 for k in keys if k.status == "active")
    revoked_cnt = sum(1 for k in keys if k.status == "revoked")

    telemetry_lines = [
        f"Snapshot UTC: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"Storage backend: {sql_store.backend_name} (ephemeral_vercel={sql_store.is_ephemeral_vercel}, vercel_env={bool(os.environ.get('VERCEL'))})",
        f"Admin auth configured: {auth_manager.admin_configured}",
        f"AI default endpoint: base_url={ai_cfg['base_url']} | model={ai_cfg['model']} | api_key_configured={bool(ai_cfg['api_key'])}",
        f"Access keys: total={len(keys)} (active={active_cnt}, pending={pending_cnt}, revoked={revoked_cnt})",
        f"Total runs consumed across keys: {total_runs_used} (finite capped sum={total_cap})",
        f"Global IP mismatch alerts: {ip_alerts}",
        (
            f"Live presence: online={presence.get('online', 0)} tabs "
            f"(with_key={presence.get('online_keys', 0)}, running_jobs={presence.get('running', 0)}, "
            f"last_24h={presence.get('today', 0)}, window={presence.get('window_seconds', 45)}s)"
        ),
        f"Local background jobs in memory: {len(active_jobs)}",
    ]
    if active_jobs:
        for job in active_jobs[:5]:
            telemetry_lines.append(
                f"  - job {job.get('job_id')}: status={job.get('status')} "
                f"completed={job.get('completed_runs')}/{job.get('total_target_runs')}"
            )

    action_status_counts: Counter[tuple[str, str]] = Counter()
    error_sigs: Counter[str] = Counter()
    ip_counts: Counter[str] = Counter()
    ip_fail_counts: Counter[str] = Counter()
    url_counts: Counter[str] = Counter()
    url_fail_counts: Counter[str] = Counter()
    batch_groups: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    total_ok_runs = 0
    total_fail_runs = 0

    for lg in logs:
        act = str(lg.get("action") or "unknown")
        st = str(lg.get("status") or "unknown")
        action_status_counts[(act, st)] += 1
        req_r = int(lg.get("requested_runs") or 0)
        succ = int(lg.get("succeeded_runs") or 0)
        fail = int(lg.get("failed_runs") or 0)
        total_ok_runs += succ
        total_fail_runs += fail

        if any(tok in act.lower() for tok in ("run", "chunk", "job", "preview", "inspect")):
            gkey = (
                str(lg.get("key_prefix") or "-"),
                str(lg.get("label") or "-"),
                act,
                st,
                str(lg.get("target_url") or "-"),
            )
            ts_val = float(lg.get("created_at") or 0)
            grp = batch_groups.get(gkey)
            if grp is None:
                batch_groups[gkey] = {
                    "events": 1,
                    "req": req_r,
                    "succ": succ,
                    "fail": fail,
                    "first_ts": ts_val,
                    "last_ts": ts_val,
                    "sample_detail": str(lg.get("detail") or "")[:120],
                }
            else:
                grp["events"] += 1
                grp["req"] += req_r
                grp["succ"] += succ
                grp["fail"] += fail
                grp["first_ts"] = min(grp["first_ts"], ts_val) if grp["first_ts"] else ts_val
                grp["last_ts"] = max(grp["last_ts"], ts_val)

        cip = str(lg.get("client_ip") or "")
        if cip:
            ip_counts[cip] += 1
            if st != "ok":
                ip_fail_counts[cip] += 1

        turl = str(lg.get("target_url") or "")
        if turl:
            url_counts[turl] += 1
            if st != "ok" or fail > 0:
                url_fail_counts[turl] += 1

        if st not in ("ok", "pending") or fail > 0:
            detail = str(lg.get("detail") or st).strip()[:120]
            error_sigs[f"[{act}:{st}] {detail}"] += 1

    rollup_lines = [
        f"Recent audit window: {len(logs)} events | succeeded_runs={total_ok_runs} | failed_runs={total_fail_runs}",
        "Action/Status breakdown:",
    ]
    for (act, st), cnt in action_status_counts.most_common(18):
        rollup_lines.append(f"  - {act} / {st}: {cnt} event(s)")

    if batch_groups:
        rollup_lines.append("Grouped recent batches by key + action + target URL:")
        sorted_groups = sorted(batch_groups.items(), key=lambda kv: kv[1]["last_ts"], reverse=True)[:16]
        for (kp, lbl, act, st, turl), g in sorted_groups:
            rollup_lines.append(
                f"  - {lbl} ({kp}) | {act} [{st}] | chunks={g['events']} req={g['req']} succ={g['succ']} fail={g['fail']} | "
                f"last={_fmt_ts(g['last_ts'])} | url={turl} | detail={g['sample_detail'] or '-'}"
            )

    if error_sigs:
        rollup_lines.append("Top non-ok / error signatures:")
        for sig, cnt in error_sigs.most_common(12):
            rollup_lines.append(f"  - ({cnt}x) {sig}")
    else:
        rollup_lines.append("Top non-ok / error signatures: none in recent window.")

    if ip_counts:
        rollup_lines.append("Top client IPs in audit log:")
        for cip, cnt in ip_counts.most_common(8):
            rollup_lines.append(f"  - {cip}: {cnt} event(s), {ip_fail_counts.get(cip, 0)} non-ok")

    if url_counts:
        rollup_lines.append("Top target URLs in audit log:")
        for turl, cnt in url_counts.most_common(6):
            rollup_lines.append(f"  - {turl}: {cnt} event(s), {url_fail_counts.get(turl, 0)} with errors/blocks")

    snapshot = {
        "keys": len(keys),
        "audit_logs": len(logs),
        "online": int(presence.get("online") or 0),
        "ip_alerts": ip_alerts,
        "storage": sql_store.backend_name,
    }

    chunks = [
        RagChunk(
            chunk_id="telemetry:global",
            kind="telemetry",
            title="System Telemetry & Runtime Configuration",
            text="\n".join(telemetry_lines),
            pinned=True,
        ),
        RagChunk(
            chunk_id="audit:rollup",
            kind="audit",
            title=f"Audit Log Rollup ({len(logs)} recent events)",
            text="\n".join(rollup_lines),
            pinned=True,
        ),
    ]
    return chunks, snapshot


def _build_key_chunks(auth_manager: AuthManager) -> list[RagChunk]:
    keys = auth_manager.list_keys()
    logs = auth_manager.list_usage_logs(limit=500)
    per_key_stats: dict[str, dict[str, int]] = {}
    for lg in logs:
        kid = str(lg.get("key_id") or "")
        st_map = per_key_stats.setdefault(
            kid, {"events": 0, "ok": 0, "err": 0, "ip_alerts": 0, "succ": 0, "fail": 0}
        )
        st_map["events"] += 1
        st = str(lg.get("status") or "")
        if st == "ok":
            st_map["ok"] += 1
        elif st != "pending":
            st_map["err"] += 1
        if st == "blocked_ip_mismatch":
            st_map["ip_alerts"] += 1
        st_map["succ"] += int(lg.get("succeeded_runs") or 0)
        st_map["fail"] += int(lg.get("failed_runs") or 0)

    chunks: list[RagChunk] = []
    for k in keys:
        rem = max(0, k.max_runs - k.runs_used) if k.max_runs > 0 else "unlimited"
        agg = per_key_stats.get(k.key_id, {})
        text = "\n".join(
            [
                f"Key ID: {k.key_id} | Prefix: {k.key_prefix} | Label: {k.label or '(unnamed)'}",
                f"Status: {k.status} | Runs: {k.runs_used} / {k.max_runs or 'unlimited'} (remaining={rem})",
                f"IP Lock: max_ips={k.max_ips} | bound_ips={k.bound_ips} | requested_ip={k.requested_ip} | last_ip={k.last_ip}",
                f"Created: {_fmt_ts(k.created_at)} | Last used: {_fmt_ts(k.last_used_at)}",
                f"User-Agent: {k.last_ua or k.requested_ua or '-'}",
                f"Admin Note: {k.admin_note or '-'}",
                (
                    f"Recent audit stats: events={agg.get('events', 0)}, ok={agg.get('ok', 0)}, "
                    f"non_ok={agg.get('err', 0)}, ip_alerts={agg.get('ip_alerts', 0)}, "
                    f"succ_runs={agg.get('succ', 0)}, fail_runs={agg.get('fail', 0)}"
                ),
            ]
        )
        chunks.append(
            RagChunk(
                chunk_id=f"key:{k.key_id}",
                kind="key",
                title=f"Key {k.label or k.key_prefix} ({k.status})",
                text=text,
                pinned=False,
            )
        )
    return chunks


def _build_audit_event_chunks(auth_manager: AuthManager) -> list[RagChunk]:
    logs = auth_manager.list_usage_logs(limit=250)
    chunks: list[RagChunk] = []
    for lg in logs:
        st = str(lg.get("status") or "")
        act = str(lg.get("action") or "")
        row_id = lg.get("id") or ""
        text = (
            f"Audit #{row_id} | Time: {_fmt_ts(lg.get('created_at'))} | Action: {act} | Status: {st}\n"
            f"Key: {lg.get('label') or '-'} ({lg.get('key_prefix')} / {lg.get('key_id')}) | IP: {lg.get('client_ip')}\n"
            f"Runs: requested={lg.get('requested_runs', 0)}, succeeded={lg.get('succeeded_runs', 0)}, failed={lg.get('failed_runs', 0)}\n"
            f"Target: {lg.get('target_url') or '-'}\n"
            f"Detail: {lg.get('detail') or '-'}\n"
            f"UA: {str(lg.get('user_agent') or '-')[:120]}"
        )
        chunks.append(
            RagChunk(
                chunk_id=f"audit:{row_id or len(chunks)}",
                kind="audit",
                title=f"{act} [{st}] · {lg.get('label') or lg.get('key_prefix')}",
                text=text,
                pinned=False,
            )
        )
    return chunks


def _build_presence_chunks(auth_manager: AuthManager) -> list[RagChunk]:
    try:
        overview = auth_manager.presence_overview()
    except Exception:
        return []

    chunks: list[RagChunk] = []
    hourly = overview.get("hourly") or []
    non_zero_hours = [
        f"{datetime.fromtimestamp(h['hour'], tz=timezone.utc).astimezone().strftime('%H:%M')}: {h['count']}"
        for h in hourly
        if int(h.get("count") or 0) > 0
    ]
    summary_text = (
        f"Live presence summary: online={overview.get('online', 0)}, "
        f"running={overview.get('running', 0)}, online_with_key={overview.get('online_keys', 0)}, "
        f"last_24h={overview.get('today', 0)}, window={overview.get('window_seconds', 45)}s\n"
        f"Non-zero hourly traffic buckets: {', '.join(non_zero_hours) or 'none'}"
    )
    chunks.append(
        RagChunk(
            chunk_id="presence:summary",
            kind="presence",
            title="Live Presence & Hourly Breakdown",
            text=summary_text,
            pinned=False,
        )
    )
    for sess in (overview.get("sessions") or [])[:60]:
        vid = str(sess.get("visitor_id") or "")
        st = str(sess.get("state") or "away")
        text = (
            f"Visitor: {vid} | State: {st} | Label: {sess.get('label') or 'Guest'}\n"
            f"Key: {sess.get('key_prefix') or 'none'} ({sess.get('key_id') or '-'}) | IP: {sess.get('client_ip') or '-'}\n"
            f"First seen: {_fmt_ts(sess.get('first_seen'))} | Last seen: {_fmt_ts(sess.get('last_seen'))}\n"
            f"UA: {str(sess.get('user_agent') or '-')[:140]}"
        )
        chunks.append(
            RagChunk(
                chunk_id=f"presence:{vid}",
                kind="presence",
                title=f"Session {sess.get('label') or 'Guest'} ({st})",
                text=text,
                pinned=False,
            )
        )
    return chunks


def _build_codebase_chunks(project_root: Path) -> list[RagChunk]:
    """Slice repository source files into searchable line-numbered chunks."""
    chunks: list[RagChunk] = []
    chunk_lines = 85
    overlap = 15
    for rel_path in _CODE_FILES:
        file_path = project_root / rel_path
        if not file_path.is_file():
            continue
        try:
            lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        step = max(1, chunk_lines - overlap)
        for start in range(0, len(lines), step):
            end = min(len(lines), start + chunk_lines)
            snippet = "\n".join(lines[start:end])
            if not snippet.strip():
                continue
            header = f"File: {rel_path} (L{start + 1}-L{end})"
            chunks.append(
                RagChunk(
                    chunk_id=f"code:{rel_path}:{start + 1}",
                    kind="code",
                    title=header,
                    text=f"{header}\n{snippet}",
                    pinned=False,
                )
            )
            if end >= len(lines):
                break
    return chunks


def build_rag_corpus(
    auth_manager: AuthManager,
    sql_store: SQLStore,
    job_manager: JobManager | None,
    project_root: Path,
    scope: str = "all",
) -> tuple[list[RagChunk], dict[str, Any]]:
    """Build live RAG chunks filtered optionally by scope (`all|keys|audit|live|code`)."""
    clean_scope = (scope or "all").strip().lower()
    telemetry_chunks, snapshot = _build_telemetry_and_rollup_chunks(auth_manager, sql_store, job_manager)
    chunks: list[RagChunk] = list(telemetry_chunks)

    if clean_scope in ("all", "keys"):
        chunks.extend(_build_key_chunks(auth_manager))
    if clean_scope in ("all", "audit"):
        chunks.extend(_build_audit_event_chunks(auth_manager))
    if clean_scope in ("all", "live"):
        chunks.extend(_build_presence_chunks(auth_manager))
    if clean_scope in ("all", "code"):
        chunks.extend(_build_codebase_chunks(project_root))
    return chunks, snapshot


def retrieve_rag_chunks(
    chunks: list[RagChunk],
    query: str,
    scope: str = "all",
    top_k: int = 12,
    max_chars: int = 18000,
) -> list[tuple[RagChunk, float]]:
    """Rank chunks with BM25-style lexical weighting + identifier/domain boosts."""
    q_tokens = _tokenize(query)
    q_low = (query or "").lower()
    clean_scope = (scope or "all").strip().lower()

    pinned = [c for c in chunks if c.pinned]
    candidates = [c for c in chunks if not c.pinned]

    doc_tokens = [Counter(_tokenize(f"{c.title}\n{c.text}")) for c in candidates]
    n_docs = max(1, len(candidates))
    df: Counter[str] = Counter()
    for tc in doc_tokens:
        for tok in tc:
            df[tok] += 1
    avg_dl = sum(sum(tc.values()) for tc in doc_tokens) / n_docs if doc_tokens else 1.0

    want_errors = any(w in q_low for w in ("error", "fail", "429", "502", "503", "block", "alert", "mismatch", "bug", "why"))
    want_keys = any(w in q_low for w in ("key", "quota", "limit", "renter", "user", "ip", "pending", "revoked", "bound"))
    want_live = any(w in q_low for w in ("live", "online", "running", "visitor", "session", "presence", "traffic"))
    want_code = any(w in q_low for w in ("code", "file", "endpoint", "api", "function", "bug", "schema", "database", "turso", "sqlite", "azure", "hybrid"))

    scored: list[tuple[RagChunk, float]] = []
    for chunk, tf_map in zip(candidates, doc_tokens):
        dl = max(1, sum(tf_map.values()))
        score = 0.0
        for tok in set(q_tokens):
            tf = tf_map.get(tok, 0)
            if tf <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[tok] + 0.5) / (df[tok] + 0.5))
            k1 = 1.4
            b = 0.65
            denom = tf + k1 * (1.0 - b + b * (dl / max(1.0, avg_dl)))
            score += idf * ((tf * (k1 + 1.0)) / max(0.1, denom))

        text_low = chunk.text.lower()
        for tok in set(q_tokens):
            if len(tok) >= 4 and tok in chunk.title.lower():
                score += 1.5

        if want_errors and chunk.kind == "audit" and any(s in text_low for s in ("status: error", "status: blocked", "status: partial", "blocked_ip_mismatch", "quota_exceeded")):
            score += 2.2
        if want_keys and chunk.kind == "key":
            score += 1.0
        if want_live and chunk.kind == "presence":
            score += 1.6
        if want_code and chunk.kind == "code":
            score += 1.2
        if clean_scope != "all" and (
            (clean_scope == "live" and chunk.kind == "presence")
            or chunk.kind == clean_scope
        ):
            score += 0.5

        if score > 0 or not q_tokens:
            scored.append((chunk, score))

    scored.sort(key=lambda item: item[1], reverse=True)

    selected: list[tuple[RagChunk, float]] = [(c, 100.0) for c in pinned]
    used_chars = sum(len(c.text) for c in pinned)

    # Ensure diversity across non-pinned kinds when scope == "all" and scores are tied/sparse
    seen_ids = {c.chunk_id for c in pinned}
    for chunk, sc in scored:
        if len(selected) >= len(pinned) + top_k:
            break
        if chunk.chunk_id in seen_ids:
            continue
        cost = len(chunk.text)
        if used_chars + cost > max_chars and len(selected) > len(pinned) + 2:
            continue
        selected.append((chunk, round(sc, 2)))
        seen_ids.add(chunk.chunk_id)
        used_chars += cost

    return selected


def _deterministic_rag_fallback(
    question: str,
    retrieved: list[tuple[RagChunk, float]],
    reason: str = "",
) -> str:
    """Synthesize a clean, factual grounded response when no LLM API is reachable."""
    lines = []
    if reason:
        lines.append(f"_Live LLM unavailable ({reason}); answering directly from retrieved admin telemetry & logs._")
    else:
        lines.append("_Grounded response from retrieved admin telemetry, logs, and source files:_")
    lines.append(f"\n**Query:** {question.strip()}")
    for chunk, score in retrieved[:8]:
        excerpt_lines = [ln for ln in chunk.text.splitlines() if ln.strip()][:8]
        lines.append(f"\n**[{chunk.kind}] {chunk.title}** (score {score})")
        for ln in excerpt_lines:
            lines.append(f"- `{ln}`")
    return "\n".join(lines)


def answer_admin_rag(
    question: str,
    auth_manager: AuthManager,
    sql_store: SQLStore,
    project_root: Path,
    job_manager: JobManager | None = None,
    history: list[dict[str, str]] | None = None,
    scope: str = "all",
) -> dict[str, Any]:
    """Retrieve live admin/system context and answer a technical question via LLM + fallback."""
    clean_q = (question or "").strip()
    if not clean_q:
        raise ValueError("Enter a technical question.")

    history = history or []
    recent_q_context = " ".join(
        str(m.get("content") or "")[:160]
        for m in history[-4:]
        if isinstance(m, dict) and m.get("role") == "user"
    )
    retrieval_query = f"{recent_q_context} {clean_q}".strip()

    corpus, snapshot = build_rag_corpus(
        auth_manager=auth_manager,
        sql_store=sql_store,
        job_manager=job_manager,
        project_root=project_root,
        scope=scope,
    )
    retrieved = retrieve_rag_chunks(corpus, retrieval_query, scope=scope)

    context_blocks = [
        f"=== SOURCE [{idx}] ({chunk.kind}) {chunk.title} ===\n{chunk.text}"
        for idx, (chunk, _score) in enumerate(retrieved, start=1)
    ]

    history_text = "\n".join(
        f"{'ADMIN' if m.get('role') == 'user' else 'ASSISTANT'}: {str(m.get('content') or '')[:500]}"
        for m in history[-6:]
        if isinstance(m, dict) and str(m.get("content") or "").strip()
    )

    system_msg = (
        "You are the GForm Automator Admin Technical & Security RAG Assistant. "
        "You have read-only access to retrieved live system telemetry, access keys, audit logs, "
        "presence sessions, and repository code snippets.\n"
        "Rules:\n"
        "1. Answer strictly using the retrieved SOURCE blocks. Cite exact key_prefix/key_id, IP addresses, "
        "timestamps, status codes, counts, and file paths (e.g. `app.py:542`).\n"
        "2. If a detail is absent from the retrieved sources, state clearly what is missing.\n"
        "3. Never expose raw passwords, raw admin secrets, or API keys.\n"
        "4. Be concise, technical, and actionable (suggest exact `/admin` actions or SQL/code fixes when debugging)."
    )
    user_msg_parts = [
        "Retrieved Context:\n" + "\n\n".join(context_blocks),
        f"Recent Conversation:\n{history_text}" if history_text else "",
        f"Admin Question:\n{clean_q}",
    ]
    user_msg = "\n\n".join(p for p in user_msg_parts if p)

    ai_settings = default_ai_settings()
    answer_text = ""
    provider_used = "local_rag"
    model_used = "deterministic"
    is_ai = False
    fallback_reason = ""

    providers_to_try: list[str] = []
    if ai_settings.get("api_key"):
        providers_to_try.append("azure")
    providers_to_try.append("devtoolbox")

    for prov in providers_to_try:
        try:
            raw, used_p, used_m = _invoke_single_provider(
                prov,
                system_msg,
                user_msg,
                AIConfig(provider=prov),
                wait_for_cooldown=False,
            )
            cleaned = str(raw or "").strip()
            if cleaned:
                answer_text = cleaned
                provider_used = used_p
                model_used = used_m
                is_ai = True
                break
        except AIProviderError as exc:
            fallback_reason = str(exc)
        except Exception as exc:
            fallback_reason = str(exc)

    if not answer_text:
        answer_text = _deterministic_rag_fallback(clean_q, retrieved, reason=fallback_reason)

    return {
        "ok": True,
        "answer": answer_text,
        "provider": provider_used,
        "model": model_used,
        "is_ai": is_ai,
        "snapshot": snapshot,
        "sources": [
            {
                "id": chunk.chunk_id,
                "kind": chunk.kind,
                "title": chunk.title,
                "score": score,
                "preview": chunk.text[:260],
            }
            for chunk, score in retrieved
        ],
    }
