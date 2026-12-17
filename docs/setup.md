# 연결과 검증

[English](setup.en.md) · [작업 절차](../STUDIO.md)

## 기본 설정

Python 3.12와 uv를 준비하고 프로젝트 폴더에서 `uv sync`를 실행합니다. 한국어가 기본입니다. 영어로 실행하려면 서버 시작 전에 PowerShell에서 `$env:DOTMCP_LANG='en'`, Bash에서 `export DOTMCP_LANG=en`을 지정합니다. 웹 채팅의 언어는 화면에서 바꿉니다. 사용자 메시지는 번역하지 않습니다.

기존 사설 수신기를 사용 중이면 그 프로필과 계정별 저장소를 유지합니다. 별도 수신기를 동시에 열지 마세요. 표준 실행기 `uv run dot.py`는 Tailscale Funnel을, `uv run --extra ngrok dot.py ngrok`는 ngrok을 전제로 합니다. 둘 다 외부 노출 범위를 확인한 환경에서만 사용합니다. 사설 터널이 필요한 경우 공개 방식으로 대체하지 마세요. 기본 로컬 관리 포트 18787과 `.data`의 인증 정보 및 원장을 외부에 공유하지 마세요.

## Dot 수신 규칙

1. 호스트마다 별도 플러그인과 자격 증명을 사용합니다. 도구를 변경하면 연결된 앱에서 다시 검색합니다. 일반 작업에는 `get_pending_tasks`, `dot_status_update`, `dot_reply`가 모두 필요합니다.
2. 해당 수신방의 기존 `task.dispatched` 구독과 처리 규칙을 확인합니다. 없을 때만 승인 후 등록합니다. 특정 시험 ID만 허용한 규칙은 일반 작업을 처리하지 못할 수 있습니다.
3. 일반 이벤트가 오면 허용된 채널과 이벤트의 `thread_id`에 맞는 대기 작업을 읽습니다. `latest_message_id`와 이벤트의 `message_id`가 일치할 때만 처리합니다. 기존 진행 메모와 결과를 확인한 뒤 한 번만 작업하고 같은 스레드에 답합니다. 배치와 제어는 `get_pending_runs`로 조회합니다.
4. 활성 구독 1개와 HTTP 200만으로 자동 실행을 판단하지 마세요. 별도 채팅 개입 없이 실제 진행 회신과 결과가 도착해야 합니다. 불확실하면 기존 ID만 조회하고 재발주하지 않습니다.

## 로컬 도구

표준 서버를 실행 중인 장비에서 `codex mcp add dot -- uv run --directory "/path/to/DotMCP" dot.py stdio`로 로컬 총괄을 연결합니다. 상태는 `uv run dot_mcp_cli.py threads`, 도움말은 `uv run dot_mcp_cli.py --help`로 봅니다. 기본 패널은 로컬 전용 `http://127.0.0.1:18787/chat`입니다. 이 명령들은 별도 사설 수신기의 DB를 자동 선택하지 않습니다.

[읽기 전용 플러그인](../plugins/dot-receipts)은 `DOT_RECEIPT_DB`에 지정한 한 장비의 원장만 읽습니다. 도구 인수로 경로를 받지 않습니다. 실행 모델·권한·비용은 계정에서 실제로 지원되는 범위를 확인하세요.
