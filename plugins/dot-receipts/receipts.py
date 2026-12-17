"""Read-only DotMCP receipt inspector. No task content or callbacks leave the host."""
import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from contextlib import closing

TOOL = {
    "name": "dot_receipts",
    "description": "Dot 작업의 처리 근거 확인 / Inspect queue, progress and reply evidence without sending messages.",
    "inputSchema": {"type": "object", "properties": {
        "thread_id": {"type": "string", "pattern": "^(t_|run_)[a-zA-Z0-9_]{1,60}$"},
        "lang": {"type": "string", "enum": ["ko", "en"]}},
        "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
}
LABELS = {
    "ko": ["수신 미확인", "진행 회신", "답변 도착", "실행 대기", "입력 필요", "실행 중", "완료 보고", "실패 보고", "미확인"],
    "en": ["Receipt unknown", "Progress reported", "Reply received", "Queued", "Input needed", "Running", "Completion reported", "Failure reported", "Unknown"]
}

def inspect(args):
    if not isinstance(args, dict) or set(args) - {"thread_id","lang"}:
        raise ValueError
    tid = args.get("thread_id")
    lang = args.get("lang", "ko")
    if lang not in LABELS or ("thread_id" in args and not re.fullmatch(TOOL["inputSchema"]["properties"]["thread_id"]["pattern"], tid)):
        raise ValueError
    path = Path(os.environ.get("DOT_RECEIPT_DB", ""))
    if not path.is_absolute() or not path.is_file():
        return {"state":"UNCONFIGURED","items":[]}
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        subs = db.execute("SELECT COUNT(*) FROM subscriptions WHERE event_name='task.dispatched' AND expires_at>strftime('%s','now')").fetchone()[0]
        items=[]
        for key, status, progress, at in db.execute("""SELECT id,status,length(trim(progress_note))>0,updated_at
              FROM threads WHERE (? IS NULL OR id=?) ORDER BY updated_at DESC,id LIMIT 50""",(tid,tid)):
            if not re.fullmatch(r"(?:t_\d{4}_\d{6}_[0-9a-f]{6}|run_[0-9a-f]{18})",key):
                continue
            agents = [r[0] for r in db.execute("SELECT status FROM agents WHERE run_id=?",(key,))]
            if agents:
                phase = next((n for s,n in (("needs_input",4),("failed",7),("running",5),("queued",3)) if s in agents),6 if set(agents)=={"completed"} else 8)
            else:
                reply = db.execute("SELECT sender='dot' FROM messages WHERE thread_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",(key,)).fetchone()
                phase = 2 if status=="replied" and reply and reply[0] else 1 if progress else 0
            items.append({"id":key,"phase":LABELS[lang][phase],"updated":datetime.datetime.fromtimestamp(at,datetime.timezone.utc).isoformat()})
        return {"state":"OK","active_subscriptions":subs,"items":items}

def rpc(msg):
    method=msg.get("method")
    args=msg.get("params") or {}
    out={"jsonrpc":"2.0","id":msg.get("id")}
    if "id" not in msg:return None
    if method=="initialize":
        v=args.get("protocolVersion")
        out["result"]={"protocolVersion":v if v in ("2024-11-05","2025-03-26","2025-06-18","2025-11-25") else "2025-11-25",
                       "capabilities":{"tools":{}},"serverInfo":{"name":"dot-receipts","version":"0.1.0"}}
    elif method=="ping":out["result"]={}
    elif method=="tools/list":out["result"]={"tools":[TOOL]}
    elif method=="tools/call" and args.get("name")==TOOL["name"]:
        try:
            data=inspect(args.get("arguments",{}))
            out["result"]={"content":[{"type":"text","text":json.dumps(data,ensure_ascii=False)}],"isError":data["state"]!="OK"}
        except (OSError,ValueError,TypeError,sqlite3.Error,OverflowError):
            out["error"]={"code":-32602,"message":"입력 또는 원장 확인 / Check input or ledger"}
    else:out["error"]={"code":-32601,"message":"Method unavailable"}
    return out

if __name__=="__main__":
    for raw in sys.stdin.buffer:
        try: result=rpc(json.loads(raw))
        except (ValueError,TypeError,AttributeError):
            result={"jsonrpc":"2.0","id":None,"error":{"code":-32600,"message":"Invalid request"}}
        if result is not None:print(json.dumps(result),flush=True)
