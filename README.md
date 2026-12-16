# DotMCP Studio

Finish one visual task at a time. Send instructions through DotMCP, resume large transfers, and review the result before sign-off.

시각 작업을 한 건씩 끝냅니다. DotMCP로 지시를 보내고, 대용량 파일은 이어받고, 결과를 검수한 뒤 작업을 마칩니다.

Windows · macOS · Native Linux

[Workflow · 사용법](STUDIO.md) · [Upstream · 원본](https://github.com/gulagala001/DotMCP)

---

# DotMCP

**有了 DotMCP，主代理就能像调用本地子代理一样，通过 MCP 调用 ChatGPT Dot 的原生子代理。**

主代理可以让多个子代理同时在不同环境里工作，再把结果带回当前对话。比如排查一个升级后才出现的问题，你可以直接说：

> 派一个子代理在本地项目里跑失败的测试，一个在干净的云电脑里用最小示例复现，再派一个用浏览器查新版文档。你把三边的结果对照一下，看看问题出在哪。

[下载源码](https://github.com/gulagala001/DotMCP/archive/refs/heads/main.zip) · [安装与连接](docs/setup.md)

**首次安装**：先在 ChatGPT 网页版打开 **Plugins（插件）→ ＋ → Add custom MCP server**。[查看填写示例](docs/setup.md#连接-chatgpt-中的-dot)。只运行 `codex mcp add` 不会把插件添加到 ChatGPT。

## 子代理可以在哪里工作？

- **本地 Mac 或 Windows**：在已授权的项目目录里读写代码、运行测试。
- **云电脑**：独立运行脚本、搭建测试环境，也可以配合浏览器边查资料边验证。
- **云端浏览器**：查阅官方文档、核对版本变化。
- **纯推理**：不联网、不开电脑，独立审阅方案或推导问题。

主代理可以为每个子代理指定环境，也可以让 Dot 自行选择。实际可用环境取决于账号和已连接的工具。**本地执行需要另行连接并授权电脑控制工具**，DotMCP 不包含该组件。

## 让主代理带两个子代理审代码

在项目里，直接对主代理说：

> 用 DotMCP 调两个子代理审一下购物车这次改动。一个检查原来的功能有没有受影响，另一个找漏测的场景。你对照代码复核一遍，按优先级告诉我合并前要改什么。

主代理可以把相关文件发给两个子代理，同时跟进两边的进度。想看它们各自做到了哪一步，可以打开[本地面板](http://127.0.0.1:18787/chat)。以下截图使用演示数据。

![购物车代码审查中，兼容性检查仍在运行，测试覆盖正在等待答复](docs/images/tasks.png)

负责测试的子代理问要不要覆盖网络超时后的重试。主代理可以直接答复，你也可以在面板里补充要求。兼容性检查会继续进行。

![在侧栏里请子代理补测网络超时后的自动重试](docs/images/reply.png)

## 主代理可以调用哪些功能

- **分配任务**：一次最多派 6 路，分别指定模型、思考强度和执行环境。
- **跟进进度**：查看每一路的回复，回答追问，随时补充要求或取消任务。
- **收发文件**：把资料交给指定的子代理，下载它交回的文件。

你还可以在本地面板回看历史对话，或把整段对话导出为 Markdown。

![深色模式下回看 Dot 给出的购物车测试清单](docs/images/chat.png)

## 开始使用

准备一个能用 Dot 原生子代理和 MCP 事件订阅的 ChatGPT 账号，以及支持 MCP 的本地客户端。按[安装指南](docs/setup.md)连接一次，以后在项目目录运行 `uv run dot.py` 即可启动。

默认使用 Tailscale Funnel，也可以选 ngrok。无需购买服务器或域名。DotMCP 本身不调用付费推理 API，可用模型和额度取决于你的账号。
