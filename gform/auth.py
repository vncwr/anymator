"""Access key lifecycle, IP binding / anti-sharing enforcement, usage logging, and admin session auth."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any

from flask import Request

from gform.storage import SQLStore


class AuthError(RuntimeError):
    """Raised when access key or admin verification fails."""

    def __init__(self, message: str, status_code: int = 403, code: str = "forbidden") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


@dataclass(slots=True)
class KeyRecord:
    key_id: str
    key_prefix: str
    label: str
    status: str  # "pending" | "active" | "revoked"
    max_ips: int
    bound_ips: list[str]
    max_runs: int
    runs_used: int
    requested_ip: str
    requested_ua: str
    last_ip: str
    last_ua: str
    admin_note: str
    created_at: float
    updated_at: float
    last_used_at: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key_id": self.key_id,
            "key_prefix": self.key_prefix,
            "label": self.label,
            "status": self.status,
            "max_ips": self.max_ips,
            "bound_ips": list(self.bound_ips),
            "max_runs": self.max_runs,
            "runs_used": self.runs_used,
            "requested_ip": self.requested_ip,
            "requested_ua": self.requested_ua,
            "last_ip": self.last_ip,
            "last_ua": self.last_ua,
            "admin_note": self.admin_note,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_used_at": self.last_used_at,
        }


def _row_to_key(row: dict[str, Any]) -> KeyRecord:
    try:
        bound_ips = json.loads(row.get("bound_ips_json") or "[]")
        if not isinstance(bound_ips, list):
            bound_ips = []
    except Exception:
        bound_ips = []
    return KeyRecord(
        key_id=str(row["key_id"]),
        key_prefix=str(row["key_prefix"]),
        label=str(row.get("label") or ""),
        status=str(row["status"]),
        max_ips=int(row.get("max_ips") if row.get("max_ips") is not None else 1),
        bound_ips=[str(ip) for ip in bound_ips],
        max_runs=int(row.get("max_runs") if row.get("max_runs") is not None else 0),
        runs_used=int(row.get("runs_used") if row.get("runs_used") is not None else 0),
        requested_ip=str(row.get("requested_ip") or ""),
        requested_ua=str(row.get("requested_ua") or ""),
        last_ip=str(row.get("last_ip") or ""),
        last_ua=str(row.get("last_ua") or ""),
        admin_note=str(row.get("admin_note") or ""),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        last_used_at=float(row["last_used_at"]) if row.get("last_used_at") is not None else None,
    )


def hash_access_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.strip().encode("utf-8")).hexdigest()


def extract_client_ip(req: Request) -> str:
    """Resolve client IP, prioritizing Vercel's trusted edge forwarding headers."""
    candidates = [
        req.headers.get("x-vercel-forwarded-for", ""),
        req.headers.get("x-real-ip", ""),
        req.headers.get("x-forwarded-for", ""),
        req.remote_addr or "",
    ]
    for raw in candidates:
        if not raw:
            continue
        first = raw.split(",")[0].strip()
        # Strip optional port from IPv4:port
        if first.count(":") == 1 and "." in first:
            first = first.split(":", 1)[0]
        try:
            ipaddress.ip_address(first)
            return first
        except ValueError:
            continue
    return (req.remote_addr or "unknown").strip()


def extract_user_agent(req: Request) -> str:
    return (req.headers.get("User-Agent") or "")[:180]


def extract_access_key_from_request(req: Request) -> str:
    header_key = (req.headers.get("X-Access-Key") or "").strip()
    if header_key:
        return header_key
    auth_hdr = (req.headers.get("Authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    return (req.args.get("access_key") or "").strip()


class AuthManager:
    """Coordinates user access keys, admin authorization, IP binding, and audit logs."""

    def __init__(self, store: SQLStore) -> None:
        self.store = store
        self._env_admin_password = os.environ.get("GFORM_ADMIN_PASSWORD", "").strip()
        self._ephemeral_local_password = (
            "" if (self._env_admin_password or os.environ.get("VERCEL")) else secrets.token_urlsafe(12)
        )
        self._session_secret = (
            os.environ.get("GFORM_ADMIN_SECRET", "").strip()
            or self._env_admin_password
            or self._ephemeral_local_password
            or secrets.token_hex(32)
        )

    @property
    def admin_configured(self) -> bool:
        return bool(self._env_admin_password or self._ephemeral_local_password)

    @property
    def effective_admin_password(self) -> str:
        return self._env_admin_password or self._ephemeral_local_password

    @property
    def local_generated_password(self) -> str:
        return self._ephemeral_local_password

    def verify_admin_password(self, candidate: str) -> bool:
        expected = self.effective_admin_password
        if not expected:
            return False
        return hmac.compare_digest(candidate.strip(), expected)

    def sign_admin_cookie(self, ttl_seconds: int = 86400) -> str:
        exp = int(time.time()) + ttl_seconds
        payload = f"admin|{exp}"
        sig = hmac.new(self._session_secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}|{sig}"

    def verify_admin_cookie(self, token: str) -> bool:
        if not token or not self.admin_configured:
            return False
        parts = token.split("|")
        if len(parts) != 3 or parts[0] != "admin":
            return False
        try:
            exp = int(parts[1])
        except ValueError:
            return False
        if time.time() > exp:
            return False
        payload = f"{parts[0]}|{parts[1]}"
        expected_sig = hmac.new(
            self._session_secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(parts[2], expected_sig)

    def request_new_key(self, label: str, client_ip: str, user_agent: str) -> tuple[str, KeyRecord]:
        """Generate a new `pending` access key returned once to the requester."""
        self.store.ensure_schema()
        raw_key = f"gf_live_{secrets.token_hex(16)}"
        key_hash = hash_access_key(raw_key)
        key_id = f"key_{secrets.token_hex(6)}"
        key_prefix = f"{raw_key[:13]}...{raw_key[-4:]}"
        now = time.time()
        clean_label = (label or "").strip()[:80] or f"User ({client_ip})"

        self.store.execute(
            """
            INSERT INTO access_keys (
                key_id, key_hash, key_prefix, label, status,
                max_ips, bound_ips_json, max_runs, runs_used,
                requested_ip, requested_ua, last_ip, last_ua,
                admin_note, created_at, updated_at, last_used_at
            ) VALUES (?, ?, ?, ?, 'pending', 1, '[]', 0, 0, ?, ?, ?, ?, '', ?, ?, NULL)
            """,
            (key_id, key_hash, key_prefix, clean_label, client_ip, user_agent, client_ip, user_agent, now, now),
        )
        self.log_usage(
            key_id=key_id,
            key_prefix=key_prefix,
            label=clean_label,
            client_ip=client_ip,
            user_agent=user_agent,
            action="key_requested",
            target_url="",
            requested_runs=0,
            succeeded_runs=0,
            failed_runs=0,
            status="pending",
            detail="New key requested; awaiting admin approval.",
        )
        rec = self.get_key_by_id(key_id)
        assert rec is not None
        return raw_key, rec

    def get_key_by_id(self, key_id: str) -> KeyRecord | None:
        self.store.ensure_schema()
        rows = self.store.query("SELECT * FROM access_keys WHERE key_id = ?", (key_id,))
        return _row_to_key(rows[0]) if rows else None

    def get_key_by_raw(self, raw_key: str) -> KeyRecord | None:
        if not raw_key:
            return None
        self.store.ensure_schema()
        rows = self.store.query("SELECT * FROM access_keys WHERE key_hash = ?", (hash_access_key(raw_key),))
        return _row_to_key(rows[0]) if rows else None

    def authorize_request(
        self,
        raw_key: str,
        client_ip: str,
        user_agent: str,
        action: str,
        requested_runs: int = 0,
        target_url: str = "",
    ) -> KeyRecord:
        """Validate key status, bind/enforce IP limits, check quota, and update last seen IP."""
        if not raw_key:
            raise AuthError("Access key required. Generate a key and wait for admin authorization.", 401, "missing_key")

        rec = self.get_key_by_raw(raw_key)
        if not rec:
            raise AuthError("Invalid access key.", 401, "invalid_key")

        if rec.status == "pending":
            raise AuthError(
                f"Access key ({rec.key_prefix}) is pending admin authorization.",
                403,
                "pending_approval",
            )
        if rec.status != "active":
            raise AuthError(
                f"Access key ({rec.key_prefix}) has been revoked by the admin.",
                403,
                "revoked",
            )

        bound_ips = list(rec.bound_ips)
        now = time.time()

        # Anti-reselling / anti-sharing IP enforcement
        if rec.max_ips > 0 and client_ip not in bound_ips:
            if len(bound_ips) >= rec.max_ips:
                self.log_usage(
                    key_id=rec.key_id,
                    key_prefix=rec.key_prefix,
                    label=rec.label,
                    client_ip=client_ip,
                    user_agent=user_agent,
                    action=action,
                    target_url=target_url,
                    requested_runs=requested_runs,
                    succeeded_runs=0,
                    failed_runs=0,
                    status="blocked_ip_mismatch",
                    detail=f"Blocked IP {client_ip}; key locked to {', '.join(bound_ips)} (max_ips={rec.max_ips}).",
                )
                raise AuthError(
                    f"Key locked to authorized IP ({', '.join(bound_ips)}). Access from {client_ip} blocked.",
                    403,
                    "ip_mismatch",
                )
            bound_ips.append(client_ip)
        elif rec.max_ips == 0 and client_ip not in bound_ips:
            # Even when max_ips=0 (unlimited IPs), track distinct IPs seen so admin can spot reselling!
            bound_ips = (bound_ips + [client_ip])[-25:]

        if rec.max_runs > 0 and requested_runs > 0 and (rec.runs_used + requested_runs) > rec.max_runs:
            remaining = max(0, rec.max_runs - rec.runs_used)
            self.log_usage(
                key_id=rec.key_id,
                key_prefix=rec.key_prefix,
                label=rec.label,
                client_ip=client_ip,
                user_agent=user_agent,
                action=action,
                target_url=target_url,
                requested_runs=requested_runs,
                succeeded_runs=0,
                failed_runs=0,
                status="quota_exceeded",
                detail=f"Requested {requested_runs} runs; remaining quota is {remaining}/{rec.max_runs}.",
            )
            raise AuthError(
                f"Key run quota exceeded ({rec.runs_used}/{rec.max_runs} used, {remaining} remaining).",
                403,
                "quota_exceeded",
            )

        self.store.execute(
            """
            UPDATE access_keys
            SET bound_ips_json = ?, last_ip = ?, last_ua = ?, updated_at = ?, last_used_at = ?
            WHERE key_id = ?
            """,
            (json.dumps(bound_ips), client_ip, user_agent, now, now, rec.key_id),
        )
        rec.bound_ips = bound_ips
        rec.last_ip = client_ip
        rec.last_ua = user_agent
        rec.last_used_at = now
        return rec

    def record_run_usage(
        self,
        rec: KeyRecord,
        client_ip: str,
        user_agent: str,
        action: str,
        target_url: str,
        requested_runs: int,
        succeeded_runs: int,
        failed_runs: int,
        detail: str = "",
        status: str = "ok",
        consume_runs: int | None = None,
    ) -> None:
        self.store.ensure_schema()
        now = time.time()
        delta = max(0, consume_runs if consume_runs is not None else succeeded_runs)
        clean_status = (status or "ok").strip() or "ok"
        self.store.execute_many(
            [
                (
                    "UPDATE access_keys SET runs_used = runs_used + ?, last_ip = ?, last_ua = ?, last_used_at = ?, updated_at = ? WHERE key_id = ?",
                    (delta, client_ip, user_agent, now, now, rec.key_id),
                ),
                (
                    """
                    INSERT INTO usage_logs (
                        key_id, key_prefix, label, client_ip, user_agent, action,
                        target_url, requested_runs, succeeded_runs, failed_runs, status, detail, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec.key_id,
                        rec.key_prefix,
                        rec.label,
                        client_ip,
                        user_agent,
                        action,
                        target_url[:300],
                        requested_runs,
                        succeeded_runs,
                        failed_runs,
                        clean_status,
                        detail[:300],
                        now,
                    ),
                ),
            ]
        )

    def log_usage(
        self,
        key_id: str,
        key_prefix: str,
        label: str,
        client_ip: str,
        user_agent: str,
        action: str,
        target_url: str,
        requested_runs: int,
        succeeded_runs: int,
        failed_runs: int,
        status: str,
        detail: str,
    ) -> None:
        self.store.ensure_schema()
        self.store.execute(
            """
            INSERT INTO usage_logs (
                key_id, key_prefix, label, client_ip, user_agent, action,
                target_url, requested_runs, succeeded_runs, failed_runs, status, detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key_id,
                key_prefix,
                label,
                client_ip,
                user_agent,
                action,
                target_url[:300],
                requested_runs,
                succeeded_runs,
                failed_runs,
                status,
                detail[:300],
                time.time(),
            ),
        )

    # ---------- Presence (live user monitoring) ----------

    PRESENCE_ONLINE_WINDOW = 45.0

    def touch_presence(
        self,
        visitor_id: str,
        rec: KeyRecord | None,
        client_ip: str,
        user_agent: str,
        state: str,
    ) -> None:
        """Record a heartbeat (or offline leave signal) from an open app tab."""
        self.store.ensure_schema()
        now = time.time()
        hour = int(now // 3600)
        is_offline = state == "offline"
        effective_state = "away" if is_offline else ("running" if state == "running" else "idle")
        effective_seen = (now - self.PRESENCE_ONLINE_WINDOW - 5.0) if is_offline else now
        stmts: list[tuple[str, tuple[Any, ...]]] = [
            (
                """
                INSERT INTO presence (
                    visitor_id, key_id, key_prefix, label, client_ip, user_agent, state, first_seen, last_seen
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(visitor_id) DO UPDATE SET
                    key_id = excluded.key_id,
                    key_prefix = excluded.key_prefix,
                    label = excluded.label,
                    client_ip = excluded.client_ip,
                    user_agent = excluded.user_agent,
                    state = excluded.state,
                    last_seen = excluded.last_seen
                """,
                (
                    visitor_id,
                    rec.key_id if rec else "",
                    rec.key_prefix if rec else "",
                    rec.label if rec else "",
                    client_ip,
                    user_agent,
                    effective_state,
                    now,
                    effective_seen,
                ),
            ),
            (
                "INSERT OR IGNORE INTO presence_hourly (hour_bucket, visitor_id) VALUES (?, ?)",
                (hour, visitor_id),
            ),
        ]
        # Occasionally prune data older than 7 days to keep the tables small.
        if secrets.randbelow(50) == 0:
            stmts.append(("DELETE FROM presence WHERE last_seen < ?", (now - 7 * 86400,)))
            stmts.append(("DELETE FROM presence_hourly WHERE hour_bucket < ?", (hour - 7 * 24,)))
        self.store.execute_many(stmts)

    def presence_overview(self) -> dict[str, Any]:
        """Live/online counts, 24h hourly unique visitors, and recent sessions."""
        self.store.ensure_schema()
        now = time.time()
        hour = int(now // 3600)
        cutoff_24h = now - 86400
        count_rows = self.store.query(
            "SELECT COUNT(*) AS n FROM presence WHERE last_seen >= ?",
            (cutoff_24h,),
        )
        today_total = int(count_rows[0]["n"]) if count_rows else 0
        rows = self.store.query(
            "SELECT * FROM presence WHERE last_seen >= ? ORDER BY last_seen DESC LIMIT 200",
            (cutoff_24h,),
        )
        hourly_rows = self.store.query(
            "SELECT hour_bucket, COUNT(*) AS n FROM presence_hourly WHERE hour_bucket > ? GROUP BY hour_bucket",
            (hour - 24,),
        )
        by_hour = {int(r["hour_bucket"]): int(r["n"]) for r in hourly_rows}
        sessions: list[dict[str, Any]] = []
        online = running = 0
        online_keys: set[str] = set()
        for r in rows:
            last_seen = float(r.get("last_seen") or 0)
            raw_state = str(r.get("state") or "idle")
            is_online = raw_state != "away" and (now - last_seen <= self.PRESENCE_ONLINE_WINDOW)
            is_running = is_online and raw_state == "running"
            if is_online:
                online += 1
                if r.get("key_id"):
                    online_keys.add(str(r["key_id"]))
            if is_running:
                running += 1
            sessions.append(
                {
                    "visitor_id": r.get("visitor_id"),
                    "key_id": r.get("key_id") or "",
                    "key_prefix": r.get("key_prefix") or "",
                    "label": r.get("label") or "",
                    "client_ip": r.get("client_ip") or "",
                    "user_agent": r.get("user_agent") or "",
                    "state": "running" if is_running else ("online" if is_online else "away"),
                    "first_seen": float(r.get("first_seen") or 0),
                    "last_seen": last_seen,
                }
            )
        return {
            "online": online,
            "running": running,
            "online_keys": len(online_keys),
            "today": max(today_total, len(rows)),
            "hourly": [{"hour": (h) * 3600, "count": by_hour.get(h, 0)} for h in range(hour - 23, hour + 1)],
            "sessions": sessions,
            "window_seconds": int(self.PRESENCE_ONLINE_WINDOW),
        }

    def list_keys(self) -> list[KeyRecord]:
        self.store.ensure_schema()
        rows = self.store.query("SELECT * FROM access_keys ORDER BY created_at DESC")
        return [_row_to_key(r) for r in rows]

    def update_key(
        self,
        key_id: str,
        status: str | None = None,
        max_ips: int | None = None,
        max_runs: int | None = None,
        clear_bound_ips: bool = False,
        label: str | None = None,
        admin_note: str | None = None,
    ) -> KeyRecord | None:
        rec = self.get_key_by_id(key_id)
        if not rec:
            return None
        new_status = status if status in ("pending", "active", "revoked") else rec.status
        new_max_ips = max(0, int(max_ips)) if max_ips is not None else rec.max_ips
        new_max_runs = max(0, int(max_runs)) if max_runs is not None else rec.max_runs
        new_bound_ips = [] if clear_bound_ips else rec.bound_ips
        new_label = label.strip()[:80] if label is not None else rec.label
        new_note = admin_note.strip()[:240] if admin_note is not None else rec.admin_note
        now = time.time()

        self.store.execute(
            """
            UPDATE access_keys
            SET status = ?, max_ips = ?, max_runs = ?, bound_ips_json = ?, label = ?, admin_note = ?, updated_at = ?
            WHERE key_id = ?
            """,
            (new_status, new_max_ips, new_max_runs, json.dumps(new_bound_ips), new_label, new_note, now, key_id),
        )
        return self.get_key_by_id(key_id)

    def delete_key(self, key_id: str) -> bool:
        rec = self.get_key_by_id(key_id)
        if not rec:
            return False
        self.store.execute_many(
            [
                ("DELETE FROM usage_logs WHERE key_id = ?", (key_id,)),
                ("DELETE FROM access_keys WHERE key_id = ?", (key_id,)),
            ]
        )
        return True

    def count_ip_violations(self, key_id: str = "") -> int:
        self.store.ensure_schema()
        if key_id.strip():
            rows = self.store.query(
                "SELECT COUNT(*) AS n FROM usage_logs WHERE status = 'blocked_ip_mismatch' AND key_id = ?",
                (key_id.strip(),),
            )
        else:
            rows = self.store.query("SELECT COUNT(*) AS n FROM usage_logs WHERE status = 'blocked_ip_mismatch'")
        return int(rows[0]["n"]) if rows else 0

    def list_usage_logs(self, limit: int = 120, key_id: str = "") -> list[dict[str, Any]]:
        self.store.ensure_schema()
        lim = max(1, min(500, int(limit)))
        if key_id.strip():
            return self.store.query(
                "SELECT * FROM usage_logs WHERE key_id = ? ORDER BY created_at DESC LIMIT ?",
                (key_id.strip(), lim),
            )
        return self.store.query(
            "SELECT * FROM usage_logs ORDER BY created_at DESC LIMIT ?",
            (lim,),
        )
