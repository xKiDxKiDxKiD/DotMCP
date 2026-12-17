# DotMCP Studio

[English](README.en.md) · [설정](docs/setup.md) · [작업과 파일](STUDIO.md)

Windows와 Linux에서 시각 작업을 하나씩 끝냅니다. Dot에 검토를 맡기고, 결과 파일의 지문과 판본을 확인한 뒤 다음 작업으로 넘어갑니다.

- **요청** — 일반 대화는 `send_to_dot`, 역할과 실행 조건을 지정할 때는 `spawn_subagents`를 씁니다.
- **확인** — 웹훅 수락, 진행 회신, 최종 답변, 파일 검증을 따로 기록합니다.
- **파일** — 작업별로 조각을 전송하고, 빠진 조각만 이어받습니다. 최종 승인 전 원본은 유지합니다.

[로컬 상태 플러그인](plugins/dot-receipts) · [원본 DotMCP](https://github.com/gulagala001/DotMCP) · [MIT](LICENSE)
