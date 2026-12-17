#!/usr/bin/env python3
"""Single source of truth for Orchestrator ↔ ChatGPT Dot native subagent specs,
dual-role MCP tool schemas, validation/linting, and natural-language dispatch formatters.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from i18n import tr

# ---------------- Canonical Models, Efforts & Environments ----------------

ASTRA = "GPT-6.3 Astra"
LEGACY_ASTRA = "GPT-6.2 Astra"

LEGACY_SOL = "GPT-6.2 Sol"
SOL_ALIASES = ("sol", "gpt-6.2 sol", "gpt-6.2-sol", "6.2 sol", "6.2-sol")
LEGACY_SOL_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
RECOMMENDED_EFFORTS = ("medium", "high", "xhigh")
EFFORT_GUIDE = tr(
    "기본값인 medium으로 대부분의 작업을 처리할 수 있습니다. 여러 모듈이 얽힌 복잡한 작업에는 high, 특히 어려운 문제에는 xhigh를 사용하세요.",
    "The default medium is sufficient for most tasks. Use high for complex cross-module tasks and xhigh for"
    " especially difficult problems.",
)
ASTRA_GUIDE = (
    tr(
        "엔지니어링, 근본 원인 분석, 여러 파일의 리팩터링, 알고리즘과 수학, 웹 및 프런트엔드 UI, 3D/SVG와 정적 시각 디자인, 독립 검토에 강한 범용 실행·창작 모델입니다."
        " 여러 장면의 영상이나 복잡한 모션 작업은 스토리보드의 호흡과 전환을 미리 정하세요.",
        "A general-purpose execution and creative model for engineering, root-cause analysis, cross-file "
        "refactoring, algorithms and math, web and frontend UI, 3D/SVG and static visual design, and "
        "independent review. Set storyboard pacing and transitions in advance for multi-shot video or "
        "complex motion.",
    )
)
PERSISTENT_GUIDE = tr(
    "지속적인 탐색이나 장기 실험에는 Astra의 persistent를 선택하고 명확한 종료 조건을 지정하세요.",
    "For sustained exploration or long experiments, choose Astra's persistent effort and specify a clear stopping condition.",
)

MODEL_SPECS: Dict[str, Dict[str, Any]] = {
    ASTRA: {
        "slug": "gpt-6.3-astra",
        "aliases": ("astra", "gpt-6.3 astra", "gpt-6.3-astra", "6.3 astra", "6.3-astra"),
        "efforts": ("low", "medium", "high", "xhigh", "max", "ultra", "persistent"),
        "recommended_efforts": RECOMMENDED_EFFORTS,
        "context": tr("표준 272K / 최대 872K", "272K standard / 872K maximum"),
        "strengths": " ".join((ASTRA_GUIDE, EFFORT_GUIDE, PERSISTENT_GUIDE)),
    },
    "GPT-6.1 Terra": {
        "aliases": ("terra", "gpt-6.1 terra", "gpt-6.1-terra", "6.1 terra", "6.1-terra"),
        "efforts": ("low", "medium", "high", "xhigh", "max"),
        "recommended_efforts": RECOMMENDED_EFFORTS,
        "context": tr("표준", "standard"),
        "strengths": tr(
            "여러 관점에서 독립적으로 교차 검증하거나 대안을 비교하기에 적합합니다(ultra 미지원).",
            "Useful for independent cross-checks from multiple perspectives and comparing alternatives (ultra unavailable).",
        ),
    },
}

ALL_MODELS = tuple(MODEL_SPECS.keys())
ALL_EFFORTS = tuple(dict.fromkeys(e for spec in MODEL_SPECS.values() for e in spec["efforts"]))
MAX_CONCURRENT_SUBAGENTS = 6

ENVIRONMENT_SPECS: Dict[str, Dict[str, str]] = {
    "cloud_computer": {
        "label": tr("클라우드 컴퓨터", "Cloud computer"),
        "desc": (
            tr(
                "기본 실행 환경은 Dot 전용 임시 Debian 13 x86_64 클라우드 컴퓨터입니다(9코어, 메모리 약 9.7 GiB, 디스크 약 18 GiB, GPU "
                "없음). Python, Node/npm, Git, rg, GCC, make, FFmpeg, Chromium이 설치되어 있습니다. 터미널의 인터넷 접속은 제한되며 "
                "로컬 Mac이나 Windows와 자동 동기화되지 않습니다. 큰 파일은 workspace_artifact로 전달하세요.",
                "The default environment is Dot's dedicated ephemeral Debian 13 x86_64 cloud computer (9 "
                "cores, about 9.7 GiB RAM, about 18 GiB disk, no GPU). Python, Node/npm, Git, rg, GCC, "
                "make, FFmpeg, and Chromium come installed. Terminal internet access is limited and files "
                "do not automatically sync with local Mac or Windows. Use workspace_artifact for large "
                "files.",
            )
        ),
        "dot_phrase": tr("전용 클라우드 컴퓨터(Debian 13)", "Dedicated cloud computer (Debian 13)"),
    },
    "local_mac": {
        "label": tr("로컬 Mac", "Local Mac"),
        "desc": (
            tr(
                "온라인 상태의 승인된 로컬 Mac에서 지정한 디렉터리를 읽고 쓰거나 터미널과 테스트를 실행합니다. 병렬 작업에는 별도의 workdir을 지정하고 파일 변경 없는 "
                "검토에는 read_only를 설정하세요. 로그인, 시스템 권한 요청, 메일 발송 및 결제는 사용자 확인이 필요합니다.",
                "Use the authorized, online local Mac to read and write specified directories and run "
                "terminal commands and tests. Assign separate workdir values to parallel tasks and set "
                "read_only for reviews. Sign-ins, system permission prompts, sending email, and payments "
                "require human confirmation.",
            )
        ),
        "dot_phrase": tr("승인된 로컬 Mac", "Authorized local Mac"),
    },
    "local_linux": {
        "label": tr("네이티브 Linux", "Native Linux"),
        "desc": tr(
            "승인된 Linux 호스트만 사용하세요. WSL이나 클라우드 컴퓨터로 대체하지 마세요.",
            "Use the authorized Linux host only. Do not substitute WSL or a cloud machine.",
        ),
        "dot_phrase": tr(
            "네이티브 Linux(local_linux). 호스트를 사용할 수 없으면 중단하고 문의하세요.",
            "Native Linux (local_linux). Stop and ask if the host is unavailable.",
        ),
    },
    "local_windows": {
        "label": tr("로컬 Windows", "Local Windows"),
        "desc": tr(
            "온라인 상태의 승인된 로컬 Windows를 사용합니다. workdir과 read_only를 지정할 수 있습니다. 접속할 수 없으면 보고하고 Mac이나 클라우드 컴퓨터로 대체하지 마세요.",
            "Use the authorized, online local Windows machine with optional workdir and read_only. Report "
            "unavailable access and do not substitute a Mac or cloud computer.",
        ),
        "dot_phrase": tr("승인된 로컬 Windows(local_windows)", "Authorized local Windows (local_windows)"),
    },
    "web_browser": {
        "label": tr("웹 검색", "Web browsing"),
        "desc": tr(
            "클라우드 브라우저에서 최신 문서를 찾고 공개 웹 자료를 확인합니다. 로그인이 필요한 페이지는 사용자에게 넘길 수 있습니다.",
            "Use the cloud browser to find current documentation and verify public web sources. Hand over pages requiring sign-in to the user.",
        ),
        "dot_phrase": tr("클라우드 웹 브라우저", "Cloud web browser"),
    },
    "computer_and_web": {
        "label": tr("클라우드 컴퓨터와 웹", "Cloud computer and web"),
        "desc": tr(
            "클라우드 브라우저로 자료를 찾고 Debian 클라우드 컴퓨터에서 스크립트와 코드를 검증합니다.",
            "Research with the cloud browser and verify scripts or code on the Debian cloud computer.",
        ),
        "dot_phrase": tr("클라우드 브라우저와 전용 클라우드 컴퓨터", "Cloud browser and dedicated cloud computer"),
    },
    "reasoning": {
        "label": tr("추론", "Reasoning"),
        "desc": tr(
            "컴퓨터나 인터넷 없이 심층 추론, 아키텍처 검토, 수학적 유도 또는 대안 비교를 수행합니다.",
            "Use deep reasoning, architecture review, mathematical derivation, or option comparison without a computer or internet access.",
        ),
        "dot_phrase": tr("추론과 분석(컴퓨터나 인터넷 사용 없음)", "Reasoning and analysis without a computer or internet access"),
    },
    "auto": {
        "label": tr("자동", "Automatic"),
        "desc": tr("실행자가 작업에 맞는 실행 환경을 선택합니다.", "The executor chooses a suitable environment for the task."),
        "dot_phrase": tr("작업에 맞춰 실행 환경 자동 선택", "Choose an environment automatically for the task"),
    },
}

LOCAL_ENVIRONMENTS = ("local_mac", "local_windows", "local_linux")
ALL_ENVIRONMENTS = tuple(ENVIRONMENT_SPECS.keys())

KNOWN_PLUGINS = (
    "github",
    "google_drive",
    "gmail",
    "google_calendar",
    "google_contacts",
    "outlook",
)

# ---------------- Role-Scoped Initialize Instructions ----------------

BATCH_GUIDE = (
    tr(
        f"독립 작업 2~{MAX_CONCURRENT_SUBAGENTS}개를 하나의 spawn_subagents 배치로 보내세요. 한 목표에 네이티브 하위 에이전트가 필요한 경우 같은 배치에 독립 검토나 검증을 포함할 수 있습니다. 간단한 단일 단계 작업에는 execution_mode='direct'를 사용해 Dot에 바로 맡길 수 있습니다.",
        f"Group 2–{MAX_CONCURRENT_SUBAGENTS} independent tasks in one spawn_subagents batch. If a single goal calls for a native subagent, include an independent review or verification in that batch. Use execution_mode='direct' only for simple, single-step tasks handled by Dot.",
    )
)
TASK_GUIDE = (
    tr(
        "각 작업에 독립적으로 검수 가능한 목표를 하나 부여하고 사용자의 최종 목표와 프로젝트 규칙에 연결하세요. 배경, 필수 제약, 파일 범위, 결정적인 검증 하나, 종료 조건을 "
        "명시하세요. 같은 방법을 두 번 시도해도 새 증거가 없으면 접근법을 바꾸고 지엽적인 조사나 반복 검증은 피하세요. 개방형 탐색에는 답을 유도하는 예시나 분량 제한을 두지 "
        "마세요.",
        "Give each task one independently verifiable goal tied to the user's final goal and project rules. "
        "Specify context, constraints, file boundaries, one decisive check, and a stopping condition. "
        "Change strategies after two tries on the same path yield no new evidence. Avoid chasing minor "
        "details or repeating checks. Avoid leading examples or pressure to be brief on open-ended work.",
    )
)

ORCHESTRATOR_INSTRUCTIONS = tr(
    f"""당신은 오케스트레이터입니다. 작업 분해, 선택, 최종 검수를 담당합니다. Dot 채널에서는 무료 네이티브 하위 에이전트만 사용하고 유료 Codex나 Work는 호출하지 마세요.

## 모델과 작업 배정

- {ASTRA}(표준 272K / 최대 872K). {ASTRA_GUIDE} GPT-6.1 Terra는 독립 교차 검증에 사용할 수 있습니다.
- {EFFORT_GUIDE} {PERSISTENT_GUIDE}
- {BATCH_GUIDE}
- 각 작업에 role, model, effort, environment와 전체 prompt를 지정하세요. {TASK_GUIDE}
- 엔지니어링 작업에는 기존 구성 요소와 인터페이스를 우선 재사용하고 기존 위치에서 수정하세요. 버그를 고칠 때는 인접한 실제 사용자 흐름도 확인하세요. 기존 UI를 수정할 때는 디자인 체계를 유지하세요. 독립 검토는 파일을 변경하지 않는 새 세션에서 원래 기준, 결과물, 증거를 제공하고 구체적인 반례를 요청하세요.

## 환경과 입력

- 기본 cloud_computer는 임시 Debian 13 클라우드 컴퓨터입니다. 9코어, 메모리 약 9.7 GiB, 디스크 18 GiB, GPU 없음, 터미널 인터넷 접속 제한이 적용됩니다.
- local_mac(Mac)과 local_windows(Windows)에서는 승인된 로컬 디렉터리만 사용하세요. 병렬 쓰기에는 별도의 workdir을 지정하고 핵심 상태는 원자적으로 갱신하세요. 자신이 시작한 프로세스만 종료하세요.
- web_browser는 검색, computer_and_web은 검색과 클라우드 컴퓨터 검증, reasoning은 추론에 사용하세요.
- 로컬, 클라우드 컴퓨터, ChatGPT Library는 자동 동기화되지 않습니다. 민감 정보를 제거한 뒤 workspace_artifact로 전달하고 artifact_ids를 첨부하세요.

## 결과 수집과 검수

- wait_subagents의 any 모드로 업데이트를 받으세요. steer_subagent로 질문에 답하거나 지시를 보완하세요. 종료된 작업을 이어갈 때는 resume_from에 원래 agent_id를 지정하고 prompt에 보완할 점을 설명하세요.
- spec_check, 실제 결과물, 검증 결과를 확인하고 사용자의 최종 목표가 실제로 진전됐는지 검수하세요. 시각 작업은 렌더링이나 재생을 확인하고 상호작용을 직접 시험하세요. 미완료 또는 미검증 항목을 밝혀 주세요.""",
    f"""You are the orchestrator. Break down tasks, make decisions, and verify the final result. Dispatch through Dot using only free native subagents. Do not invoke paid Codex or Work.

## Models and assignment

- {ASTRA} (272K standard / 872K maximum). {ASTRA_GUIDE} Use GPT-6.1 Terra for independent cross-checks.
- {EFFORT_GUIDE} {PERSISTENT_GUIDE}
- {BATCH_GUIDE}
- Set role, model, effort, environment, and the full prompt for each task. {TASK_GUIDE}
- For engineering work, reuse existing components and interfaces and edit in place. Check adjacent real user flows when fixing bugs. Preserve the design system when editing existing UI. For independent review, open a new session with no file changes, supply the original criteria, outputs, and evidence, and ask for specific counterexamples.

## Environments and inputs

- The default cloud_computer is an ephemeral Debian 13 VM with 9 cores, about 9.7 GiB RAM, 18 GiB disk, no GPU, and limited terminal internet access.
- Use only authorized local folders on local_mac (Mac) and local_windows (Windows). Give parallel writers separate workdir values, update critical state atomically, and stop only processes you started.
- Use web_browser for research, computer_and_web for research and cloud verification, and reasoning for reasoning alone.
- Local machines, the cloud computer, and ChatGPT Library do not sync automatically. Remove sensitive information before transferring inputs with workspace_artifact and passing artifact_ids.

## Collection and verification

- Receive updates with wait_subagents in any mode. Use steer_subagent to answer questions or steer work. To continue a finished task, specify its original agent_id in resume_from and explain the gap in the prompt.
- Check spec_check, the actual outputs, and verification results. Check that the work advances the user's final goal beyond isolated passing tests. Inspect renders or playback and try the interactions for visual work. Identify unfinished or unverified items.""",
)

DOT_INSTRUCTIONS = tr(
    """당신은 Dot 실행자입니다. task.dispatched를 받으면 실행 방식을 먼저 확인하세요. 배치 본문이 잘렸다면 get_pending_runs로 작업과 제어 지시를 가져오세요. 일반 대화에는 get_pending_tasks를 사용하세요. 재연결 후에는 중복 실행을 피하도록 먼저 상태를 확인하세요.

- subagent 모드에서는 지정된 모델, 추론 강도, 환경으로 무료 네이티브 하위 에이전트를 시작하고 각 작업의 전체 프롬프트와 입력을 그대로 전달하세요. direct 모드에서는 Dot이 직접 실행합니다. 두 모드 모두 유료 Codex나 Work를 호출하지 마세요.
- agent_id가 있는 작업이 시작되면 agent_start로 실제 구성을 보고하세요. 지정된 구성을 사용할 수 없다면 임의로 모델이나 강도를 바꾸지 말고 agent_ask로 오케스트레이터에 알리세요.
- local_windows의 경우 승인된 로컬 Windows를 사용하고 실제 환경을 local_windows로 보고하세요. 접근할 수 없다면 agent_ask를 사용하고 Mac이나 클라우드 컴퓨터로 대체하지 마세요.
- 주요 발견은 agent_progress로 보고하세요. 오케스트레이터의 결정이 필요하면 agent_ask를 사용하고 pending_control의 답변, 추가 지시, 취소를 제때 처리하세요. 처리 후 ack_control_ids를 반환하세요.
- 작업이 끝나면 agent_complete로 실제 구성, 상태, 전체 출력을 제출하세요. 파일은 workspace_artifact로 전달하세요. 다른 작업을 기다리거나 결과를 묶어 다시 보낼 필요는 없습니다.
- thread_id만 있는 일반 대화에는 dot_reply로 답하고 필요하면 dot_status_update로 진행 상황을 알려 주세요.""",
    """You are the Dot worker. Check the execution mode when task.dispatched arrives. If the batch body is truncated, fetch tasks and controls with get_pending_runs. For ordinary conversations, use get_pending_tasks. After reconnecting, check the current state to avoid duplicate starts.

- In subagent mode, start free native subagents with the requested model, effort, and environment. Forward each full prompt and its inputs verbatim. In direct mode, Dot completes the task directly. Do not invoke paid Codex or Work in either mode.
- At the start of any task with an agent_id, report the actual configuration with agent_start. If the requested configuration is unavailable, notify the orchestrator with agent_ask instead of switching models or reducing effort.
- For local_windows, use the authorized local Windows machine and report local_windows as the actual environment. If unavailable, use agent_ask and do not substitute a Mac or cloud computer.
- Report important findings with agent_progress. Use agent_ask for orchestrator decisions. Handle answers, steering, and cancellation in pending_control promptly and return ack_control_ids after processing.
- As each task ends, submit the actual configuration, status, and complete verbatim output with agent_complete. Transfer files with workspace_artifact. No need to wait for other tasks or send a combined reply.
- Reply to ordinary conversations that have only a thread_id with dot_reply. Use dot_status_update for progress as needed.""",
)


# ---------------- Helper Normalization & Validation ----------------


def normalize_model(raw: str) -> str:
    val = (raw or "").strip()
    if val in MODEL_SPECS:
        return val
    low = val.lower()
    # Keep callback and historical version identities separate from new dispatches.
    if low in ("gpt-6.2 astra", "gpt-6.2-astra", "6.2 astra", "6.2-astra"):
        return LEGACY_ASTRA
    if low in SOL_ALIASES:
        return LEGACY_SOL
    for canonical, spec in MODEL_SPECS.items():
        if low == canonical.lower() or low in spec["aliases"]:
            return canonical
    return val


def normalize_effort(raw: str) -> str:
    return (raw or "").strip().lower()


def normalize_env(raw: str) -> str:
    val = (raw or "cloud_computer").strip()
    if not val:
        return "cloud_computer"
    low = val.lower()
    if low in ENVIRONMENT_SPECS:
        return low
    alias = {
        "cloud": "cloud_computer",
        "computer": "cloud_computer",
        "debian": "cloud_computer",
        "cloud computer": "cloud_computer",
        "클라우드 컴퓨터": "cloud_computer",
        "native_linux": "local_linux",
        "local_ubuntu": "local_linux",
        "native linux": "local_linux",
        "네이티브 linux": "local_linux",
        "mac": "local_mac",
        "local": "local_mac",
        "local mac": "local_mac",
        "로컬 mac": "local_mac",
        "로컬 windows": "local_windows",
        "browser": "web_browser",
        "web": "web_browser",
        "web browsing": "web_browser",
        "웹 검색": "web_browser",
        "both": "computer_and_web",
        "hybrid": "computer_and_web",
        "cloud computer and web": "computer_and_web",
        "클라우드 컴퓨터와 웹": "computer_and_web",
        "think": "reasoning",
        "none": "reasoning",
        "추론": "reasoning",
        "automatic": "auto",
        "자동": "auto",
    }
    if low in alias:
        return alias[low]
    has_mac = ("本地" in val and "mac" in low) or "local_mac" in low
    has_cloud = "云电脑" in val or "debian" in low
    has_web = "浏览器" in val or "联网" in val
    has_think = "纯思考" in val or "纯推理" in val or "无需开电脑" in val
    if has_think:
        return "reasoning"
    if re.fullmatch(r"(?:本地\s*|local[ _-]+)?win(?:dows)?(?:\s*(?:10|11))?(?:电脑)?", low):
        return "local_windows"
    if has_mac:
        return "local_mac"
    if has_cloud and has_web:
        return "computer_and_web"
    if has_cloud:
        return "cloud_computer"
    if has_web:
        return "web_browser"
    if "自动" in val:
        return "auto"
    return low


def validate_and_lint_agents(
    agents_raw: Any,
    *,
    execution_mode: str = "subagent",
) -> Tuple[List[Dict[str, Any]], List[str], str]:
    """Validate and normalize spawn_subagents.agents[].
    Returns (normalized_agents, warnings, fatal_error_msg).
    """
    if not isinstance(agents_raw, list) or not agents_raw:
        return [], [], tr(
            "agents는 비어 있지 않은 배열이어야 합니다(subagent 모드는 2~6개, direct 모드는 1개).",
            "agents must be a nonempty array (2–6 in subagent mode, 1 in direct mode).",
        )
    if execution_mode == "subagent" and len(agents_raw) < 2:
        return [], [], BATCH_GUIDE
    if len(agents_raw) > MAX_CONCURRENT_SUBAGENTS:
        return [], [], tr(
            f"네이티브 하위 에이전트는 한 번에 최대 {MAX_CONCURRENT_SUBAGENTS}개까지 보낼 수 있습니다. 요청한 {len(agents_raw)}개를 여러 배치로 나누세요.",
            f"Up to {MAX_CONCURRENT_SUBAGENTS} native subagents can be dispatched at once. Split the {len(agents_raw)} requested tasks into batches.",
        )

    normalized: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for idx, item in enumerate(agents_raw, 1):
        if not isinstance(item, dict):
            return [], [], tr(f"agents[{idx - 1}]는 객체여야 합니다.", f"agents[{idx - 1}] must be an object.")

        role = str(item.get("role") or f"agent-{idx}").strip()[:64] or f"agent-{idx}"
        prompt = item.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return [], [], tr(f"agents[{idx - 1}]({role})에 prompt가 없습니다.", f"agents[{idx - 1}] ({role}) is missing a prompt.")

        direct = execution_mode == "direct"
        model = normalize_model(str(item.get("model") or (ASTRA if direct else "")))
        effort = normalize_effort(str(item.get("effort") or ("medium" if direct else "")))
        if model == LEGACY_ASTRA:
            warnings.append(tr(
                f"[{role}] {LEGACY_ASTRA}이 업데이트되어 이번 작업은 {ASTRA}로 보냅니다.",
                f"[{role}] {LEGACY_ASTRA} has been upgraded. This task will use {ASTRA}.",
            ))
            model = ASTRA
        if not direct:
            # Preserve explicit requests from older clients without recommending Sol to new ones.
            if model != LEGACY_SOL and model not in MODEL_SPECS:
                return [], [], (
                    tr(
                        f"agents[{idx - 1}]({role})의 model '{item.get('model')}'이 유효하지 않습니다. 선택 가능: {', '.join(ALL_MODELS)}.",
                        f"agents[{idx - 1}] ({role}) has an invalid model '{item.get('model')}'. Available: {', '.join(ALL_MODELS)}.",
                    )
                )
            allowed_efforts = LEGACY_SOL_EFFORTS if model == LEGACY_SOL else MODEL_SPECS[model]["efforts"]
            if effort not in allowed_efforts:
                return [], [], (
                    tr(
                        f"agents[{idx - 1}]({role})의 effort '{item.get('effort')}'은 {model}에서 사용할 수 없습니다. 선택 가능: {', '.join(allowed_efforts)}.",
                        f"agents[{idx - 1}] ({role}) cannot use effort '{item.get('effort')}' with {model}. Available: {', '.join(allowed_efforts)}.",
                    )
                )

        env = normalize_env(str(item.get("environment") or "cloud_computer"))
        if env not in ENVIRONMENT_SPECS:
            return [], [], (
                tr(
                    f"agents[{idx - 1}]({role})의 environment '{item.get('environment')}'이 유효하지 않습니다. 선택 가능: {', '.join(ALL_ENVIRONMENTS)}.",
                    f"agents[{idx - 1}] ({role}) has an invalid environment '{item.get('environment')}'. Available: {', '.join(ALL_ENVIRONMENTS)}.",
                )
            )

        workdir = str(item.get("workdir") or "").strip()
        read_only = bool(item.get("read_only", False))
        save_to_library = bool(item.get("save_to_library", False))
        resume_from = str(item.get("resume_from") or "").strip()

        plugins_in = item.get("plugins") or []
        if not isinstance(plugins_in, list):
            return [], [], tr(
                f"agents[{idx - 1}]({role})의 plugins는 문자열 배열이어야 합니다.",
                f"agents[{idx - 1}] ({role}) requires plugins to be an array of strings.",
            )
        plugins = [str(p).strip().lower() for p in plugins_in if str(p).strip()]

        arts_in = item.get("artifact_ids") or []
        if not isinstance(arts_in, list):
            return [], [], tr(
                f"agents[{idx - 1}]({role})의 artifact_ids는 문자열 배열이어야 합니다.",
                f"agents[{idx - 1}] ({role}) requires artifact_ids to be an array of strings.",
            )
        artifact_ids = [str(a).strip() for a in arts_in if str(a).strip()]

        low_prompt = prompt.lower()
        if env == "cloud_computer":
            if re.search(r"\b(git clone https?://|pip install |npm install |apt-get install )\b", low_prompt):
                warnings.append(tr(
                    f"[{role}] 클라우드 터미널의 인터넷 접속이 제한되어 prompt의 외부 다운로드나 설치가 실패할 수 있습니다. artifact 또는 computer_and_web을 사용하세요.",
                    f"[{role}] Downloads or installs in the prompt may fail because cloud terminal internet access is limited. Use an artifact or computer_and_web.",
                ))
            if re.search(r"\b(cuda|nvidia|torch\.cuda|gpu (?:加速|가속|acceleration))\b", low_prompt):
                warnings.append(tr(
                    f"[{role}] 클라우드 컴퓨터에는 GPU가 없어 prompt에 나온 CUDA/GPU 기능을 실행하지 못할 수 있습니다.",
                    f"[{role}] The cloud computer has no GPU, so CUDA/GPU functionality in the prompt may be unavailable.",
                ))
        if workdir and env not in LOCAL_ENVIRONMENTS:
            warnings.append(tr(
                f"[{role}] workdir='{workdir}'을 지정했지만 현재 환경은 '{env}'입니다. workdir은 local_mac, local_windows, local_linux에서만 적용됩니다.",
                f"[{role}] workdir='{workdir}' was set for '{env}'. workdir applies only to local_mac, local_windows, and local_linux.",
            ))
        if any(tag in prompt for tag in ("[CMD]", "[PROMPT_START]", "CODEX_THREAD_ID")):
            warnings.append(tr(
                f"[{role}] prompt에 프로토콜 태그나 내부 식별자가 포함되어 있습니다. 자연어로 작성하세요.",
                f"[{role}] The prompt contains rigid protocol tags or internal identifiers. Use natural language.",
            ))

        normalized.append(
            {
                "slot_index": idx,
                "role": role,
                "model": model,
                "effort": effort,
                "environment": env,
                "workdir": workdir,
                "read_only": read_only,
                "plugins": plugins,
                "artifact_ids": artifact_ids,
                "save_to_library": save_to_library,
                "resume_from": resume_from,
                "prompt": prompt,
            }
        )

    return normalized, warnings, ""


def compare_spec(
    req_model: str,
    req_effort: str,
    act_model: str,
    act_effort: str,
    *,
    execution_mode: str = "subagent",
) -> Tuple[str, str]:
    """Compare requested vs actual model/effort. Returns (spec_match, warning_text)."""
    if execution_mode == "direct":
        return "matched", ""
    if not act_model and not act_effort:
        return "unknown", tr("실제 모델과 추론 강도가 아직 보고되지 않았습니다", "The actual model and effort have not been reported")

    norm_act_m = normalize_model(act_model) if act_model else ""
    norm_act_e = normalize_effort(act_effort) if act_effort else ""
    diffs: List[str] = []
    if req_model and norm_act_m and norm_act_m.lower() != req_model.lower():
        diffs.append(tr(f"요청 모델 {req_model}, 실제 모델 {act_model}", f"Requested model {req_model}, actual model {act_model}"))
    if req_effort and norm_act_e and norm_act_e != normalize_effort(req_effort):
        diffs.append(tr(f"요청 강도 {req_effort}, 실제 강도 {act_effort}", f"Requested effort {req_effort}, actual effort {act_effort}"))
    if not diffs and (not norm_act_m or not norm_act_e):
        return "unknown", tr("실제 모델 또는 추론 강도 보고가 누락되었습니다", "The actual model or effort report is incomplete")
    if diffs:
        return "mismatch", ". ".join(diffs)
    return "matched", ""


# ---------------- Natural-Language Dispatch & Control Formatters ----------------


def format_dot_dispatch_body(
    *,
    run_id: str,
    run_title: str,
    execution_mode: str,
    subagents: List[Dict[str, Any]],
    artifact_meta: Dict[str, Dict[str, Any]],
    resume_contexts: Dict[str, str],
) -> str:
    """Format a clean, natural-language task assignment for Dot."""
    lines: List[str] = [
        tr(f"작업: {run_title}", f"Task: {run_title}"),
        tr(f"배치 ID: {run_id}", f"Batch ID: {run_id}"),
    ]

    direct = execution_mode == "direct"
    if direct:
        lines.append(tr(
            "실행 방식은 direct입니다. 아래 작업을 직접 완료하세요. 하위 에이전트나 유료 Codex, Work를 호출하지 마세요.",
            "Execution mode is direct. Complete the task below directly. Do not start subagents or invoke paid Codex or Work.",
        ))
    else:
        lines.append(
            tr(
                f"실행 방식은 subagent입니다. 아래 {len(subagents)}개의 무료 네이티브 하위 에이전트를 병렬로 시작하세요. 유료 Codex나 Work는 호출하지 마세요. 각 작업에 지정된 모델, 추론 강도, 실행 환경을 사용하고 프롬프트를 그대로 전달하세요.",
                f"Execution mode is subagent. Start the following {len(subagents)} free native subagents in parallel. Do not invoke paid Codex or Work. Use the assigned model, effort, and environment for each task and forward its prompt verbatim.",
            )
        )

    lines.extend([
        "",
        tr(
            "agent_id별로 결과를 반환하세요. 시작할 때 agent_start로 실제 모델, 강도, 환경을 보고하세요. 지정된 구성을 사용할 수 없으면 임의로 바꾸지 말고 agent_ask로 오케스트레이터에 알리세요.",
            "Report by agent_id. At the start, use agent_start to report the actual model, effort, and "
            "environment. If the requested configuration is unavailable, notify the orchestrator with "
            "agent_ask and do not substitute it.",
        ),
        tr(
            "주요 발견은 agent_progress로 보고하세요. 결정이 필요하면 agent_ask를 사용하고 pending_control을 제때 처리하세요. 파일은 workspace_artifact로 전달하세요.",
            "Report key findings with agent_progress. Use agent_ask for orchestrator decisions and handle "
            "pending_control promptly. Transfer files with workspace_artifact.",
        ),
        tr(
            "작업이 끝나면 agent_complete로 실제 상태와 구성, 전체 출력을 제출하세요.",
            "When the task ends, use agent_complete to submit its actual status, configuration, and full verbatim output.",
        ) if direct
        else tr(
            "각 작업이 끝나면 다른 작업을 기다리지 말고 agent_complete로 실제 상태와 구성, 전체 출력을 제출하세요.",
            "As each task ends, submit its actual status, configuration, and full verbatim output with "
            "agent_complete without waiting for other tasks.",
        ),
    ])

    for ag in subagents:
        env_info = ENVIRONMENT_SPECS.get(ag["requested_env"], ENVIRONMENT_SPECS["cloud_computer"])
        lines.append("")
        label = tr("직접 실행", "Direct task") if direct else tr(f"하위 에이전트 #{ag['slot_index']}", f"Subagent #{ag['slot_index']}")
        lines.append(f"--- {label}: {ag['role']} (agent_id: {ag['id']}) ---")
        slug = MODEL_SPECS.get(ag["requested_model"], {}).get("slug")
        suffix = tr(f" (모델 ID: {slug})", f" (model ID: {slug})") if slug else ""
        lines.append(tr(
            f"모델과 강도: {ag['requested_model']} · {ag['requested_effort']}{suffix}",
            f"Model and effort: {ag['requested_model']} · {ag['requested_effort']}{suffix}",
        ))
        env_desc = env_info["dot_phrase"]
        if ag["requested_env"] in LOCAL_ENVIRONMENTS and ag.get("workdir"):
            env_desc += tr(f", 작업 디렉터리: {ag['workdir']}", f", working directory: {ag['workdir']}")
        if ag.get("read_only"):
            env_desc += tr(" (읽기 전용 검토, 파일 수정 금지)", " (read-only review, do not edit files)")
        lines.append(tr(f"실행 환경: {env_desc}", f"Environment: {env_desc}"))
        if ag.get("plugins"):
            lines.append(tr(f"필요에 따라 사용할 플러그인: {', '.join(ag['plugins'])}", f"Plugins available as needed: {', '.join(ag['plugins'])}"))
        if ag.get("save_to_library"):
            lines.append(tr(
                "완료 후 최종본 또는 대용량 결과물을 ChatGPT Library에 보관하고 결과에 이름이나 링크를 적어 주세요. 비밀 키는 저장하지 마세요.",
                "After finishing, save a copy of the final or large deliverable to ChatGPT Library and give"
                " its name or link in the result. Do not store secrets.",
            ))
        if ag.get("input_artifacts"):
            art_strs = []
            for aid in ag["input_artifacts"]:
                am = artifact_meta.get(aid)
                if am:
                    size = tr(f"{am['size_bytes']}바이트", f"{am['size_bytes']} bytes")
                    art_strs.append(f"{aid} ({am['name']}, {size})")
                else:
                    art_strs.append(aid)
            lines.append(tr(
                f"첨부 입력 파일(workspace_artifact로 읽기): {', '.join(art_strs)}",
                f"Attached inputs (read with workspace_artifact): {', '.join(art_strs)}",
            ))
        if ag.get("resume_from") and ag["resume_from"] in resume_contexts:
            lines.append(tr(f"이전 작업 결과({ag['resume_from']}에서 이어서 실행):", f"Previous result for continuation from {ag['resume_from']}:"))
            lines.append(resume_contexts[ag["resume_from"]])
        lines.append(tr("작업 본문:", "Task:") if direct else tr("전체 프롬프트(하위 에이전트에 그대로 전달):", "Full prompt (forward verbatim to this subagent):"))
        lines.append(ag["prompt"])

    return "\n".join(lines)


def format_dot_control_body(
    *,
    run_id: str,
    run_title: str,
    agent_id: str,
    agent_role: str,
    action: str,
    message: str,
    artifact_ids: List[str],
    created_by: str,
    control_ids: Optional[List[str]] = None,
) -> str:
    who = tr("사용자", "User") if created_by == "human" else tr("오케스트레이터", "Orchestrator")
    action_label = {"steer": tr("추가 지시", "Steering instruction"), "answer": tr("질문에 대한 답변", "Answer to question"), "cancel": tr("작업 취소", "Cancellation")}.get(action, action)
    target = tr(f"작업 '{agent_role}' ({agent_id})", f"Task '{agent_role}' ({agent_id})") if agent_id else tr("이 배치의 모든 실행 중인 작업", "All running tasks in this batch")
    lines = [
        tr(f"{who}의 {action_label}:", f"{action_label} from {who}:"),
        tr(f"배치: {run_title} ({run_id})", f"Batch: {run_title} ({run_id})"),
        tr(f"대상: {target}", f"Target: {target}"),
    ]
    if action == "cancel":
        lines.append(tr(
            "지정된 작업의 후속 실행을 중단하고 새 작업을 시작하지 마세요. 해당 agent_id로 agent_complete를 호출해 상태를 cancelled로 표시하세요.",
            "Stop work on the specified tasks and do not start new tasks. Call agent_complete for each "
            "corresponding agent_id with status cancelled.",
        ))
        if message:
            lines.append(tr(f"설명: {message}", f"Details: {message}"))
    else:
        lines.append("")
        lines.append(message)
        if artifact_ids:
            lines.append(tr(
                f"\n새 공유 파일(workspace_artifact로 읽기): {', '.join(artifact_ids)}",
                f"\nNew shared files (read with workspace_artifact): {', '.join(artifact_ids)}",
            ))
        lines.append(tr(
            "\n위 내용을 반영해 실행을 계속하고, 완료 후 agent_complete로 전체 출력을 제출하세요.",
            "\nContinue with the information above. When finished, submit the complete verbatim output with agent_complete.",
        ))
    if control_ids:
        lines.append(tr(
            f" (처리 후 콜백의 ack_control_ids에 포함: {', '.join(control_ids)})",
            f" (After processing, include these in ack_control_ids on the callback: {', '.join(control_ids)})",
        ))
    return "\n".join(lines).strip()


# ---------------- Dual-Role MCP Tool Schemas ----------------

ORCHESTRATOR_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "spawn_subagents",
        "title": "Spawn Dot Native Subagents",
        "description": (
            tr(
                "Dot을 통해 무료 네이티브 하위 에이전트로 작업을 보냅니다. 유료 Codex나 Work는 호출하지 않습니다.",
                "Dispatch tasks through Dot using free native subagents. Do not invoke paid Codex or Work.",
            )
            + BATCH_GUIDE + tr(
                " 큰 파일은 workspace_artifact로 올리고 artifact_ids로 전달하세요.",
                "Upload large files with workspace_artifact and pass their artifact_ids.",
            )
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_title": {"type": "string", "description": tr("실시간 대화 사이드바에 표시할 간결한 배치 제목", "Short batch title shown in the live conversation sidebar")},
                "agents": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_CONCURRENT_SUBAGENTS,
                    "description": tr(
                        "작업 목록. subagent 모드에서는 독립 작업 2~6개를 같은 배치에 지정하고 direct 모드에서는 작업 하나를 지정하세요.",
                        "Tasks. Supply 2–6 independent tasks in one batch for subagent mode, or one task for direct mode.",
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "role": {"type": "string", "description": tr(
                                "근본 원인 분석, 코드 검토, 벤치마크 등 간결한 역할 이름",
                                "Short role name such as root-cause analysis, code review, or benchmarking",
                            )},
                            "model": {
                                "type": "string",
                                "enum": list(ALL_MODELS),
                                "default": ASTRA,
                                "description": tr(
                                    f"{ASTRA}(표준 272K / 최대 872K). {ASTRA_GUIDE} GPT-6.1 Terra는 독립 교차 검증에 사용할 수 있습니다.",
                                    f"{ASTRA} (272K standard / 872K maximum). {ASTRA_GUIDE} Use GPT-6.1 Terra for independent cross-checks.",
                                ),
                            },
                            "effort": {
                                "type": "string",
                                "enum": list(ALL_EFFORTS),
                                "default": "medium",
                                "description": EFFORT_GUIDE + PERSISTENT_GUIDE + tr(" Astra는 ultra도 지원합니다.", "Astra also supports ultra."),
                            },
                            "environment": {
                                "type": "string",
                                "enum": list(ALL_ENVIRONMENTS),
                                "default": "cloud_computer",
                                "description": (
                                    tr(
                                        "실행 환경은 cloud_computer(기본 Debian 13 클라우드 컴퓨터, 9코어, 메모리 9.7 GiB, 디스크 18 GiB, "
                                        "GPU 없음, 터미널 인터넷 제한), local_mac / local_windows / local_linux(승인된 로컬 머신에서 "
                                        "workdir과 read_only 사용 가능), web_browser(공개 웹 브라우저), computer_and_web(브라우저와 "
                                        "클라우드 컴퓨터), reasoning(컴퓨터와 인터넷 없이 추론), auto(자동) 중 하나입니다.",
                                        "Execution environments: cloud_computer (default Debian 13 VM, 9 cores, 9.7 "
                                        "GiB RAM, 18 GiB disk, no GPU, limited terminal internet); local_mac / "
                                        "local_windows / local_linux (authorized local machines supporting workdir "
                                        "and read_only); web_browser (public web browser); computer_and_web (browser"
                                        " and cloud VM); reasoning (no computer or internet); auto (automatic).",
                                    )
                                ),
                            },
                            "workdir": {"type": "string", "description": tr(
                                "선택 사항. local_mac, local_windows, local_linux의 작업 디렉터리입니다. 병렬 작업을 격리하는 데 사용할 수 있습니다.",
                                "Optional working directory for local_mac, local_windows, or local_linux. Use to isolate parallel tasks.",
                            )},
                            "read_only": {"type": "boolean", "default": False, "description": tr("선택 사항. 파일을 변경하지 않는 읽기 전용 검토임을 표시합니다.", "Optional. Run a read-only review without editing files.")},
                            "plugins": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": tr(
                                    f"필요에 따라 활성화할 Dot 플러그인(예: {', '.join(KNOWN_PLUGINS)})",
                                    f"Optional Dot plugins to enable as needed (e.g., {', '.join(KNOWN_PLUGINS)}).",
                                ),
                            },
                            "artifact_ids": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": tr("하위 에이전트에 전달할 공유 파일 ID 목록(선택 사항)", "Optional list of shared file IDs to pass to the subagent."),
                            },
                            "save_to_library": {
                                "type": "boolean",
                                "default": False,
                                "description": tr(
                                    "선택 사항. 완료 후 최종본이나 큰 결과물을 ChatGPT Library(100 GB)에 저장합니다. 비밀 키는 저장하지 마세요.",
                                    "Optional. Save the final or large deliverable to ChatGPT Library (100 GB) when finished. Do not store secrets.",
                                ),
                            },
                            "resume_from": {
                                "type": "string",
                                "description": tr(
                                    "선택 사항. 종료된 하위 에이전트의 agent_id로 후속 작업을 이어갑니다.",
                                    "Optional agent_id of a finished subagent to continue its work.",
                                ),
                            },
                            "prompt": {
                                "type": "string",
                                "description": tr("그대로 전달할 전체 작업 설명입니다.", "Full task instructions to forward verbatim.") + TASK_GUIDE,
                            },
                        },
                        "required": ["role", "model", "effort", "prompt"],
                    },
                },
                "execution_mode": {
                    "type": "string",
                    "enum": ["subagent", "direct"],
                    "default": "subagent",
                    "description": tr(
                        "기본값인 subagent는 같은 배치에서 네이티브 하위 에이전트를 시작합니다. 단순한 한 단계 작업만 direct로 Dot이 직접 완료하도록 지정할 수 있습니다.",
                        "The default subagent mode starts native subagents in one batch. Use direct for simple, single-step tasks handled by Dot.",
                    ),
                },
                "channel": {"type": "string", "default": "default", "description": tr("선택 사항인 채널 이름. 기본값은 default입니다.", "Optional channel name. Defaults to default.")},
                "wait_seconds": {
                    "type": "integer",
                    "default": 0,
                    "description": tr(
                        "작업을 보낸 후 기다릴 시간(선택 사항, 0~45초). 0이면 run_id와 agent_ids를 바로 반환합니다.",
                        "Optional wait after dispatch (0–45 seconds). At 0, return run_id and agent_ids immediately.",
                    ),
                },
            },
            "required": ["run_title", "agents"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "wait_subagents",
        "title": "Wait or Poll Subagents",
        "description": (
            tr(
                "지정된 배치나 하위 에이전트의 최신 상태, 구성 검증(spec_check), 타임라인, 답변 대기 질문(needs_input), 완료된 작업의 전체 출력과 결과 파일을 조회하거나 기다립니다.",
                "Query or wait for the latest run or subagent status, configuration check (spec_check), "
                "timeline, blocking questions (needs_input), and full outputs and artifact files from "
                "finished subagents.",
            )
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": tr("배치 ID. run_id와 agent_ids 중 하나 이상을 지정하세요.", "Run ID. Supply at least one of run_id or agent_ids.")},
                "agent_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": tr("선택 사항. 지정한 agent_id 목록에 해당하는 작업만 확인합니다.", "Optional list of agent_id values to watch."),
                },
                "wait_mode": {
                    "type": "string",
                    "enum": ["poll", "any", "all"],
                    "default": "poll",
                    "description": tr(
                        "poll은 즉시 현재 상태를 반환합니다. any는 하위 에이전트 하나라도 업데이트, 질문 또는 완료 이벤트가 생기면 반환합니다. all은 모두 종료되거나 시간이 초과될 때까지 기다립니다.",
                        "poll returns an immediate snapshot. any returns on any update, question, or "
                        "completion. all waits for every task to end or the timeout.",
                    ),
                },
                "wait_seconds": {
                    "type": "integer",
                    "default": 0,
                    "description": tr("wait_mode가 any 또는 all일 때의 최대 대기 시간(0~45초)", "Maximum wait for any or all mode (0–45 seconds)."),
                },
                "since_seq": {
                    "type": "integer",
                    "default": 0,
                    "description": tr(
                        "선택 사항. wait_mode='any'에서 since_seq보다 큰 새 이벤트가 생길 때 반환합니다.",
                        "Optional. With wait_mode='any', return only when an event newer than since_seq arrives.",
                    ),
                },
                "include_prompts": {"type": "boolean", "default": False, "description": tr(
                    "원래 프롬프트 포함 여부. 컨텍스트를 절약하기 위해 기본값은 false입니다.",
                    "Include the original prompts. Defaults to false to save context.",
                )},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "steer_subagent",
        "title": "Steer, Answer or Cancel Subagent",
        "description": (
            tr(
                "실행 중인 하위 에이전트에 개입합니다. agent_ask 질문에 답하거나 추가 지시를 보내거나 작업을 취소합니다. 제어 메시지는 다음 Dot 콜백에 포함되며 웹훅으로도 즉시 전송됩니다.",
                "Intervene in an active subagent: answer agent_ask, send steering or additional "
                "instructions, or cancel execution. The control mailbox includes the message in the next "
                "Dot callback, and a webhook is sent immediately.",
            )
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": tr("배치 ID. agent_id를 지정하면 생략할 수 있습니다.", "Run ID. Optional if agent_id is provided.")},
                "agent_id": {"type": "string", "description": tr(
                    "선택 사항. 하위 에이전트 하나를 지정합니다. 비워 두면 이 배치에서 종료되지 않은 모든 하위 에이전트에 적용됩니다.",
                    "Optional subagent ID. Omit to apply to all unfinished subagents in the run.",
                )},
                "action": {
                    "type": "string",
                    "enum": ["steer", "answer", "cancel"],
                    "description": tr(
                        "steer로 추가 지시를 보내고, answer로 질문에 답하고, cancel로 실행을 취소합니다.",
                        "steer sends additional instructions, answer responds to a question, and cancel cancels execution.",
                    ),
                },
                "message": {"type": "string", "description": tr(
                    "구체적인 답변, 추가 설명 또는 취소 사유",
                    "Specific answer, further instruction, or reason for cancellation",
                )},
                "artifact_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": tr(
                        "이 지시에 새로 첨부하는 공유 파일 ID(선택 사항)",
                        "Optional IDs of new shared files attached to this instruction.",
                    ),
                },
                "force": {
                    "type": "boolean",
                    "default": False,
                    "description": tr(
                        "선택 사항. action='cancel'일 때만 적용합니다. true이면 즉시 cancelled로 표시하고 동시 실행 슬롯을 해제합니다.",
                        "Optional. Applies only to action='cancel'. If true, immediately mark the task cancelled and release its concurrency slot.",
                    ),
                },
            },
            "required": ["action"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "workspace_artifact",
        "title": "Shared Workspace Artifact Store",
        "description": (
            tr(
                "여러 환경에서 공유하는 파일 저장소입니다. 웹훅이나 대화에 큰 내용을 싣지 않도록 별도로 저장합니다. 코드, diff, 로그, 바이너리 쓰기(write), 파일 목록 조회(list), 오프셋부터 일부 읽기(read)를 지원합니다.",
                "Shared file storage across environments. Files are stored separately to keep webhook and "
                "conversation payloads small. Write code, diffs, logs, or binary files (write), list files "
                "(list), or read a slice by offset (read).",
            )
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "read", "write"], "description": tr("작업 유형", "Operation")},
                "run_id": {"type": "string", "description": tr(
                    "선택 사항인 배치 ID. 작업을 보내기 전에 올릴 경우 생략하거나 'shared'를 지정하세요.",
                    "Optional run ID. Leave blank or use 'shared' for uploads before dispatch.",
                )},
                "artifact_id": {"type": "string", "description": tr("action='read'일 때 필수", "Required for action='read'.")},
                "name": {"type": "string", "description": tr(
                    "action='write'일 때 필수 파일 이름(예: repo.patch 또는 spec.md)",
                    "Required file name for action='write', e.g., repo.patch or spec.md.",
                )},
                "content": {"type": "string", "description": tr(
                    "action='write'일 때 필수 내용(UTF-8 텍스트 또는 base64 문자열)",
                    "Required content for action='write' (UTF-8 text or base64 string).",
                )},
                "encoding": {"type": "string", "enum": ["utf-8", "base64"], "default": "utf-8"},
                "mime_type": {"type": "string", "default": "text/plain; charset=utf-8"},
                "offset": {"type": "integer", "default": 0, "description": tr("action='read' 시 읽기를 시작할 문자 오프셋", "Starting character offset for action='read'.")},
                "limit": {"type": "integer", "default": 40000, "description": tr(
                    "action='read' 시 최대 읽기 문자 수(상한 120000)",
                    "Maximum characters to read for action='read' (limit 120000).",
                )},
            },
            "required": ["action"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "list_subagents",
        "title": "List Subagent Pool & Recent Runs",
        "description": tr(
            "동시 실행 슬롯 6개의 사용 현황, 최근 배치, Dot 온라인 구독 및 선택적으로 모델과 환경 사양을 확인합니다.",
            "View usage of the six concurrency slots, recent runs, Dot online subscriptions, and optionally model and environment capabilities.",
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 15, "description": tr("반환할 최근 배치 수(1~50)", "Number of recent runs to return (1–50).")},
                "status": {"type": "string", "default": "all", "description": tr("필터: all / active / needs_input / completed", "Filter: all / active / needs_input / completed.")},
                "include_runtime_specs": {"type": "boolean", "default": False, "description": tr(
                    "전체 모델과 실행 환경 사양 포함 여부",
                    "Include the full model and execution environment specifications.",
                )},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
]

_ACK_CONTROL_PROP = {
    "type": "array",
    "items": {"type": "string"},
    "description": tr(
        "이번에 처리를 마친 pending_control 지시 ID 목록(선택 사항)",
        "Optional list of pending_control instruction IDs processed in this call.",
    ),
}

DOT_WORKER_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "agent_start",
        "title": "Report Subagent Started",
        "description": (
            tr(
                "[Dot 콜백] 각 작업을 시작할 때 요청값을 복사하는 대신 실제 모델, 추론 강도, 실행 환경을 보고하세요. 반환된 pending_control의 새 지시를 즉시 처리하세요.",
                "[Dot callback] At the start of each task, report the actual model, effort, and environment"
                " instead of copying requested values. Process new instructions in returned pending_control"
                " immediately.",
            )
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": tr("작업 본문의 agent_id", "agent_id from the task body.")},
                "actual_model": {"type": "string", "description": tr(
                    f"실제로 시작한 전체 모델 이름 또는 ID(예: {ASTRA} 또는 gpt-6.3-astra)",
                    f"Full name or ID of the model actually started, e.g., {ASTRA} or gpt-6.3-astra.",
                )},
                "actual_effort": {"type": "string", "description": tr("실제로 사용한 추론 강도(예: medium)", "Actual reasoning effort, e.g., medium.")},
                "actual_environment": {"type": "string", "description": tr(
                    "선택 사항인 실제 실행 환경(cloud_computer / local_mac / local_windows / local_linux / web_browser / reasoning 등)",
                    "Optional actual execution environment (cloud_computer / local_mac / local_windows / local_linux / web_browser / reasoning, etc.).",
                )},
                "note": {"type": "string", "description": tr("간단한 추가 설명(선택 사항)", "Optional short note.")},
                "ack_control_ids": _ACK_CONTROL_PROP,
            },
            "required": ["agent_id", "actual_model", "actual_effort"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "agent_progress",
        "title": "Report Subagent Milestone or Partial Output",
        "description": (
            tr(
                "[Dot 콜백] 단계별 성과, 스크립트 실측값, 주요 발견이 있을 때 선택적으로 보고합니다. 작업 내용을 반복할 필요는 없습니다. 최신 pending_control을 함께 반환합니다.",
                "[Dot callback] Optionally report a substantive milestone, measured script results, or a "
                "key finding. Avoid repeating the task. Returns current pending_control.",
            )
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": tr("해당 agent_id", "Corresponding agent_id.")},
                "kind": {
                    "type": "string",
                    "enum": ["milestone", "partial_output", "tool_result", "note"],
                    "default": "milestone",
                },
                "summary": {"type": "string", "description": tr("실제 발견이나 중간 결과를 한 문장으로 설명", "One sentence describing the actual finding or milestone.")},
                "content": {"type": "string", "description": tr("상세 진행 내용이나 일부 결과의 원문(선택 사항)", "Optional detailed progress or verbatim partial output.")},
                "artifact_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": tr(
                        "이 단계에서 공유 저장소에 새로 기록한 파일 ID(선택 사항)",
                        "Optional IDs of new files written to shared storage at this stage.",
                    ),
                },
                "ack_control_ids": _ACK_CONTROL_PROP,
            },
            "required": ["agent_id", "summary"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "agent_ask",
        "title": "Ask Orchestrator When Blocked",
        "description": (
            tr(
                "[Dot 콜백] 필수 입력이 없거나 지정한 구성을 사용할 수 없거나 권한 확대가 필요하면 구체적인 장애물과 오케스트레이터가 결정할 내용을 설명하세요. 기본적으로 답변을 기다리는 동안 해당 작업을 일시 중단합니다.",
                "[Dot callback] When key input is missing, the configuration is unavailable, or more "
                "authorization is needed, explain what is blocked and what the orchestrator must decide. By"
                " default the task pauses for a reply.",
            )
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": tr("질문을 보낸 작업의 agent_id", "agent_id of the task asking the question.")},
                "question": {"type": "string", "description": tr("명확하고 구체적인 질문", "Clear, specific question.")},
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": tr("오케스트레이터나 사용자가 선택할 수 있는 옵션 2~4개(선택 사항)", "Optional 2–4 choices for the orchestrator or user."),
                },
                "blocking": {"type": "boolean", "default": True, "description": tr("답변을 기다리는 동안 중단할지 여부. 기본값은 true입니다.", "Whether to pause for a reply. Defaults to true.")},
                "ack_control_ids": _ACK_CONTROL_PROP,
            },
            "required": ["agent_id", "question"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "agent_complete",
        "title": "Submit Completed Subagent Output",
        "description": (
            tr(
                "[Dot 콜백] 각 작업이 끝날 때 agent_id로 전체 출력, 실제 구성, 실제 상태를 반환합니다. direct 작업에서도 이 도구를 사용하며 dot_reply를 중복해 보내지 않습니다.",
                "[Dot callback] On completion, return the full verbatim output, actual configuration, and "
                "actual status by agent_id. Use this tool for direct tasks too, without a duplicate "
                "dot_reply.",
            )
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": tr("해당 agent_id", "Corresponding agent_id.")},
                "status": {
                    "type": "string",
                    "enum": ["completed", "partial", "failed", "cancelled"],
                    "default": "completed",
                },
                "actual_model": {"type": "string", "description": tr("실제로 사용한 모델 이름", "Model name actually used.")},
                "actual_effort": {"type": "string", "description": tr("실제로 사용한 추론 강도", "Reasoning effort actually used.")},
                "actual_environment": {"type": "string", "description": tr("실제로 사용한 실행 환경(선택 사항)", "Optional execution environment actually used.")},
                "summary": {"type": "string", "description": tr("결론 요약 1~2문장(선택 사항)", "Optional conclusion in 1–2 sentences.")},
                "full_output": {"type": "string", "description": tr(
                    "작업의 전체 원문 출력. 오류와 미완료 항목을 포함하고 축약하거나 재작성하지 마세요.",
                    "Full verbatim task output. Preserve errors and unfinished work without shortening or rewriting.",
                )},
                "artifact_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": tr("결과로 만든 공유 파일 ID 목록(선택 사항)", "Optional list of shared file IDs produced."),
                },
                "ack_control_ids": _ACK_CONTROL_PROP,
            },
            "required": ["agent_id", "status", "actual_model", "actual_effort", "full_output"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "workspace_artifact",
        "title": "Shared Workspace Artifact Store",
        "description": tr(
            "[Dot 콜백] 오케스트레이터와 공유하는 저장소에 파일을 읽고 씁니다. 입력 코드와 로그를 읽거나 패치, 긴 보고서, 이미지를 올릴 수 있습니다.",
            "[Dot callback] Read and write the file store shared with the orchestrator. Read input code or "
            "logs, or upload patches, long reports, or images.",
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "read", "write"]},
                "run_id": {"type": "string", "description": tr("소속 배치 ID", "ID of the run.")},
                "agent_id": {"type": "string", "description": tr("현재 하위 에이전트의 agent_id(선택 사항)", "Optional agent_id of the current subagent.")},
                "artifact_id": {"type": "string", "description": tr("action='read'일 때 필수", "Required for action='read'.")},
                "name": {"type": "string", "description": tr("action='write'일 때 필수 파일 이름(예: fix.patch)", "Required file name for action='write', e.g., fix.patch.")},
                "content": {"type": "string", "description": tr("action='write'일 때 필수", "Required for action='write'.")},
                "encoding": {"type": "string", "enum": ["utf-8", "base64"], "default": "utf-8"},
                "mime_type": {"type": "string", "default": "text/plain; charset=utf-8"},
                "offset": {"type": "integer", "default": 0},
                "limit": {"type": "integer", "default": 40000},
            },
            "required": ["action"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "get_pending_runs",
        "title": "Get Pending Runs & Control Directives",
        "description": tr(
            "[Dot 콜백] 완료되지 않은 배치 상세 정보와 처리할 제어 지시를 가져옵니다. 웹훅 본문이 잘렸거나 연결이 끊겼다가 복구되면 사용하세요.",
            "[Dot callback] Fetch active run details and pending controls. Use when the webhook body is truncated or after reconnecting.",
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": tr("채널 필터(선택 사항)", "Optional channel filter.")},
                "run_id": {"type": "string", "description": tr("특정 배치의 전체 작업 목록만 가져옵니다(선택 사항).", "Optionally fetch only the full task list for the given run.")},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
]

# Fork extensions use the existing authenticated role endpoints.
def studio_tool(name, actions, description):
    fields = {key: {"type": "string"} for key in ("run_id", "agent_id")}
    fields["action"] = {"type": "string", "enum": actions}
    if name == "internal_answer":
        fields.update(question_seq={"type": "integer"}, message={"type": "string"})
    else:
        fields.update(index={"type": "integer"}, data={"type": "string"},
                      part_sha256={"type": "string"})
        if "plan" in actions:
            fields.update(size={"type": "integer"}, sha256={"type": "string"},
                          revision={"type": "string"}, checks={"type": "array", "items": {"type": "string"}},
                          evidence={"type": "object", "additionalProperties": {"type": "string"}})
    return dict(name=name, description=description, inputSchema=dict(
        type="object", properties=fields, required=["action", "run_id", "agent_id"], additionalProperties=False))


ORCHESTRATOR_INSTRUCTIONS += tr("""
네이티브 Ubuntu가 필요한 경우 승인된 Linux 작업자가 이미 있을 때만 local_linux를 요청하세요.
답변을 기다리는 질문은 internal_answer의 status로 확인한 다음 question_seq와 message로 한 번만 답하세요.
알림을 채팅에 복사하지 마세요. 수신 확인은 별도로 검증하세요. 시각 작업에서는 하나의 리비전을 정해
파일 크기(바이트), SHA-256, 검수 항목을 포함한 studio_file 전송을 계획하세요. 승인 전에 파일을 검증하고
가져와 확인하세요. 각 검수 항목에 사용자 승인과 증거를 요구하세요. 기기에서의 검수 결과를 추정하지 마세요.""", """
For native Ubuntu request local_linux only with an existing authorized Linux worker.
For blocking questions use internal_answer status, then answer once with question_seq and message.
Never paste reminders into chat. Check acknowledged separately. For visual work choose one revision,
plan a studio_file transfer with its byte size, SHA-256 and review checks. Verify, retrieve and inspect
before approve. Require the user's approval and evidence for every check. Never infer device QA.""")
DOT_INSTRUCTIONS += tr("""
local_linux에서는 WSL, Windows, Mac, 클라우드로 대체하지 마세요. 네이티브 접근을 확인할 수 없다면 문의하세요.
제어 이벤트가 오면 해당 배치의 get_pending_runs를 조회하고 처리한 ID만 ack_control_ids로 확인하세요.
계획된 studio_file 업로드에는 status를 조회하고 누락된 0부터 시작하는 인덱스의 블록만 base64 데이터와
16진수 part_sha256으로 올린 뒤 진행 상황을 보고하세요. 채팅 알림은 보내지 마세요.""", """
For local_linux never substitute WSL, Windows, Mac or cloud. Ask if native access cannot be verified.
On a control event read get_pending_runs for that run and acknowledge only handled IDs via ack_control_ids.
For a planned studio_file upload read status, put only missing zero-based blocks with base64 data and
hex part_sha256, then report progress. Do not send a chat reminder.""")
ORCHESTRATOR_TOOLS.extend([
    studio_tool("internal_answer", ["status", "answer"],
                tr("답변을 기다리는 최신 질문의 순번과 수신 확인을 조회하거나 네이티브 제어 메시지로 한 번만 답변합니다.",
                   "Read latest blocking question sequence and ACK or answer once via the native control mailbox.")),
    studio_tool("studio_file", ["plan", "status", "put", "verify", "get", "approve", "abandon"],
                tr("배치당 파일 하나입니다. 리비전, 크기, sha256, 검수 항목을 계획하고 블록을 업로드합니다. "
                   "검증 후 파일을 가져오고 일치하는 sha256과 항목별 증거를 첨부해 승인합니다.",
                   "One file per run. Plan revision, size, sha256 and checks. Upload blocks. "
                   "Verify, get, then approve with matching sha256 and evidence keyed by check.")),
])
DOT_WORKER_TOOLS.append(studio_tool("studio_file", ["status", "put", "get"],
                                   tr("승인된 파일의 블록을 인덱스별로 전송합니다. status로 block_size와 누락 인덱스를 확인합니다.",
                                      "Transfer approved file blocks by index. Read status for block_size and missing indices.")))
