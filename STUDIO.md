# DotMCP Studio · v0.2.0-studio.1

## Internal answers · 내부 답변

Use the orchestrator endpoint. Call `internal_answer` with `action=status`, `run_id` and `agent_id`. Match the blocking question in the run timeline. Submit `action=answer` once with the same IDs, `question_seq` and `message`.

The bridge saves a native control and attempts one signed `task.dispatched` webhook to the single matching subscription. A repeated answer returns the existing control ID. If delivery is uncertain, check status only. The worker reads `get_pending_runs` and includes handled IDs in `ack_control_ids` on its next report. A webhook response alone cannot confirm processing or wake a paused worker.

총괄이 질문 번호를 확인한 뒤 내부 수신함에 한 번 답합니다. Dot이 처리한 ID를 돌려줄 때까지 확인 대기입니다. 개인 대화에 알림을 보내지 않습니다.

## Visual delivery · 시각 작업

1. Choose one cut or revision with the user. Use a direct run and one worker. Keep other candidates on hold.
2. Once the output is known, call `studio_file` with `action=plan`, both IDs, `revision`, byte `size`, lowercase `sha256` and distinct `checks` such as framing, captions and device playback.
3. Read `status`. Submit only missing indices via `put` with zero-based `index`, base64 `data` and hex `part_sha256`. Use the reported block size except for the last block.
4. The controller calls `verify`, then `get` for each index. Reassemble in order and independently hash the received bytes. Inspect the actual file and record device checks separately.
5. After worker completion and user sign-off, call `approve` with the received `sha256` and an `evidence` object keyed by every check. Review notes are human attestations. The server cannot observe a physical display. Use `abandon` to close an unfinished review without deleting bytes.

선택한 판본 하나만 전송합니다. 중단되면 빠진 조각부터 이어받습니다. 회수한 파일의 지문과 실제 화면을 확인하고, 항목별 검수 근거와 사용자 승인을 받은 뒤 완료합니다.

## Limits · 범위

One open Studio review per database and one file per run. Other upstream runs are independent. Blocks are 256 KiB and the maximum file size is 2 GiB. Check free space for SQLite, its write log and the returned file. Blocks remain in the local database. Keep each trusted workspace isolated. Run and agent IDs identify work within an existing trusted endpoint. Do not share it across unrelated tenants.

The extensions are registered on fork startup. Existing installations stay unchanged. Use a separate database for trials and keep the previous installation for rollback.

Offline checks use a mock webhook and synthetic bytes. Run `python -m unittest test_control test_flow test_windows test_studio` with the upstream dependencies on Python 3.12.

## Local controller · 로컬 명령

On the trusted controller host, run `python studio_control.py --database DB --client CLIENT RUN AGENT` to inspect the current question and acknowledgement. Supply the existing receiver database, expected subscription client, run ID and agent ID. Status opens SQLite read-only.

For a pending question with an approved answer, add `--answer QUESTION_SEQ` and provide the answer on standard input as UTF-8. The controller rechecks the subscription and uses the same control path. If delivery fails, read status and inspect the pending control. Never repeat a submission to wake a worker.

기존 수신기의 원장과 구독을 확인한 뒤 승인된 답만 내부 경로로 보냅니다. 작업자 쪽에 총괄 권한을 추가할 필요가 없습니다.

## Native Linux · 네이티브 Linux

Select `local_linux` for an authorized native Linux host. The alias `local_ubuntu` maps to the same target. WSL and cloud workers remain separate. Selecting a target does not grant device access.

In a fresh, private checkout with Python 3.12 and the project dependencies, run
`python linux_proof.py --dispatch HEX` with a random 64-character lowercase hexadecimal challenge.
The in-process worker reads one attached challenge, hashes its bytes and returns a linked JSON file.
It accepts no shell commands or filesystem paths. Run `python linux_proof.py` to inspect the saved receipt.
Existing proof directories block replay. Keep the directory private.

Linux 실행과 파일 회수는 별도 원장에 기록합니다. 내장 시험은 모델을 호출하지 않으며 Dot 계정의 구독이나 원격 수신을 검증하지 않습니다.
