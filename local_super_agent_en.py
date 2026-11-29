#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local Ollama serial agent: plan -> act -> observe -> reflect -> deliver, with compressed handoffs at each step."""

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
    return s if len(s) <= n else s[:n] + f"…[{len(s)-n} chars]"

def sp(a):
    return os.path.abspath(a or os.path.join(os.getcwd(), "agent_data", ".superagent.json"))

def load(p):
    if not os.path.exists(p):
        raise SystemExit(f"Not initialized: {p}")
    return json.load(open(p, encoding="utf-8"))

def save(p, s):
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    json.dump(s, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def pick(names, want):
    return next((n for n in names if n == want or n.split(":")[0] == want.split(":")[0]), names[0])

def clean(t):
    t = re.sub(r"^\s*```[a-z]*\s*$", "", str(t).strip(), flags=re.I | re.M)
    t = re.sub(r"^```.*?\s*|\s*```$", "", t.strip(), flags=re.I)
    return re.sub(r"^\s*(final answer|answer|brief|output)[:：]\s*", "", t).strip()

def hist(s, n=8):
    return "\n".join(f"[{h['phase']}] {clip(h['text'], 250)}" for h in s["hist"][-n:]) or "none"

def mock(s, system):
    if "Planner" in system:
        if s["i"] == 0:
            return '{"thought":"check the directory","tool":"list_dir","args":{"path":"."}}'
        return '{"thought":"answer is clear","tool":"done","args":{"answer":"mock complete"}}'
    if "Reviewer" in system:
        return '{"decision":"%s","summary":"mock review"}' % ("finish" if s["i"] >= 1 else "continue")
    if "Splitter" in system:
        return '{"tasks":[{"text":"continue"}]}'
    return "mock output"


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
            print(f"[warn] request failed: HTTP {exc.code} {exc.reason}")
            raise RuntimeError(f"API request failed: {name} (HTTP {exc.code}: {clip(detail, 300)})") from exc
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, IndexError, ValueError) as exc:
            last_error = exc
            print(f"[warn] request failed: {exc}")
            if attempt < 2:
                time.sleep(1)
    raise RuntimeError(f"API request failed: {name} (reason: {last_error})")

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
    raise ValueError("JSON parse failed")

def jcall(s, key, system, user, purpose):
    raw = call(s, key, system, user, True)
    try:
        return jparse(raw)
    except ValueError:
        pass
    try:
        return jparse(call(s, key, "Fix to strict JSON, output JSON only", "Original: " + clip(raw, 1500), True))
    except ValueError:
        if purpose == "plan":
            return {"tool": "done", "args": {"answer": "JSON parsing failed, forced stop"}}
        if purpose == "review":
            return {"decision": "finish", "summary": "forced stop"}
        return {"tasks": []} if purpose == "split" else {}

def need_write(s):
    marks = ("write", "write file", "create file", "write_file")
    return any(k in s["goal"].lower() for k in marks) and not any("written and verified" in e for e in s["evidence"])

def brief_of(s):
    actions = [h["text"] for h in s["hist"] if h["phase"] in ("plan", "action", "observe", "reflect")]
    actions += [h["subtask"] for h in s["handoffs"][-3:] if h.get("subtask") not in (None, "none")]
    evidence = clip("; ".join(clip(e, 300) for e in s["evidence"][-3:]), 500)
    todo = "; ".join(t["text"] for t in s["tasks"] if t["status"] in ("active", "pending")) or "none"
    return clip(f"Goal: {s['goal']}\nDone: {'; '.join(actions[-5:]) or 'none'}\nKey evidence: {evidence or 'none'}\nTo do: {todo}", 800)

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
    raise ValueError(f"outside root and no same-name file found: {target}")


def run_shell(s, command):
    cmd = str(command or "").strip()
    if not cmd:
        raise ValueError("shell command is empty")
    mode = s.get("shell_mode", "confirm")
    if mode == "strict":
        low = cmd.lower()
        if cmd.split()[0].lower() not in SAFE_CMDS or re.search(r"[|;&`$]", low) or any(k in low for k in STRICT_BLOCK):
            raise ValueError(f"command blocked in strict mode: {clip(cmd, 200)}")
    elif mode == "confirm":
        if input(f"[safety block] AI requests to run: {cmd}. Allow? (y/N) ").strip().lower() != "y":
            raise ValueError("command rejected by the user; do not retry the same or a similar operation, try another approach.")
    elif re.search(DEAD, cmd.lower()):
        raise ValueError(f"absolutely forbidden dangerous command: {clip(cmd, 200)}")
    r = subprocess.run(cmd, shell=True, cwd=s["root"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    return clip((r.stdout or "") + (r.stderr or "")) or "command succeeded, exit code: 0, no terminal output."

def desc(s):
    return "\n".join([
        "read_file(path): read a file relative to root",
        "write_file(path,content): write a file relative to root",
        "list_dir(path): list a directory relative to root",
        "shell(command): run a local command under root, subject to shell_mode",
        *s.get("tools", {}).keys(),
        "done(answer): give the final answer and finish",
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
            raise ValueError("write_file requires complete path and content in args")
        t = fp(s, g["path"])
        recent = " ".join(clip(e, 500) for e in s.get("evidence", [])[-5:])
        if "written and verified" in recent and (g["path"] in recent or t in recent):
            raise ValueError("blocked: this file was already written successfully; do not write it again! Move to the next step (e.g. read_file to verify).")
        os.makedirs(os.path.dirname(t), exist_ok=True)
        open(t, "w", encoding="utf-8").write(str(g["content"]))
        return {"text": "file written successfully."}
    if name == "list_dir":
        return {"text": clip("\n".join(sorted(os.listdir(fp(s, g.get("path", "."))))))}
    if name == "shell":
        return {"text": run_shell(s, g.get("command"))}
    if name in s.get("tools", {}):
        return {"text": run_shell(s, s["tools"][name].format(**g))}
    raise ValueError(f"unknown tool: {name}")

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
    to = active["model"] if active else "end"
    s["handoffs"].append({"step": len(s["handoffs"]) + 1, "phase": phase, "from": s.get("last", ""),
                          "to": to, "subtask": active["text"] if active else "none"})
    s["archive"].append([s["hist"], s["obs"]])
    s["archive"] = s["archive"][-10:]
    s["hist"] = [{"phase": "handoff", "text": f"Brief: {brief}\nNow: {to}"}]
    s["obs"] = [brief]


def step(s):
    phase = s["phase"]
    thought = ""
    if phase == "plan":
        w = wk(s)
        system = (f"You are the Planner. Role: {s['role']}. Goal: {s['goal']}. Available tools:\n{desc(s)}\n"
                  'Important: for read_file or list_dir, args must be {"path":"file path"}; '
                  'for write_file, args must include both {"path":"filename","content":"full content"} or it will fail; '
                  'for shell, args must be {"command":"command"}; '
                  'for done, args must be {"answer":"final answer"}. '
                  'Important: if history/observations already show "written and verified" or "command succeeded", never call write_file again for the same file! Use read_file to verify instead! '
                  'Output strict JSON only: {"thought":"brief thought","tool":"tool name","args":{}}. No code blocks.')
        a = jcall(s, "worker", system, f"History: {hist(s)}\nObservation: {clip(' '.join(s['obs']), 1500)}\nNext step?", "plan")
        if "tool" not in a:
            raise ValueError("plan is missing the tool field")
        thought = clean(str(a.get("thought", "")))
        s["thought"].append({"phase": "plan", "text": clip(thought, 500)})
        s["hist"].append({"phase": "plan", "text": f"→{a['tool']} ({w})"})
        s["action"] = a
        s["phase"] = "action"
        out = f"Plan: {a['tool']} (worker: {w})"
    elif phase == "action":
        failed = False
        try:
            r = tool(s, s["action"])
            if s["action"].get("tool") == "write_file":
                path = fp(s, (s["action"].get("args") or {}).get("path"))
                content = clip(open(path, encoding="utf-8", errors="replace").read(), 500)
                r["text"] = "written and verified " + path + ": " + (content or "(empty file)")
        except Exception as exc:
            failed = True
            r = {"text": f"tool failed: {exc}. Re-plan."}
        if s["action"].get("tool") == "write_file":
            s["write_fails"] = (s.get("write_fails", 0) + 1) if failed else 0
            if s["write_fails"] >= 2:
                s["final"] = "Write failed twice in a row, forced stop. " + brief_of(s)
                s["done"] = True
                s["phase"] = "final"
                return phase, "Forced stop:\n" + s["final"], ""
        s["raw"] = r["text"]
        if r.get("done"):
            s["final"] = r["text"]
        s["hist"].append({"phase": "action", "text": clip(r["text"], 250)})
        s["phase"] = "observe"
        out = f"Executed: {clip(r['text'], 300)}"
    elif phase == "observe":
        s["evidence"].append(clip(s["raw"], 4000))
        s["evidence"] = s["evidence"][-5:]
        s["obs"].append(clip(s["raw"], 2000))
        s["hist"].append({"phase": "observe", "text": clip(s["raw"], 250)})
        s["phase"] = "reflect"
        out = f"Observation recorded ({len(s['raw'])} chars)"
    elif phase == "reflect":
        w = wk(s)
        system = (f"You are the Reviewer. Goal: {s['goal']}. Output strict JSON only: "
                  '{"decision":"continue|finish","summary":"brief review"}. No code blocks.')
        v = jcall(s, "worker", system, f"History: {hist(s)}\nObservation: {clip(s['raw'], 1500)}\nContinue?", "review")
        decision = v.get("decision", "continue")
        if need_write(s) and decision == "finish":
            decision = "continue"
            v["summary"] = "write not finished, re-plan"
        recent = " ".join(clip(e, 500) for e in s.get("evidence", [])[-5:])
        if s.get("active") and "write" in s["active"].get("text", "").lower() and ("written and verified" in recent or "file written successfully" in recent):
            s["active"]["status"] = "done"
        has_pending_tasks = any(t.get("status") == "pending" for t in s.get("tasks", []))
        if has_pending_tasks:
            decision = "continue"
            v["summary"] = "There are unfinished subtasks; continue."
        if decision == "finish" and s.get("active"):
            s["active"]["status"] = "done"
        if decision == "finish" and any(t.get("status") in ("active", "pending") for t in s.get("tasks", [])):
            decision = "continue"
            v["summary"] = "There are unfinished subtasks; continue."
        thought = clean(str(v.get("summary", "")))
        s["thought"].append({"phase": "reflect", "text": clip(thought, 500)})
        s["hist"].append({"phase": "reflect", "text": f"{decision} ({w})"})
        if decision == "finish" or s["i"] >= s["max"]:
            s["phase"] = "final"
        else:
            s["i"] += 1
            s["phase"] = "plan"
        out = f"Review: {decision} (worker: {w})"
    else:
        if not s.get("final"):
            s["models"].setdefault("output", s["models"]["head"])
            system = ("You are the Outputer. Output only the final answer for the user: no thought process, tool names, JSON, code blocks, or self-description. "
                      'Do not repeat prompt labels such as "Goal", "Brief", or "Raw evidence"; answer the user question itself. If information is insufficient, say so.')
            user = f"Goal: {s['goal']}\nBrief: {s['brief']}\nRaw evidence:\n{chr(10).join(clip(e, 2000) for e in s['evidence']) or 'none'}\nAnswer the user's question directly."
            answer = clean(call(s, "output", system, user))
            if len(answer) < 2 or answer.startswith("{"):
                answer = clean(call(s, "output", system + " Previous output was invalid; output a natural-language answer only.", user))
            s["final"] = answer or "no valid output"
        s["done"] = True
        s["hist"].append({"phase": "final", "text": "delivered"})
        out = "Output:\n" + s["final"]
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
                print(f"[handoff] #{h['step']} {h['from']}→{h['to']} | {h['subtask']}")
        save(p, s)
        if thought:
            print("[thought]", clip(thought, 250))
        print(f"[{phase}] {out}")

def init(a):
    cfg = json.load(open(a.config, encoding="utf-8")) if a.config else {}
    goal = a.goal or cfg.get("goal")
    if not goal:
        raise SystemExit("--goal is required")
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
            raise SystemExit("openai mode requires --head to specify a cloud model name")
        models = {"head": head, "output": head, "worker": head}
    else:
        names = [m["name"] for m in json.load(urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=10))["models"]]
        if not names:
            raise SystemExit("No models available in Ollama")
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
        "goal": goal, "role": a.role or cfg.get("role", "Local assistant"), "url": url,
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
    system = "You are the Splitter. Break the goal into 2-4 subtasks. Output JSON only: {\"tasks\":[{\"text\":\"description\"}]}."
    raw = jcall(s, "head", system, f"Goal: {goal}", "split").get("tasks") or []
    pool = s["pool"] if s["sub"] else []
    for t in raw:
        if isinstance(t, dict) and t.get("text"):
            t["model"] = t.get("model") if t.get("model") in pool else (pool[s["k"] % len(pool)] if pool else s["models"]["head"])
            s["k"] += 1
            t["status"] = "pending"
            s["tasks"].append(t)
    os.makedirs(s["root"], exist_ok=True)
    save(sp(a.state), s)
    print(f"Initialized {sp(a.state)}\nGoal: {goal}\nHead model: {models['head']} | Sub-agents: {'on' if sub else 'off'} {pool}\n"
          f"shell safety mode: {mode} | API: {provider}\nNext: python local_super_agent_en.py next")

def show(a):
    s = load(sp(a.state))
    print(f"Goal: {s['goal']}\nPhase: {s['phase']} (round {s['i']}) Status: {'done' if s['done'] else 'running'}")
    print(f"Head model: {s['models']['head']} | Sub-agents: {'on' if s['sub'] else 'off'} {s['pool']} | Head joined: {'yes' if s['join'] else 'no'}")
    print(f"shell safety mode: {s.get('shell_mode', 'confirm')}")
    key = s.get("api_key", "")
    masked = ("sk-..." + key[-4:]) if key else "not set"
    print(f"API: {s.get('api_provider', 'ollama')} | Base: {s.get('api_base', '')} | Key: {masked}")
    if not s["mock"]:
        v = vr(s)
        print(f"VRAM: total {v['total']} used {v['used']} reserved {v['reserve']} head {v['head']} free {v['free']} MB (serial)")
        print("Estimate: " + ", ".join(f"{k}:{n}" for k, n in v["est"].items()))
    print("Brief: " + clip(s["brief"], 300))
    if s["final"]:
        print("Output:\n" + s["final"])
    print("Handoffs:\n" + "\n".join(f"#{h['step']} {h['from']}→{h['to']} | {h['subtask']}" for h in s["handoffs"][-5:]))
    print("Thoughts:\n" + "\n".join(f"{t['phase']}: {clip(t['text'], 150)}" for t in s["thought"][-10:]))


def main():
    p = argparse.ArgumentParser(description="Local Ollama / OpenAI-compatible API serial agent with compressed handoffs at each step",
                                epilog="init -> next / auto -> show -> reset; --api-provider openai for cloud APIs; --mock for offline dry run")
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
    for cmd, help_text in [("next", "advance one step"), ("auto", "advance continuously"),
                           ("show", "show full state"), ("reset", "delete state")]:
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
            print("reset done")
        elif a.cmd == "show":
            show(a)
        else:
            run(a, 1 if a.cmd == "next" else a.steps)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
