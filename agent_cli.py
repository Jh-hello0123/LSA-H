#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 Agent 的 rich 命令行界面：中英文版本共用，状态面板与流式步骤输出。"""

import argparse
import json
import os
import py_compile
import re
import shlex
import subprocess
import sys

try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.prompt import Confirm, Prompt
    from rich.table import Table
    from rich.text import Text
except ImportError:
    raise SystemExit("缺少 rich，请先退出，后执行：python -m pip install rich")

C = Console()
HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = {"zh": "local_super_agent_zh.py", "en": "local_super_agent_en.py"}
BOOL_FLAGS = {"mock", "no-sub", "join", "no-handoff"}
BANNER = """

██         ██████     ████              ██    ██
██        ███   ██   ██  ██             ██    ██
██        ██        ██    ██            ██    ██
██         ██████   ████████  ████████  ████████
██             ███  ██    ██            ██    ██
██        ██   ███  ██    ██            ██    ██
████████   ██████   ██    ██            ██    ██
"""
GRADIENT = ("bold cyan", "cyan", "bright_cyan", "bold bright_cyan", "cyan",
            "bright_cyan", "bold cyan", "cyan", "bold bright_cyan")
STYLES = {
    "plan": "cyan", "action": "green", "observe": "blue", "reflect": "magenta",
    "final": "bold green", "思考": "yellow", "thought": "yellow", "交接": "dim",
    "handoff": "dim", "警告": "yellow", "warn": "yellow", "错误": "bold red", "error": "bold red",
}
TXT = {
    "zh": {"title": "Agent 状态", "goal": "目标", "phase": "阶段", "round": "轮次", "status": "状态",
           "done": "完成", "running": "进行中", "head": "头部AI", "sub": "从AI", "shell": "shell 模式",
           "brief": "简报", "tasks": "任务", "handoffs": "交接", "final": "最终输出", "none": "无",
           "on": "启用", "off": "关闭", "env": "环境面板", "lang": "当前语言", "cmd": "命令面板"},
    "en": {"title": "Agent status", "goal": "Goal", "phase": "Phase", "round": "Round", "status": "Status",
           "done": "done", "running": "running", "head": "Head model", "sub": "Sub-agents", "shell": "shell mode",
           "brief": "Brief", "tasks": "Tasks", "handoffs": "Handoffs", "final": "Final answer", "none": "none",
           "on": "on", "off": "off", "env": "Environment", "lang": "Language", "cmd": "Commands"},
}
HELP = {
    "zh": {
        "title": "帮助 / 使用说明", "cmd": "命令", "desc": "说明", "examples_title": "示范指令",
        "rows": (
            ("init", "初始化新任务，需配合 --goal 指定目标"),
            ("--head <模型名>", "指定主脑模型（规划与评审）"),
            ("--pool <模型1,模型2>", "指定从 AI 模型池（干苦力的工人）"),
            ("next", "推进一步"),
            ("auto [n]", "连续推进 n 步，默认 30 步"),
            ("show", "查看完整状态与最终输出"),
            ("reset", "删除状态文件，执行前需确认"),
            ("lang zh|en", "切换 Agent 语言版本"),
            ("state <路径>", "切换状态文件"),
            ("help", "显示当前语言的帮助"),
            ("exit", "退出交互界面"),
        ),
        "examples": (
            "init --mock --goal \"列出目录并给出简报\"",
            "init --goal \"写个带空格的 任务\" --head xxx",
            "init --goal \"写个任务\" --head \"qwopus\" --pool \"deepseek,qwen\"",
            "auto 30",
            "show",
            "repl",
        ),
        "tip": "提示：带空格的参数请使用英文引号包裹",
    },
    "en": {
        "title": "Help / Usage", "cmd": "Command", "desc": "Description", "examples_title": "Examples",
        "rows": (
            ("init", "Initialize a new task; supply the goal with --goal"),
            ("--head <model>", "Specify the brain model (planning and review)"),
            ("--pool <model1,model2>", "Specify the sub-AI model pool (the workers)"),
            ("next", "Advance one step"),
            ("auto [n]", "Advance n steps, 30 by default"),
            ("show", "Show full state and the final answer"),
            ("reset", "Delete the state file after confirmation"),
            ("lang zh|en", "Switch the agent language"),
            ("state <path>", "Switch the state file"),
            ("help", "Show help in the current language"),
            ("exit", "Exit the interactive interface"),
        ),
        "examples": (
            "init --mock --goal \"List the directory and report\"",
            "init --goal \"A task with spaces\" --head xxx",
            "init --goal \"A task\" --head \"qwopus\" --pool \"deepseek,qwen\"",
            "auto 30",
            "show",
            "repl",
        ),
        "tip": "Tip: wrap arguments containing spaces in double quotes",
    },
}
LINE = re.compile(r"^\s*\[([^\]]+)\]\s*(.*)$")


def script(lang):
    p = os.path.join(HERE, SCRIPTS[lang])
    if not os.path.exists(p):
        raise SystemExit(f"找不到脚本：{p}")
    try:
        py_compile.compile(p, doraise=True)
    except py_compile.PyCompileError as exc:
        C.print(Text(f"子脚本语法错误：{exc.msg}", style="bold red"))
        sys.exit(1)
    return p

def state_of(state):
    return os.path.abspath(os.path.join(HERE, state)) if state else os.path.join(HERE, "agent_data", ".superagent.json")

def emit(line):
    line = line.rstrip("\n")
    if not line.strip():
        return
    m = LINE.match(line)
    if m:
        key, body = m.group(1), m.group(2)
        C.print(Text(key + " ", style="bold " + STYLES.get(key, "cyan")), Text(body), sep="")
    else:
        C.print(Text(line, style=STYLES["error"] if line.startswith(("错误", "error:")) else None))

def call(lang, state, cmd, extra=()):
    args = [sys.executable, "-X", "utf8", script(lang), cmd, "--state", state_of(state), *extra]
    p = subprocess.Popen(args, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    for line in p.stdout:
        emit(line)
    return p.wait()

def load(state):
    path = state_of(state)
    if not os.path.exists(path):
        raise SystemExit(f"未初始化：{path}")
    return json.load(open(path, encoding="utf-8"))

def banner():
    t = Text()
    for line, style in zip(BANNER.strip("\n").split("\n"), GRADIENT):
        t.append(line.rstrip() + "\n", style=style)
    C.print(t, justify="center")
    C.print(Text("Local Super Agent - Hybrid", style="bold yellow"), justify="center")

def env_table(lang, state):
    try:
        s = load(state)
    except SystemExit:
        s = {}
    t = TXT[lang]
    pool = s.get("pool") or []
    table = Table(title=t["env"], box=box.ROUNDED, show_header=False, padding=(0, 2),
                  title_style="bold cyan", border_style="cyan")
    rows = (
        (t["lang"], lang.upper()),
        (t["head"], str(s.get("models", {}).get("head", "-"))),
        (t["sub"], str(pool) if s.get("sub") and pool else "-"),
        (t["shell"], str(s.get("shell_mode", "-"))),
    )
    for k, v in rows:
        table.add_row(Text(k, style="bold cyan"), Text(v, style="green" if v != "-" else "dim"))
    C.print(table)

def commands(lang):
    init_desc = ("  初始化任务 (支持 --head 和 --pool 参数)\n" if lang == "zh"
                 else "  Initialize task (supports --head and --pool)\n")
    t = Text.assemble(
        ("init", "bold magenta"), (init_desc, "white"),
        ("next", "bold green"), ("  推进一步\n", "white"),
        ("auto [n]", "bold cyan"), ("  连续推进\n", "white"),
        ("show", "bold blue"), ("  查看完整状态\n", "white"),
        ("reset", "bold red"), ("  删除状态\n", "white"),
        ("lang", "bold yellow"), ("  zh|en 切换语言\n", "white"),
        ("state", "bold bright_cyan"), ("  <路径> 切换状态文件\n", "white"),
        ("help", "bold white"), ("  中英双语帮助\n", "white"),
        ("exit", "dim"), ("  退出", "white"),
    )
    C.print(Panel(t, title=TXT[lang]["cmd"], border_style="cyan", box=box.ROUNDED))

def help_table(lang):
    h = HELP[lang]
    table = Table(title=h["title"], box=box.ROUNDED, border_style="cyan", show_lines=True)
    table.add_column(h["cmd"], style="bold green")
    table.add_column(h["desc"], style="yellow" if lang == "zh" else "cyan")
    for cmd, desc in h["rows"]:
        table.add_row(cmd, desc)
    C.print(table)
    C.print(Panel(Text("\n".join(h["examples"]), style="green"),
                  title=h["examples_title"], border_style="green", box=box.ROUNDED))
    C.print(Text(h["tip"], style="bold yellow"))

def view(lang, state):
    s = load(state)
    t = TXT[lang]
    table = Table(title=t["title"], show_header=False, box=None, padding=(0, 2))
    for k, v in ((t["goal"], s["goal"]), (t["phase"], f"{s['phase']} / {t['round']} {s['i']}"),
                 (t["status"], t["done"] if s["done"] else t["running"]), (t["head"], s["models"]["head"]),
                 (t["sub"], f"{t['on'] if s['sub'] else t['off']} {s['pool']}"),
                 (t["shell"], s.get("shell_mode", "confirm"))):
        table.add_row(k, Text(str(v)))
    C.print(table)
    C.print(Panel(Text(s["brief"]), title=t["brief"], border_style="cyan"))
    todo = [f"{x['status']} {x['text']}" for x in s.get("tasks", [])]
    C.print(Panel(Text("\n".join(todo) or t["none"]), title=t["tasks"], border_style="blue"))
    hands = [f"#{h['step']} {h['from']}→{h['to']} {h['subtask']}" for h in s["handoffs"][-5:]]
    if hands:
        C.print(Panel(Text("\n".join(hands)), title=t["handoffs"], border_style="magenta"))
    if s.get("final"):
        C.print(Panel(Text(s["final"]), title=t["final"], border_style="green"))

def reset(state):
    path = state_of(state)
    if not Confirm.ask(f"删除状态文件 {path}？"):
        C.print(Text("已取消", style="yellow"))
        return
    if os.path.exists(path):
        os.remove(path)
    C.print(Text("已重置", style="green"))

def init(a, lang):
    extra = ["--goal", a.goal]
    for name in ("role", "root", "config", "url", "head", "pool", "shell-mode", "api-provider",
                 "api-base", "api-key", "max", "gpu", "reserve"):
        v = getattr(a, name.replace("-", "_"), None)
        if v is not None:
            extra += ["--" + name, str(v)]
    for flag in ("mock", "no_sub", "join", "no_handoff"):
        if getattr(a, flag):
            extra.append("--" + flag.replace("_", "-"))
    rc = call(lang, a.state, "init", extra + a.extra)
    if not rc:
        view(lang, a.state)
    return rc

def parse_init(args):
    extra = []
    goal = ""
    i = 0
    while i < len(args):
        x = args[i]
        if x.startswith("--goal="):
            goal = x.split("=", 1)[1]
            i += 1
        elif x == "--goal":
            goal = args[i + 1] if i + 1 < len(args) else ""
            i += 2
        elif x.startswith("--"):
            name = x[2:]
            if name in BOOL_FLAGS:
                extra.append(x)
                i += 1
            elif i + 1 < len(args):
                extra += [x, args[i + 1]]
                i += 2
            else:
                extra.append(x)
                i += 1
        else:
            goal = (goal + " " + x).strip()
            i += 1
    return goal, extra

def repl(lang, state):
    banner()
    env_table(lang, state)
    commands(lang)
    try:
        while True:
            raw = Prompt.ask(Text("❯ LSA-H >", style="bold green"), default="", show_default=False).strip()
            if not raw:
                continue
            C.rule(style="dim cyan")
            cmd, *args = shlex.split(raw)
            if cmd in ("exit", "quit"):
                break
            if cmd == "lang":
                if args and args[0] in SCRIPTS:
                    lang = args[0]
                C.print(Text(f"语言：{lang}", style="cyan"))
                env_table(lang, state)
            elif cmd == "state":
                if args:
                    state = args[0]
                C.print(Text(f"状态：{state_of(state)}", style="cyan"))
                env_table(lang, state)
            elif cmd == "init":
                goal, flags = parse_init(args)
                goal = goal or Prompt.ask("目标", default="")
                if goal:
                    call(lang, state, "init", ["--goal", goal] + flags)
                    env_table(lang, state)
            elif cmd == "next":
                call(lang, state, "next")
            elif cmd == "auto":
                call(lang, state, "auto", ["--steps", args[0] if args else "30"])
                view(lang, state)
                env_table(lang, state)
            elif cmd == "show":
                view(lang, state)
            elif cmd == "help":
                help_table(lang)
            elif cmd == "reset":
                reset(state)
                env_table(lang, state)
            else:
                C.print(Text(f"未知命令：{cmd}", style="bold red"))
    except KeyboardInterrupt:
        C.print(Text("已中断，退出 LSA-H", style="bold red"))
        sys.exit(0)

def main():
    p = argparse.ArgumentParser(description="本地 Agent 的 rich 命令行界面",
                                epilog="python agent_cli.py --lang zh init --mock --goal '列出目录'")
    p.add_argument("--lang", choices=("zh", "en"), default="zh")
    p.add_argument("--state")
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="初始化新任务")
    i.add_argument("--goal")
    for name in ("role", "root", "config", "url", "head", "pool", "shell-mode", "api-provider", "api-base", "api-key"):
        i.add_argument("--" + name)
    for name in ("max", "gpu", "reserve"):
        i.add_argument("--" + name, type=int)
    for flag in ("mock", "no_sub", "join", "no_handoff"):
        i.add_argument("--" + flag.replace("_", "-"), action="store_true", dest=flag)
    i.add_argument("extra", nargs=argparse.REMAINDER, help="其它原脚本参数")
    for name, help_text in (("next", "推进一步"), ("auto", "连续推进"), ("show", "查看状态"),
                            ("reset", "删除状态"), ("repl", "交互式界面")):
        q = sub.add_parser(name, help=help_text)
        q.add_argument("--steps", type=int, default=30)
    sub.add_parser("help", help="显示中英双语帮助")
    a = p.parse_args()
    try:
        if a.cmd == "init":
            if not a.goal:
                raise SystemExit("缺少 --goal")
            rc = init(a, a.lang)
        elif a.cmd in ("next", "auto"):
            rc = call(a.lang, a.state, a.cmd, ["--steps", str(a.steps)] if a.cmd == "auto" else [])
            if a.cmd == "auto" and not rc:
                view(a.lang, a.state)
        elif a.cmd == "show":
            view(a.lang, a.state)
            rc = 0
        elif a.cmd == "help":
            help_table(a.lang)
            rc = 0
        elif a.cmd == "reset":
            reset(a.state)
            rc = 0
        else:
            repl(a.lang, a.state)
            rc = 0
    except SystemExit:
        raise
    except KeyboardInterrupt:
        C.print(Text("已中断，退出 LSA-H", style="bold red"))
        sys.exit(0)
    except Exception as exc:
        C.print(Text(f"错误：{exc}", style="bold red"))
        rc = 1
    sys.exit(rc)

if __name__ == "__main__":
    main()
