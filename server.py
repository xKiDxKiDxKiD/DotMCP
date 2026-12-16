#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import ipaddress
import json
import os
import secrets
import socket
import sqlite3
import time
from collections import deque
from contextlib import asynccontextmanager, closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from agent_runtime import (
    SCHEMA as AGENT_SCHEMA, TERMINAL, AgentRuntime, RuntimeErrorDetail, integer, new_id, require_text, string_list,
)
import studio
from runtime_spec import (
    ASTRA, DOT_INSTRUCTIONS, DOT_WORKER_TOOLS, ENVIRONMENT_SPECS, MODEL_SPECS, ORCHESTRATOR_INSTRUCTIONS,
    ORCHESTRATOR_TOOLS, format_dot_control_body, format_dot_dispatch_body, validate_and_lint_agents,
)

# ---------------- Configuration ----------------

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"

PUBLIC_DOMAIN = os.environ.get("PUBLIC_DOMAIN", "localhost").strip()
PUBLIC_ORIGIN = f"https://{PUBLIC_DOMAIN}"
RESOURCE_URL = f"{PUBLIC_ORIGIN}/mcp"
ORCHESTRATOR_PATH = "/mcp/orchestrator"
ORCHESTRATOR_URL = PUBLIC_ORIGIN + ORCHESTRATOR_PATH
ORCHESTRATOR_SCOPE = "mcp:orchestrate"
_RESOURCE_META_PATH = "/.well-known/oauth-protected-resource"
APPROVAL_PASSWORD = os.environ.get("APPROVAL_PASSWORD", "").strip()
SESSION_SECRET = os.environ.get("SESSION_SECRET", secrets.token_urlsafe(32)).strip()
AG_API_KEY = os.environ.get("AG_API_KEY", "").strip()
STATIC_CLIENT_ID = os.environ.get("STATIC_CLIENT_ID", "").strip()
STATIC_CLIENT_SECRET = os.environ.get("STATIC_CLIENT_SECRET", "").strip()
DB_PATH = Path(os.environ.get("DOT_MCP_DB_PATH", ".data/tasks.sqlite3"))

ACCESS_TOKEN_TTL = int(os.environ.get("ACCESS_TOKEN_TTL", "86400"))       # 24h
REFRESH_TOKEN_TTL = int(os.environ.get("REFRESH_TOKEN_TTL", "2592000"))   # 30d
AUTH_CODE_TTL = 180
DEFAULT_SUB_TTL_MS = 7 * 24 * 3600 * 1000                                 # 7d
MAX_SUB_TTL_MS = 30 * 24 * 3600 * 1000                                    # 30d
MAX_LOGIN_FAILS = 5
LOCKOUT_SECONDS = 300
MAX_WEBHOOK_BYTES = 240_000                                               # Safe margin under 256 KiB

MCP_EVENTS_EXTENSION = "io.modelcontextprotocol/events"
SUPPORTED_VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26")

_FAIL_TRACKER: Dict[str, List[float]] = {}
_LOCKED_UNTIL: Dict[str, float] = {}
_CSRF_TOKENS: Dict[str, float] = {}
_STATE_VERSION = 1
_STATE_EVENT = asyncio.Event()
_SHUTTING_DOWN = False
_PROTOCOL_TRACE: Deque[Dict[str, Any]] = deque(maxlen=60)
_DELIVERY_TASKS: set[asyncio.Task] = set()


def now_ts() -> float:
    return time.time()


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_dt(ts: float) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def fmt_short_dt(ts: float) -> str:
    if not ts:
        return "-"
    dt = datetime.fromtimestamp(ts)
    if dt.date() == datetime.now().date():
        return dt.strftime("%H:%M:%S")
    return dt.strftime("%m-%d %H:%M")


def fmt_duration(sec: Optional[int]) -> str:
    if sec is None or sec < 0:
        return ""
    if sec < 60:
        return f"{sec}s"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


def sha256_hex(val: str) -> str:
    return hashlib.sha256(val.encode("utf-8")).hexdigest()


def pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def real_client_ip(request: Request) -> str:
    for hdr in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
        v = request.headers.get(hdr, "").strip()
        if v:
            return v.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def notify_state_change() -> None:
    global _STATE_VERSION, _STATE_EVENT
    _STATE_VERSION += 1
    event, _STATE_EVENT = _STATE_EVENT, asyncio.Event()
    event.set()


def trace_event(kind: str, info: str) -> None:
    _PROTOCOL_TRACE.appendleft({"ts": now_ts(), "time": fmt_short_dt(now_ts()), "kind": kind, "info": info[:240]})


# ---------------- SQLite Store ----------------


def db_connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    with closing(db_connect()) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS clients (
                client_id TEXT PRIMARY KEY,
                client_secret_hash TEXT NOT NULL DEFAULT '',
                client_name TEXT NOT NULL DEFAULT '',
                redirect_uris TEXT NOT NULL DEFAULT '[]',
                token_endpoint_auth_method TEXT NOT NULL DEFAULT 'none',
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_codes (
                code_hash TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                code_challenge TEXT NOT NULL,
                scope TEXT NOT NULL,
                resource TEXT NOT NULL DEFAULT '',
                expires_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS access_tokens (
                token_hash TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                scope TEXT NOT NULL,
                expires_at REAL NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS refresh_tokens (
                token_hash TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                scope TEXT NOT NULL,
                expires_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS threads (
                id TEXT PRIMARY KEY,
                subject TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'default',
                status TEXT NOT NULL DEFAULT 'waiting',
                progress_note TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                waiting_since REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                body TEXT NOT NULL,
                models_used TEXT NOT NULL DEFAULT '',
                latency_sec INTEGER,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, created_at ASC);
            CREATE TABLE IF NOT EXISTS subscriptions (
                id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL DEFAULT '',
                event_name TEXT NOT NULL,
                arguments_json TEXT NOT NULL DEFAULT '{}',
                delivery_mode TEXT NOT NULL DEFAULT 'webhook',
                callback_url TEXT NOT NULL,
                secret TEXT NOT NULL,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL,
                last_delivery_at REAL NOT NULL DEFAULT 0,
                last_delivery_status TEXT NOT NULL DEFAULT 'verified'
            );
            CREATE TABLE IF NOT EXISTS event_log (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                event_name TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'default',
                thread_id TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            """
        )
        conn.executescript(AGENT_SCHEMA)
        for table in ("access_tokens", "refresh_tokens"):
            if "resource" not in {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN resource TEXT NOT NULL DEFAULT ''")
        if STATIC_CLIENT_ID:
            conn.execute(
                """
                INSERT INTO clients (client_id, client_secret_hash, client_name, redirect_uris, token_endpoint_auth_method, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(client_id) DO UPDATE SET
                    client_secret_hash = excluded.client_secret_hash,
                    token_endpoint_auth_method = excluded.token_endpoint_auth_method
                """,
                (
                    STATIC_CLIENT_ID,
                    sha256_hex(STATIC_CLIENT_SECRET) if STATIC_CLIENT_SECRET else "",
                    "Static Dot MCP Client",
                    json.dumps(["*"]),
                    "client_secret_post" if STATIC_CLIENT_SECRET else "none",
                    now_ts(),
                ),
            )


runtime = AgentRuntime(lambda: db_connect(), notify_state_change)


# ---------------- OAuth 2.1 Helpers ----------------


def get_client(client_id: str) -> Optional[Dict[str, Any]]:
    with closing(db_connect()) as conn, conn:
        row = conn.execute("SELECT * FROM clients WHERE client_id = ?", (client_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["redirect_uris"] = json.loads(d["redirect_uris"] or "[]")
        return d


def is_valid_redirect_uri(uri: str) -> bool:
    try:
        u = urlparse(uri)
    except Exception:
        return False
    if u.scheme == "https" and bool(u.netloc):
        return True
    if u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1"):
        return True
    return False


def redirect_uri_allowed(client: Dict[str, Any], uri: str) -> bool:
    if not is_valid_redirect_uri(uri):
        return False
    allowed = client.get("redirect_uris") or []
    return "*" in allowed or uri in allowed


def append_query(url: str, extra: Dict[str, str]) -> str:
    u = urlparse(url)
    pairs = list(parse_qsl(u.query, keep_blank_values=True))
    for k, v in extra.items():
        if v is not None and v != "":
            pairs.append((k, v))
    return urlunparse((u.scheme, u.netloc, u.path, u.params, urlencode(pairs), u.fragment))


def issue_token_pair(client_id: str, scope: str, resource: str) -> Dict[str, Any]:
    now = now_ts()
    access_raw = "dot_at_" + secrets.token_urlsafe(40)
    refresh_raw = "dot_rt_" + secrets.token_urlsafe(48)
    with closing(db_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO access_tokens (token_hash, client_id, scope, expires_at, resource) VALUES (?, ?, ?, ?, ?)",
            (sha256_hex(access_raw), client_id, scope, now + ACCESS_TOKEN_TTL, resource),
        )
        conn.execute(
            "INSERT INTO refresh_tokens (token_hash, client_id, scope, expires_at, resource) VALUES (?, ?, ?, ?, ?)",
            (sha256_hex(refresh_raw), client_id, scope, now + REFRESH_TOKEN_TTL, resource),
        )
    return {
        "access_token": access_raw,
        "token_type": "Bearer",
        "expires_in": ACCESS_TOKEN_TTL,
        "refresh_token": refresh_raw,
        "scope": scope,
    }


def validate_bearer(request: Request, resource: str) -> Optional[Dict[str, Any]]:
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        return None
    if resource == ORCHESTRATOR_URL and AG_API_KEY and hmac.compare_digest(token, AG_API_KEY):
        return {"client_id": "local-agy", "scope": ORCHESTRATOR_SCOPE, "local": True}
    h = sha256_hex(token)
    now = now_ts()
    with closing(db_connect()) as conn, conn:
        row = conn.execute(
            "SELECT client_id, scope, expires_at, revoked, resource FROM access_tokens WHERE token_hash = ?",
            (h,),
        ).fetchone()
    if not row or row["revoked"] or float(row["expires_at"]) <= now:
        return None
    if (row["resource"] or RESOURCE_URL) != resource:
        return None
    return {"client_id": row["client_id"], "scope": row["scope"]}


def check_lockout(ip: str) -> int:
    until = _LOCKED_UNTIL.get(ip, 0.0)
    return int(until - now_ts()) + 1 if until > now_ts() else 0


def record_login_failure(ip: str) -> int:
    now = now_ts()
    arr = [t for t in _FAIL_TRACKER.get(ip, []) if now - t < LOCKOUT_SECONDS]
    arr.append(now)
    _FAIL_TRACKER[ip] = arr
    if len(arr) >= MAX_LOGIN_FAILS:
        _LOCKED_UNTIL[ip] = now + LOCKOUT_SECONDS
        _FAIL_TRACKER[ip] = []
        return LOCKOUT_SECONDS
    return 0


def clear_login_failures(ip: str) -> None:
    _FAIL_TRACKER.pop(ip, None)
    _LOCKED_UNTIL.pop(ip, None)


def issue_csrf() -> str:
    now = now_ts()
    for k, exp in list(_CSRF_TOKENS.items()):
        if exp < now:
            _CSRF_TOKENS.pop(k, None)
    tok = secrets.token_urlsafe(24)
    _CSRF_TOKENS[tok] = now + 600
    return tok


def consume_csrf(tok: str) -> bool:
    return _CSRF_TOKENS.pop(tok, 0.0) > now_ts()


# ---------------- Chat UI Session Cookie ----------------


def make_chat_cookie() -> str:
    exp = str(int(now_ts() + 30 * 86400))
    sig = hmac.new(SESSION_SECRET.encode("utf-8"), exp.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def verify_chat_cookie(request: Request) -> bool:
    val = request.cookies.get("dot_chat_sess", "")
    if "." not in val:
        return False
    exp_s, sig = val.split(".", 1)
    try:
        if int(exp_s) <= int(now_ts()):
            return False
    except ValueError:
        return False
    expected = hmac.new(SESSION_SECRET.encode("utf-8"), exp_s.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


# ---------------- Standard Webhooks + MCP Events (SEP-3415) ----------------


def validate_webhook_url(url: str) -> Tuple[bool, str]:
    try:
        u = urlparse(url.strip())
    except Exception:
        return False, "Invalid callback URL"
    allow_local = os.environ.get("ALLOW_LOCAL_WEBHOOK_TEST", "") == "1"
    if u.scheme != "https":
        if not (allow_local and u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")):
            return False, "Webhook callback URL must use https://"
    if not u.hostname:
        return False, "Missing hostname in callback URL"
    if allow_local and u.hostname in ("127.0.0.1", "localhost"):
        return True, ""
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or 443)
    except socket.gaierror as exc:
        return False, f"DNS resolution failed for {u.hostname}: {exc}"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False, f"SSRF guard blocked non-public IP {ip}"
    return True, ""


def decode_whsec_key(secret: str) -> bytes:
    s = secret.strip()
    if s.startswith("whsec_"):
        b64 = s[6:]
        pad = "=" * ((4 - len(b64) % 4) % 4)
        try:
            return base64.b64decode(b64 + pad)
        except Exception:
            pass
    return s.encode("utf-8")


def derive_subscription_id(client_id: str, callback_url: str, event_name: str, canonical_args: str) -> str:
    raw = f"{client_id}\n{callback_url}\n{event_name}\n{canonical_args}".encode("utf-8")
    return "sub_" + hashlib.sha256(raw).hexdigest()[:24]


_VERIFIED_CALLBACKS: Dict[Tuple[str, str], float] = {}


def sign_standard_webhook(
    secret: str,
    raw_body: bytes,
    webhook_id: str,
    subscription_id: str,
    old_secret: str = "",
) -> Dict[str, str]:
    ts = str(int(now_ts()))
    signed_payload = f"{webhook_id}.{ts}.".encode("utf-8") + raw_body
    sigs = []
    for sec in (secret, old_secret):
        if not sec:
            continue
        key = decode_whsec_key(sec)
        digest = hmac.new(key, signed_payload, hashlib.sha256).digest()
        sigs.append("v1," + base64.b64encode(digest).decode("ascii"))
    return {
        "Content-Type": "application/json",
        "webhook-id": webhook_id,
        "webhook-timestamp": ts,
        "webhook-signature": " ".join(sigs),
        "X-MCP-Subscription-Id": subscription_id,
    }


def latest_cursor() -> str:
    with closing(db_connect()) as conn, conn:
        row = conn.execute("SELECT MAX(seq) AS m FROM event_log").fetchone()
    return str(int(row["m"] or 0))


def active_subscriptions(event_name: Optional[str] = None) -> List[Dict[str, Any]]:
    now = now_ts()
    with closing(db_connect()) as conn, conn:
        if event_name:
            rows = conn.execute(
                "SELECT * FROM subscriptions WHERE event_name = ? AND expires_at > ?",
                (event_name, now),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM subscriptions WHERE expires_at > ?", (now,)).fetchall()
    return [dict(r) for r in rows]


def _sub_matches(sub: Dict[str, Any], channel: str, thread_id: str) -> bool:
    try:
        args = json.loads(sub.get("arguments_json") or "{}")
    except Exception:
        args = {}
    if not isinstance(args, dict):
        return True
    if args.get("channel") and str(args["channel"]) != channel:
        return False
    if args.get("thread_id") and str(args["thread_id"]) != thread_id:
        return False
    return True


async def deliver_event_webhooks(
    http_client: httpx.AsyncClient,
    *,
    event_id: str,
    event_name: str,
    cursor: str,
    channel: str,
    thread_id: str,
    data: Dict[str, Any],
    single_target=None,
) -> List[Dict[str, Any]]:
    subs = [s for s in active_subscriptions(event_name) if s["delivery_mode"] == "webhook" and _sub_matches(s, channel, thread_id)]
    results: List[Dict[str, Any]] = []
    if single_target is not None and [sub["id"] for sub in subs] != [single_target]:
        return results
    if not subs:
        return results

    # Strictly match payloadSchema (no extra keys, no top-level 'type' on event objects)
    body_str = str(data.get("body", ""))
    recovery = "\n\n[正文已截断。批次用 get_pending_runs 并传入批次 ID，普通对话用 get_pending_tasks。]"
    if len(body_str.encode("utf-8")) > 180_000:
        body_str = body_str[:50000] + recovery

    safe_data = {
        "thread_id": str(data.get("thread_id", "")),
        "message_id": str(data.get("message_id", "")),
        "subject": str(data.get("subject", "")),
        "channel": str(data.get("channel", "default")),
        "sender": str(data.get("sender", "gemini")),
        "body": body_str,
        "created_at": str(data.get("created_at", iso_utc(now_ts()))),
    }

    ts_iso = iso_utc(now_ts())
    envelope = {
        "eventId": event_id,
        "name": event_name,
        "timestamp": ts_iso,
        "data": safe_data,
        "cursor": cursor,
    }
    raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > MAX_WEBHOOK_BYTES:
        safe_data["body"] = body_str[:12000] + recovery
        envelope["data"] = safe_data
        raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

    for sub in subs:
        ok = False
        last_status = "error"
        attempts = 1 if single_target is not None else 3
        for attempt in range(attempts):
            # Official spec: webhook-id MUST equal eventId; fresh timestamp+signature on each retry
            headers = sign_standard_webhook(
                sub["secret"],
                raw,
                webhook_id=event_id,
                subscription_id=sub["id"],
            )
            try:
                resp = await http_client.post(sub["callback_url"], content=raw, headers=headers, timeout=12.0)
                last_status = f"HTTP {resp.status_code}"
                if 200 <= resp.status_code < 300:
                    ok = True
                    break
                if resp.status_code in (410, 413) or (400 <= resp.status_code < 500 and resp.status_code not in (408, 429)):
                    break
            except Exception as exc:
                last_status = f"ERR {type(exc).__name__}"
            if attempt + 1 < attempts:
                await asyncio.sleep(1.5 * (2 ** attempt))

        with closing(db_connect()) as conn, conn:
            conn.execute(
                "UPDATE subscriptions SET last_delivery_at = ?, last_delivery_status = ? WHERE id = ?",
                (now_ts(), last_status, sub["id"]),
            )
        trace_event("webhook_push", f"{event_name} -> {sub['id']} ({last_status})")
        results.append({"subscription_id": sub["id"], "ok": ok, "status": last_status})

    notify_state_change()
    return results


# ---------------- Thread / Message Operations ----------------


def create_or_append_gemini_message(
    *,
    body: str,
    subject: str = "",
    thread_id: str = "",
    channel: str = "default",
    connection: Optional[sqlite3.Connection] = None,
    sender: str = "gemini",
    is_control: bool = False,
) -> Tuple[str, str, str, str, str]:
    now = now_ts()
    tid = thread_id.strip()
    mid = "m_" + secrets.token_hex(8)
    ch = (channel or "default").strip() or "default"

    with (nullcontext(connection) if connection else closing(db_connect())) as conn, (nullcontext() if connection else conn):
        if tid:
            row = conn.execute("SELECT id, subject, channel FROM threads WHERE id = ?", (tid,)).fetchone()
            if not row:
                subj = subject.strip() or body.strip().splitlines()[0][:60] or "未命名任务"
                conn.execute(
                    "INSERT INTO threads (id, subject, channel, status, progress_note, created_at, updated_at, waiting_since) VALUES (?, ?, ?, 'waiting', '', ?, ?, ?)",
                    (tid, subj, ch, now, now, now),
                )
            else:
                subj = row["subject"]
                ch = row["channel"]
                # runtime.control owns the run state. A notification is not a new request.
                if is_control:
                    conn.execute("UPDATE threads SET updated_at = ? WHERE id = ?", (now, tid))
                else:
                    conn.execute(
                        "UPDATE threads SET status = 'waiting', progress_note = '', updated_at = ?, waiting_since = ? WHERE id = ?",
                        (now, now, tid),
                    )
        else:
            tid = "t_" + datetime.now().strftime("%m%d_%H%M%S_") + secrets.token_hex(3)
            first_line = (body.strip().splitlines()[0] if body.strip() else "未命名任务")[:64]
            subj = subject.strip() or first_line
            conn.execute(
                "INSERT INTO threads (id, subject, channel, status, progress_note, created_at, updated_at, waiting_since) VALUES (?, ?, ?, 'waiting', '', ?, ?, ?)",
                (tid, subj, ch, now, now, now),
            )

        conn.execute(
            "INSERT INTO messages (id, thread_id, sender, body, models_used, latency_sec, created_at) VALUES (?, ?, ?, ?, '', NULL, ?)",
            (mid, tid, sender, body.strip(), now),
        )

        event_id = "evt_" + secrets.token_hex(8)
        payload = {
            "thread_id": tid,
            "message_id": mid,
            "subject": subj,
            "channel": ch,
            "sender": sender,
            "body": body.strip(),
            "created_at": iso_utc(now),
        }
        cur = conn.execute(
            "INSERT INTO event_log (event_id, event_name, channel, thread_id, payload_json, created_at) VALUES (?, 'task.dispatched', ?, ?, ?, ?)",
            (event_id, ch, tid, json.dumps(payload, ensure_ascii=False), now),
        )
        cursor = str(cur.lastrowid)

    if connection is None:
        notify_state_change()
    return tid, mid, subj, event_id, cursor


def append_dot_reply(*, thread_id: str, body: str, models_used: str = "", structured: bool = False) -> Dict[str, Any]:
    now = now_ts()
    tid = thread_id.strip()
    mid = "m_" + secrets.token_hex(8)

    with closing(db_connect()) as conn, conn:
        row = conn.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
        if not row:
            # Create thread gracefully if Dot replies with an unknown ID
            conn.execute(
                "INSERT INTO threads (id, subject, channel, status, progress_note, created_at, updated_at, waiting_since) VALUES (?, ?, 'default', 'replied', '', ?, ?, 0)",
                (tid, f"Dot 回复 ({tid})", now, now),
            )
            latency_sec = None
        else:
            ws = float(row["waiting_since"] or 0)
            latency_sec = int(round(now - ws)) if ws > 0 and now >= ws else None
            if structured:
                conn.execute("UPDATE threads SET updated_at = ? WHERE id = ?", (now, tid))
            else:
                conn.execute(
                    "UPDATE threads SET status = 'replied', progress_note = '', updated_at = ?, waiting_since = 0 WHERE id = ?",
                    (now, tid),
                )

        conn.execute(
            "INSERT INTO messages (id, thread_id, sender, body, models_used, latency_sec, created_at) VALUES (?, ?, 'dot', ?, ?, ?, ?)",
            (mid, tid, body.strip(), models_used.strip(), latency_sec, now),
        )

    notify_state_change()
    trace_event("dot_reply", f"thread={tid} len={len(body)} latency={fmt_duration(latency_sec)}")
    return {
        "ok": True,
        "thread_id": tid,
        "message_id": mid,
        "latency_sec": latency_sec,
        "latency_str": fmt_duration(latency_sec),
    }


def update_dot_progress(*, thread_id: str, note: str) -> Dict[str, Any]:
    now = now_ts()
    tid = thread_id.strip()
    with closing(db_connect()) as conn, conn:
        row = conn.execute("SELECT id FROM threads WHERE id = ?", (tid,)).fetchone()
        if not row:
            return {"ok": False, "error": f"Thread not found: {tid}"}
        conn.execute("UPDATE threads SET progress_note = ?, updated_at = ? WHERE id = ?", (note.strip()[:240], now, tid))
    notify_state_change()
    return {"ok": True, "thread_id": tid, "progress_note": note.strip()[:240]}


def get_thread_full(thread_id: str, *, include_run=False) -> Optional[Dict[str, Any]]:
    with closing(db_connect()) as conn, conn:
        t = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        if not t:
            return None
        msgs = conn.execute("SELECT * FROM messages WHERE thread_id = ? ORDER BY created_at ASC", (thread_id,)).fetchall()
    run = runtime.get(thread_id, details=include_run)

    msg_list: List[Dict[str, Any]] = []
    for m in msgs:
        ts = float(m["created_at"])
        lat = m["latency_sec"]
        msg_list.append(
            {
                "id": m["id"],
                "sender": m["sender"],
                "body": m["body"],
                "models_used": m["models_used"] or "",
                "ts": ts,
                "time_str": fmt_dt(ts),
                "short_time": fmt_short_dt(ts),
                "latency_sec": lat,
                "latency_str": fmt_duration(lat),
            }
        )

    last_body = msg_list[-1]["body"] if msg_list else ""
    return {
        "id": t["id"],
        "subject": t["subject"],
        "channel": t["channel"],
        "status": t["status"],
        "progress_note": t["progress_note"] or "",
        "waiting_since": float(t["waiting_since"] or 0),
        "created_at": float(t["created_at"]),
        "updated_at": float(t["updated_at"]),
        "updated_str": fmt_dt(float(t["updated_at"])),
        "updated_short": fmt_short_dt(float(t["updated_at"])),
        "message_count": len(msg_list),
        "preview": " ".join(last_body.split())[:140],
        "messages": msg_list,
        "run": run,
    }


def list_all_threads_snapshot(limit: int = 50) -> Dict[str, Any]:
    with closing(db_connect()) as conn, conn:
        trows = conn.execute("SELECT id FROM threads ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
    threads = [t for r in trows if (t := get_thread_full(r["id"])) is not None]
    subs = active_subscriptions()
    return {
        "updated_at": now_ts(),
        "updated_str": fmt_dt(now_ts()),
        "domain": PUBLIC_DOMAIN,
        "thread_count": len(threads),
        "waiting_count": sum(1 for t in threads if t["status"] == "waiting"),
        "active_subscriptions": len(subs),
        "subscriptions": [
            {
                "id": s["id"],
                "event_name": s["event_name"],
                "expires_at": iso_utc(float(s["expires_at"])),
                "last_delivery_status": s["last_delivery_status"],
            }
            for s in subs
        ],
        "threads": threads,
    }


def render_thread_markdown(t: Dict[str, Any]) -> str:
    run = t.get("run")
    if run:
        st_map = {"active": "执行中", "needs_input": "等待答复", "completed": "已完成"}
        st_label = st_map.get(run["status"], run["status"])
        lines = [
            f"# {t['subject']}",
            "",
            f"- 批次 ID: `{t['id']}`",
            f"- 状态: {st_label}",
            f"- 最近更新: {t['updated_str']}",
            "",
            "---",
            "",
        ]
        for agent in run.get("agents", []):
            model = agent.get("actual_model") or agent.get("requested_model") or "-"
            effort = agent.get("actual_effort") or agent.get("requested_effort") or "-"
            lines.extend([
                f"## {agent['role']}",
                "",
                f"- 模型与强度：{model} · {effort}",
                f"- 状态：{agent['status']}",
                "",
            ])
            if agent.get("full_output"):
                lines.extend([agent["full_output"], ""])
        followups = [
            m for m in t.get("messages", [])[1:]
            if "ack_control_ids" not in (m.get("body") or "")
        ]
        if followups:
            lines.extend(["---", "", "## 后续对话", ""])
            for m in followups:
                who = {"gemini": "Gemini", "user": "你"}.get(m["sender"], "Dot")
                lines.extend([f"### [{m['time_str']}] {who}", "", m["body"], ""])
        return "\n".join(lines).rstrip() + "\n"

    st_label = "等待 Dot 回复" if t["status"] == "waiting" else "Dot 已回复"
    lines = [
        f"# {t['subject']}",
        "",
        f"- Thread ID: `{t['id']}`",
        f"- 状态: {st_label}",
        f"- 消息数: {t['message_count']}",
        f"- 最近更新: {t['updated_str']}",
        "",
        "---",
        "",
    ]
    for idx, m in enumerate(t["messages"], 1):
        who = {"gemini": "Gemini → Dot", "user": "你 → Dot"}.get(m["sender"], "Dot → Gemini")
        extra = []
        if m.get("latency_str"):
            extra.append(f"耗时 {m['latency_str']}")
        if m.get("models_used"):
            extra.append(m["models_used"])
        suffix = f" · {' · '.join(extra)}" if extra else ""
        lines.append(f"## #{idx} [{m['time_str']}] {who}{suffix}")
        lines.append("")
        lines.append(m["body"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ---------------- MCP 2026-07-28 Tool Definitions & Dispatcher ----------------

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "send_to_dot",
        "title": "Send Task to Dot",
        "description": (
            "[主控专用] 向 ChatGPT Dot 派发新任务或追问，并通过 MCP Events Webhook 秒级唤醒 Dot。"
            "新任务留空 thread_id；仅简短追问时传原 thread_id。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "任务主题（新线程必填，清晰简明）"},
                "body": {"type": "string", "description": "普通对话的任务正文。需要按模型和强度派发批次时请使用 spawn_subagents。"},
                "thread_id": {"type": "string", "description": "可选：在已有线程继续追问时传入原 thread_id；留空则开新线程"},
                "channel": {"type": "string", "description": "可选通道名，默认 default", "default": "default"},
            },
            "required": ["body"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "get_dot_reply",
        "title": "Get Dot Reply",
        "description": (
            "[主控专用] 读取指定 thread_id 的完整对话或等待 Dot 新回复。"
            "可传 wait_seconds（0~45 秒）顺手等待快速回复。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string", "description": "目标线程 ID"},
                "wait_seconds": {"type": "integer", "description": "可选：若尚在等待中，最多等待多少秒（0-45，默认 0）", "default": 0},
                "latest_only": {"type": "boolean", "description": "是否仅返回最新一条 Dot 回复，默认 false 返回整条线程", "default": False},
            },
            "required": ["thread_id"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "list_dot_threads",
        "title": "List Threads",
        "description": "列出主控与 Dot 最近的对话线程列表、状态（waiting / replied）、进度备注和活跃 Webhook 订阅数。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "返回线程数量（1-50，默认 15）", "default": 15},
                "status": {"type": "string", "description": "可选筛选：all / waiting / replied", "default": "all"},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "get_pending_tasks",
        "title": "Get Pending Tasks for Dot",
        "description": "[Dot 专用] 获取当前待处理的任务（状态为 waiting 的线程及最新完整正文）。普通对话漏收时调用，批次任务请使用 get_pending_runs。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "可选通道过滤，默认全部"},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "dot_reply",
        "title": "Submit Dot Reply",
        "description": "[Dot 专用] 按 thread_id 提交普通对话回复。有 agent_id 的批次任务使用 agent_complete 逐路回传，无需再次合并回复。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string", "description": "对应的任务线程 ID"},
                "body": {"type": "string", "description": "该对话的完整回复原文，保留必要的验证结果和未完成事项。"},
                "models_used": {"type": "string", "description": f"可选，按实际情况填写原生子代理模型与思考强度（如 2x {ASTRA} high）"},
            },
            "required": ["thread_id", "body"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "dot_status_update",
        "title": "Update Task Progress",
        "description": "[Dot 专用] 按 thread_id 上报普通对话进度。有 agent_id 的批次任务使用 agent_progress。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string", "description": "对应的任务线程 ID"},
                "note": {"type": "string", "description": "简短实时进度说明"},
            },
            "required": ["thread_id", "note"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    },
]

MCP_EVENTS_DESCRIPTORS: List[Dict[str, Any]] = [
    {
        "name": "task.dispatched",
        "description": "Fired immediately when a new task or follow-up message is sent from the local client to Dot.",
        "delivery": ["webhook"],
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {
                    "type": "string",
                    "description": "Optional channel filter (e.g. default). Omit to receive all channels.",
                },
                "thread_id": {
                    "type": "string",
                    "description": "Optional thread ID filter to monitor only one specific thread.",
                },
            },
            "additionalProperties": False,
        },
        "payloadSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "message_id": {"type": "string"},
                "subject": {"type": "string"},
                "channel": {"type": "string"},
                "sender": {"type": "string"},
                "body": {"type": "string"},
                "created_at": {"type": "string"},
            },
            "required": ["thread_id", "message_id", "subject", "channel", "sender", "body", "created_at"],
            "additionalProperties": False,
        },
    }
]


def jrpc_ok(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def jrpc_err(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def tool_text(obj: Any, is_error: bool = False) -> Dict[str, Any]:
    txt = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": txt}], "isError": is_error}


async def handle_tool_call(http_client: httpx.AsyncClient, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "send_to_dot":
        body = str(args.get("body") or "").strip()
        if not body:
            return tool_text("body 不能为空。", is_error=True)
        subject = str(args.get("subject") or "").strip()
        thread_id = str(args.get("thread_id") or "").strip()
        channel = str(args.get("channel") or "default").strip() or "default"
        tid, mid, subj, evt_id, cursor = create_or_append_gemini_message(
            body=body, subject=subject, thread_id=thread_id, channel=channel
        )
        push_data = {
            "thread_id": tid,
            "message_id": mid,
            "subject": subj,
            "channel": channel,
            "sender": "gemini",
            "body": body,
            "created_at": iso_utc(now_ts()),
        }
        deliveries = await deliver_event_webhooks(
            http_client,
            event_id=evt_id,
            event_name="task.dispatched",
            cursor=cursor,
            channel=channel,
            thread_id=tid,
            data=push_data,
        )
        return tool_text(
            {
                "ok": True,
                "thread_id": tid,
                "message_id": mid,
                "subject": subj,
                "chat_url": "http://127.0.0.1:18787/chat",
                "webhook_deliveries": deliveries,
                "active_dot_subscriptions": len(active_subscriptions("task.dispatched")),
            }
        )

    if name == "get_dot_reply":
        tid = str(args.get("thread_id") or "").strip()
        if not tid:
            return tool_text("thread_id 不能为空。", is_error=True)
        wait_sec = max(0, min(45, int(args.get("wait_seconds") or 0)))
        latest_only = bool(args.get("latest_only", False))
        deadline = now_ts() + wait_sec
        t = get_thread_full(tid)
        while t and t["status"] == "waiting" and now_ts() < deadline:
            await asyncio.sleep(1.5)
            t = get_thread_full(tid)
        if not t:
            return tool_text(f"未找到线程：{tid}", is_error=True)
        if latest_only:
            dot_msgs = [m for m in t["messages"] if m["sender"] == "dot"]
            return tool_text(
                {
                    "thread_id": t["id"],
                    "subject": t["subject"],
                    "status": t["status"],
                    "progress_note": t["progress_note"],
                    "latest_reply": dot_msgs[-1] if dot_msgs else None,
                }
            )
        return tool_text(t)

    if name == "list_dot_threads":
        limit = max(1, min(50, int(args.get("limit") or 15)))
        st_filter = str(args.get("status") or "all").strip().lower()
        snap = list_all_threads_snapshot(limit=limit)
        items = snap["threads"]
        if st_filter in ("waiting", "replied"):
            items = [x for x in items if x["status"] == st_filter]
        compact = [
            {
                "id": x["id"],
                "subject": x["subject"],
                "status": x["status"],
                "progress_note": x["progress_note"],
                "message_count": x["message_count"],
                "updated_str": x["updated_str"],
                "preview": x["preview"],
            }
            for x in items
        ]
        return tool_text(
            {
                "active_dot_subscriptions": snap["active_subscriptions"],
                "count": len(compact),
                "threads": compact,
            }
        )

    if name == "get_pending_tasks":
        ch = str(args.get("channel") or "").strip()
        snap = list_all_threads_snapshot(limit=30)
        pending = []
        for t in snap["threads"]:
            # Active batches are recovered via get_pending_runs. Completed threads can have ordinary follow-ups.
            if t["status"] != "waiting" or (t["run"] and t["run"]["active_count"]):
                continue
            if ch and t["channel"] != ch:
                continue
            latest_msg = t["messages"][-1] if t["messages"] else None
            pending.append(
                {
                    "thread_id": t["id"],
                    "subject": t["subject"],
                    "channel": t["channel"],
                    "waiting_since": fmt_dt(t["waiting_since"]),
                    "latest_message_id": latest_msg["id"] if latest_msg else "",
                    "body": latest_msg["body"] if latest_msg else "",
                }
            )
        return tool_text({"pending_count": len(pending), "tasks": pending})

    if name == "dot_reply":
        tid = str(args.get("thread_id") or "").strip()
        body = str(args.get("body") or "").strip()
        models_used = str(args.get("models_used") or "").strip()
        if not tid or not body:
            return tool_text("thread_id 和 body 不能为空。", is_error=True)
        run_info = runtime.get(tid, details=False)
        keep_waiting = bool(run_info and run_info.get("active_count", 0) > 0)
        res = append_dot_reply(thread_id=tid, body=body, models_used=models_used, structured=keep_waiting)
        return tool_text(res)

    if name == "dot_status_update":
        tid = str(args.get("thread_id") or "").strip()
        note = str(args.get("note") or "").strip()
        if not tid or not note:
            return tool_text("thread_id 和 note 不能为空。", is_error=True)
        res = update_dot_progress(thread_id=tid, note=note)
        return tool_text(res, is_error=not res.get("ok"))

    return tool_text(f"未知工具：{name}", is_error=True)


async def handle_events_subscribe(
    http_client: httpx.AsyncClient,
    client_id: str,
    req_id: Any,
    params: Dict[str, Any],
) -> Dict[str, Any]:
    event_name = str(params.get("name") or "").strip()
    if event_name not in ("task.dispatched",):
        return jrpc_err(req_id, -32602, f"Unknown event name: {event_name}")

    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        return jrpc_err(req_id, -32602, "arguments must be an object")
    canonical_args = json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    delivery = params.get("delivery") or {}
    mode = str(delivery.get("mode") or "webhook").strip().lower()
    if mode != "webhook":
        return jrpc_err(req_id, -32602, f"Unsupported subscribe delivery mode: {mode} (use webhook or events/poll)")

    callback_url = str(delivery.get("url") or delivery.get("callbackUrl") or "").strip()
    secret = str(delivery.get("secret") or "").strip()
    if not callback_url or not secret:
        return jrpc_err(req_id, -32602, "delivery.url and delivery.secret are required for webhook mode")

    ok_url, url_err = validate_webhook_url(callback_url)
    if not ok_url:
        return jrpc_err(req_id, -32602, url_err)

    key_bytes = decode_whsec_key(secret)
    if not secret.startswith("whsec_") or not (24 <= len(key_bytes) <= 64):
        return jrpc_err(req_id, -32602, "delivery.secret must be whsec_<base64> decoding to 24-64 bytes")

    # Deterministic subscription ID derived from (principal, callback_url, event_name, canonical_args)
    sub_id = derive_subscription_id(client_id, callback_url, event_name, canonical_args)

    # Perform signed Standard Webhooks verification challenge (cached per principal+callback for 10m)
    cache_key = (client_id, callback_url)
    if _VERIFIED_CALLBACKS.get(cache_key, 0.0) <= now_ts():
        challenge = "chk_" + secrets.token_urlsafe(24)
        ver_body = json.dumps({"type": "verification", "challenge": challenge}, separators=(",", ":")).encode("utf-8")
        ver_wid = "msg_verification_" + secrets.token_hex(8)
        ver_headers = sign_standard_webhook(secret, ver_body, webhook_id=ver_wid, subscription_id=sub_id)
        try:
            vresp = await http_client.post(callback_url, content=ver_body, headers=ver_headers, timeout=12.0)
        except httpx.TimeoutException:
            trace_event("sub_verify_timeout", f"{event_name} callback timed out")
            return jrpc_err(req_id, -32015, "CallbackEndpointError: timeout", data={"reason": "timeout"})
        except Exception as exc:
            trace_event("sub_verify_err", f"{event_name} callback failed: {exc}")
            return jrpc_err(req_id, -32015, f"CallbackEndpointError: {exc}", data={"reason": "connection_failed"})

        if not (200 <= vresp.status_code < 300):
            trace_event("sub_verify_fail", f"{event_name} HTTP {vresp.status_code}")
            return jrpc_err(req_id, -32015, f"CallbackEndpointError: HTTP {vresp.status_code}", data={"reason": "challenge_failed"})

        verified = False
        try:
            vjson = vresp.json()
            if isinstance(vjson, dict) and isinstance(vjson.get("challenge"), str) and hmac.compare_digest(vjson["challenge"], challenge):
                verified = True
        except Exception:
            if hmac.compare_digest(vresp.text.strip(), challenge):
                verified = True

        if not verified:
            trace_event("sub_verify_mismatch", f"{event_name} challenge echo mismatch")
            return jrpc_err(req_id, -32015, "CallbackEndpointError: challenge mismatch", data={"reason": "challenge_failed"})

        _VERIFIED_CALLBACKS[cache_key] = now_ts() + 600

    now = now_ts()
    has_ttl = "ttlMs" in params
    raw_ttl = params.get("ttlMs")
    if has_ttl and raw_ttl is None:
        # Grant long finite TTL or infinite if requested; official allows refreshBefore: null only for ttlMs: null
        expires_at = now + 365 * 24 * 3600
        refresh_before_val: Optional[str] = None
    else:
        ttl_ms = int(raw_ttl) if raw_ttl is not None else DEFAULT_SUB_TTL_MS
        ttl_ms = max(60_000, min(MAX_SUB_TTL_MS, ttl_ms))
        expires_at = now + ttl_ms / 1000.0
        refresh_before_val = iso_utc(expires_at)

    # Idempotent upsert by deterministic subscription id
    with closing(db_connect()) as conn, conn:
        conn.execute(
            """
            INSERT INTO subscriptions (id, client_id, event_name, arguments_json, delivery_mode, callback_url, secret, expires_at, created_at, last_delivery_at, last_delivery_status)
            VALUES (?, ?, ?, ?, 'webhook', ?, ?, ?, ?, 0, 'verified')
            ON CONFLICT(id) DO UPDATE SET
                secret = excluded.secret,
                expires_at = excluded.expires_at,
                last_delivery_status = 'verified'
            """,
            (sub_id, client_id, event_name, canonical_args, callback_url, secret, expires_at, now),
        )

    notify_state_change()
    trace_event("events/subscribe", f"verified {sub_id} for {event_name}")
    return jrpc_ok(
        req_id,
        {
            "id": sub_id,
            "refreshBefore": refresh_before_val,
            "cursor": latest_cursor(),
            "truncated": False,
        },
    )


_WORKER_LEGACY = {"dot_status_update", "dot_reply", "get_pending_tasks"}
_LEGACY_READS = {"get_dot_reply", "list_dot_threads"}
_WORKER_NAMES = {tool["name"] for tool in DOT_WORKER_TOOLS} | _WORKER_LEGACY
_ORCHESTRATOR_NAMES = {tool["name"] for tool in ORCHESTRATOR_TOOLS}


async def deliver_saved_event(http_client, cursor, *, single_target=None):
    with closing(db_connect()) as conn:
        event = conn.execute("SELECT * FROM event_log WHERE seq = ?", (cursor,)).fetchone()
    return await deliver_event_webhooks(
        http_client, event_id=event["event_id"], event_name=event["event_name"], cursor=str(event["seq"]),
        channel=event["channel"], thread_id=event["thread_id"], data=json.loads(event["payload_json"]), single_target=single_target,
    )


def dispatch_native_run(http_client, run_id, cursor):
    async def deliver():
        try:
            results = await deliver_saved_event(http_client, cursor)
            runtime.delivered(run_id, results)
        except Exception as exc:
            trace_event("native_dispatch_error", f"{run_id} {type(exc).__name__}")

    task = asyncio.create_task(deliver())
    _DELIVERY_TASKS.add(task)
    task.add_done_callback(_DELIVERY_TASKS.discard)
    return task


async def spawn_native_run(http_client, args, *, local_receiver=None):
    title = require_text(args, "run_title", 300)
    mode = args.get("execution_mode", "subagent")
    if mode not in ("subagent", "direct"):
        raise RuntimeErrorDetail("execution_mode 必须是 subagent 或 direct。")
    channel = require_text(args, "channel", 100, optional=True) or "default"
    timeout = integer(args.get("wait_seconds", 0), "wait_seconds", 0, 45)
    specs, warnings, error = validate_and_lint_agents(args.get("agents"), execution_mode=mode)
    if error:
        raise RuntimeErrorDetail(error)
    if mode == "direct" and len(specs) != 1:
        raise RuntimeErrorDetail("direct 模式每次仅支持单条任务。")
    run_id = new_id("run")
    with closing(db_connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        agents, artifacts, history = runtime.prepare_agents(conn, specs)
        body = format_dot_dispatch_body(
            run_id=run_id, run_title=title, execution_mode=mode, subagents=agents,
            artifact_meta=artifacts, resume_contexts=history,
        )
        if len(body.encode()) > 1024 * 1024:
            raise RuntimeErrorDetail("派发正文不能超过 1 MiB，较大内容请改用 workspace_artifact 传递。")
        _, _, _, _, cursor = create_or_append_gemini_message(
            body=body, subject=title, thread_id=run_id, channel=channel, connection=conn,
        )
        runtime.insert_run(conn, run_id, mode, agents, now_ts())
    notify_state_change()
    if local_receiver is not None:
        # A Python-only callback. RPC arguments cannot select a local worker.
        local_receiver(run_id)
        return {"ok": True, "run_id": run_id, "agent_ids": [agent["id"] for agent in agents]}
    task = dispatch_native_run(http_client, run_id, cursor)
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=8.0)
    except asyncio.TimeoutError:
        pass
    result = await wait_native_runs({"run_id": run_id, "wait_mode": "all", "wait_seconds": timeout})
    return {"ok": True, "run_id": run_id, "agent_ids": [agent["id"] for agent in agents], "warnings": warnings, **result}


async def wait_native_runs(args):
    run_id = require_text(args, "run_id", 100, optional=True)
    ids = string_list(args.get("agent_ids", []), "agent_ids")
    if not run_id and not ids:
        raise RuntimeErrorDetail("请提供 run_id 或 agent_ids。")
    if len(ids) > 50:
        raise RuntimeErrorDetail("单次最多查询 50 个子代理。")
    mode = args.get("wait_mode", "poll")
    if mode not in ("any", "all", "poll"):
        raise RuntimeErrorDetail("wait_mode 必须是 poll、any 或 all。")
    timeout = integer(args.get("wait_seconds", 0), "wait_seconds", 0, 45)
    seq = integer(args.get("since_seq", 0), "since_seq", 0, 2**63-1)
    with closing(db_connect()) as conn:
        run_ids = list(dict.fromkeys(
            row["run_id"] for agent_id in ids
            if (row := conn.execute("SELECT run_id FROM agents WHERE id = ?", (agent_id,)).fetchone())
        ))
        if ids and sum(conn.execute("SELECT 1 FROM agents WHERE id = ?", (agent_id,)).fetchone() is not None for agent_id in ids) != len(ids):
            raise RuntimeErrorDetail("部分 agent_ids 不存在。")
    if run_id and run_ids and run_ids != [run_id]:
        raise RuntimeErrorDetail("传入的 agent_ids 不属于指定的 run_id。")
    run_ids = [run_id] if run_id else run_ids
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        change = _STATE_EVENT
        runs = [
            runtime.get(rid, agent_ids=ids, since_seq=seq, include_prompts=args.get("include_prompts") is True)
            for rid in run_ids
        ]
        if any(run is None for run in runs):
            raise RuntimeErrorDetail("未找到对应的任务批次。")
        agents = [agent for run in runs for agent in run["agents"]]
        done = all(agent["status"] in TERMINAL for agent in agents)
        triggered = (
            any(run["timeline"] for run in runs) if seq else
            any(agent["status"] in (*TERMINAL, "needs_input") or agent["started_at"] for agent in agents)
        )
        if mode == "poll" or done or (mode == "any" and triggered):
            break
        seconds_left = deadline - asyncio.get_running_loop().time()
        if seconds_left <= 0:
            break
        try:
            await asyncio.wait_for(change.wait(), timeout=seconds_left)
        except asyncio.TimeoutError:
            continue
    return {
        "runs": runs, "all_finished": done,
        "last_seq": max((run["last_seq"] for run in runs), default=seq),
    }


async def steer_native_run(http_client, args, *, sender="gemini", internal=False, expected_subscription=None):
    with closing(db_connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if internal:
            result = studio.answer_state(conn, args)
            if result is not None:
                return result
            args = {key: args[key] for key in ("run_id", "agent_id", "action", "message")}
            subs = active_subscriptions("task.dispatched")
            target = conn.execute("SELECT channel FROM threads WHERE id=?", (args["run_id"],)).fetchone()
            studio.check(len(subs) == 1 and subs[0]["delivery_mode"] == "webhook"
                         and (expected_subscription is None or subs[0]["id"] == expected_subscription)
                         and target and _sub_matches(subs[0], target[0], args["run_id"]),
                         "Expected one matching active webhook")
        run, controls = runtime.control(conn, args)
        body = format_dot_control_body(
            run_id=run["id"], run_title=run["title"], agent_id=args.get("agent_id", ""),
            agent_role=controls[0]["role"], action=args["action"], message=args.get("message", ""),
            artifact_ids=args.get("artifact_ids", []), created_by="human" if sender == "user" else "gemini",
            control_ids=[control["id"] for control in controls],
        )
        _, _, _, _, cursor = create_or_append_gemini_message(
            body=body, thread_id=run["id"], connection=conn, sender=sender, is_control=True,
        )
    notify_state_change()
    if internal:
        results = await deliver_saved_event(http_client, cursor, single_target=subs[0]["id"])
        return dict(run_id=run["id"], control_id=controls[0]["id"], controls=controls,
                    queued=True, webhook_deliveries=results, acknowledged=False)
    results = await deliver_saved_event(http_client, cursor)
    return {"ok": True, "run_id": run["id"], "controls": controls, "webhook_deliveries": results}


def structured_legacy_callback(name, args):
    run_id = require_text(args, "thread_id", 100)
    if runtime.get(run_id, details=False) is None:
        return None
    if name == "dot_status_update":
        note = require_text(args, "note")
        try:
            payload = json.loads(note)
        except ValueError:
            return None
        if not isinstance(payload, dict) or "agent_id" not in payload:
            return None
        event = {"start": "agent_start", "progress": "agent_progress", "ask": "agent_ask"}.get(payload.get("event"))
        if event is None:
            raise RuntimeErrorDetail("event 必须是 start、progress 或 ask。")
        return runtime.report(event, payload, expected_run=run_id)
    try:
        payload = json.loads(require_text(args, "models_used", 10000, optional=True))
    except ValueError:
        return None
    if not isinstance(payload, dict) or "agent_id" not in payload:
        return None
    payload["full_output"] = require_text(args, "body", verbatim=True)
    return runtime.report("agent_complete", payload, expected_run=run_id)


async def handle_role_tool(http_client, name, args, *, orchestrator, local):
    try:
        available = _ORCHESTRATOR_NAMES if orchestrator else _WORKER_NAMES | _LEGACY_READS
        if name not in available and not (local and name in _WORKER_NAMES | _LEGACY_READS):
            return tool_text(f"当前 MCP 入口未开放工具：{name}", is_error=True)
        if name == "spawn_subagents":
            result = await spawn_native_run(http_client, args)
        elif name == "wait_subagents":
            result = await wait_native_runs(args)
        elif name == "internal_answer":
            result = await steer_native_run(http_client, args, internal=True)
        elif name == "studio_file":
            result = studio.transfer(db_connect, args, worker=not orchestrator)
        elif name == "steer_subagent":
            result = await steer_native_run(http_client, args)
        elif name == "list_subagents":
            status = args.get("status", "all")
            if status not in ("all", "active", "needs_input", "completed"):
                raise RuntimeErrorDetail("status 必须是 all、active、needs_input 或 completed。")
            result = runtime.list(limit=integer(args.get("limit", 15), "limit", 1, 50), status=status)
            result["active_dot_subscriptions"] = len(active_subscriptions("task.dispatched"))
            if args.get("include_runtime_specs"):
                result["model_specs"] = MODEL_SPECS
                result["environments"] = ENVIRONMENT_SPECS
        elif name == "workspace_artifact":
            result = runtime.artifact(args, worker=not orchestrator)
        elif name == "get_pending_runs":
            result = runtime.pending(args)
        elif name in ("agent_start", "agent_progress", "agent_ask", "agent_complete"):
            result = runtime.report(name, args)
        elif name in ("dot_status_update", "dot_reply"):
            result = structured_legacy_callback(name, args)
            if result is None:
                return await handle_tool_call(http_client, name, args)
        else:
            return await handle_tool_call(http_client, name, args)
    except (RuntimeErrorDetail, TypeError) as exc:
        return tool_text({"error": str(exc)}, is_error=True)
    return tool_text(result)


async def dispatch_jsonrpc_message(
    http_client: httpx.AsyncClient,
    claims: Dict[str, Any],
    msg: Dict[str, Any],
    *,
    orchestrator: bool = False,
) -> Optional[Dict[str, Any]]:
    req_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") or {}
    is_notification = "id" not in msg
    capabilities = {"tools": {}} if orchestrator else {"tools": {}, "events": {}}
    server_info = {
        "name": "gemini2dot-orchestrator" if orchestrator else "gemini2dot-bridge",
        "title": "DotMCP Native Subagents" if orchestrator else "主控 ↔ Dot Realtime MCP Bridge",
        "version": "0.1.0-alpha.2",
    }
    if not isinstance(params, dict):
        return jrpc_err(req_id, -32602, "params must be an object")

    trace_event("rpc", f"{method} (client={claims['client_id'][:14]})")
    print(f"[mcp-rpc] method={method} client={claims['client_id'][:16]}", flush=True)

    if method == "notifications/initialized" or method.startswith("notifications/"):
        return None if is_notification else jrpc_ok(req_id, {})

    if method == "ping":
        return jrpc_ok(req_id, {})

    if method == "server/discover":
        return jrpc_ok(
            req_id,
            {
                "resultType": "complete",
                "supportedVersions": ["2026-07-28"],
                "capabilities": capabilities,
                "serverInfo": server_info,
            },
        )

    if method == "initialize":
        req_ver = str(params.get("protocolVersion") or "2025-03-26")
        chosen_ver = req_ver if req_ver in SUPPORTED_VERSIONS else "2025-03-26"
        return jrpc_ok(
            req_id,
            {
                "protocolVersion": chosen_ver,
                "capabilities": capabilities,
                "serverInfo": server_info,
                "instructions": ORCHESTRATOR_INSTRUCTIONS if orchestrator else DOT_INSTRUCTIONS,
            },
        )

    if method == "tools/list":
        tools = ORCHESTRATOR_TOOLS if orchestrator else [
            *DOT_WORKER_TOOLS, *(tool for tool in MCP_TOOLS if tool["name"] in _WORKER_LEGACY),
        ]
        return jrpc_ok(req_id, {"tools": tools})

    if method == "tools/call":
        tname = str(params.get("name") or "")
        targs = params.get("arguments") or {}
        if not isinstance(targs, dict):
            return jrpc_err(req_id, -32602, "arguments must be an object")
        res = await handle_role_tool(http_client, tname, targs, orchestrator=orchestrator, local=claims.get("local", False))
        return jrpc_ok(req_id, res)

    if orchestrator and method.startswith("events/"):
        return jrpc_err(req_id, -32601, f"Method not found: {method}")

    if method == "events/list":
        return jrpc_ok(req_id, {"events": MCP_EVENTS_DESCRIPTORS})

    if method == "events/subscribe":
        return await handle_events_subscribe(http_client, claims["client_id"], req_id, params)

    if method == "events/unsubscribe":
        sub_id = str(params.get("id") or params.get("subscriptionId") or "").strip()
        event_name = str(params.get("name") or "").strip()
        arguments = params.get("arguments") or {}
        canonical_args = json.dumps(arguments if isinstance(arguments, dict) else {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        delivery = params.get("delivery") or {}
        cb_url = str(delivery.get("url") or delivery.get("callbackUrl") or "").strip()
        with closing(db_connect()) as conn, conn:
            if sub_id:
                conn.execute("DELETE FROM subscriptions WHERE id = ? AND client_id = ?", (sub_id, claims["client_id"]))
            elif event_name and cb_url:
                det_id = derive_subscription_id(claims["client_id"], cb_url, event_name, canonical_args)
                conn.execute(
                    "DELETE FROM subscriptions WHERE id = ? AND client_id = ?",
                    (det_id, claims["client_id"]),
                )
        notify_state_change()
        trace_event("events/unsubscribe", sub_id or f"{event_name} {cb_url}")
        return jrpc_ok(req_id, {})

    if method == "events/poll":
        event_name = str(params.get("name") or "task.dispatched").strip()
        cursor_raw = params.get("cursor")
        since_seq = int(cursor_raw) if (cursor_raw is not None and str(cursor_raw).isdigit()) else 0
        limit = max(1, min(50, int(params.get("limit") or 20)))
        with closing(db_connect()) as conn, conn:
            rows = conn.execute(
                "SELECT seq, event_id, event_name, payload_json, created_at FROM event_log WHERE event_name = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
                (event_name, since_seq, limit),
            ).fetchall()
        events_out = [
            {
                "eventId": r["event_id"],
                "name": r["event_name"],
                "timestamp": iso_utc(float(r["created_at"])),
                "cursor": str(r["seq"]),
                "data": json.loads(r["payload_json"]),
            }
            for r in rows
        ]
        next_cur = str(rows[-1]["seq"]) if rows else str(since_seq)
        return jrpc_ok(req_id, {"events": events_out, "cursor": next_cur, "hasMore": len(rows) == limit})

    if is_notification:
        return None
    return jrpc_err(req_id, -32601, f"Method not found: {method}")


# ---------------- HTTP Route Handlers ----------------


async def health(_request: Request) -> JSONResponse:
    subs = active_subscriptions()
    return JSONResponse(
        {
            "status": "ok",
            "service": "dot-mcp-bridge",
            "protocol": "2026-07-28",
            "active_subscriptions": len(subs),
        }
    )


async def protected_resource_meta(request: Request) -> JSONResponse:
    orchestrator = request.url.path == _RESOURCE_META_PATH + ORCHESTRATOR_PATH
    return JSONResponse(
        {
            "resource": ORCHESTRATOR_URL if orchestrator else RESOURCE_URL,
            "authorization_servers": [PUBLIC_ORIGIN],
            "bearer_methods_supported": ["header"],
            "scopes_supported": [ORCHESTRATOR_SCOPE] if orchestrator else ["mcp:tools", "mcp:events"],
            "resource_name": "DotMCP Native Subagents" if orchestrator else "主控 ↔ Dot Realtime MCP Bridge",
        }
    )


async def auth_server_meta(_request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "issuer": PUBLIC_ORIGIN,
            "authorization_endpoint": f"{PUBLIC_ORIGIN}/oauth/authorize",
            "token_endpoint": f"{PUBLIC_ORIGIN}/oauth/token",
            "registration_endpoint": f"{PUBLIC_ORIGIN}/oauth/register",
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": [
                "none",
                "client_secret_post",
                "client_secret_basic",
            ],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["mcp:tools", "mcp:events", ORCHESTRATOR_SCOPE],
            "authorization_response_iss_parameter_supported": True,
        }
    )


async def oauth_register(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
    redirect_uris = body.get("redirect_uris") or []
    if not isinstance(redirect_uris, list) or not redirect_uris:
        return JSONResponse({"error": "invalid_redirect_uri"}, status_code=400)
    for u in redirect_uris:
        if not isinstance(u, str) or not is_valid_redirect_uri(u):
            return JSONResponse({"error": "invalid_redirect_uri", "error_description": f"Invalid URI: {u}"}, status_code=400)

    client_name = str(body.get("client_name") or "MCP Client")[:120]
    auth_method = str(body.get("token_endpoint_auth_method") or "none")
    if auth_method not in ("none", "client_secret_post", "client_secret_basic"):
        auth_method = "none"

    client_id = "dcr_" + secrets.token_urlsafe(18)
    client_secret = ("sec_" + secrets.token_urlsafe(32)) if auth_method != "none" else ""
    now = int(now_ts())
    with closing(db_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO clients (client_id, client_secret_hash, client_name, redirect_uris, token_endpoint_auth_method, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (client_id, sha256_hex(client_secret) if client_secret else "", client_name, json.dumps(redirect_uris), auth_method, now),
        )
    resp: Dict[str, Any] = {
        "client_id": client_id,
        "client_name": client_name,
        "redirect_uris": redirect_uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": auth_method,
        "client_id_issued_at": now,
    }
    if client_secret:
        resp["client_secret"] = client_secret
        resp["client_secret_expires_at"] = 0
    return JSONResponse(resp, status_code=201)


def render_password_page(
    *,
    title: str,
    badge: str,
    desc: str,
    action: str,
    meta_rows: List[Tuple[str, str]],
    hidden_fields: Dict[str, str],
    show_deny: bool = True,
    error_msg: str = "",
    locked_sec: int = 0,
) -> str:
    meta_html = "".join(
        f'<div class="meta-row"><span class="meta-k">{html.escape(k)}</span><span class="meta-v">{html.escape(v)}</span></div>'
        for k, v in meta_rows
    )
    hidden_html = "\n".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
        for k, v in hidden_fields.items()
    )
    err_html = ""
    if locked_sec > 0:
        err_html = f'<div class="alert">连续验证失败过多，已锁定 {locked_sec} 秒后再试。</div>'
    elif error_msg:
        err_html = f'<div class="alert">{html.escape(error_msg)}</div>'
    dis = "disabled" if locked_sec > 0 else ""
    deny_btn = '<button type="submit" name="decision" value="deny" class="btn-deny" formnovalidate>拒绝</button>' if show_deny else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{html.escape(title)}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; background: #f9f9f9; color: #0d0d0d;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif;
    display: flex; align-items: center; justify-content: center; padding: 20px;
  }}
  .card {{
    width: min(430px, 100%); background: #fff; border: 1px solid #e5e5e5;
    border-radius: 16px; padding: 28px 26px; box-shadow: 0 8px 30px rgba(0,0,0,0.05);
  }}
  .tag {{
    display: inline-block; font-size: 12px; font-weight: 600; color: #1d4ed8;
    background: #eff6ff; border: 1px solid #dbeafe; padding: 3px 10px;
    border-radius: 999px; margin-bottom: 12px;
  }}
  h1 {{ margin: 0 0 8px; font-size: 19px; font-weight: 700; }}
  .desc {{ margin: 0 0 18px; font-size: 14px; color: #525252; line-height: 1.6; }}
  .meta {{
    background: #fafafa; border: 1px solid #ececec; border-radius: 10px;
    padding: 12px 14px; margin-bottom: 18px; font-size: 13px; line-height: 1.7;
  }}
  .meta-row {{ display: flex; justify-content: space-between; gap: 12px; }}
  .meta-k {{ color: #737373; }}
  .meta-v {{ color: #171717; font-weight: 500; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; text-align: right; word-break: break-all; }}
  .alert {{ background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; border-radius: 9px; padding: 10px 12px; font-size: 13px; margin-bottom: 14px; }}
  label {{ display: block; font-size: 13px; font-weight: 600; margin-bottom: 6px; }}
  input[type="password"] {{
    width: 100%; height: 42px; padding: 0 12px; border: 1px solid #d4d4d4;
    border-radius: 9px; font-size: 15px; outline: none; margin-bottom: 16px;
  }}
  input[type="password"]:focus {{ border-color: #0d0d0d; }}
  .actions {{ display: flex; gap: 10px; }}
  button {{ flex: 1; height: 42px; border-radius: 9px; font-size: 14px; font-weight: 600; cursor: pointer; border: 1px solid transparent; }}
  .btn-approve {{ background: #0d0d0d; color: #fff; }}
  .btn-approve:hover {{ background: #262626; }}
  .btn-approve:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  .btn-deny {{ background: #fff; color: #404040; border-color: #d4d4d4; }}
</style>
</head>
<body>
  <div class="card">
    <div class="tag">{html.escape(badge)}</div>
    <h1>{html.escape(title)}</h1>
    <p class="desc">{html.escape(desc)}</p>
    {f'<div class="meta">{meta_html}</div>' if meta_rows else ''}
    {err_html}
    <form method="post" action="{html.escape(action)}">
      {hidden_html}
      <label for="pw">授权密码</label>
      <input id="pw" name="password" type="password" placeholder="输入 启动窗口显示的授权密码" required {dis} autofocus />
      <div class="actions">
        {deny_btn}
        <button type="submit" name="decision" value="approve" class="btn-approve" {dis}>确认</button>
      </div>
    </form>
  </div>
</body>
</html>"""


async def oauth_authorize_get(request: Request) -> Response:
    q = request.query_params
    client_id = q.get("client_id", "").strip()
    redirect_uri = q.get("redirect_uri", "").strip()
    response_type = q.get("response_type", "").strip()
    state = q.get("state", "")
    scope = q.get("scope", "mcp:tools mcp:events").strip() or "mcp:tools mcp:events"
    code_challenge = q.get("code_challenge", "").strip()
    code_challenge_method = q.get("code_challenge_method", "").strip()
    resource = q.get("resource", "").strip() or (ORCHESTRATOR_URL if ORCHESTRATOR_SCOPE in scope.split() else RESOURCE_URL)
    if resource not in (RESOURCE_URL, ORCHESTRATOR_URL):
        return HTMLResponse("<h3>无效的 MCP 资源</h3>", status_code=400)
    if resource == ORCHESTRATOR_URL:
        scope = ORCHESTRATOR_SCOPE

    client = get_client(client_id)
    if not client or not redirect_uri_allowed(client, redirect_uri):
        return HTMLResponse("<h3>无效的 client_id 或 redirect_uri</h3>", status_code=400)
    if response_type != "code":
        return RedirectResponse(append_query(redirect_uri, {"error": "unsupported_response_type", "state": state, "iss": PUBLIC_ORIGIN}), status_code=302)
    if not code_challenge or code_challenge_method.upper() != "S256":
        return RedirectResponse(append_query(redirect_uri, {"error": "invalid_request", "state": state, "iss": PUBLIC_ORIGIN}), status_code=302)

    ip = real_client_ip(request)
    locked = check_lockout(ip)
    fields = {
        "csrf": issue_csrf(),
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": scope,
        "code_challenge": code_challenge,
        "resource": resource,
    }
    return HTMLResponse(
        render_password_page(
            title="批准接入 Dot MCP 桥接服务",
            badge="OAuth 2.1 · MCP Events 2026-07-28",
            desc="允许此 AI 客户端（Gemini 或 ChatGPT Dot）接入你的 主控 ↔ Dot 实时通信频道。",
            action="/oauth/authorize",
            meta_rows=[
                ("请求应用", client.get("client_name") or client_id),
                ("回调域名", urlparse(redirect_uri).netloc),
                ("当前 IP", ip),
                ("授权范围", scope),
                ("MCP 入口", resource),
            ],
            hidden_fields=fields,
            locked_sec=locked,
        ),
        status_code=429 if locked else 200,
    )


async def oauth_authorize_post(request: Request) -> Response:
    form = await request.form()
    csrf = str(form.get("csrf", ""))
    decision = str(form.get("decision", "deny"))
    password = str(form.get("password", "")).strip()
    client_id = str(form.get("client_id", "")).strip()
    redirect_uri = str(form.get("redirect_uri", "")).strip()
    state = str(form.get("state", ""))
    scope = str(form.get("scope", "mcp:tools mcp:events")).strip() or "mcp:tools mcp:events"
    code_challenge = str(form.get("code_challenge", "")).strip()
    resource = str(form.get("resource", RESOURCE_URL)).strip()
    if resource not in (RESOURCE_URL, ORCHESTRATOR_URL):
        return HTMLResponse("<h3>无效的 MCP 资源</h3>", status_code=400)
    if resource == ORCHESTRATOR_URL:
        scope = ORCHESTRATOR_SCOPE

    client = get_client(client_id)
    if not client or not redirect_uri_allowed(client, redirect_uri):
        return HTMLResponse("<h3>非法授权请求</h3>", status_code=400)
    if decision != "approve":
        return RedirectResponse(append_query(redirect_uri, {"error": "access_denied", "state": state, "iss": PUBLIC_ORIGIN}), status_code=302)

    ip = real_client_ip(request)
    fields = {
        "csrf": issue_csrf(),
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": scope,
        "code_challenge": code_challenge,
        "resource": resource,
    }
    meta = [
        ("请求应用", client.get("client_name") or client_id),
        ("回调域名", urlparse(redirect_uri).netloc),
        ("当前 IP", ip),
        ("授权范围", scope),
        ("MCP 入口", resource),
    ]

    locked = check_lockout(ip)
    if locked > 0:
        return HTMLResponse(
            render_password_page(title="批准接入 Dot MCP 桥接服务", badge="OAuth 2.1", desc="", action="/oauth/authorize", meta_rows=meta, hidden_fields=fields, locked_sec=locked),
            status_code=429,
        )
    if not consume_csrf(csrf):
        return HTMLResponse(
            render_password_page(title="批准接入 Dot MCP 桥接服务", badge="OAuth 2.1", desc="", action="/oauth/authorize", meta_rows=meta, hidden_fields=fields, error_msg="页面会话已过期，请重新提交。"),
            status_code=400,
        )
    if not APPROVAL_PASSWORD or not hmac.compare_digest(password, APPROVAL_PASSWORD):
        locked_now = record_login_failure(ip)
        return HTMLResponse(
            render_password_page(title="批准接入 Dot MCP 桥接服务", badge="OAuth 2.1", desc="", action="/oauth/authorize", meta_rows=meta, hidden_fields=fields, error_msg="审批密码错误。", locked_sec=locked_now),
            status_code=429 if locked_now else 403,
        )

    clear_login_failures(ip)
    code_raw = "dot_code_" + secrets.token_urlsafe(32)
    with closing(db_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO auth_codes (code_hash, client_id, redirect_uri, code_challenge, scope, resource, expires_at, used) VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            (sha256_hex(code_raw), client_id, redirect_uri, code_challenge, scope, resource, now_ts() + AUTH_CODE_TTL),
        )
    return RedirectResponse(append_query(redirect_uri, {"code": code_raw, "state": state, "iss": PUBLIC_ORIGIN}), status_code=302)


def _extract_client_creds(request: Request, params: Dict[str, str]) -> Tuple[str, str]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("basic "):
        try:
            raw = base64.b64decode(auth[6:].strip()).decode("utf-8")
            cid, csec = raw.split(":", 1)
            return cid, csec
        except Exception:
            pass
    return params.get("client_id", "").strip(), params.get("client_secret", "").strip()


async def oauth_token(request: Request) -> JSONResponse:
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            params = {str(k): str(v) for k, v in (await request.json()).items()}
        except Exception:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
    else:
        params = {str(k): str(v) for k, v in (await request.form()).items()}

    grant_type = params.get("grant_type", "").strip()
    client_id, client_secret = _extract_client_creds(request, params)

    if grant_type == "authorization_code":
        code_raw = params.get("code", "").strip()
        redirect_uri = params.get("redirect_uri", "").strip()
        code_verifier = params.get("code_verifier", "").strip()
        if not code_raw or not code_verifier:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        code_h = sha256_hex(code_raw)
        now = now_ts()
        with closing(db_connect()) as conn, conn:
            row = conn.execute("SELECT * FROM auth_codes WHERE code_hash = ?", (code_h,)).fetchone()
            if not row or row["used"] or float(row["expires_at"]) <= now:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            cid = row["client_id"]
            if (client_id and client_id != cid) or (redirect_uri and redirect_uri != row["redirect_uri"]):
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            client = get_client(cid)
            if not client:
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            if client["client_secret_hash"]:
                if not client_secret or not hmac.compare_digest(sha256_hex(client_secret), client["client_secret_hash"]):
                    return JSONResponse({"error": "invalid_client"}, status_code=401)
            if not hmac.compare_digest(pkce_s256(code_verifier), row["code_challenge"]):
                return JSONResponse({"error": "invalid_grant", "error_description": "PKCE mismatch"}, status_code=400)
            resource = row["resource"] or RESOURCE_URL
            if params.get("resource") and params["resource"] != resource:
                return JSONResponse({"error": "invalid_target"}, status_code=400)
            result = conn.execute("UPDATE auth_codes SET used = 1 WHERE code_hash = ? AND used = 0", (code_h,))
            if result.rowcount != 1:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
        return JSONResponse(issue_token_pair(cid, row["scope"], resource), headers={"Cache-Control": "no-store"})

    if grant_type == "refresh_token":
        rt_raw = params.get("refresh_token", "").strip()
        if not rt_raw:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        rt_h = sha256_hex(rt_raw)
        now = now_ts()
        with closing(db_connect()) as conn, conn:
            row = conn.execute("SELECT * FROM refresh_tokens WHERE token_hash = ?", (rt_h,)).fetchone()
            if not row:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            cid = row["client_id"]
            if row["used"] or row["revoked"] or float(row["expires_at"]) <= now:
                if row["used"]:
                    conn.execute("UPDATE access_tokens SET revoked = 1 WHERE client_id = ?", (cid,))
                    conn.execute("UPDATE refresh_tokens SET revoked = 1 WHERE client_id = ?", (cid,))
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            if client_id and client_id != cid:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            client = get_client(cid)
            if not client:
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            if client["client_secret_hash"]:
                if not client_secret or not hmac.compare_digest(sha256_hex(client_secret), client["client_secret_hash"]):
                    return JSONResponse({"error": "invalid_client"}, status_code=401)
            resource = row["resource"] or RESOURCE_URL
            if params.get("resource") and params["resource"] != resource:
                return JSONResponse({"error": "invalid_target"}, status_code=400)
            result = conn.execute("UPDATE refresh_tokens SET used = 1 WHERE token_hash = ? AND used = 0", (rt_h,))
            if result.rowcount != 1:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
        return JSONResponse(issue_token_pair(cid, row["scope"], resource), headers={"Cache-Control": "no-store"})

    return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)


# ---------------- MCP Endpoint (/mcp) ----------------


async def mcp_endpoint(request: Request) -> Response:
    if request.method == "OPTIONS":
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version, Mcp-Name",
            },
        )

    orchestrator = request.url.path == ORCHESTRATOR_PATH
    resource = ORCHESTRATOR_URL if orchestrator else RESOURCE_URL
    claims = validate_bearer(request, resource)
    if orchestrator and not (claims and claims.get("local")):
        return Response(status_code=403)
    if not claims:
        return JSONResponse(
            {"error": "unauthorized", "message": "Valid OAuth Bearer token required"},
            status_code=401,
            headers={"WWW-Authenticate": f'Bearer resource_metadata="{PUBLIC_ORIGIN}{_RESOURCE_META_PATH}{ORCHESTRATOR_PATH if orchestrator else ""}"'},
        )

    if request.method == "GET":
        return Response(status_code=405, headers={"Allow": "POST, DELETE, OPTIONS"})
    if request.method == "DELETE":
        return Response(status_code=204)

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(jrpc_err(None, -32700, "Parse error"), status_code=400)

    http_client: httpx.AsyncClient = request.app.state.http_client

    if isinstance(payload, list):
        replies = []
        for item in payload:
            if isinstance(item, dict):
                r = await dispatch_jsonrpc_message(http_client, claims, item, orchestrator=orchestrator)
                if r is not None:
                    replies.append(r)
        if not replies:
            return Response(status_code=202)
        return JSONResponse(replies)

    if not isinstance(payload, dict):
        return JSONResponse(jrpc_err(None, -32600, "Invalid Request"), status_code=400)

    resp_obj = await dispatch_jsonrpc_message(http_client, claims, payload, orchestrator=orchestrator)
    if resp_obj is None:
        return Response(status_code=202)
    return JSONResponse(resp_obj)


# ---------------- Local AGY Direct API (/api/ag/*) ----------------


def _check_ag_auth(request: Request) -> bool:
    auth = request.headers.get("authorization", "")
    tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    return bool(AG_API_KEY and tok and hmac.compare_digest(tok, AG_API_KEY))


async def ag_send(request: Request) -> JSONResponse:
    if not _check_ag_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body_json = await request.json()
    body = str(body_json.get("body") or "").strip()
    if not body:
        return JSONResponse({"error": "body required"}, status_code=400)
    subject = str(body_json.get("subject") or "").strip()
    thread_id = str(body_json.get("thread_id") or "").strip()
    if thread_id and runtime.get(thread_id, details=False):
        return JSONResponse({"error": "结构化批次请使用 steer_subagent"}, status_code=400)
    channel = str(body_json.get("channel") or "default").strip() or "default"

    tid, mid, subj, evt_id, cursor = create_or_append_gemini_message(
        body=body, subject=subject, thread_id=thread_id, channel=channel
    )
    push_data = {
        "thread_id": tid,
        "message_id": mid,
        "subject": subj,
        "channel": channel,
        "sender": "gemini",
        "body": body,
        "created_at": iso_utc(now_ts()),
    }
    deliveries = await deliver_event_webhooks(
        request.app.state.http_client,
        event_id=evt_id,
        event_name="task.dispatched",
        cursor=cursor,
        channel=channel,
        thread_id=tid,
        data=push_data,
    )
    return JSONResponse(
        {
            "ok": True,
            "thread_id": tid,
            "message_id": mid,
            "subject": subj,
            "webhook_deliveries": deliveries,
            "active_subscriptions": len(active_subscriptions("task.dispatched")),
        }
    )


async def ag_thread(request: Request) -> JSONResponse:
    if not _check_ag_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    tid = request.path_params["thread_id"]
    t = get_thread_full(tid, include_run=True)
    if not t:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(t)


async def ag_threads(request: Request) -> JSONResponse:
    if not _check_ag_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(list_all_threads_snapshot(limit=40))


# ---------------- 24/7 Minimal ChatGPT-Style Live Viewer (/chat) ----------------


async def chat_page(request: Request) -> Response:
    if not verify_chat_cookie(request):
        ip = real_client_ip(request)
        locked = check_lockout(ip)
        return_run = request.query_params.get("run", "")[:100]
        return HTMLResponse(
            render_password_page(
                title="DotMCP 任务面板",
                badge="本地访问",
                desc="输入启动窗口中的授权密码查看 主控 ↔ Dot 实时对话记录与 Webhook 订阅状态。",
                action="/chat/login",
                meta_rows=[],
                hidden_fields={"csrf": issue_csrf(), "run": return_run},
                show_deny=False,
                locked_sec=locked,
            ),
            status_code=429 if locked else 200,
        )
    return HTMLResponse((WEB_DIR / "chat.html").read_text(encoding="utf-8"))


async def chat_login_post(request: Request) -> Response:
    form = await request.form()
    csrf = str(form.get("csrf", ""))
    password = str(form.get("password", "")).strip()
    ip = real_client_ip(request)
    run = str(form.get("run", ""))[:100]
    target = append_query("/chat", {"run": run})
    fields = {"csrf": issue_csrf(), "run": run}

    locked = check_lockout(ip)
    if locked > 0:
        return HTMLResponse(
            render_password_page(title="DotMCP 任务面板", badge="本地访问", desc="", action="/chat/login", meta_rows=[], hidden_fields=fields, show_deny=False, locked_sec=locked),
            status_code=429,
        )
    if not consume_csrf(csrf):
        return RedirectResponse(target, status_code=302)
    if not APPROVAL_PASSWORD or not hmac.compare_digest(password, APPROVAL_PASSWORD):
        locked_now = record_login_failure(ip)
        return HTMLResponse(
            render_password_page(title="DotMCP 任务面板", badge="本地访问", desc="", action="/chat/login", meta_rows=[], hidden_fields=fields, show_deny=False, error_msg="密码错误。", locked_sec=locked_now),
            status_code=429 if locked_now else 403,
        )

    clear_login_failures(ip)
    resp = RedirectResponse(target, status_code=302)
    resp.set_cookie(
        "dot_chat_sess",
        make_chat_cookie(),
        max_age=30 * 86400,
        httponly=True,
        secure=False,
        path="/chat",
        samesite="strict",
    )
    return resp


async def chat_api_conversations(request: Request) -> Response:
    if not verify_chat_cookie(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    snap = list_all_threads_snapshot(limit=50)
    snap["trace"] = list(_PROTOCOL_TRACE)[:25]
    return JSONResponse(snap)


async def chat_api_thread_md(request: Request) -> Response:
    if not verify_chat_cookie(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    tid = request.query_params.get("id", "").strip()
    t = get_thread_full(tid, include_run=True)
    if not t:
        return Response("Not found", status_code=404)
    return Response(render_thread_markdown(t), media_type="text/plain; charset=utf-8")


async def chat_api_run(request: Request) -> Response:
    if not verify_chat_cookie(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    run = runtime.get(request.path_params["run_id"], include_prompts=True)
    if run is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(run, headers={"Cache-Control": "no-store"})


def _chat_origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin", "")
    return origin == "http://127.0.0.1:18787"


async def chat_api_control(request: Request) -> Response:
    if not verify_chat_cookie(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not _chat_origin_ok(request):
        return JSONResponse({"error": "invalid origin"}, status_code=403)
    try:
        args = await request.json()
        if not isinstance(args, dict):
            raise RuntimeErrorDetail("请求须为 JSON 对象。")
        result = await steer_native_run(request.app.state.http_client, args, sender="user")
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(result)


async def chat_api_message(request: Request) -> Response:
    if not verify_chat_cookie(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not _chat_origin_ok(request):
        return JSONResponse({"error": "invalid origin"}, status_code=403)
    try:
        args = await request.json()
        if not isinstance(args, dict):
            raise ValueError("请求须为 JSON 对象。")
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    thread_id = str(args.get("thread_id") or "").strip()
    body = str(args.get("message") or "").strip()
    subject = str(args.get("subject") or "").strip()
    if not body:
        return JSONResponse({"error": "消息不能为空。"}, status_code=400)
    if len(body.encode("utf-8")) > 200_000:
        return JSONResponse({"error": "消息过长。"}, status_code=400)
    tid, mid, subj, evt_id, cursor = create_or_append_gemini_message(
        body=body, subject=subject, thread_id=thread_id, sender="user"
    )
    push_data = {
        "thread_id": tid,
        "message_id": mid,
        "subject": subj,
        "channel": "default",
        "sender": "user",
        "body": body,
        "created_at": iso_utc(now_ts()),
    }
    deliveries = await deliver_event_webhooks(
        request.app.state.http_client,
        event_id=evt_id,
        event_name="task.dispatched",
        cursor=cursor,
        channel="default",
        thread_id=tid,
        data=push_data,
    )
    return JSONResponse(
        {
            "ok": True,
            "thread_id": tid,
            "message_id": mid,
            "webhook_deliveries": deliveries,
        }
    )


async def favicon_svg(_request: Request) -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="8" fill="#0d0d0d"/>'
        '<circle cx="12" cy="16" r="4" fill="#ffffff"/>'
        '<circle cx="21" cy="16" r="3" fill="#10a37f"/>'
        '</svg>'
    )
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


async def chat_api_artifact(request: Request) -> Response:
    if not verify_chat_cookie(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    artifact_id = request.path_params["artifact_id"]
    with closing(db_connect()) as conn:
        row = conn.execute(
            "SELECT name, encoding, content FROM agent_artifacts WHERE id = ?", (artifact_id,),
        ).fetchone()
    if row is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if row["encoding"] == "utf-8" and request.query_params.get("preview") == "1":
        return Response(row["content"], media_type="text/plain", headers=headers)
    headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(row["name"], safe="")
    return Response(row["content"], media_type="application/octet-stream", headers=headers)


async def chat_api_stream(request: Request) -> Response:
    if not verify_chat_cookie(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    async def gen():
        last_v = -1
        while not _SHUTTING_DOWN:
            change = _STATE_EVENT
            if await request.is_disconnected():
                break
            if _STATE_VERSION != last_v:
                last_v = _STATE_VERSION
                snap = list_all_threads_snapshot(limit=50)
                snap["trace"] = list(_PROTOCOL_TRACE)[:20]
                yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"
            try:
                await asyncio.wait_for(change.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def root_redirect(_request: Request) -> RedirectResponse:
    return RedirectResponse("/chat", status_code=302)


@asynccontextmanager
async def lifespan(app: Starlette):
    init_db()
    app.state.http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=10.0, read=20.0, write=20.0, pool=10.0),
        follow_redirects=False,
    )
    with closing(db_connect()) as conn:
        pending = conn.execute(
            """SELECT r.id, MIN(e.seq) AS cursor FROM agent_runs r
            JOIN event_log e ON e.thread_id = r.id WHERE r.dispatch_state = 'pending' GROUP BY r.id"""
        ).fetchall()
    for row in pending:
        dispatch_native_run(app.state.http_client, row["id"], row["cursor"])
    try:
        yield
    finally:
        global _SHUTTING_DOWN
        _SHUTTING_DOWN = True
        notify_state_change()
        tasks = list(_DELIVERY_TASKS)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await app.state.http_client.aclose()


routes = [
    Route("/", root_redirect, methods=["GET"]),
    Route("/favicon.ico", favicon_svg, methods=["GET"]),
    Route("/health", health, methods=["GET"]),
    Route("/.well-known/oauth-protected-resource", protected_resource_meta, methods=["GET"]),
    Route("/.well-known/oauth-protected-resource/mcp", protected_resource_meta, methods=["GET"]),
    Route(_RESOURCE_META_PATH + ORCHESTRATOR_PATH, protected_resource_meta, methods=["GET"]),
    Route("/.well-known/oauth-authorization-server", auth_server_meta, methods=["GET"]),
    Route("/.well-known/openid-configuration", auth_server_meta, methods=["GET"]),
    Route("/oauth/register", oauth_register, methods=["POST"]),
    Route("/oauth/authorize", oauth_authorize_get, methods=["GET"]),
    Route("/oauth/authorize", oauth_authorize_post, methods=["POST"]),
    Route("/oauth/token", oauth_token, methods=["POST"]),
    Route("/mcp", mcp_endpoint, methods=["GET", "POST", "DELETE", "OPTIONS"]),
    Route(ORCHESTRATOR_PATH, mcp_endpoint, methods=["GET", "POST", "DELETE", "OPTIONS"]),
    Route("/api/ag/send", ag_send, methods=["POST"]),
    Route("/api/ag/threads", ag_threads, methods=["GET"]),
    Route("/api/ag/thread/{thread_id}", ag_thread, methods=["GET"]),
    Route("/chat", chat_page, methods=["GET"]),
    Route("/chat/login", chat_login_post, methods=["POST"]),
    Route("/chat/api/conversations", chat_api_conversations, methods=["GET"]),
    Route("/chat/api/thread-md", chat_api_thread_md, methods=["GET"]),
    Route("/chat/api/stream", chat_api_stream, methods=["GET"]),
    Route("/chat/api/run/{run_id}", chat_api_run, methods=["GET"]),
    Route("/chat/api/control", chat_api_control, methods=["POST"]),
    Route("/chat/api/message", chat_api_message, methods=["POST"]),
    Route("/chat/api/artifact/{artifact_id}", chat_api_artifact, methods=["GET"]),
]

app = Starlette(routes=routes, lifespan=lifespan)
