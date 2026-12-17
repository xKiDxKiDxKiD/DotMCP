# Dot Receipts

Local MCP over stdio. Set `DOT_RECEIPT_DB` to the absolute path of one local DotMCP SQLite database in the host environment. The server opens it read-only. It accepts a thread ID and language, never a database path. It returns only opaque IDs, status, subscription count and timestamps. This tool never dispatches or acknowledges tasks.

로컬 환경 변수 `DOT_RECEIPT_DB`에 한 장비의 원장 절대 경로를 지정합니다. `dot_receipts`에 `lang`을 `ko` 또는 `en`으로 지정하고 필요하면 `thread_id`로 필터링합니다. 결과는 최근 50건으로 제한합니다. 구독 수와 처리 근거만 조회하며 작업 원문과 인증 정보는 반환하지 않습니다.
