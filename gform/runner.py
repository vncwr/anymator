"""Batch job runner with live SSE streaming, pacing, dry-run preview, and export."""

from __future__ import annotations

import csv
import io
import json
import queue
import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from gform.ai_engine import (
    AIConfig,
    AIProviderError,
    generate_answer_batch,
    recommended_batch_size,
    repair_answers_with_ai,
)
from gform.parser import FormParseError, fetch_and_parse_form
from gform.schema import FormSchema
from gform.submitter import should_attempt_ai_repair, submit_form_payload
from gform.validator import build_submission_payload


@dataclass(slots=True)
class RunRecord:
    """Audit record for a single generated/submitted form response."""

    run_index: int
    form_index: int
    form_url: str
    form_title: str
    status: str  # "submitted" | "preview" | "failed" | "blocked" | "stopped"
    provider: str
    model: str
    is_ai: bool
    page_history: list[int]
    readable_answers: dict[str, Any]
    raw_tuples: list[tuple[str, str]]
    message: str
    errors: list[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_index": self.run_index,
            "form_index": self.form_index,
            "form_url": self.form_url,
            "form_title": self.form_title,
            "status": self.status,
            "provider": self.provider,
            "model": self.model,
            "is_ai": self.is_ai,
            "page_history": list(self.page_history),
            "readable_answers": self.readable_answers,
            "raw_tuples": [[k, v] for k, v in self.raw_tuples],
            "message": self.message,
            "errors": list(self.errors),
            "timestamp": self.timestamp,
        }


@dataclass
class AutomationJob:
    """Thread-safe batch automation job state and SSE broadcaster."""

    job_id: str
    urls: list[str]
    runs_per_form: int
    dry_run: bool
    delay_seconds: float
    jitter_seconds: float
    user_input: str
    ai_config: AIConfig
    overrides_by_url: dict[str, dict[str, Any]]
    concurrency: int = 1
    status: str = "queued"  # queued | running | completed | stopped | failed
    total_target: int = 0
    completed_count: int = 0
    success_count: int = 0
    failed_count: int = 0
    blocked_count: int = 0
    records: list[RunRecord] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    stop_event: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _subscribers: list[queue.Queue[dict[str, Any] | None]] = field(default_factory=list)

    def emit(self, event_type: str, data: dict[str, Any]) -> None:
        evt = {
            "type": event_type,
            "timestamp": time.time(),
            **data,
        }
        with self._lock:
            self.events.append(evt)
            for sub in list(self._subscribers):
                sub.put(evt)

    def subscribe(self) -> queue.Queue[dict[str, Any] | None]:
        q: queue.Queue[dict[str, Any] | None] = queue.Queue()
        with self._lock:
            for evt in self.events:
                q.put(evt)
            if self.status in ("completed", "stopped", "failed"):
                q.put(None)
            else:
                self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def finish_stream(self) -> None:
        with self._lock:
            for sub in list(self._subscribers):
                sub.put(None)

    def request_stop(self) -> None:
        self.stop_event.set()

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "job_id": self.job_id,
                "status": self.status,
                "urls": list(self.urls),
                "runs_per_form": self.runs_per_form,
                "concurrency": self.concurrency,
                "dry_run": self.dry_run,
                "total_target": self.total_target,
                "completed_count": self.completed_count,
                "success_count": self.success_count,
                "failed_count": self.failed_count,
                "blocked_count": self.blocked_count,
                "records": [r.to_dict() for r in sorted(self.records, key=lambda item: item.run_index)],
            }


class JobManager:
    """In-memory manager for active and finished Google Form automation jobs."""

    def __init__(self) -> None:
        self._jobs: dict[str, AutomationJob] = {}
        self._lock = threading.Lock()

    def get(self, job_id: str) -> AutomationJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self._jobs.values())
        return [
            {
                "job_id": j.job_id,
                "status": j.status,
                "completed_runs": j.completed_count,
                "total_target_runs": j.total_target,
                "success_count": j.success_count,
                "failed_count": j.failed_count,
                "blocked_count": j.blocked_count,
                "dry_run": j.dry_run,
            }
            for j in jobs
        ]

    def start_job(
        self,
        urls: list[str],
        runs_per_form: int,
        user_input: str,
        ai_config: AIConfig,
        overrides_by_url: dict[str, dict[str, Any]] | None = None,
        delay_seconds: float = 1.5,
        jitter_seconds: float = 0.8,
        dry_run: bool = False,
        concurrency: int = 1,
    ) -> AutomationJob:
        clean_urls = [u.strip() for u in urls if u.strip()]
        job_id = uuid.uuid4().hex[:12]
        job = AutomationJob(
            job_id=job_id,
            urls=clean_urls,
            runs_per_form=max(1, runs_per_form),
            dry_run=dry_run,
            delay_seconds=max(0.0, delay_seconds),
            jitter_seconds=max(0.0, jitter_seconds),
            user_input=user_input,
            ai_config=ai_config,
            overrides_by_url=overrides_by_url or {},
            concurrency=max(1, min(8, int(concurrency or 1))),
            total_target=len(clean_urls) * max(1, runs_per_form),
        )
        with self._lock:
            self._jobs[job_id] = job

        thread = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        thread.start()
        return job

    def _sleep_paced(self, job: AutomationJob, seconds: float) -> bool:
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            if job.stop_event.is_set():
                return False
            time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
        return not job.stop_event.is_set()

    def _run_job(self, job: AutomationJob) -> None:
        job.status = "running"
        job.emit(
            "job_started",
            {
                "job_id": job.job_id,
                "total_target": job.total_target,
                "form_count": len(job.urls),
                "runs_per_form": job.runs_per_form,
                "dry_run": job.dry_run,
            },
        )

        global_run_idx = 0
        try:
            for form_idx, raw_url in enumerate(job.urls, start=1):
                if job.stop_event.is_set():
                    break

                job.emit(
                    "log",
                    {
                        "level": "info",
                        "message": f"[Form {form_idx}/{len(job.urls)}] Inspecting {raw_url}...",
                    },
                )

                try:
                    schema, _ = fetch_and_parse_form(raw_url)
                except FormParseError as exc:
                    job.emit(
                        "log",
                        {
                            "level": "error",
                            "message": f"[Form {form_idx}] Failed to parse {raw_url}: {exc}",
                        },
                    )
                    for _ in range(job.runs_per_form):
                        global_run_idx += 1
                        rec = RunRecord(
                            run_index=global_run_idx,
                            form_index=form_idx,
                            form_url=raw_url,
                            form_title="Unparsed Form",
                            status="failed",
                            provider="none",
                            model="none",
                            is_ai=False,
                            page_history=[],
                            readable_answers={},
                            raw_tuples=[],
                            message=str(exc),
                            errors=[str(exc)],
                        )
                        self._record_result(job, rec)
                    continue

                job.emit(
                    "form_inspected",
                    {
                        "form_index": form_idx,
                        "schema": schema.to_dict(),
                    },
                )

                if schema.is_blocked:
                    reason = "; ".join(schema.blockers)
                    job.emit(
                        "log",
                        {
                            "level": "warn",
                            "message": f"[Form {form_idx}] Blocked ({schema.title}): {reason}",
                        },
                    )
                    for _ in range(job.runs_per_form):
                        global_run_idx += 1
                        rec = RunRecord(
                            run_index=global_run_idx,
                            form_index=form_idx,
                            form_url=raw_url,
                            form_title=schema.title,
                            status="blocked",
                            provider="none",
                            model="none",
                            is_ai=False,
                            page_history=[],
                            readable_answers={},
                            raw_tuples=[],
                            message=reason,
                            errors=list(schema.blockers),
                        )
                        self._record_result(job, rec)
                    continue

                overrides = job.overrides_by_url.get(raw_url) or job.overrides_by_url.get(schema.resolved_url) or {}
                batch_sz = recommended_batch_size(schema, job.ai_config)

                chunks: list[tuple[int, int, int]] = []
                remaining = job.runs_per_form
                local_run_num = 1
                while remaining > 0:
                    chunk_sz = min(batch_sz, remaining)
                    chunks.append((global_run_idx + 1, local_run_num, chunk_sz))
                    global_run_idx += chunk_sz
                    local_run_num += chunk_sz
                    remaining -= chunk_sz

                halt_form_event = threading.Event()
                effective_workers = min(max(1, job.concurrency), len(chunks))
                if effective_workers > 1:
                    job.emit(
                        "log",
                        {
                            "level": "info",
                            "message": f"[Form {form_idx}] Dispatching {len(chunks)} batch(es) across {effective_workers} parallel workers...",
                        },
                    )

                def _should_abort() -> bool:
                    return job.stop_event.is_set() or halt_form_event.is_set()

                def _process_chunk(chunk_info: tuple[int, int, int]) -> None:
                    c_global_start, c_local_start, c_size = chunk_info
                    if _should_abort():
                        return

                    job.emit(
                        "log",
                        {
                            "level": "info",
                            "message": f"[Form {form_idx}] Generating AI answers for {c_size} response(s) (runs #{c_global_start}..#{c_global_start + c_size - 1})...",
                        },
                    )

                    try:
                        ai_res = generate_answer_batch(
                            schema=schema,
                            user_input=job.user_input,
                            count=c_size,
                            config=job.ai_config,
                            overrides=overrides,
                            start_run_index=c_local_start,
                            status_cb=lambda msg: job.emit("log", {"level": "info", "message": msg}),
                            stop_check=_should_abort,
                        )
                    except AIProviderError as exc:
                        if _should_abort() and "Cancelled" in str(exc):
                            return
                        job.emit(
                            "log",
                            {
                                "level": "error",
                                "message": f"[Form {form_idx}] AI generation failed (runs #{c_global_start}..#{c_global_start + c_size - 1}): {exc}",
                            },
                        )
                        for offset in range(c_size):
                            rec = RunRecord(
                                run_index=c_global_start + offset,
                                form_index=form_idx,
                                form_url=raw_url,
                                form_title=schema.title,
                                status="failed",
                                provider=job.ai_config.provider,
                                model=job.ai_config.model or "auto",
                                is_ai=False,
                                page_history=[],
                                readable_answers={},
                                raw_tuples=[],
                                message=str(exc),
                                errors=[str(exc)],
                            )
                            self._record_result(job, rec)
                        return

                    for note in ai_res.notes:
                        job.emit("log", {"level": "warn", "message": note})

                    for offset, raw_answers in enumerate(ai_res.answers_list):
                        if _should_abort():
                            break
                        run_id = c_global_start + offset
                        form_tuples, readable, visited = build_submission_payload(
                            schema=schema,
                            raw_answers=raw_answers,
                            overrides=overrides,
                        )

                        if job.dry_run:
                            rec = RunRecord(
                                run_index=run_id,
                                form_index=form_idx,
                                form_url=raw_url,
                                form_title=schema.title,
                                status="preview",
                                provider=ai_res.provider_used,
                                model=ai_res.model_used,
                                is_ai=ai_res.is_ai,
                                page_history=visited,
                                readable_answers=readable,
                                raw_tuples=form_tuples,
                                message="Dry-run preview generated (not submitted).",
                            )
                            self._record_result(job, rec)
                        else:
                            sub_res = submit_form_payload(
                                schema=schema,
                                form_tuples=form_tuples,
                                fresh_session=True,
                            )

                            if should_attempt_ai_repair(sub_res) and not _should_abort():
                                job.emit(
                                    "log",
                                    {
                                        "level": "warn",
                                        "message": f"[Run #{run_id}] Rejected ({sub_res.errors}); repairing via AI...",
                                    },
                                )
                                try:
                                    repaired = repair_answers_with_ai(
                                        schema=schema,
                                        previous_answers=raw_answers,
                                        google_errors=sub_res.errors,
                                        user_input=job.user_input,
                                        config=job.ai_config,
                                        stop_check=_should_abort,
                                    )
                                    form_tuples, readable, visited = build_submission_payload(
                                        schema=schema,
                                        raw_answers=repaired,
                                        overrides=overrides,
                                    )
                                    sub_res = submit_form_payload(
                                        schema=schema,
                                        form_tuples=form_tuples,
                                        fresh_session=True,
                                    )
                                except Exception as repair_exc:
                                    sub_res.errors.append(f"AI repair skipped: {repair_exc}")

                            status_str = (
                                "submitted"
                                if sub_res.ok
                                else "blocked"
                                if sub_res.blocked
                                else "failed"
                            )
                            rec = RunRecord(
                                run_index=run_id,
                                form_index=form_idx,
                                form_url=raw_url,
                                form_title=schema.title,
                                status=status_str,
                                provider=ai_res.provider_used,
                                model=ai_res.model_used,
                                is_ai=ai_res.is_ai,
                                page_history=visited,
                                readable_answers=readable,
                                raw_tuples=form_tuples,
                                message=sub_res.message,
                                errors=sub_res.errors,
                            )
                            self._record_result(job, rec)

                            if sub_res.blocked:
                                halt_form_event.set()
                                job.emit(
                                    "log",
                                    {
                                        "level": "warn",
                                        "message": f"[Form {form_idx}] Halted remaining runs for this form: {sub_res.message}",
                                    },
                                )
                                break

                        if not job.dry_run and not _should_abort() and (offset + 1 < c_size or effective_workers == 1):
                            wait = job.delay_seconds + random.uniform(0.0, job.jitter_seconds)
                            if wait > 0 and not self._sleep_paced(job, wait):
                                break

                if effective_workers <= 1:
                    for ch in chunks:
                        if _should_abort():
                            break
                        _process_chunk(ch)
                else:
                    with ThreadPoolExecutor(max_workers=effective_workers) as executor:
                        futures = [executor.submit(_process_chunk, ch) for ch in chunks]
                        for fut in as_completed(futures):
                            if job.stop_event.is_set() or halt_form_event.is_set():
                                for pending in futures:
                                    pending.cancel()
                            fut.result()

            job.status = "stopped" if job.stop_event.is_set() else "completed"
        except Exception as exc:
            job.status = "failed"
            job.emit("log", {"level": "error", "message": f"Unexpected job error: {exc}"})
        finally:
            job.emit("job_finished", job.summary())
            job.finish_stream()

    def _record_result(self, job: AutomationJob, rec: RunRecord) -> None:
        with job._lock:
            job.records.append(rec)
            job.completed_count += 1
            if rec.status in ("submitted", "preview"):
                job.success_count += 1
            elif rec.status == "blocked":
                job.blocked_count += 1
            else:
                job.failed_count += 1
        job.emit(
            "run_update",
            {
                "record": rec.to_dict(),
                "completed_count": job.completed_count,
                "total_target": job.total_target,
                "success_count": job.success_count,
                "failed_count": job.failed_count,
                "blocked_count": job.blocked_count,
            },
        )


def export_records_csv(job: AutomationJob) -> str:
    """Serialize all run records of a job into a flat CSV report."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "run_index",
            "form_index",
            "form_title",
            "form_url",
            "status",
            "provider",
            "model",
            "is_ai",
            "page_history",
            "message",
            "answers_json",
            "errors",
        ]
    )
    for rec in sorted(job.records, key=lambda item: item.run_index):
        writer.writerow(
            [
                rec.run_index,
                rec.form_index,
                rec.form_title,
                rec.form_url,
                rec.status,
                rec.provider,
                rec.model,
                rec.is_ai,
                ",".join(str(p) for p in rec.page_history),
                rec.message,
                json.dumps(rec.readable_answers, ensure_ascii=False),
                " | ".join(rec.errors),
            ]
        )
    return output.getvalue()
