#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 Ollama 串行 agent：计划→执行→观察→反思→交付，每步压缩交接。"""

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

Q = {"Q2": .35, "Q3": .45, "Q4": .55, "Q5": .68, "Q6": .78, "Q8": 1.05, "F16": 2, "F32": 4}
SAFE_CMDS = {"python", "pip", "dir", "ls", "type", "cat", "echo", "git"}
STRICT_BLOCK = ("os.remove", "shutil.rmtree", "subprocess", "os.system")
DEAD = r"^\s*format\s+c:"

def clip(s, n=4000):
    s = str(s)
    return s if len(s) <= n else s[:n] + f"…[{len(s)-n}字]"

def sp(a):
    return os.path.abspath(a or os.path.join(os.getcwd(), "agent_data", ".superagent.json"))

def load(p):
    if not os.path.exists(p):
        raise SystemExit(f"未初始化：{p}")
    return json.load(open(p, encoding="utf-8"))

def save(p, s):
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    json.dump(s, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def pick(names, want):
    return next((n for n in names if n == want or n.split(":")[0] == want.split(":")[0]), names[0])

def clean(t):
    t = re.sub(r"^\s*```[a-z]*\s*$", "", str(t).strip(), flags=re.I | re.M)
    t = re.sub(r"^```.*?\s*|\s*```$", "", t.strip(), flags=re.I)
    return re.sub(r"^\s*(最终答案|答案|简报|输出)[:：]\s*", "", t).strip()

def hist(s, n=8):
    return "\n".join(f"[{h['phase']}] {clip(h['text'], 250)}" for h in s["hist"][-n:]) or "无"

def mock(s, system):
    if "规划器" in system:
        if s["i"] == 0:
            return '{"thought":"先看目录","tool":"list_dir","args":{"path":"."}}'
        return '{"thought":"答案明确","tool":"done","args":{"answer":"模拟完成"}}'
    if "评审器" in system:
        return '{"decision":"%s","summary":"模拟评审"}' % ("finish" if s["i"] >= 1 else "continue")
    if "拆分器" in system:
        return '{"tasks":[{"text":"继续推进"}]}'
    return "模拟输出"


def call(s, key, system, user, js=False):
    if s["mock"]:
        return mock(s, system)
    name = s["models"][key]
    s["last"] = name
    provider = s.get("api_provider", "ollama")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if provider == "openai":
        url = s["api_base"].rstrip("/") + "/chat/completions"
        headers = {"Authorization": "Bearer " + s["api_key"], "Content-Type": "application/json"}
        payload = {"model": name, "messages": messages, "temperature": .1 if js else .3, "stream": False}
        if js:
            payload["response_format"] = {"type": "json_object"}
    else:
        url = s["url"].rstrip("/") + "/api/chat"
        headers = {"Content-Type": "application/json"}
        payload = {
            "model": name,
            "messages": messages,
            "stream": False,
            "keep_alive": 0,
            "think": False,
            "options": {"temperature": .1 if js else .3, "num_predict": 512 if js else 1024},
        }
        if js:
            payload["format"] = "json"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=240) as r:
                body = json.loads(r.read().decode("utf-8"))
            return body["choices"][0]["message"]["content"] if provider == "openai" else body["message"]["content"]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            print(f"[警告] 请求失败: HTTP {exc.code} {exc.reason}")
            raise RuntimeError(f"API 请求失败：{name}（HTTP {exc.code}：{clip(detail, 300)}）") from exc
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, IndexError, ValueError) as exc:
            last_error = exc
            print(f"[警告] 请求失败: {exc}")
            if attempt < 2:
                time.sleep(1)
    raise RuntimeError(f"API 请求失败：{name}（原因：{last_error}）")

def jparse(text):
    x = re.sub(r"```(?:json)?", "", str(text), flags=re.I)
    a, b = x.find("{"), x.rfind("}")
    c = x[a:b + 1] if b > a else (x[a:] if a >= 0 else "")
    variants = [c, re.sub(r",\s*([}\]])", r"\1", c)]
    for _ in range(3):
        if variants[-1].count("{") > variants[-1].count("}"):
            variants.append(variants[-1] + "}")
        if variants[-1].count("[") > variants[-1].count("]"):
            variants.append(variants[-1] + "]")
    for v in variants:
        try:
            return json.loads(v)
        except Exception:
            try:
                return ast.literal_eval(v)
            except Exception:
                pass
    raise ValueError("JSON 解析失败")

def jcall(s, key, system, user, purpose):
    raw = call(s, key, system, user, True)
    try:
        return jparse(raw)
    except ValueError:
        pass
    try:
        return jparse(call(s, key, "修正为严格 JSON，只输出 JSON", "原始：" + clip(raw, 1500), True))
    except ValueError:
        if purpose == "规划":
            return {"tool": "done", "args": {"answer": "JSON解析失败，强制结束"}}
        if purpose == "评审":
            return {"decision": "finish", "summary": "强制结束"}
        return {"tasks": []} if purpose == "拆任务" else {}

def need_write(s):
    marks = ("写入", "写文件", "创建文件", "write_file")
    return any(k in s["goal"] for k in marks) and not any("已写入" in e for e in s["evidence"])

def brief_of(s):
    actions = [h["text"] for h in s["hist"] if h["phase"] in ("plan", "action", "observe", "reflect")]
    actions += [h["subtask"] for h in s["handoffs"][-3:] if h.get("subtask") not in (None, "无")]
    evidence = clip("；".join(clip(e, 300) for e in s["evidence"][-3:]), 500)
    todo = "；".join(t["text"] for t in s["tasks"] if t["status"] in ("active", "pending")) or "无"
    return clip(f"目标：{s['goal']}\n已完成：{'；'.join(actions[-5:]) or '无'}\n关键证据：{evidence or '无'}\n待办：{todo}", 800)

def fp(s, p):
    root = os.path.abspath(s["root"])
    raw = str(p or ".").strip().strip('"\'')
    target = os.path.abspath(os.path.join(root, raw))
    try:
        inside = os.path.commonpath([root, target]) == root
    except ValueError:
        inside = False
    if inside:
        return target
    name = os.path.basename(raw.replace("\\", "/"))
    for dirpath, _, names in os.walk(root):
        if name in names:
            return os.path.join(dirpath, name)
    raise ValueError(f"越界且找不到同名文件：{target}")


def run_shell(s, command):
    cmd = str(command or "").strip()
    if not cmd:
        raise ValueError("shell 命令为空")
    mode = s.get("shell_mode", "confirm")
    if mode == "strict":
        low = cmd.lower()
        if cmd.split()[0].lower() not in SAFE_CMDS or re.search(r"[|;&`$]", low) or any(k in low for k in STRICT_BLOCK):
            raise ValueError(f"strict 模式禁止该命令：{clip(cmd, 200)}")
    elif mode == "confirm":
        if input(f"[安全拦截] AI 请求执行命令：{cmd}。是否允许？(y/N) ").strip().lower() != "y":
            raise ValueError("用户拒绝了该命令执行，请勿重复尝试相同或类似的危险操作，请换一种思路。")
    elif re.search(DEAD, cmd.lower()):
        raise ValueError(f"绝对禁止的危险命令：{clip(cmd, 200)}")
    r = subprocess.run(cmd, shell=True, cwd=s["root"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    return clip((r.stdout or "") + (r.stderr or "")) or "命令执行成功，退出码：0，无终端输出。"

def desc(s):
    return "\n".join([
        "read_file(path): 读 root 下相对路径文件",
        "write_file(path,content): 写 root 下相对路径文件",
        "list_dir(path): 列 root 下相对路径目录",
        "shell(command): 在 root 下执行本地命令，受 shell_mode 约束",
        *s.get("tools", {}).keys(),
        "done(answer): 直接给出最终答案并结束",
    ])

def tool(s, a):
    name, g = a.get("tool"), a.get("args") or {}
    if name == "done":
        for t in s.get("tasks", []):
            if t.get("status") == "active":
                t["status"] = "done"
        return {"done": True, "text": str(g.get("answer", ""))}
    if name == "read_file":
        return {"text": clip(open(fp(s, g.get("path")), encoding="utf-8", errors="replace").read())}
    if name == "write_file":
        if not g.get("path") or g.get("content") is None:
            raise ValueError("write_file 必须在 args 中提供完整的 path 和 content")
        t = fp(s, g["path"])
        recent = " ".join(clip(e, 500) for e in s.get("evidence", [])[-5:])
        if "已写入并校验" in recent and (g["path"] in recent or t in recent):
            raise ValueError("系统拦截：该文件之前已经成功写入过，禁止重复写入！请立刻执行下一步任务（例如使用 read_file 验证）。")
        os.makedirs(os.path.dirname(t), exist_ok=True)
        open(t, "w", encoding="utf-8").write(str(g["content"]))
        return {"text": "文件已成功写入，无报错。"}
    if name == "list_dir":
        return {"text": clip("\n".join(sorted(os.listdir(fp(s, g.get("path", "."))))))}
    if name == "shell":
        return {"text": run_shell(s, g.get("command"))}
    if name in s.get("tools", {}):
        return {"text": run_shell(s, s["tools"][name].format(**g))}
    raise ValueError(f"未知工具：{name}")

def wk(s):
    active = s.get("active")
    if active and active.get("model"):
        name = active["model"]
    else:
        pool = s["pool"] if s["sub"] else []
        name = pool[s["k"] % len(pool)] if pool else s["models"]["head"]
        if pool:
            s["k"] += 1
    s["models"]["worker"] = name
    s["last"] = name
    return name

def em(s, name):
    try:
        url = s["url"].rstrip("/") + "/api/show"
        req = urllib.request.Request(url, data=json.dumps({"name": name}).encode(),
                                     headers={"Content-Type": "application/json"})
        d = json.load(urllib.request.urlopen(req, timeout=15))
        mb = float(d.get("size") or 0) / 1048576
        if mb:
            return round(mb * 1.1 + 512)
        dt = d.get("details") or {}
        m = re.search(r"([\d.]+)\s*([BM])", dt.get("parameter_size", ""), re.I)
        q = next((v for k, v in Q.items() if k in dt.get("quantization_level", "Q4").upper()), .6)
        if m:
            return round(float(m.group(1)) * (1000 if m.group(2).upper() == "B" else 1) * q * 1.15 + 512)
    except Exception:
        pass
    return 4096

def vr(s):
    total = used = 0
    try:
        line = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.used", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=15).stdout.splitlines()[0].split(",")
        total, used = int(float(line[0])), int(float(line[1]))
    except Exception:
        pass
    if s.get("gpu"):
        total, used = int(s["gpu"]), 0
    est = {n: em(s, n) for n in s["pool"]}
    head = s["models"]["head"]
    hm = em(s, head) if head not in est else 0
    reserve = int(s.get("reserve") or total * .1)
    return {"total": total, "used": used, "reserve": reserve, "head": hm,
            "free": max(0, total - used - reserve - hm), "est": est}

def hoff(s, phase):
    if not s["handoff"]:
        return
    refresh = phase in ("reflect", "final") or not s["brief"]
    if refresh:
        brief = brief_of(s)
        all_tasks = s.get("tasks", [])
    else:
        brief, all_tasks = s["brief"], s["tasks"]
    tasks = [t for t in all_tasks if t.get("status") in ("active", "pending")]
    active = next((t for t in tasks if t["status"] == "active"), None) or next((t for t in tasks if t["status"] == "pending"), None)
    if active:
        active["status"] = "active"
    s.update(brief=brief, tasks=all_tasks, active=active)
    to = active["model"] if active else "结束"
    s["handoffs"].append({"step": len(s["handoffs"]) + 1, "phase": phase, "from": s.get("last", ""),
                          "to": to, "subtask": active["text"] if active else "无"})
    s["archive"].append([s["hist"], s["obs"]])
    s["archive"] = s["archive"][-10:]
    s["hist"] = [{"phase": "handoff", "text": f"简报：{brief}\n当前：{to}"}]
    s["obs"] = [brief]


def step(s):
    phase = s["phase"]
    thought = ""
    if phase == "plan":
        w = wk(s)
        system = (f"你是规划器。角色：{s['role']}。目标：{s['goal']}。可用工具：\n{desc(s)}\n"
                  "特别注意：tool 为 read_file 或 list_dir 时，args 必须是 {\"path\":\"文件路径\"}；"
                  "tool 为 write_file 时，args 必须同时提供 {\"path\":\"文件名\",\"content\":\"完整内容\"}，缺少 content 会失败；"
                  "tool 为 shell 时，args 必须是 {\"command\":\"命令\"}；"
                  "tool 为 done 时，args 必须是 {\"answer\":\"最终答案\"}。"
                  "特别注意：如果你在历史记录（观察）中已经看到了【已写入并校验】或【执行成功】的结果，绝对禁止再次调用 write_file 写入相同的文件！如果你需要确认文件内容，必须且只能调用 read_file 工具！"
                  "只输出严格JSON：{\"thought\":\"简短思考\",\"tool\":\"工具名\",\"args\":{}}。不要代码块。")
        a = jcall(s, "worker", system, f"记录：{hist(s)}\n观察：{clip(' '.join(s['obs']), 1500)}\n下一步？", "规划")
        if "tool" not in a:
            raise ValueError("规划缺 tool 字段")
        thought = clean(str(a.get("thought", "")))
        s["thought"].append({"phase": "plan", "text": clip(thought, 500)})
        s["hist"].append({"phase": "plan", "text": f"→{a['tool']}（{w}）"})
        s["action"] = a
        s["phase"] = "action"
        out = f"计划：{a['tool']}（执行AI：{w}）"
    elif phase == "action":
        failed = False
        try:
            r = tool(s, s["action"])
            if s["action"].get("tool") == "write_file":
                path = fp(s, (s["action"].get("args") or {}).get("path"))
                content = clip(open(path, encoding="utf-8", errors="replace").read(), 500)
                r["text"] = "已写入并校验 " + path + "：" + (content or "（空文件）")
        except Exception as exc:
            failed = True
            r = {"text": f"工具执行失败：{exc}。请重新规划。"}
        if s["action"].get("tool") == "write_file":
            s["write_fails"] = (s.get("write_fails", 0) + 1) if failed else 0
            if s["write_fails"] >= 2:
                s["final"] = "写入连续失败 2 次，强制结束。" + brief_of(s)
                s["done"] = True
                s["phase"] = "final"
                return phase, "强制结束：\n" + s["final"], ""
        s["raw"] = r["text"]
        if r.get("done"):
            s["final"] = r["text"]
        s["hist"].append({"phase": "action", "text": clip(r["text"], 250)})
        s["phase"] = "observe"
        out = f"执行：{clip(r['text'], 300)}"
    elif phase == "observe":
        s["evidence"].append(clip(s["raw"], 4000))
        s["evidence"] = s["evidence"][-5:]
        s["obs"].append(clip(s["raw"], 2000))
        s["hist"].append({"phase": "observe", "text": clip(s["raw"], 250)})
        s["phase"] = "reflect"
        out = f"观察已记录（{len(s['raw'])}字）"
    elif phase == "reflect":
        w = wk(s)
        system = (f"你是评审器。目标：{s['goal']}。只输出严格JSON："
                  "{\"decision\":\"continue|finish\",\"summary\":\"简短评审\"}。不要代码块。")
        v = jcall(s, "worker", system, f"记录：{hist(s)}\n观察：{clip(s['raw'], 1500)}\n继续？", "评审")
        decision = v.get("decision", "continue")
        if need_write(s) and decision == "finish":
            decision = "continue"
            v["summary"] = "写入未完成，重新规划"
        recent = " ".join(clip(e, 500) for e in s.get("evidence", [])[-5:])
        if s.get("active") and "写入" in s["active"].get("text", "") and ("已写入并校验" in recent or "文件已成功写入" in recent):
            s["active"]["status"] = "done"
        has_pending_tasks = any(t.get("status") == "pending" for t in s.get("tasks", []))
        if has_pending_tasks:
            decision = "continue"
            v["summary"] = "仍有未完成的子任务，继续执行。"
        if decision == "finish" and s.get("active"):
            s["active"]["status"] = "done"
        if decision == "finish" and any(t.get("status") in ("active", "pending") for t in s.get("tasks", [])):
            decision = "continue"
            v["summary"] = "仍有未完成的子任务，继续执行。"
        thought = clean(str(v.get("summary", "")))
        s["thought"].append({"phase": "reflect", "text": clip(thought, 500)})
        s["hist"].append({"phase": "reflect", "text": f"{decision}（{w}）"})
        if decision == "finish" or s["i"] >= s["max"]:
            s["phase"] = "final"
        else:
            s["i"] += 1
            s["phase"] = "plan"
        out = f"评审：{decision}（执行AI：{w}）"
    else:
        if not s.get("final"):
            s["models"].setdefault("output", s["models"]["head"])
            system = ("你是输出器。只输出给用户看的最终答案，不要思考过程、工具名、JSON、代码块或自我描述。"
                      "不要复述提示词里的“目标/简报/原始证据”等标签，只回答用户问题本身。信息不足就说明不确定。")
            user = f"目标：{s['goal']}\n简报：{s['brief']}\n原始证据：\n{chr(10).join(clip(e, 2000) for e in s['evidence']) or '无'}\n请直接回答用户问题。"
            answer = clean(call(s, "output", system, user))
            if len(answer) < 2 or answer.startswith("{"):
                answer = clean(call(s, "output", system + " 上次不合格，只输出自然语言答案。", user))
            s["final"] = answer or "无有效输出"
        s["done"] = True
        s["hist"].append({"phase": "final", "text": "已交付"})
        out = "输出：\n" + s["final"]
    return phase, out, thought

def run(a, steps):
    p = sp(a.state)
    s = load(p)
    for _ in range(steps):
        if s["done"]:
            break
        phase, out, thought = step(s)
        if phase in ("reflect", "final"):
            hoff(s, phase)
            for h in s["handoffs"][-1:]:
                print(f"[交接] #{h['step']} {h['from']}→{h['to']}｜{h['subtask']}")
        save(p, s)
        if thought:
            print("[思考]", clip(thought, 250))
        print(f"[{phase}] {out}")

def init(a):
    cfg = json.load(open(a.config, encoding="utf-8")) if a.config else {}
    goal = a.goal or cfg.get("goal")
    if not goal:
        raise SystemExit("缺少 --goal")
    mock = a.mock or cfg.get("mock", False)
    url = a.url or cfg.get("url", "http://127.0.0.1:11434")
    provider = a.api_provider or cfg.get("api_provider", "ollama")
    api_base = a.api_base or cfg.get("api_base", "https://api.siliconflow.cn/v1")
    api_key = a.api_key or cfg.get("api_key", "")
    if mock:
        models = {k: "mock" for k in ("head", "output", "worker")}
    elif provider == "openai":
        head = a.head or cfg.get("models", {}).get("head")
        if not head:
            raise SystemExit("openai 模式必须用 --head 指定云端模型名")
        models = {"head": head, "output": head, "worker": head}
    else:
        names = [m["name"] for m in json.load(urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=10))["models"]]
        if not names:
            raise SystemExit("Ollama 没有可用模型")
        head = pick(names, a.head or cfg.get("models", {}).get("head") or names[0])
        models = {"head": head, "output": head, "worker": head}
    mode = a.shell_mode or cfg.get("shell_mode", "confirm")
    sub = not a.no_sub and cfg.get("sub", True)
    join = a.join or cfg.get("join", False)
    configured = [x.strip() for x in a.pool.split(",") if x.strip()] if a.pool else cfg.get("pool", [])
    pool = list(dict.fromkeys(configured or [n for k, n in models.items() if k not in ("head", "output", "worker")]))
    if join and models["head"] not in pool:
        pool.append(models["head"])
    if not sub:
        pool = []
    s = {
        "goal": goal, "role": a.role or cfg.get("role", "本地助理"), "url": url,
        "root": os.path.abspath(a.root or cfg.get("root") or os.getcwd()),
        "models": models, "mock": mock, "sub": sub, "join": join, "pool": pool, "k": 0,
        "tools": cfg.get("tools", {}), "shell_mode": mode,
        "api_provider": provider, "api_base": api_base, "api_key": api_key,
        "max": a.max or cfg.get("max", 20), "gpu": a.gpu or cfg.get("gpu"),
        "reserve": a.reserve or cfg.get("reserve"), "handoff": not a.no_handoff and cfg.get("handoff", True),
        "i": 0, "write_fails": 0, "done": False, "phase": "plan", "hist": [], "thought": [], "evidence": [],
        "obs": [], "raw": "", "action": None, "final": "", "brief": goal,
        "tasks": [], "active": None, "handoffs": [], "archive": [], "last": "",
    }
    system = "你是拆分器。把目标拆成2到4个子任务，只输出JSON：{\"tasks\":[{\"text\":\"描述\"}]}。"
    raw = jcall(s, "head", system, f"目标：{goal}", "拆任务").get("tasks") or []
    pool = s["pool"] if s["sub"] else []
    for t in raw:
        if isinstance(t, dict) and t.get("text"):
            t["model"] = t.get("model") if t.get("model") in pool else (pool[s["k"] % len(pool)] if pool else s["models"]["head"])
            s["k"] += 1
            t["status"] = "pending"
            s["tasks"].append(t)
    os.makedirs(s["root"], exist_ok=True)
    save(sp(a.state), s)
    print(f"已初始化 {sp(a.state)}\n目标：{goal}\n头部AI：{models['head']}｜从AI：{'启用' if sub else '关闭'} {pool}\n"
          f"shell 安全模式：{mode}｜API：{provider}\n下一步：python local_super_agent_zh.py next")

def show(a):
    s = load(sp(a.state))
    print(f"目标：{s['goal']}\n阶段：{s['phase']}（第{s['i']}轮）状态：{'完成' if s['done'] else '进行中'}")
    print(f"头部AI：{s['models']['head']}｜从AI：{'启用' if s['sub'] else '关闭'} {s['pool']}｜头部加入：{'是' if s['join'] else '否'}")
    print(f"shell 安全模式：{s.get('shell_mode', 'confirm')}")
    key = s.get("api_key", "")
    masked = ("sk-..." + key[-4:]) if key else "未设置"
    print(f"API：{s.get('api_provider', 'ollama')}｜Base：{s.get('api_base', '')}｜Key：{masked}")
    if not s["mock"]:
        v = vr(s)
        print(f"显存：总{v['total']} 已用{v['used']} 预留{v['reserve']} 头部{v['head']} 可用{v['free']} MB（串行）")
        print("估算：" + ", ".join(f"{k}:{n}" for k, n in v["est"].items()))
    print("简报：" + clip(s["brief"], 300))
    if s["final"]:
        print("输出：\n" + s["final"])
    print("交接：\n" + "\n".join(f"#{h['step']} {h['from']}→{h['to']}｜{h['subtask']}" for h in s["handoffs"][-5:]))
    print("思考：\n" + "\n".join(f"{t['phase']}: {clip(t['text'], 150)}" for t in s["thought"][-10:]))


def main():
    p = argparse.ArgumentParser(description="本地 Ollama / OpenAI 兼容 API 串行 agent，每步压缩交接",
                                epilog="init → next / auto → show → reset；--api-provider openai 可接云端；--mock 离线演练")
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    for name in ("goal", "role", "root", "config", "state"):
        i.add_argument("--" + name)
    i.add_argument("--url", "--ollama-url", dest="url")
    i.add_argument("--head", "--head-model", dest="head")
    i.add_argument("--pool", "--model-pool", dest="pool")
    i.add_argument("--gpu", "--gpu-vram-mb", dest="gpu", type=int)
    i.add_argument("--reserve", "--vram-reserve-mb", dest="reserve", type=int)
    i.add_argument("--max", "--max-iterations", dest="max", type=int)
    i.add_argument("--shell-mode", choices=("strict", "confirm", "yolo"))
    i.add_argument("--api-provider", choices=("ollama", "openai"))
    i.add_argument("--api-base")
    i.add_argument("--api-key")
    for flag in ("mock", "no_sub", "join", "no_handoff"):
        i.add_argument("--" + flag.replace("_", "-"), action="store_true", dest=flag)
    for cmd, help_text in [("next", "推进一步"), ("auto", "连续推进"), ("show", "查看全部状态"), ("reset", "删除状态")]:
        q = sub.add_parser(cmd, help=help_text)
        q.add_argument("--state")
        q.add_argument("--steps", type=int, default=30)
    a = p.parse_args()
    try:
        if a.cmd == "init":
            init(a)
        elif a.cmd == "reset":
            path = sp(a.state)
            if os.path.exists(path):
                os.remove(path)
            print("已重置")
        elif a.cmd == "show":
            show(a)
        else:
            run(a, 1 if a.cmd == "next" else a.steps)
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
