#!/usr/bin/env python3
"""Single source of truth for Orchestrator ↔ ChatGPT Dot native subagent specs,
dual-role MCP tool schemas, validation/linting, and natural-language dispatch formatters.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# ---------------- Canonical Models, Efforts & Environments ----------------

ASTRA = "GPT-6.3 Astra"
LEGACY_ASTRA = "GPT-6.2 Astra"

LEGACY_SOL = "GPT-6.2 Sol"
SOL_ALIASES = ("sol", "gpt-6.2 sol", "gpt-6.2-sol", "6.2 sol", "6.2-sol")
LEGACY_SOL_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
RECOMMENDED_EFFORTS = ("medium", "high", "xhigh")
EFFORT_GUIDE = "默认 medium 已足够强；复杂跨模块任务升 high，极难问题才用 xhigh。"
ASTRA_GUIDE = (
    "主力全能执行与创作模型，强于工程编码、根因排查、跨文件重构、算法数学、网页/前端 UI、3D/SVG 与静态视觉设计及独立审查；"
    "重度多镜头视频或复杂动态需提前锁定分镜节奏与转场。"
)
PERSISTENT_GUIDE = "需要持续探索或长程实验时可选 Astra 的 persistent，并附明确停机条件。"

MODEL_SPECS: Dict[str, Dict[str, Any]] = {
    ASTRA: {
        "slug": "gpt-6.3-astra",
        "aliases": ("astra", "gpt-6.3 astra", "gpt-6.3-astra", "6.3 astra", "6.3-astra"),
        "efforts": ("low", "medium", "high", "xhigh", "max", "ultra", "persistent"),
        "recommended_efforts": RECOMMENDED_EFFORTS,
        "context": "272K 标准 / 872K 上限",
        "strengths": ASTRA_GUIDE + EFFORT_GUIDE + PERSISTENT_GUIDE,
    },
    "GPT-6.1 Terra": {
        "aliases": ("terra", "gpt-6.1 terra", "gpt-6.1-terra", "6.1 terra", "6.1-terra"),
        "efforts": ("low", "medium", "high", "xhigh", "max"),
        "recommended_efforts": RECOMMENDED_EFFORTS,
        "context": "standard",
        "strengths": "独立多角度交叉验证与对照备选（不支持 ultra）",
    },
}

ALL_MODELS = tuple(MODEL_SPECS.keys())
ALL_EFFORTS = tuple(dict.fromkeys(e for spec in MODEL_SPECS.values() for e in spec["efforts"]))
MAX_CONCURRENT_SUBAGENTS = 6

ENVIRONMENT_SPECS: Dict[str, Dict[str, str]] = {
    "cloud_computer": {
        "label": "云电脑",
        "desc": (
            "默认运行面：Dot 专属 Debian 13 x86_64 云电脑（9 核 / ~9.7 GiB 内存 / ~18 GiB 盘，无 GPU，非长驻）；"
            "预装 Python、Node/npm、Git、rg、GCC、make、FFmpeg、Chromium。终端出网受限，与本地 Mac / Windows 不自动同步，大文件请走 workspace_artifact。"
        ),
        "dot_phrase": "专属云电脑（Debian 13）",
    },
    "local_mac": {
        "label": "本地 Mac",
        "desc": (
            "直接操作在线且已授权的本地 Mac：可读写指定目录、运行终端与测试（多路并行请分配独立 workdir，纯审查设 read_only）；"
            "涉及登录、系统权限弹窗、发邮件或付款等敏感动作仍需人工确认。"
        ),
        "dot_phrase": "已授权的本地 Mac",
    },
    "local_linux": {
        "label": "Native Linux",
        "desc": "Use the authorized Linux host only. Do not substitute WSL or a cloud machine.",
        "dot_phrase": "Native Linux (local_linux). Stop and ask if the host is unavailable.",
    },
    "local_windows": {
        "label": "本地 Windows",
        "desc": "操作在线且已授权的本地 Windows，支持指定 workdir 和 read_only。无法访问时请报告，不改用 Mac 或云电脑。",
        "dot_phrase": "已授权的本地 Windows（local_windows）",
    },
    "web_browser": {
        "label": "联网浏览",
        "desc": "使用云端公网浏览器检索最新文档、查证公开网页资料（需登录的页面可交由用户接管）。",
        "dot_phrase": "云端联网浏览器",
    },
    "computer_and_web": {
        "label": "云电脑+联网",
        "desc": "结合云端公网浏览器查资料与 Debian 云电脑执行脚本/代码验证。",
        "dot_phrase": "云端浏览器与专属云电脑结合",
    },
    "reasoning": {
        "label": "纯推理",
        "desc": "不开电脑也不联网，纯深度思考、架构审阅、数学推导或方案对比。",
        "dot_phrase": "纯思考分析（无需开电脑或联网）",
    },
    "auto": {
        "label": "自动",
        "desc": "由执行端按任务需要自行选择合适的运行面。",
        "dot_phrase": "按任务需要自动选择运行面",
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
    f"将 2–{MAX_CONCURRENT_SUBAGENTS} 路独立任务放进同一个 spawn_subagents 批次，不拆成多次单路派发。"
    "单个目标需要原生子代理时，可同批安排独立复核或查证。仅轻量单步任务可用 execution_mode='direct' 交给 Dot 直接处理。"
)
TASK_GUIDE = (
    "每路一个可独立验收的目标，显式挂钩用户最终目标与项目规范；写清背景、硬约束、文件边界、单一决定性检查与停机条件，"
    "要求同一路径试两次无新证据就换策略，不过度深挖细枝末节或重复验证。开放探索不给诱导示例，不对执行施压“简短”。"
)

ORCHESTRATOR_INSTRUCTIONS = f"""你是主控调用方，负责任务拆解、判断取舍与最终验收。通过 Dot 通道派发时仅使用免费原生子代理，不使用付费 Codex 或 Work。

## 模型规格与派活要点

- {ASTRA}（272K 标准 / 872K 上限）是{ASTRA_GUIDE}GPT-6.1 Terra 可作独立对照验证。
- {EFFORT_GUIDE}{PERSISTENT_GUIDE}
- {BATCH_GUIDE}
- 每路指定 role、model、effort、environment 和完整 prompt。{TASK_GUIDE}
- 工程任务要求先复用已有组件/接口、直接原地修改；修 Bug 需核查相邻真实用户流程。改现有页面 UI 保留原设计体系；独立审查开新会话且不改文件，提供原始标准、产物与证据，要求给出具体反例。

## 环境与输入

- 默认 cloud_computer 为临时 Debian 13 云电脑，9 核、约 9.7 GiB 内存、18 GiB 磁盘，无 GPU，终端出网受限。
- local_mac（Mac）和 local_windows（Windows）只操作已授权的本地目录。并行写入分配独立 workdir，关键状态原子更新，只停止自己启动的进程。
- web_browser 用于检索，computer_and_web 用于联网加云电脑验证，reasoning 用于纯推理。
- 本地、云电脑和 ChatGPT Library 不自动同步。跨端输入用 workspace_artifact 传递并附 artifact_ids，先移除敏感信息。

## 回收与验收

- 用 wait_subagents 的 any 模式接收更新。用 steer_subagent 答复提问或纠偏。补做已结束的任务时，用 resume_from 指定原 agent_id，在 prompt 中说明缺口。
- 核对 spec_check、实际产物和验证结果。剥去形式包装，核验是否真正推进用户最终目标（不能只看局部测试全绿）；视觉任务查看渲染或回放并试用交互，说明仍未完成或未验证的部分。"""

DOT_INSTRUCTIONS = """你是 Dot 执行端。收到 task.dispatched 后先读执行方式。批次正文被截断时用 get_pending_runs 补齐任务和控制指令，普通对话用 get_pending_tasks。重连后先核对状态，避免重复启动。

- subagent 模式按每路指定的模型、思考强度和环境启动免费原生子代理，原样传递各自的完整提示词和输入。direct 模式由你直接完成，不启动子代理。两种模式都不调用付费 Codex 或 Work。
- 有 agent_id 的任务开始时用 agent_start 报告实际配置。无法满足指定配置时用 agent_ask 告知主控，不自行换模型或降档。
- local_windows 使用已授权的本地 Windows，实际环境回报 local_windows；无法访问时用 agent_ask，不改用 Mac 或云电脑。
- 关键发现可用 agent_progress 上报。需要主控决定时用 agent_ask，及时处理 pending_control 中的答复、补充或取消指令，处理后回传 ack_control_ids。
- 每路结束即用 agent_complete 提交实际配置、真实状态和完整原文。文件用 workspace_artifact 传递。无需等待其他任务或另发合并回复。
- 只有 thread_id 的普通对话用 dot_reply 回复，必要时用 dot_status_update 报告进度。"""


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
        "native_linux": "local_linux",
        "local_ubuntu": "local_linux",
        "mac": "local_mac",
        "local": "local_mac",
        "browser": "web_browser",
        "web": "web_browser",
        "both": "computer_and_web",
        "hybrid": "computer_and_web",
        "think": "reasoning",
        "none": "reasoning",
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
        return [], [], "agents 必须是非空数组（subagent 模式需 2–6 路，direct 模式为 1 路）。"
    if execution_mode == "subagent" and len(agents_raw) < 2:
        return [], [], BATCH_GUIDE
    if len(agents_raw) > MAX_CONCURRENT_SUBAGENTS:
        return [], [], f"单次最多同时派发 {MAX_CONCURRENT_SUBAGENTS} 路原生子代理，当前传入了 {len(agents_raw)} 路，请拆分批次。"

    normalized: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for idx, item in enumerate(agents_raw, 1):
        if not isinstance(item, dict):
            return [], [], f"agents[{idx - 1}] 必须是对象。"

        role = str(item.get("role") or f"agent-{idx}").strip()[:64] or f"agent-{idx}"
        prompt = item.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return [], [], f"agents[{idx - 1}]（{role}）缺少 prompt。"

        direct = execution_mode == "direct"
        model = normalize_model(str(item.get("model") or (ASTRA if direct else "")))
        effort = normalize_effort(str(item.get("effort") or ("medium" if direct else "")))
        if model == LEGACY_ASTRA:
            warnings.append(f"[{role}] {LEGACY_ASTRA} 已升级，本次按 {ASTRA} 派发。")
            model = ASTRA
        if not direct:
            # Preserve explicit requests from older clients without recommending Sol to new ones.
            if model != LEGACY_SOL and model not in MODEL_SPECS:
                return [], [], (
                    f"agents[{idx - 1}]（{role}）的 model '{item.get('model')}' 无效，"
                    f"可选：{', '.join(ALL_MODELS)}。"
                )
            allowed_efforts = LEGACY_SOL_EFFORTS if model == LEGACY_SOL else MODEL_SPECS[model]["efforts"]
            if effort not in allowed_efforts:
                return [], [], (
                    f"agents[{idx - 1}]（{role}）的 effort '{item.get('effort')}' 不适用于 {model}，"
                    f"可选：{', '.join(allowed_efforts)}。"
                )

        env = normalize_env(str(item.get("environment") or "cloud_computer"))
        if env not in ENVIRONMENT_SPECS:
            return [], [], (
                f"agents[{idx - 1}]（{role}）的 environment '{item.get('environment')}' 无效，"
                f"可选：{', '.join(ALL_ENVIRONMENTS)}。"
            )

        workdir = str(item.get("workdir") or "").strip()
        read_only = bool(item.get("read_only", False))
        save_to_library = bool(item.get("save_to_library", False))
        resume_from = str(item.get("resume_from") or "").strip()

        plugins_in = item.get("plugins") or []
        if not isinstance(plugins_in, list):
            return [], [], f"agents[{idx - 1}]（{role}）的 plugins 必须是字符串数组。"
        plugins = [str(p).strip().lower() for p in plugins_in if str(p).strip()]

        arts_in = item.get("artifact_ids") or []
        if not isinstance(arts_in, list):
            return [], [], f"agents[{idx - 1}]（{role}）的 artifact_ids 必须是字符串数组。"
        artifact_ids = [str(a).strip() for a in arts_in if str(a).strip()]

        low_prompt = prompt.lower()
        if env == "cloud_computer":
            if re.search(r"\b(git clone https?://|pip install |npm install |apt-get install )\b", low_prompt):
                warnings.append(f"[{role}] 云电脑终端出网受限，prompt 中的外网拉取/安装命令可能失败，建议改走 artifact 或 computer_and_web。")
            if re.search(r"\b(cuda|nvidia|torch\.cuda|gpu 加速)\b", low_prompt):
                warnings.append(f"[{role}] 云电脑无 GPU，prompt 中提及 CUDA/GPU 可能无法执行。")
        if workdir and env not in LOCAL_ENVIRONMENTS:
            warnings.append(f"[{role}] 指定了 workdir='{workdir}'，但当前环境为 '{env}'（workdir 仅在 local_mac / local_windows / local_linux 下生效）。")
        if any(tag in prompt for tag in ("[CMD]", "[PROMPT_START]", "CODEX_THREAD_ID")):
            warnings.append(f"[{role}] prompt 包含僵硬协议标签或内部标识，建议改为自然语言。")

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
        return "unknown", "尚未报备实际模型与思考强度"

    norm_act_m = normalize_model(act_model) if act_model else ""
    norm_act_e = normalize_effort(act_effort) if act_effort else ""
    diffs: List[str] = []
    if req_model and norm_act_m and norm_act_m.lower() != req_model.lower():
        diffs.append(f"要求 {req_model}，实际 {act_model}")
    if req_effort and norm_act_e and norm_act_e != normalize_effort(req_effort):
        diffs.append(f"强度要求 {req_effort}，实际 {act_effort}")
    if not diffs and (not norm_act_m or not norm_act_e):
        return "unknown", "实际模型或思考强度报备不完整"
    if diffs:
        return "mismatch", "；".join(diffs)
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
        f"任务：{run_title}",
        f"批次 ID：{run_id}",
    ]

    direct = execution_mode == "direct"
    if direct:
        lines.append("执行方式为 direct。请直接完成下方任务，不启动子代理，不调用付费 Codex 或 Work。")
    else:
        lines.append(
            f"执行方式为 subagent。请并行启动以下 {len(subagents)} 路免费原生子代理，不调用付费 Codex 或 Work。"
            "各路按指定的模型、思考强度和运行环境执行，原样传递对应提示词。"
        )

    lines.extend([
        "",
        "按 agent_id 回传。开始时用 agent_start 报告实际模型、强度与环境。无法按指定配置执行时用 agent_ask 告知主控，不自行替换。",
        "关键发现可用 agent_progress 上报。需要主控决定时用 agent_ask，及时处理 pending_control。文件用 workspace_artifact 传递。",
        "结束时用 agent_complete 提交真实状态、实际配置和完整原文。" if direct
        else "每路结束即用 agent_complete 提交真实状态、实际配置和完整原文，无需等待其他路。",
    ])

    for ag in subagents:
        env_info = ENVIRONMENT_SPECS.get(ag["requested_env"], ENVIRONMENT_SPECS["cloud_computer"])
        lines.append("")
        label = "直接任务" if direct else f"子代理 #{ag['slot_index']}"
        lines.append(f"--- {label}：{ag['role']}（agent_id: {ag['id']}）---")
        slug = MODEL_SPECS.get(ag["requested_model"], {}).get("slug")
        suffix = f"（模型 ID：{slug}）" if slug else ""
        lines.append(f"模型与强度：{ag['requested_model']} · {ag['requested_effort']}{suffix}")
        env_desc = env_info["dot_phrase"]
        if ag["requested_env"] in LOCAL_ENVIRONMENTS and ag.get("workdir"):
            env_desc += f"，工作目录：{ag['workdir']}"
        if ag.get("read_only"):
            env_desc += "（仅只读审查，不修改文件）"
        lines.append(f"运行面：{env_desc}")
        if ag.get("plugins"):
            lines.append(f"可按需调用的插件：{', '.join(ag['plugins'])}")
        if ag.get("save_to_library"):
            lines.append("归档要求：完成后顺手将定稿或大产物存一份到 ChatGPT Library（勿存密钥），并在结果中注明名称或链接。")
        if ag.get("input_artifacts"):
            art_strs = []
            for aid in ag["input_artifacts"]:
                am = artifact_meta.get(aid)
                if am:
                    art_strs.append(f"{aid}（{am['name']}，{am['size_bytes']} bytes）")
                else:
                    art_strs.append(aid)
            lines.append(f"附带输入文件（通过 workspace_artifact 读取）：{', '.join(art_strs)}")
        if ag.get("resume_from") and ag["resume_from"] in resume_contexts:
            lines.append(f"上一轮结果背景（承接 {ag['resume_from']}）：")
            lines.append(resume_contexts[ag["resume_from"]])
        lines.append("任务正文：" if direct else "完整提示词（请原样交给该子代理）：")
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
    who = "用户" if created_by == "human" else "主控"
    action_zh = {"steer": "补充指令", "answer": "答复提问", "cancel": "取消任务"}.get(action, action)
    target = f"任务「{agent_role}」（{agent_id}）" if agent_id else "本批次全部运行中任务"
    lines = [
        f"来自{who}的{action_zh}：",
        f"批次：{run_title}（{run_id}）",
        f"对象：{target}",
    ]
    if action == "cancel":
        lines.append("请停止指定任务的后续执行，不再启动新任务，并按对应 agent_id 调用 agent_complete 标记为 cancelled。")
        if message:
            lines.append(f"说明：{message}")
    else:
        lines.append("")
        lines.append(message)
        if artifact_ids:
            lines.append(f"\n新增共享文件（通过 workspace_artifact 读取）：{', '.join(artifact_ids)}")
        lines.append("\n请结合以上内容继续执行，完成后照常通过 agent_complete 提交完整原文。")
    if control_ids:
        lines.append(f"（处理后请在回调的 ack_control_ids 中带上：{', '.join(control_ids)}）")
    return "\n".join(lines).strip()


# ---------------- Dual-Role MCP Tool Schemas ----------------

ORCHESTRATOR_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "spawn_subagents",
        "title": "Spawn Dot Native Subagents",
        "description": (
            "通过 Dot 派发任务，只用免费原生子代理，不使用付费 Codex 或 Work。"
            + BATCH_GUIDE + " 大文件用 workspace_artifact 上传，再传入 artifact_ids。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_title": {"type": "string", "description": "简明清晰的批次标题，将展示在实时对话侧栏"},
                "agents": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_CONCURRENT_SUBAGENTS,
                    "description": "任务清单：subagent 模式必须传入 2–6 个独立子代理任务（合并在同一批次派发）；direct 模式传入 1 项。",
                    "items": {
                        "type": "object",
                        "properties": {
                            "role": {"type": "string", "description": "简洁的角色名称，如 根因排查 / 代码审阅 / 基准测试"},
                            "model": {
                                "type": "string",
                                "enum": list(ALL_MODELS),
                                "default": ASTRA,
                                "description": f"{ASTRA}（272K 标准 / 872K 上限）是{ASTRA_GUIDE}GPT-6.1 Terra 可用于独立对照验证。",
                            },
                            "effort": {
                                "type": "string",
                                "enum": list(ALL_EFFORTS),
                                "default": "medium",
                                "description": EFFORT_GUIDE + PERSISTENT_GUIDE + "Astra 还支持 ultra。",
                            },
                            "environment": {
                                "type": "string",
                                "enum": list(ALL_ENVIRONMENTS),
                                "default": "cloud_computer",
                                "description": (
                                    "运行面：cloud_computer（默认 Debian 13 云电脑，9 核/9.7G/18G，无 GPU，终端出网受限）；"
                                    "local_mac / local_windows / local_linux（已授权本地 Mac / Windows / Linux，配合 workdir/read_only）；"
                                    "web_browser（公网浏览器）；computer_and_web（联网+云电脑）；"
                                    "reasoning（纯深度思考，不开电脑不联网）；auto（自动）。"
                                ),
                            },
                            "workdir": {"type": "string", "description": "可选：仅 local_mac / local_windows / local_linux 生效，指定工作目录或并行隔离目录。"},
                            "read_only": {"type": "boolean", "default": False, "description": "可选：声明仅只读审查，不修改文件。"},
                            "plugins": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": f"可选：按需启用的 Dot 插件（如 {', '.join(KNOWN_PLUGINS)}）。",
                            },
                            "artifact_ids": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "可选：传递给该子代理的共享文件 ID 列表。",
                            },
                            "save_to_library": {
                                "type": "boolean",
                                "default": False,
                                "description": "可选：完成后顺手将定稿或大产物保存到 ChatGPT Library（100GB，勿存密钥）。",
                            },
                            "resume_from": {
                                "type": "string",
                                "description": "可选：承接某个已结束子代理的 agent_id 继续下一轮。",
                            },
                            "prompt": {
                                "type": "string",
                                "description": "原样传递的完整任务说明。" + TASK_GUIDE,
                            },
                        },
                        "required": ["role", "model", "effort", "prompt"],
                    },
                },
                "execution_mode": {
                    "type": "string",
                    "enum": ["subagent", "direct"],
                    "default": "subagent",
                    "description": "默认 subagent 在同一批次启动原生子代理。仅轻量单步任务可用 direct 由 Dot 直接完成。",
                },
                "channel": {"type": "string", "default": "default", "description": "可选通道名，默认 default"},
                "wait_seconds": {
                    "type": "integer",
                    "default": 0,
                    "description": "可选：派发后顺手等待的秒数（0–45）；0 表示立即返回 run_id 与 agent_ids。",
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
            "查询或阻塞等待指定批次/子代理的最新状态、配置核验（spec_check）、时间线更新、"
            "阻塞提问（needs_input）及已完成子代理的完整原文与产出文件。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "批次 ID（与 agent_ids 至少提供一个）"},
                "agent_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：只关注指定的 agent_id 列表。",
                },
                "wait_mode": {
                    "type": "string",
                    "enum": ["poll", "any", "all"],
                    "default": "poll",
                    "description": "poll 立即返回快照；any 任一子代理有更新/提问/完成即返回；all 等待全部结束或超时。",
                },
                "wait_seconds": {
                    "type": "integer",
                    "default": 0,
                    "description": "wait_mode 为 any 或 all 时的最大等待秒数（0–45）。",
                },
                "since_seq": {
                    "type": "integer",
                    "default": 0,
                    "description": "可选：仅在出现大于 since_seq 的新事件时唤醒，配合 wait_mode='any' 实现增量等待。",
                },
                "include_prompts": {"type": "boolean", "default": False, "description": "是否回显原始提示词，默认 false 以节省上下文。"},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
    {
        "name": "steer_subagent",
        "title": "Steer, Answer or Cancel Subagent",
        "description": (
            "中途干预运行中的子代理：回复 agent_ask 提问、发送纠偏/补充指令，或取消执行。"
            "同时写入控制信箱（Dot 下次回调自动带回）并立即推送 Webhook。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "所属批次 ID（传了 agent_id 时可省略）"},
                "agent_id": {"type": "string", "description": "可选：指定单个子代理；留空则作用于该批次全部未结束子代理"},
                "action": {
                    "type": "string",
                    "enum": ["steer", "answer", "cancel"],
                    "description": "steer 补充指令/纠偏；answer 回复提问；cancel 取消执行。",
                },
                "message": {"type": "string", "description": "具体的答复、补充说明或取消原因"},
                "artifact_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：随本次指令新附带的共享文件 ID。",
                },
                "force": {
                    "type": "boolean",
                    "default": False,
                    "description": "可选：仅 action='cancel' 时生效；设为 true 立即强制标记为 cancelled 并释放并发槽位。",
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
            "跨端共享文件存储（独立落盘，避免撑爆 Webhook 或对话上下文）："
            "支持写入代码、diff、日志或二进制（write），列出文件（list），以及按偏移切片读取（read）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "read", "write"], "description": "操作类型"},
                "run_id": {"type": "string", "description": "可选：关联的批次 ID（派单前上传可留空或传 'shared'）"},
                "artifact_id": {"type": "string", "description": "action='read' 时必填"},
                "name": {"type": "string", "description": "action='write' 时必填，如 repo.patch 或 spec.md"},
                "content": {"type": "string", "description": "action='write' 时必填（utf-8 文本或 base64 字符串）"},
                "encoding": {"type": "string", "enum": ["utf-8", "base64"], "default": "utf-8"},
                "mime_type": {"type": "string", "default": "text/plain; charset=utf-8"},
                "offset": {"type": "integer", "default": 0, "description": "action='read' 时的起始字符偏移"},
                "limit": {"type": "integer", "default": 40000, "description": "action='read' 时的最大读取字符数（上限 120000）"},
            },
            "required": ["action"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "list_subagents",
        "title": "List Subagent Pool & Recent Runs",
        "description": "查看当前 6 路并发槽位占用、近期任务批次列表、Dot 在线订阅状态及可选的模型/环境能力字典。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 15, "description": "返回最近批次数量（1–50）"},
                "status": {"type": "string", "default": "all", "description": "筛选：all / active / needs_input / completed"},
                "include_runtime_specs": {"type": "boolean", "default": False, "description": "是否附上完整的模型与运行面规格"},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
    },
]

_ACK_CONTROL_PROP = {
    "type": "array",
    "items": {"type": "string"},
    "description": "可选：本次已处理完成的 pending_control 指令 ID 列表。",
}

DOT_WORKER_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "agent_start",
        "title": "Report Subagent Started",
        "description": (
            "[Dot 回调] 每路任务开始时调用，报告实际模型、思考强度与运行环境，不照抄请求值。"
            "返回值中的 pending_control 如有主控新指令，请立即处理。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "任务正文里的 agent_id"},
                "actual_model": {"type": "string", "description": f"实际启动的完整模型名或 ID，如 {ASTRA} 或 gpt-6.3-astra"},
                "actual_effort": {"type": "string", "description": "实际使用的思考强度，如 medium。按实际值回报"},
                "actual_environment": {"type": "string", "description": "可选：实际运行环境（cloud_computer / local_mac / local_windows / local_linux / web_browser / reasoning 等）"},
                "note": {"type": "string", "description": "可选：简短补充说明"},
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
            "[Dot 回调] 可选调用：仅当出现实质性的阶段成果、脚本实测数据或关键发现时上报，避免重复复述题目；"
            "返回值同步附带最新 pending_control。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "对应的 agent_id"},
                "kind": {
                    "type": "string",
                    "enum": ["milestone", "partial_output", "tool_result", "note"],
                    "default": "milestone",
                },
                "summary": {"type": "string", "description": "一句话说明实际发现或阶段结果"},
                "content": {"type": "string", "description": "可选：阶段详细内容或局部产出原文"},
                "artifact_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：本阶段新写入共享存储的文件 ID",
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
            "[Dot 回调] 缺少关键输入、指定配置不可用或需扩大授权时，说明具体阻碍和需要主控决定的事项。默认暂停该路等待答复。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "提问的任务 agent_id"},
                "question": {"type": "string", "description": "清晰具体的问题"},
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：供主控或用户直接选择的 2–4 个方案",
                },
                "blocking": {"type": "boolean", "default": True, "description": "是否暂停等待答复，默认 true"},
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
            "[Dot 回调] 每路结束即按 agent_id 回传完整原文、实际配置和真实状态。direct 任务同样使用此工具，不重复发送 dot_reply。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "对应的 agent_id"},
                "status": {
                    "type": "string",
                    "enum": ["completed", "partial", "failed", "cancelled"],
                    "default": "completed",
                },
                "actual_model": {"type": "string", "description": "实际使用的模型名称"},
                "actual_effort": {"type": "string", "description": "实际使用的思考强度"},
                "actual_environment": {"type": "string", "description": "可选：实际使用的运行面"},
                "summary": {"type": "string", "description": "可选：1–2 句结论摘要"},
                "full_output": {"type": "string", "description": "该路任务的完整输出原文，保留错误和未完成事项，不精简或改写"},
                "artifact_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：产出的共享文件 ID 列表",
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
        "description": "[Dot 回调] 读写与主控共享的文件存储（读取输入代码/日志，或上传补丁、长报告、图片）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "read", "write"]},
                "run_id": {"type": "string", "description": "所属批次 ID"},
                "agent_id": {"type": "string", "description": "可选：当前子代理 agent_id"},
                "artifact_id": {"type": "string", "description": "action='read' 时必填"},
                "name": {"type": "string", "description": "action='write' 时必填，如 fix.patch"},
                "content": {"type": "string", "description": "action='write' 时必填"},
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
        "description": "[Dot 回调] 拉取当前未完成的批次详情与待处理控制指令（Webhook 正文截断或断线重连后使用）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "可选通道过滤"},
                "run_id": {"type": "string", "description": "可选：只获取指定批次的完整任务清单"},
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


ORCHESTRATOR_INSTRUCTIONS += """
For native Ubuntu request local_linux only with an existing authorized Linux worker.
For blocking questions use internal_answer status, then answer once with question_seq and message.
Never paste reminders into chat. Check acknowledged separately. For visual work choose one revision,
plan a studio_file transfer with its byte size, SHA-256 and review checks. Verify, retrieve and inspect
before approve. Require the user's approval and evidence for every check. Never infer device QA."""
DOT_INSTRUCTIONS += """
For local_linux never substitute WSL, Windows, Mac or cloud. Ask if native access cannot be verified.
On a control event read get_pending_runs for that run and acknowledge only handled IDs via ack_control_ids.
For a planned studio_file upload read status, put only missing zero-based blocks with base64 data and
hex part_sha256, then report progress. Do not send a chat reminder."""
ORCHESTRATOR_TOOLS.extend([
    studio_tool("internal_answer", ["status", "answer"],
                "Read latest blocking question sequence and ACK or answer once via the native control mailbox."),
    studio_tool("studio_file", ["plan", "status", "put", "verify", "get", "approve", "abandon"],
                "One file per run. Plan revision, size, sha256 and checks. Upload blocks. Verify, get, then approve with matching sha256 and evidence keyed by check."),
])
DOT_WORKER_TOOLS.append(studio_tool("studio_file", ["status", "put", "get"],
                                   "Transfer approved file blocks by index. Read status for block_size and missing indices."))
