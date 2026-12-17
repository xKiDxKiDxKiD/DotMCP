# Connect and verify

[한국어](setup.md) · [Workflow](../STUDIO.md)

Use Python 3.12 and run `uv sync` in this checkout. Korean is the default. Before starting the server, set `$env:DOTMCP_LANG='en'` in PowerShell or `export DOTMCP_LANG=en` in Bash. The chat page has a separate language control. User messages stay intact.

Keep existing private receiver profiles and separate databases. Never start a second receiver against a live installation. The standard launcher `uv run dot.py` expects Tailscale Funnel. The alternative `uv run --extra ngrok dot.py ngrok` uses ngrok. Both involve external exposure. Do not substitute either for an approved private connection. Keep port 18787, credentials and the local ledger in `.data` private.

## Dot event handling

1. Use a separate plugin and credentials per host. Rescan the plugin after tool changes. Ordinary requests require `get_pending_tasks`, `dot_status_update` and `dot_reply`.
2. Inspect the existing `task.dispatched` subscription and handler in the receiving conversation. Only subscribe with approval if none exists. A rule for one proof ID may not cover later messages.
3. For an ordinary event, filter by the permitted channel and its `thread_id`. Match `latest_message_id` to the event's `message_id`. Check prior progress and results before acting once. Report progress and reply on the same thread. Use `get_pending_runs` for batches and controls.
4. One active subscription and HTTP 200 establish transport only. Verify progress and output without manual chat intervention. If uncertain, inspect the original ID without resending.

## Local controller

With the standard local server active, run `codex mcp add dot -- uv run --directory "/path/to/DotMCP" dot.py stdio`. Use `uv run dot_mcp_cli.py threads` or `uv run dot_mcp_cli.py --help`. The local panel is at `http://127.0.0.1:18787/chat`. These commands do not select a separate private database automatically.

The [read-only receipt plugin](../plugins/dot-receipts) reads one database configured by the host via `DOT_RECEIPT_DB`. No tool accepts a path. Check available models, permissions and costs with your account.
