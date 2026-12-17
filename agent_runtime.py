"""Persist structured Dot runs in the bridge database."""
from __future__ import annotations

import base64
import binascii
import json
import secrets
import sqlite3
import time
from contextlib import closing

from i18n import tr
from runtime_spec import MAX_CONCURRENT_SUBAGENTS, compare_spec, normalize_effort, normalize_env, normalize_model

TERMINAL = ("completed", "partial", "failed", "cancelled")
ACTIVE_SQL = "status IN ('queued', 'running', 'needs_input')"
MAX_ARTIFACT_BYTES = 4 * 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    execution_mode TEXT NOT NULL,
    dispatch_state TEXT NOT NULL DEFAULT 'pending',
    delivery_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(id),
    slot_index INTEGER NOT NULL,
    config TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    actual_model TEXT NOT NULL DEFAULT '',
    actual_effort TEXT NOT NULL DEFAULT '',
    actual_environment TEXT NOT NULL DEFAULT '',
    started_at REAL,
    completed_at REAL,
    pending_question TEXT,
    summary TEXT NOT NULL DEFAULT '',
    full_output TEXT,
    output_artifacts TEXT NOT NULL DEFAULT '[]',
    UNIQUE (run_id, slot_index)
);
CREATE TABLE IF NOT EXISTS agent_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES agent_runs(id),
    agent_id TEXT REFERENCES agents(id),
    kind TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_events_run ON agent_events (run_id, seq);
CREATE TABLE IF NOT EXISTS agent_controls (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents(id),
    action TEXT NOT NULL,
    message TEXT NOT NULL,
    artifact_ids TEXT NOT NULL,
    created_at REAL NOT NULL,
    acknowledged_at REAL
);
CREATE INDEX IF NOT EXISTS idx_agent_controls_pending ON agent_controls (agent_id, acknowledged_at);
CREATE TABLE IF NOT EXISTS agent_artifacts (
    id TEXT PRIMARY KEY,
    run_id TEXT REFERENCES agent_runs(id),
    agent_id TEXT REFERENCES agents(id),
    name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    encoding TEXT NOT NULL,
    content BLOB NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_artifacts_run ON agent_artifacts (run_id, created_at);
CREATE TABLE IF NOT EXISTS agent_inputs (
    agent_id TEXT NOT NULL REFERENCES agents(id),
    artifact_id TEXT NOT NULL REFERENCES agent_artifacts(id),
    PRIMARY KEY (agent_id, artifact_id)
);
"""


class RuntimeErrorDetail(ValueError):
    """Invalid invocation or state transition that can be explained to the caller."""


def new_id(prefix):
    return f"{prefix}_{secrets.token_hex(9)}"


def as_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def require_text(data, field, limit=MAX_TEXT_BYTES, *, optional=False, verbatim=False):
    value = data.get(field, "")
    if not isinstance(value, str):
        raise RuntimeErrorDetail(tr(f"{field}은 문자열이어야 합니다.", f"{field} must be a string."))
    if not optional and not value.strip():
        raise RuntimeErrorDetail(tr(f"{field}은 비워 둘 수 없습니다.", f"{field} cannot be empty."))
    if len(value.encode()) > limit:
        raise RuntimeErrorDetail(tr(f"{field}이 {limit}바이트를 초과했습니다.", f"{field} exceeds {limit} bytes."))
    return value if verbatim else value.strip()


def string_list(values, field):
    if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
        raise RuntimeErrorDetail(tr(f"{field}은 비어 있지 않은 문자열의 배열이어야 합니다.", f"{field} must be an array of nonempty strings."))
    return list(dict.fromkeys(values))


def integer(value, field, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise RuntimeErrorDetail(tr(
            f"{field}은 {minimum}에서 {maximum} 사이의 정수여야 합니다.",
            f"{field} must be an integer between {minimum} and {maximum}.",
        ))
    return value


def record_event(conn, run_id, agent_id, kind, data, now):
    cursor = conn.execute(
        "INSERT INTO agent_events (run_id, agent_id, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
        (run_id, agent_id, kind, as_json(data), now),
    )
    return cursor.lastrowid


def update_thread(conn, run_id, now):
    active = conn.execute(f"SELECT 1 FROM agents WHERE run_id = ? AND {ACTIVE_SQL} LIMIT 1", (run_id,)).fetchone()
    conn.execute(
        "UPDATE threads SET updated_at = ?, status = ?, waiting_since = CASE WHEN ? THEN waiting_since ELSE 0 END WHERE id = ?",
        (now, "waiting" if active else "replied", bool(active), run_id),
    )


def read_artifact_meta(conn, artifact_id):
    row = conn.execute(
        """SELECT id, run_id, agent_id, name, mime_type, encoding, length(content) AS size_bytes, created_at
        FROM agent_artifacts WHERE id = ?""",
        (artifact_id,),
    ).fetchone()
    if row is None:
        raise RuntimeErrorDetail(tr(f"공유 파일을 찾을 수 없습니다: {artifact_id}", f"Shared file not found: {artifact_id}"))
    return dict(row)


def allow_artifact(conn, meta, run_id, *, worker):
    if meta["run_id"] == run_id:
        return
    if worker:
        linked = conn.execute(
            """SELECT 1 FROM agent_inputs i JOIN agents a ON a.id = i.agent_id
            WHERE a.run_id = ? AND i.artifact_id = ? LIMIT 1""",
            (run_id, meta["id"]),
        ).fetchone()
        if not linked:
            raise RuntimeErrorDetail(tr("이 파일은 현재 배치에 연결되어 있지 않습니다.", "This file is not associated with the current run."))


def run_header(conn, run_id):
    row = conn.execute(
        """SELECT r.*, t.subject AS title, t.channel, t.created_at, t.updated_at FROM agent_runs r
        JOIN threads t ON t.id = r.id WHERE r.id = ?""",
        (run_id,),
    ).fetchone()
    return dict(row) if row else None


def agent_payload(row, run, *, include_prompt=False, include_output=True, cancel_requested=False):
    cfg = json.loads(row["config"])
    if not include_prompt:
        cfg.pop("prompt", None)
    act_model = normalize_model(row["actual_model"]) if row["actual_model"] else ""
    act_effort = normalize_effort(row["actual_effort"])
    act_env = normalize_env(row["actual_environment"]) if row["actual_environment"] else ""
    status, warning = compare_spec(
        cfg["requested_model"], cfg["requested_effort"], act_model, act_effort,
        execution_mode=run["execution_mode"],
    )
    requested = cfg["requested_env"]
    if requested in ("local_windows", "local_linux"):
        if act_env and act_env != requested:
            status, warning = "mismatch", ". ".join(filter(None, (warning, tr(
                f"요청 환경 {requested}, 실제 환경 {act_env}",
                f"Requested environment {requested}, actual environment {act_env}",
            ))))
        elif not act_env and status != "mismatch":
            status, warning = "unknown", tr(f"실제 실행 환경({requested})이 아직 보고되지 않았습니다", f"The actual environment ({requested}) has not been reported")
    if requested == "local_linux" and act_model == "script" and status == "matched":
        status, warning = "unknown", "Script execution only. No model was invoked."
    if row["status"] == "queued":
        status, warning = "pending", ""
    data = {key: row[key] for key in (
        "id", "run_id", "status", "started_at", "completed_at", "summary",
    )}
    data["actual_model"] = act_model
    data["actual_effort"] = act_effort
    data["actual_environment"] = act_env
    data.update(cfg)
    data["spec_check"] = {"status": status, "match": {"matched": True, "mismatch": False}.get(status), "warning": warning}
    data["pending_question"] = json.loads(row["pending_question"]) if row["status"] == "needs_input" and row["pending_question"] else None
    data["artifact_ids"] = json.loads(row["output_artifacts"])
    data["cancel_requested"] = cancel_requested
    if include_output:
        data["full_output"] = row["full_output"]
    return data


def run_snapshot(conn, run_id, *, agent_ids=(), since_seq=0, include_prompts=False, details=True):
    run = run_header(conn, run_id)
    if run is None:
        return None
    run["run_id"] = run_id
    run["webhook_deliveries"] = json.loads(run.pop("delivery_json"))
    rows = conn.execute("SELECT * FROM agents WHERE run_id = ? ORDER BY slot_index", (run_id,)).fetchall()
    visible = {row["id"] for row in rows if not agent_ids or row["id"] in agent_ids}
    cancel_ids = {
        r["agent_id"]
        for r in conn.execute(
            "SELECT DISTINCT agent_id FROM agent_controls WHERE action = 'cancel' AND acknowledged_at IS NULL AND agent_id IN (SELECT id FROM agents WHERE run_id = ?)",
            (run_id,),
        ).fetchall()
    }
    run["active_count"] = sum(row["status"] not in TERMINAL for row in rows)
    run["status"] = (
        "needs_input" if any(row["status"] == "needs_input" for row in rows)
        else "active" if run["active_count"] else "completed"
    )
    run["agents"] = [
        agent_payload(
            row, run,
            include_prompt=include_prompts,
            include_output=details,
            cancel_requested=row["id"] in cancel_ids,
        )
        for row in rows if row["id"] in visible
    ]
    event_rows = conn.execute(
        """SELECT seq, agent_id, kind, created_at, data FROM agent_events
        WHERE run_id = ? AND seq > ? ORDER BY seq""",
        (run_id, since_seq),
    ).fetchall() if details else ()
    run["timeline"] = [
        {"seq": row["seq"], "agent_id": row["agent_id"], "kind": row["kind"], "created_at": row["created_at"],
         **json.loads(row["data"])}
        for row in event_rows if row["agent_id"] is None or row["agent_id"] in visible
    ]
    if details:
        art_ids: set[str] = set()
        for ag in run["agents"]:
            art_ids.update(ag.get("input_artifacts") or [])
            art_ids.update(ag.get("artifact_ids") or [])
        for ev in run["timeline"]:
            art_ids.update(ev.get("artifact_ids") or [])
        art_meta = {}
        for aid in sorted(art_ids):
            arow = conn.execute(
                "SELECT id, name, mime_type, encoding, length(content) AS size_bytes FROM agent_artifacts WHERE id = ?",
                (aid,),
            ).fetchone()
            if arow:
                art_meta[aid] = dict(arow)
        run["artifact_meta"] = art_meta
    run["last_seq"] = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM agent_events WHERE run_id = ?", (run_id,)).fetchone()[0]
    return run


class AgentRuntime:
    def __init__(self, connect, changed):
        self.connect = connect
        self.changed = changed

    def get(self, run_id, **opts):
        with closing(self.connect()) as conn:
            conn.execute("BEGIN")
            return run_snapshot(conn, run_id, **opts)

    def prepare_agents(self, conn, specs):
        agents, meta, history = [], {}, {}
        for spec in specs:
            for artifact_id in spec["artifact_ids"]:
                meta[artifact_id] = read_artifact_meta(conn, artifact_id)
            previous = spec["resume_from"]
            if previous:
                row = conn.execute("SELECT status, full_output, output_artifacts FROM agents WHERE id = ?", (previous,)).fetchone()
                if not row or row["status"] not in TERMINAL:
                    raise RuntimeErrorDetail(tr(
                        f"resume_from으로 이어갈 하위 에이전트는 종료된 상태여야 합니다. 현재 사용할 수 없는 ID: {previous}",
                        f"resume_from requires a finished subagent. Unavailable ID: {previous}",
                    ))
                previous_artifacts = json.loads(row["output_artifacts"])
                spec["artifact_ids"] = list(dict.fromkeys(spec["artifact_ids"] + previous_artifacts))
                for artifact_id in previous_artifacts:
                    meta[artifact_id] = read_artifact_meta(conn, artifact_id)
                history[previous] = row["full_output"] or tr("(이전 작업의 텍스트 출력 없음)", "(No text output from the previous task)")
            agents.append({
                "id": new_id("ag"), "slot_index": spec["slot_index"], "role": spec["role"],
                "requested_model": spec["model"], "requested_effort": spec["effort"], "requested_env": spec["environment"],
                "workdir": spec["workdir"], "read_only": spec["read_only"], "plugins": spec["plugins"],
                "input_artifacts": spec["artifact_ids"], "save_to_library": spec["save_to_library"],
                "resume_from": previous, "prompt": spec["prompt"],
            })
        return agents, meta, history

    def insert_run(self, conn, run_id, mode, agents, now):
        if mode == "subagent":
            count = conn.execute(
                f"""SELECT count(*) FROM agents WHERE {ACTIVE_SQL}
                AND run_id IN (SELECT id FROM agent_runs WHERE execution_mode = 'subagent')"""
            ).fetchone()[0]
            if count + len(agents) > MAX_CONCURRENT_SUBAGENTS:
                raise RuntimeErrorDetail(tr(
                    f"현재 {count}/{MAX_CONCURRENT_SUBAGENTS}개가 실행 중입니다. 슬롯이 비면 다시 보내세요.",
                    f"{count}/{MAX_CONCURRENT_SUBAGENTS} slots are active. Wait for a slot to free up before dispatching.",
                ))
        conn.execute("INSERT INTO agent_runs (id, execution_mode) VALUES (?, ?)", (run_id, mode))
        for agent in agents:
            agent_id = agent["id"]
            conn.execute(
                "INSERT INTO agents (id, run_id, slot_index, config) VALUES (?, ?, ?, ?)",
                (agent_id, run_id, agent["slot_index"], as_json({key: val for key, val in agent.items() if key != "id"})),
            )
            self.link_artifacts(conn, agent_id, agent["input_artifacts"])
        record_event(conn, run_id, None, "dispatch", {"summary": tr("작업을 보냈습니다", "Task dispatched")}, now)

    def link_artifacts(self, conn, agent_id, artifact_ids):
        for artifact_id in artifact_ids:
            read_artifact_meta(conn, artifact_id)
            conn.execute("INSERT OR IGNORE INTO agent_inputs VALUES (?, ?)", (agent_id, artifact_id))

    def local_received(self, run_id):
        """Record an in-process receipt independently of Dot webhooks."""
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                "UPDATE agent_runs SET dispatch_state='local_received' WHERE id=? AND dispatch_state='pending'",
                (run_id,),
            )
            if changed.rowcount != 1:
                raise RuntimeErrorDetail(tr("배치를 찾을 수 없거나 이미 전달했습니다.", "Missing or already delivered run"))
            record_event(conn, run_id, None, "local_receive", {"summary": "Local Linux receipt"}, time.time())
        self.changed()

    def delivered(self, run_id, results):
        state = "delivered" if any(result["ok"] for result in results) else "failed"
        now = time.time()
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE agent_runs SET dispatch_state = ?, delivery_json = ? WHERE id = ?", (state, as_json(results), run_id))
            if state == "failed":
                summary = tr("Dot에 보내지 못했습니다", "Delivery to Dot failed") if results else tr("온라인 상태인 Dot 구독이 없습니다", "No online Dot subscription")
                conn.execute(
                    "UPDATE agents SET status = 'failed', completed_at = ?, summary = ? WHERE run_id = ? AND status = 'queued'",
                    (now, summary, run_id),
                )
            else:
                summary = tr("Dot에 전달했습니다", "Delivered to Dot")
            record_event(conn, run_id, None, "delivery", {"summary": summary}, now)
            update_thread(conn, run_id, now)
        self.changed()

    def pending_control(self, conn, agent_ids):
        pending = []
        for agent_id in agent_ids:
            rows = conn.execute(
                "SELECT * FROM agent_controls WHERE agent_id = ? AND acknowledged_at IS NULL ORDER BY created_at, rowid",
                (agent_id,),
            )
            for row in rows:
                data = {key: row[key] for key in ("id", "agent_id", "action", "message", "created_at")}
                data["artifact_ids"] = json.loads(row["artifact_ids"])
                pending.append(data)
        return pending

    def report(self, name, data, *, expected_run=None):
        agent_id = require_text(data, "agent_id", 100)
        ack_ids = string_list(data.get("ack_control_ids", []), "ack_control_ids")
        now = time.time()
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if row is None or (expected_run is not None and row["run_id"] != expected_run):
                raise RuntimeErrorDetail(tr("해당 하위 에이전트를 찾을 수 없습니다.", "Subagent not found."))
            run_id = row["run_id"]
            if row["status"] in TERMINAL and name != "agent_complete":
                raise RuntimeErrorDetail(tr(
                    "이 하위 에이전트가 종료되어 상태를 갱신할 수 없습니다.",
                    "This subagent has finished and its status cannot be updated.",
                ))
            conn.executemany(
                "UPDATE agent_controls SET acknowledged_at = ? WHERE agent_id = ? AND id = ? AND acknowledged_at IS NULL",
                [(now, agent_id, cid) for cid in ack_ids],
            )
            if name == "agent_start":
                model = normalize_model(require_text(data, "actual_model", 120))
                effort = normalize_effort(require_text(data, "actual_effort", 60))
                raw_env = require_text(data, "actual_environment", 80, optional=True)
                env = normalize_env(raw_env) if raw_env else ""
                note = require_text(data, "note", 1000, optional=True)
                if not row["actual_model"]:
                    conn.execute(
                        """UPDATE agents SET status = 'running', pending_question = NULL, started_at = COALESCE(started_at, ?), actual_model = ?, actual_effort = ?,
                        actual_environment = ? WHERE id = ?""",
                        (now, model, effort, env, agent_id),
                    )
                    record_event(conn, run_id, agent_id, "start", {"summary": note or tr("시작했습니다", "Started")}, now)
                elif (normalize_model(row["actual_model"]), normalize_effort(row["actual_effort"])) != (model, effort):
                    raise RuntimeErrorDetail(tr(
                        "이 하위 에이전트가 이전에 다른 실제 구성을 보고했습니다. 최종 제출에 차이를 설명하세요.",
                        "This subagent previously reported a different actual configuration. Explain the discrepancy in the final submission.",
                    ))
            elif name == "agent_progress":
                kind = data.get("kind", "milestone")
                if kind not in ("milestone", "partial_output", "tool_result", "note"):
                    raise RuntimeErrorDetail(tr(
                        "kind는 milestone, partial_output, tool_result, note 중 하나여야 합니다.",
                        "kind must be milestone, partial_output, tool_result, or note.",
                    ))
                summary = require_text(data, "summary", 4096)
                content = require_text(data, "content", optional=True, verbatim=True)
                artifact_ids = self.report_artifacts(conn, run_id, data)
                conn.execute(
                    "UPDATE agents SET status = 'running', started_at = COALESCE(started_at, ?), pending_question = NULL WHERE id = ?",
                    (now, agent_id),
                )
                record_event(conn, run_id, agent_id, "progress", {"progress_kind": kind, "summary": summary,
                             "content": content, "artifact_ids": artifact_ids}, now)
            elif name == "agent_ask":
                question = require_text(data, "question", 16384)
                options = string_list(data.get("options", []), "options")
                blocking = data.get("blocking", True)
                if not isinstance(blocking, bool):
                    raise RuntimeErrorDetail(tr("blocking은 불리언 값이어야 합니다.", "blocking must be a boolean."))
                pending = {"question": question, "options": options}
                if blocking:
                    conn.execute("UPDATE agents SET status = 'needs_input', pending_question = ? WHERE id = ?", (as_json(pending), agent_id))
                record_event(conn, run_id, agent_id, "question", {"summary": question, "options": options, "blocking": blocking}, now)
            elif name == "agent_complete":
                status = data.get("status")
                if status not in TERMINAL:
                    raise RuntimeErrorDetail(tr("status는 completed, partial, failed, cancelled 중 하나여야 합니다.", "status must be completed, partial, failed, or cancelled."))
                model = normalize_model(require_text(data, "actual_model", 120))
                effort = normalize_effort(require_text(data, "actual_effort", 60))
                raw_env = require_text(data, "actual_environment", 80, optional=True)
                env = (normalize_env(raw_env) if raw_env else "") or (
                    normalize_env(row["actual_environment"]) if row["actual_environment"] else ""
                )
                summary = require_text(data, "summary", 4096, optional=True)
                output = require_text(data, "full_output", optional=(status == "cancelled"), verbatim=True)
                if not output and status == "cancelled":
                    output = summary or tr("취소했습니다", "Cancelled")
                artifact_ids = self.report_artifacts(conn, run_id, data)
                if row["status"] in TERMINAL:
                    if (row["status"], normalize_model(row["actual_model"]), normalize_effort(row["actual_effort"]),
                            row["full_output"], json.loads(row["output_artifacts"])) != (status, model, effort, output, artifact_ids):
                        raise RuntimeErrorDetail(tr(
                            "이 하위 에이전트의 최종 결과가 이미 있어 덮어쓸 수 없습니다.",
                            "This subagent already has a final result that cannot be overwritten.",
                        ))
                else:
                    conn.execute(
                        """UPDATE agents SET status = ?, actual_model = ?, actual_effort = ?, actual_environment = ?,
                        summary = ?, full_output = ?, completed_at = ?, output_artifacts = ?, pending_question = NULL WHERE id = ?""",
                        (status, model, effort, env, summary, output, now, as_json(artifact_ids), agent_id),
                    )
                    label = {"completed": tr("완료했습니다", "Completed"), "partial": tr("일부 완료했습니다", "Partially completed"), "failed": tr("실행에 실패했습니다", "Failed"), "cancelled": tr("취소했습니다", "Cancelled")}[status]
                    record_event(conn, run_id, agent_id, "complete", {"summary": summary or label, "status": status}, now)
            update_thread(conn, run_id, now)
            run = run_snapshot(conn, run_id, details=False)
            result = {
                "ok": True, "run_id": run_id, "agent_id": agent_id, "status": run["status"],
                "agents": [{"id": agent["id"], "status": agent["status"], "spec_check": agent["spec_check"]} for agent in run["agents"]],
                "pending_control": self.pending_control(conn, [agent_id]),
            }
        self.changed()
        return result

    def report_artifacts(self, conn, run_id, data):
        artifact_ids = string_list(data.get("artifact_ids", []), "artifact_ids")
        for artifact_id in artifact_ids:
            allow_artifact(conn, read_artifact_meta(conn, artifact_id), run_id, worker=True)
        return artifact_ids

    def artifact(self, data, *, worker=False):
        action = data.get("action")
        run_id = require_text(data, "run_id", 100, optional=True)
        run_id = None if run_id in ("", "shared") else run_id
        if worker and run_id is None:
            raise RuntimeErrorDetail(tr("소속 배치의 run_id를 지정하세요.", "Provide the run_id of the associated batch."))
        agent_id = require_text(data, "agent_id", 100, optional=True) or None
        with closing(self.connect()) as conn, conn:
            if run_id and run_header(conn, run_id) is None:
                raise RuntimeErrorDetail(tr(f"배치를 찾을 수 없습니다: {run_id}", f"Run not found: {run_id}"))
            if agent_id and not conn.execute("SELECT 1 FROM agents WHERE id = ? AND run_id = ?", (agent_id, run_id)).fetchone():
                raise RuntimeErrorDetail(tr("지정한 agent_id가 이 배치에 속하지 않습니다.", "The specified agent_id does not belong to the run."))
            if action == "list":
                rows = conn.execute(
                    """SELECT id FROM agent_artifacts WHERE run_id IS ?
                    UNION SELECT i.artifact_id FROM agent_inputs i JOIN agents a ON a.id = i.agent_id WHERE a.run_id = ?""",
                    (run_id, run_id),
                )
                result = {"artifacts": [read_artifact_meta(conn, row["id"]) for row in rows]}
            elif action == "read":
                artifact_id = require_text(data, "artifact_id", 100)
                meta = read_artifact_meta(conn, artifact_id)
                allow_artifact(conn, meta, run_id, worker=worker)
                content = conn.execute("SELECT content FROM agent_artifacts WHERE id = ?", (artifact_id,)).fetchone()[0]
                encoded = content.decode() if meta["encoding"] == "utf-8" else base64.b64encode(content).decode("ascii")
                offset = integer(data.get("offset", 0), "offset", 0, len(encoded))
                limit = integer(data.get("limit", 40000), "limit", 1, 120000)
                end = min(len(encoded), offset + limit)
                result = {**meta, "content": encoded[offset:end], "offset": offset, "next_offset": end if end < len(encoded) else None}
            elif action == "write":
                name = require_text(data, "name", 240)
                encoding = data.get("encoding", "utf-8")
                value = require_text(data, "content", MAX_ARTIFACT_BYTES * 2, optional=True, verbatim=True)
                if encoding not in ("utf-8", "base64"):
                    raise RuntimeErrorDetail(tr("encoding은 utf-8 또는 base64여야 합니다.", "encoding must be utf-8 or base64."))
                try:
                    content = value.encode() if encoding == "utf-8" else base64.b64decode(value, validate=True)
                except (ValueError, binascii.Error) as exc:
                    raise RuntimeErrorDetail(tr("파일 내용이 올바른 base64가 아닙니다.", "File content is not valid base64.")) from exc
                if len(content) > MAX_ARTIFACT_BYTES:
                    raise RuntimeErrorDetail(tr("공유 파일 하나의 최대 크기는 4 MiB입니다.", "Each shared file can be at most 4 MiB."))
                mime = require_text(data, "mime_type", 120, optional=True) or "application/octet-stream"
                artifact_id = new_id("art")
                conn.execute("INSERT INTO agent_artifacts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (artifact_id, run_id, agent_id, name, mime, encoding, content, time.time()))
                result = read_artifact_meta(conn, artifact_id)
            else:
                raise RuntimeErrorDetail(tr("action은 list, read, write 중 하나여야 합니다.", "action must be list, read, or write."))
            if run_id and action in ("read", "write"):
                now = time.time()
                record_event(conn, run_id, agent_id, f"artifact_{action}", {
                    "summary": (tr("파일 업로드: ", "Uploaded file: ") if action == "write" else tr("파일 읽기: ", "Read file: ")) + result["name"],
                    "artifact_ids": [result["id"]],
                }, now)
                update_thread(conn, run_id, now)
            if worker and agent_id:
                result["pending_control"] = self.pending_control(conn, [agent_id])
        if run_id and action in ("read", "write"):
            self.changed()
        return result

    def list(self, *, limit, status="all"):
        with closing(self.connect()) as conn:
            conn.execute("BEGIN")
            run_ids = conn.execute(
                "SELECT r.id FROM agent_runs r JOIN threads t ON t.id = r.id ORDER BY t.updated_at DESC"
            ).fetchall()
            runs = []
            for row in run_ids:
                run = run_snapshot(conn, row["id"], details=False)
                if status == "all" or run["status"] == status:
                    runs.append(run)
                if len(runs) >= limit:
                    break
            used = conn.execute(
                f"""SELECT count(*) FROM agents WHERE {ACTIVE_SQL}
                AND run_id IN (SELECT id FROM agent_runs WHERE execution_mode = 'subagent')"""
            ).fetchone()[0]
            return {"runs": runs, "capacity": MAX_CONCURRENT_SUBAGENTS, "active_subagents": used}

    def pending(self, data):
        run_id = require_text(data, "run_id", 100, optional=True)
        channel = require_text(data, "channel", 100, optional=True)
        with closing(self.connect()) as conn:
            conn.execute("BEGIN")
            rows = conn.execute(
                f"""SELECT DISTINCT a.run_id FROM agents a JOIN threads t ON t.id = a.run_id
                WHERE a.{ACTIVE_SQL} AND (? = '' OR a.run_id = ?) AND (? = '' OR t.channel = ?)
                ORDER BY t.updated_at DESC LIMIT 10""",
                (run_id, run_id, channel, channel),
            ).fetchall()
            if run_id and run_header(conn, run_id) and not rows:
                rows = [{"run_id": run_id}]
            runs = [run_snapshot(conn, row["run_id"], include_prompts=True, details=False) for row in rows]
            ids = [a["id"] for run in runs for a in run["agents"] if a["status"] not in TERMINAL]
            return {"runs": runs, "pending_control": self.pending_control(conn, ids)}

    def control(self, conn, data, *, created_by="gemini"):
        run_id = require_text(data, "run_id", 100, optional=True)
        agent_id = require_text(data, "agent_id", 100, optional=True)
        action = data.get("action")
        if action not in ("steer", "answer", "cancel"):
            raise RuntimeErrorDetail(tr("action은 steer, answer, cancel 중 하나여야 합니다.", "action must be steer, answer, or cancel."))
        message = require_text(data, "message", 16000, optional=action == "cancel", verbatim=True)
        artifact_ids = string_list(data.get("artifact_ids", []), "artifact_ids")
        if agent_id:
            row = conn.execute("SELECT run_id FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if not row or (run_id and run_id != row["run_id"]):
                raise RuntimeErrorDetail(tr("지정한 agent_id가 이 배치에 속하지 않습니다.", "The specified agent_id does not belong to the run."))
            run_id = row["run_id"]
        run = run_header(conn, run_id)
        if run is None:
            raise RuntimeErrorDetail(tr("해당 배치를 찾을 수 없습니다.", "Run not found."))
        rows = conn.execute(
            f"SELECT id, config FROM agents WHERE run_id = ? AND {ACTIVE_SQL} AND (? = '' OR id = ?) ORDER BY slot_index",
            (run_id, agent_id, agent_id),
        ).fetchall()
        if not rows:
            raise RuntimeErrorDetail(tr("대상 하위 에이전트가 종료되었습니다.", "The target subagent has finished."))
        force = bool(data.get("force", False))
        now = time.time()
        controls = []
        for row in rows:
            control_id = new_id("ctl")
            conn.execute(
                "INSERT INTO agent_controls VALUES (?, ?, ?, ?, ?, ?, ?)",
                (control_id, row["id"], action, message, as_json(artifact_ids), now, now if (action == "cancel" and force) else None),
            )
            self.link_artifacts(conn, row["id"], artifact_ids)
            if action == "cancel" and force:
                conn.execute(
                    "UPDATE agents SET status = 'cancelled', completed_at = ?, summary = ?, pending_question = NULL WHERE id = ?",
                    (now, message or tr("강제 종료했습니다", "Force-cancelled"), row["id"]),
                )
                record_event(conn, run_id, row["id"], "complete", {"summary": message or tr("강제 종료하고 슬롯을 해제했습니다", "Force-cancelled and released the slot"), "status": "cancelled"}, now)
            controls.append({"id": control_id, "agent_id": row["id"], "role": json.loads(row["config"])["role"]})
        if action == "cancel" and force:
            update_thread(conn, run_id, now)
        summary_text = tr("강제 종료", "Force cancellation") if (action == "cancel" and force) else {"steer": tr("추가 지시", "Steering instruction"), "answer": tr("질문에 대한 답변", "Answer to question"), "cancel": tr("작업 취소", "Cancellation")}[action]
        record_event(conn, run_id, agent_id or None, "control", {
            "action": action, "summary": summary_text,
            "content": message, "artifact_ids": artifact_ids,
            "created_by": created_by,
        }, now)
        return run, controls
