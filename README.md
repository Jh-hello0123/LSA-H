# LSA-H (Local Super Agent - Hybrid)

一个专为低显存设备（如 6GB 显卡）设计的轻量级本地 Agent 框架。
Agent 核心纯 Python 标准库编写、无第三方依赖；CLI 界面需 `rich`。支持本地 Ollama 与云端 OpenAI 兼容接口。
准确来说，就是为本地准备的（否则就不会是单车道了）。

## 目录结构

| 文件 | 作用 |
| --- | --- |
| `agent_core.py` | 唯一核心实现：五阶段循环、模型路由、工具调用、Shell 安全策略、状态原子写入 |
| `agent_cli.py` | 可选 `rich` 交互界面：启动横幅、状态面板、彩色命令输出，按 `--lang` 调用核心 |
| `agent_data/zh.json`、`en.json` | 中英文语言包：提示词、文案、错误与日志标记，键集合一一对应 |

运行时在 `agent_data/.superagent.json` 生成状态文件；采用临时文件 + `os.replace` 原子替换，中途中断不会留下截断的 JSON。

## 特性

*   **低显存占用**：单车道串行执行，一次只跑一个模型，Ollama 请求固定 `keep_alive: 0`，用完即释放。
*   **主脑 + 工人**：`--head` 指定主脑模型负责拆任务、规划与评审，`--pool` 指定从 AI 模型池轮流执行子任务。
*   **逻辑与文案分离**：中英文共用一份核心代码，切换语言只加载对应语言包。
*   **防死循环**：重复写入拦截、写入失败熔断、任务队列强约束、done 答案保护，专治小模型抽风。
*   **Shell 三级安全**：`strict`（白名单）、`confirm`（人工审批）、`yolo`（放行）三种执行策略。
*   **本地 / 云端双栈**：同时支持 Ollama `/api/chat` 与 OpenAI 兼容 `/chat/completions`。
*   **状态可续跑**：`next` 单步、`auto` 连跑、`show` 查看完整上下文，随时接上。

## 安装

```bash
python -m pip install rich   # 仅 agent_cli.py 需要
```

`agent_core.py` 不需要任何第三方库。跑本地模型需已启动 Ollama（默认 `http://127.0.0.1:11434`）；加 `--mock` 可完全离线演练。

## 快速开始

默认中文，加 `--lang en` 切英文。

### 1. 初始化任务

```bash
python agent_cli.py init --goal "创建一个 test.txt，写入 hello，然后读取验证" --head "qwen2.5-coder:latest" --shell-mode confirm
```

指定从 AI 模型池（逗号分隔，多个模型轮流干执行活）：

```bash
python agent_cli.py init --goal "写个任务" --head "qwopus" --pool "deepseek,qwen"
```

离线模拟（不连任何模型）：在任意 `init` 命令后加 `--mock`。

### 2. 运行 Agent

全自动跑（最多 10 步）：

```bash
python agent_cli.py auto --steps 10
```

或者手动单步推：

```bash
python agent_cli.py next
```

### 3. 查看与交互

```bash
python agent_cli.py show
```

交互式界面（含启动横幅、环境面板、帮助、语言与状态切换、重置）：

```bash
python agent_cli.py repl
```

`repl` 内输入 `help` 查看当前语言的命令说明与示范指令；带空格的参数请使用英文双引号包裹。

### 不用 rich 直接跑核心

```bash
python agent_core.py --lang zh init --mock --goal "列出目录并给出简报"
python agent_core.py --lang zh auto --steps 30
```

## 参数速查

| 参数 | 说明 |
| --- | --- |
| `--goal` | 任务目标（`init` 必填） |
| `--head` | 主脑模型名（规划与评审） |
| `--pool` | 从 AI 模型池，逗号分隔，如 `"deepseek,qwen"` |
| `--no-sub` / `--join` | 关闭从 AI / 让主脑也加入模型池 |
| `--shell-mode` | `strict` / `confirm`（默认）/ `yolo` |
| `--api-provider` | `ollama`（默认）/ `openai` |
| `--api-base` / `--api-key` | OpenAI 兼容接口地址与密钥 |
| `--max` / `--steps` | 最大迭代轮次 / 本次推进步数 |
| `--gpu` / `--reserve` | 手动指定显存总量与预留量（MB），用于显存估算 |
| `--config` | 从 JSON 配置文件读取默认参数 |
| `--mock` | 离线模拟模式，不调用任何模型 |
| `--state` | 自定义状态文件路径 |
| `--lang` | `zh`（默认）/ `en`，切换提示词与输出语言 |

## Shell 安全模式

| 模式 | 行为 |
| --- | --- |
| `strict` | 仅放行白名单命令（`python/pip/dir/ls/type/cat/echo/git`），禁止管道、重定向与危险调用 |
| `confirm` | 每条命令执行前人工输入 `y` 确认，其它输入一律拒绝（默认） |
| `yolo` | 直接放行，仅拦截 `format C:` 这类格式化盘符操作 |

## 进阶：使用云端 API（未验证）

不跑本地模型，直接接云端 OpenAI 兼容接口（例如硅基流动）：

```bash
python agent_cli.py init --goal "你的任务" --api-provider openai --api-base "https://api.siliconflow.cn/v1" --api-key "sk-xxx" --head "Qwen/Qwen2.5-Coder-32B-Instruct"
```

注意：`--api-key` 会明文写入状态文件 `agent_data/.superagent.json`，请勿把该文件提交到仓库。

## Thanks

感谢workbuddy,deepseek,kimi，hy4等的帮忙！<br>
感谢endfiled的精神支持！（对了这个H本身是宏山的意思）<br>
以及感谢来看这个项目的各位！<br>
这是我第一个项目，求求给个star吧！<br>

## 部分原仓库

ollama:https://github.com/ollama/ollama

## License

MIT
