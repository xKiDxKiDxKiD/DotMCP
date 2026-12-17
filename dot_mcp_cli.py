#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import subprocess
import sys
import time
from pathlib import Path

import httpx

from i18n import tr

ROOT_DIR = Path(__file__).resolve().parent
SECRETS_PATH = ROOT_DIR / ".data" / "client"


def load_cfg() -> dict:
    if not SECRETS_PATH.exists():
        raise SystemExit(tr(f"{SECRETS_PATH} 파일이 없습니다", f"Missing {SECRETS_PATH}"))
    return {"ag_api_key": SECRETS_PATH.read_text().strip()}


def make_client(cfg: dict) -> httpx.Client:
    headers = {"Authorization": f"Bearer {cfg['ag_api_key']}"}
    return httpx.Client(base_url="http://127.0.0.1:18787", headers=headers, timeout=30, trust_env=False)


def call_orchestrator(client: httpx.Client, tool: str, arguments: dict) -> dict:
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    resp = client.post("/mcp/orchestrator", json=req, timeout=65.0)
    resp.raise_for_status()
    payload = resp.json()
    if "error" in payload:
        raise RuntimeError(json.dumps(payload["error"], ensure_ascii=False))
    res = payload["result"]
    txt = res["content"][0]["text"]
    try:
        parsed = json.loads(txt)
    except ValueError:
        parsed = {"raw": txt}
    if res.get("isError"):
        raise RuntimeError(json.dumps(parsed, ensure_ascii=False))
    return parsed


def notify_macos(title: str, subtitle: str, msg: str) -> None:
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:180]

    script = f'display notification "{esc(msg)}" with title "{esc(title)}" subtitle "{esc(subtitle)}" sound name "Glass"'
    try:
        subprocess.run(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, check=False)
    except Exception:
        pass


def print_run_full(run: dict) -> None:
    print(f"# {run.get('title') or run.get('run_id')} ({run['run_id']}) [{run['status']}]\n", flush=True)
    for ag in run.get("agents", []):
        model = ag.get("actual_model") or ag.get("requested_model")
        effort = ag.get("actual_effort") or ag.get("requested_effort")
        env = ag.get("actual_environment") or ag.get("requested_env")
        warn = (ag.get("spec_check") or {}).get("warning") or ""
        print(f"## [{ag['slot_index']}] {ag['role']} ({ag['id']}) [{ag['status']}] — {model} · {effort} · {env}", flush=True)
        if warn:
            print(tr(f"   ⚠ 구성 확인: {warn}", f"   ⚠ Configuration check: {warn}"), flush=True)
        if ag.get("pending_question"):
            pq = ag["pending_question"]
            print(tr(
                f"   ❓ 답변 대기: {pq.get('question')} (선택지={pq.get('options')})",
                f"   ❓ Awaiting an answer: {pq.get('question')} (options={pq.get('options')})",
            ), flush=True)
        if ag.get("artifact_ids"):
            print(tr(f"   📎 결과 파일: {', '.join(ag['artifact_ids'])}", f"   📎 Output files: {', '.join(ag['artifact_ids'])}"), flush=True)
        if ag.get("full_output") is not None:
            print("", flush=True)
            print(ag["full_output"], flush=True)
        print("", flush=True)


def cmd_send(args: argparse.Namespace) -> None:
    cfg = load_cfg()
    body = Path(args.body_file).expanduser().read_text(encoding="utf-8") if args.body_file else (args.body or "")
    if not body.strip():
        raise SystemExit(tr("--body 또는 --body-file을 지정하세요", "Provide --body or --body-file"))
    payload = {"subject": args.subject or "", "body": body, "thread_id": args.thread_id or "", "channel": args.channel}
    with make_client(cfg) as c:
        r = c.post("/api/ag/send", json=payload)
        r.raise_for_status()
        res = r.json()
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_wait(args: argparse.Namespace) -> None:
    cfg = load_cfg()
    tid = args.thread_id.strip()
    deadline = time.time() + float(args.timeout)
    seen_seq = 0
    with make_client(cfg) as c:
        while True:
            r = c.get(f"/api/ag/thread/{tid}")
            r.raise_for_status()
            t = r.json()
            run = t.get("run")
            if run:
                for ev in run.get("timeline", []):
                    if ev["seq"] > seen_seq:
                        seen_seq = ev["seq"]
                        print(f"[seq={ev['seq']} {ev['kind']} {ev.get('agent_id') or 'run'}] {ev.get('summary','')}", flush=True)
                if run.get("status") == "needs_input" and not args.wait_all:
                    print(tr(f"=== 답변 필요 run={tid} ===", f"=== NEEDS INPUT run={tid} ==="), flush=True)
                    print_run_full(run)
                    sys.exit(3)
                if run.get("active_count", 0) == 0:
                    if args.notify:
                        notify_macos("gemini2dot · MCP", tr(f"하위 에이전트 {len(run.get('agents', []))}개 완료", f"All {len(run.get('agents', []))} subagents finished"), t["subject"])
                    print_run_full(run)
                    sys.exit(0)
            elif t.get("status") == "replied":
                dot_msgs = [m for m in t.get("messages", []) if m.get("sender") == "dot"]
                latest = dot_msgs[-1] if dot_msgs else {}
                if args.notify:
                    completion = tr("완료", "Complete")
                    notify_macos("gemini2dot · MCP", tr(f"Dot 답변 도착 ({latest.get('latency_str') or completion})", f"Dot replied ({latest.get('latency_str') or completion})"), f"{t['subject']} — {latest.get('body','')[:120]}")
                model = latest.get("models_used") or "-"
                latency = latest.get("latency_str") or "-"
                print(tr(
                    f"=== DOT 답변 thread={tid} 모델={model} 지연={latency} ===",
                    f"=== DOT REPLY thread={tid} models={model} latency={latency} ===",
                ), flush=True)
                print(latest.get("body", ""), flush=True)
                sys.exit(0)
            if time.time() >= deadline:
                print(tr(f"{tid} 대기 시간 초과({args.timeout}초)", f"TIMEOUT waiting on {tid} ({args.timeout}s)"), flush=True)
                sys.exit(2)
            time.sleep(max(2.0, float(args.poll)))


def cmd_threads(_args: argparse.Namespace) -> None:
    cfg = load_cfg()
    with make_client(cfg) as c:
        r = c.get("/api/ag/threads")
        r.raise_for_status()
        d = r.json()
    print(f"Dot MCP ({d['domain']}) | active_subscriptions={d['active_subscriptions']} | threads={d['thread_count']}")
    for t in d.get("threads", [])[:20]:
        run = t.get("run")
        tag = f"run:{run['status']}({len(run['agents'])})" if run else t["status"]
        print(f"  [{tag:16s}] {t['id']} | {t['updated_short']} | {t['subject']}")


def cmd_show(args: argparse.Namespace) -> None:
    cfg = load_cfg()
    with make_client(cfg) as c:
        r = c.get(f"/api/ag/thread/{args.thread_id.strip()}")
        r.raise_for_status()
        t = r.json()
    if t.get("run"):
        print_run_full(t["run"])
        if len(t.get("messages", [])) > 1:
            print(tr("=== 후속 대화 ===\n", "=== Follow-up conversation ===\n"))
            for idx, m in enumerate(t["messages"][1:], 2):
                who = {"gemini": "Gemini → Dot", "user": tr("나 → Dot", "You → Dot")}.get(m["sender"], "Dot → Gemini")
                print(f"## #{idx} [{m['time_str']}] {who}\n{m['body']}\n")
        return
    print(f"# {t['subject']} ({t['id']}) [{t['status']}]\n")
    for idx, m in enumerate(t.get("messages", []), 1):
        who = {"gemini": "Gemini → Dot", "user": tr("나 → Dot", "You → Dot")}.get(m["sender"], "Dot → Gemini")
        print(f"## #{idx} [{m['time_str']}] {who} {m.get('latency_str','')}\n")
        print(m["body"])
        print()


def cmd_upload(args: argparse.Namespace) -> None:
    p = Path(args.file).expanduser()
    if not p.is_file():
        raise SystemExit(tr(f"파일을 찾을 수 없습니다: {p}", f"File not found: {p}"))
    raw = p.read_bytes()
    mime = args.mime or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    try:
        text = raw.decode("utf-8")
        encoding, content = "utf-8", text
    except UnicodeDecodeError:
        encoding, content = "base64", base64.b64encode(raw).decode("ascii")
    payload = {"action": "write", "name": args.name or p.name, "encoding": encoding, "mime_type": mime, "content": content}
    if args.run_id:
        payload["run_id"] = args.run_id
    with make_client(load_cfg()) as client:
        res = call_orchestrator(client, "workspace_artifact", payload)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_mcp(args: argparse.Namespace) -> None:
    if args.args_file and args.json:
        raise SystemExit(tr("--args-file 또는 --json 중 하나를 지정하세요", "Provide one of --args-file or --json"))
    source = Path(args.args_file).expanduser().read_text(encoding="utf-8") if args.args_file else args.json
    with make_client(load_cfg()) as client:
        try:
            res = call_orchestrator(client, args.tool, json.loads(source) if source else {})
        except RuntimeError as exc:
            print(str(exc))
            raise SystemExit(1)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def main() -> None:
    p = argparse.ArgumentParser(description=tr(
        "Dot MCP 2.0 네이티브 하위 에이전트 런타임용 로컬 AGY CLI",
        "Local AGY CLI for Dot MCP 2.0 Native Subagent Runtime",
    ))
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("send", help=tr(
        "MCP Events 웹훅으로 Dot에 대화 메시지 전송",
        "Send legacy message to Dot via MCP Events webhook",
    ))
    ps.add_argument("--subject", default="")
    ps.add_argument("--body", default=None)
    ps.add_argument("--body-file", default=None)
    ps.add_argument("--thread-id", default="")
    ps.add_argument("--channel", default="default")
    ps.set_defaults(func=cmd_send)

    pw = sub.add_parser("wait", help=tr("배치 또는 대화 완료 대기", "Wait for structured run or legacy thread completion"))
    pw.add_argument("thread_id")
    pw.add_argument("--timeout", type=int, default=900)
    pw.add_argument("--poll", type=float, default=3.0)
    pw.add_argument("--notify", action="store_true")
    pw.add_argument("--wait-all", action="store_true", help=tr(
        "needs_input 상태에서도 대기 계속", "Do not exit early on needs_input",
    ))
    pw.set_defaults(func=cmd_wait)

    pt = sub.add_parser("threads", help=tr(
        "Dot MCP 배치, 대화, 웹훅 상태 목록", "List Dot MCP runs/threads and webhook status",
    ))
    pt.set_defaults(func=cmd_threads)

    psh = sub.add_parser("show", help=tr(
        "배치 또는 대화 메시지 전체 보기", "Show full structured run or thread messages",
    ))
    psh.add_argument("thread_id")
    psh.set_defaults(func=cmd_show)

    pu = sub.add_parser("upload", help=tr(
        "로컬 파일을 공유 workspace_artifact에 업로드", "Upload a local file to shared workspace_artifact store",
    ))
    pu.add_argument("file")
    pu.add_argument("--name", default="")
    pu.add_argument("--run-id", default="")
    pu.add_argument("--mime", default="")
    pu.set_defaults(func=cmd_upload)

    pm = sub.add_parser("mcp", help=tr(
        "/mcp/orchestrator에서 하위 에이전트 도구 호출", "Call a structured subagent tool on /mcp/orchestrator",
    ))
    pm.add_argument("tool", choices=["spawn_subagents", "wait_subagents", "steer_subagent", "workspace_artifact", "list_subagents"])
    pm.add_argument("--json", help=tr("도구 인수가 담긴 JSON 객체", "Tool arguments as a JSON object"))
    pm.add_argument("--args-file", help=tr(
        "도구 인수가 담긴 JSON 파일 경로", "Path to the JSON object containing tool arguments",
    ))
    pm.set_defaults(func=cmd_mcp)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
