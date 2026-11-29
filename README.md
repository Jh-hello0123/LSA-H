# LSA-H (Local Super Agent-Hybrid)

一个专为低显存设备（如 6GB 显卡）设计的轻量级本地 Agent 框架。
Agent 核心纯 Python 标准库编写、无第三方依赖；CLI 界面需 rich。支持本地 Ollama 与云端 OpenAI 兼容接口。
准确来说，就是为本地准备的（否则就不会是单车道了）

## 特性

*   **低显存占用**：单车道串行执行，用完即释放（`keep_alive: 0`）。
*   **多模型路由**：自动将任务拆分，并根据配置的模型池，将子任务派发给不同的模型。
*   **防死循环**：内置拦截器，防止小模型重复写入同一文件、或者空输出瞎编。
*   **安全模式**：支持 `strict`（白名单）、`confirm`（人类审批）、`yolo`（放行）三种 Shell 执行策略。

## 快速开始

命令行入口为 `agent_cli.py`（依赖 rich，先装一下：`python -m pip install rich`）。默认中文，加 `--lang en` 切英文。

### 1. 初始化任务

`python agent_cli.py init --goal "创建一个 test.txt，写入 hello，然后读取验证" --head "qwen2.5-coder:latest" --shell-mode confirm`

### 2. 运行 Agent

全自动跑（最多 10 步）：

`python agent_cli.py auto --steps 10`

或者手动单步推：

`python agent_cli.py next`

### 3. 查看状态

`python agent_cli.py show`

交互式界面（含帮助、语言切换、重置）：

`python agent_cli.py repl`

## 进阶：使用云端 API（未验证）

不跑本地模型，直接接云端（例如硅基流动）：

`python agent_cli.py init --goal "你的任务" --api-provider openai --api-base "https://api.siliconflow.cn/v1" --api-key "sk-xxx" --head "Qwen/Qwen2.5-Coder-32B-Instruct"`

## Thanks

感谢workbuddy,deepseek,kimi，hy4等的帮忙！<br>
感谢endfiled的精神支持！（对了这个H本身是宏山的意思）<br>
以及感谢来看这个项目的各位！<br>
这是我第一个项目，求求给个star吧！<br>

## 部分原仓库

ollama:https://github.com/ollama/ollama

## License

MIT
