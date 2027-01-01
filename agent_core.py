#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一 agent 核心：逻辑只有一份，文案从 agent_data/<lang>.json 加载。"""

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
T = {}
LANG = "zh"


def set_lang(lang):
    global T, LANG
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent_data")
    with open(os.path.join(root, lang + ".json"), encoding="utf-8") as f:
        T = json.load(f)
    LANG = lang


def tpl(name, **kw):
    s = T[name]
    for k, v in kw.items():
        s = s.replace("__" + k.upper() + "__", str(v))
    return s


def clip(s, n=4000):
    s = str(s)
    return s if len(s) <= n else s[:n] + f"…[{len(s)-n}{T['clip_tail']}]"

def sp(a):
    return os.path.abspath(a or os.path.join(os.getcwd(), "agent_data", ".superagent.json"))

def load(p):
    if not os.path.exists(p):
        raise SystemExit(tpl("not_init", p=p))
    return json.load(open(p, encoding="utf-8"))

def save(p, s):
    d = os.path.dirname(p) or "."
    os.makedirs(d, exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)

def pick(names, want):
    return next((n for n in names if n == want or n.split(":")[0] == want.split(":")[0]), names[0])

def clean(t):
    t = re.sub(r"^\s*```[a-z]*\s*$", "", str(t).strip(), flags=re.I | re.M)
    t = re.sub(r"^```.*?\s*|\s*```$", "", t.strip(), flags=re.I)
    return re.sub(r"^\s*(" + T["clean_labels"] + r")[:：]\s*", "", t).strip()

def hist(s, n=8):
    return "\n".join(f"[{h['phase']}] {clip(h['text'], 250)}" for h in s["hist"][-n:]) or T["none"]

def mock(s, system):
    if T["mock_planner"] in system:
        if s["i"] == 0:
            return T["mock_plan_first"]
        return T["mock_plan_done"]
    if T["mock_reviewer"] in system:
        return tpl("mock_review", d="finish" if s["i"] >= 1 else "continue")
    if T["mock_splitter"] in system:
        return T["mock_split"]
    return T["mock_default"]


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
            print(tpl("warn_failed", e=f"HTTP {exc.code} {exc.reason}"))
            raise RuntimeError(tpl("api_http", name=name, code=exc.code, detail=clip(detail, 300))) from exc
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, IndexError, ValueError) as exc:
            last_error = exc
            print(tpl("warn_failed", e=str(exc)))
            if attempt < 2:
                time.sleep(1)
    raise RuntimeError(tpl("api_reason", name=name, e=last_error))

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
    raise ValueError(T["json_fail"])

def jcall(s, key, system, user, purpose):
    raw = call(s, key, system, user, True)
    try:
        return jparse(raw)
    except ValueError:
        pass
    try:
        return jparse(call(s, key, T["fix_json_system"], T["fix_json_user"] + clip(raw, 1500), True))
    except ValueError:
        if purpose == "规划" or purpose == "plan":
            return {"tool": "done", "args": {"answer": T["json_fail_answer"]}}
        if purpose == "评审" or purpose == "review":
            return {"decision": "finish", "summary": T["json_fail_review"]}
        return {"tasks": []} if purpose in ("拆任务", "split") else {}

def need_write(s):
    goal = s["goal"].lower() if LANG == "en" else s["goal"]
    return any(k in goal for k in T["write_marks"]) and not any(T["mark_written"] in e for e in s["evidence"])

def brief_of(s):
    actions = [h["text"] for h in s["hist"] if h["phase"] in ("plan", "action", "observe", "reflect")]
    actions += [h["subtask"] for h in s["handoffs"][-3:] if h.get("subtask") not in (None, T["none"])]
    evidence = clip(T["sep"].join(clip(e, 300) for e in s["evidence"][-3:]), 500)
    todo = T["sep"].join(t["text"] for t in s["tasks"] if t["status"] in ("active", "pending")) or T["none"]
    return clip(tpl("brief_tpl", goal=s["goal"], done=T["sep"].join(actions[-5:]) or T["none"],
                    evidence=evidence or T["none"], todo=todo), 800)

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
    raise ValueError(tpl("fp_error", t=target))


def run_shell(s, command):
    cmd = str(command or "").strip()
    if not cmd:
        raise ValueError(T["shell_empty"])
    mode = s.get("shell_mode", "confirm")
    if mode == "strict":
        low = cmd.lower()
        if cmd.split()[0].lower() not in SAFE_CMDS or re.search(r"[|;&`$]", low) or any(k in low for k in STRICT_BLOCK):
            raise ValueError(tpl("shell_strict", c=clip(cmd, 200)))
    elif mode == "confirm":
        if input(tpl("shell_confirm", c=cmd)).strip().lower() != "y":
            raise ValueError(T["shell_reject"])
    elif re.search(DEAD, cmd.lower()):
        raise ValueError(tpl("shell_dead", c=clip(cmd, 200)))
    r = subprocess.run(cmd, shell=True, cwd=s["root"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    return clip((r.stdout or "") + (r.stderr or "")) or T["shell_ok"]

def desc(s):
    return "\n".join(T["desc"] + list(s.get("tools", {}).keys()) + [T["desc_done"]])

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
            raise ValueError(T["write_missing"])
        t = fp(s, g["path"])
        recent = " ".join(clip(e, 500) for e in s.get("evidence", [])[-5:])
        if T["mark_written_verified"] in recent and (g["path"] in recent or t in recent):
            raise ValueError(T["write_dup"])
        os.makedirs(os.path.dirname(t), exist_ok=True)
        open(t, "w", encoding="utf-8").write(str(g["content"]))
        return {"text": T["write_ok"]}
    if name == "list_dir":
        return {"text": clip("\n".join(sorted(os.listdir(fp(s, g.get("path", "."))))))}
    if name == "shell":
        return {"text": run_shell(s, g.get("command"))}
    if name in s.get("tools", {}):
        return {"text": run_shell(s, s["tools"][name].format(**g))}
    raise ValueError(tpl("unknown_tool", n=name))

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
    to = active["model"] if active else T["end"]
    s["handoffs"].append({"step": len(s["handoffs"]) + 1, "phase": phase, "from": s.get("last", ""),
                          "to": to, "subtask": active["text"] if active else T["none"]})
    s["archive"].append([s["hist"], s["obs"]])
    s["archive"] = s["archive"][-10:]
    s["hist"] = [{"phase": "handoff", "text": tpl("handoff_brief", b=brief, t=to)}]
    s["obs"] = [brief]


def step(s):
    phase = s["phase"]
    thought = ""
    if phase == "plan":
        w = wk(s)
        system = tpl("plan_system", role=s["role"], goal=s["goal"], desc=desc(s))
        a = jcall(s, "worker", system, tpl("plan_user", hist=hist(s), obs=clip(T["sep"].join(s["obs"]), 1500)), "规划")
        if "tool" not in a:
            raise ValueError(T["plan_missing_tool"])
        thought = clean(str(a.get("thought", "")))
        s["thought"].append({"phase": "plan", "text": clip(thought, 500)})
        s["hist"].append({"phase": "plan", "text": f"→{a['tool']}（{w}）"})
        s["action"] = a
        s["phase"] = "action"
        out = tpl("plan_out", tool=a["tool"], w=w)
    elif phase == "action":
        failed = False
        try:
            r = tool(s, s["action"])
            if s["action"].get("tool") == "write_file":
                path = fp(s, (s["action"].get("args") or {}).get("path"))
                content = clip(open(path, encoding="utf-8", errors="replace").read(), 500)
                r["text"] = T["mark_written_verified"] + " " + path + T["colon"] + (content or T["empty_file"])
        except Exception as exc:
            failed = True
            r = {"text": tpl("action_fail", e=exc)}
        if s["action"].get("tool") == "write_file":
            s["write_fails"] = (s.get("write_fails", 0) + 1) if failed else 0
            if s["write_fails"] >= 2:
                s["final"] = T["write_fail_twice"] + brief_of(s)
                s["done"] = True
                s["phase"] = "final"
                return phase, T["forced_stop"] + s["final"], ""
        s["raw"] = r["text"]
        if r.get("done"):
            s["final"] = r["text"]
        s["hist"].append({"phase": "action", "text": clip(r["text"], 250)})
        s["phase"] = "observe"
        out = tpl("action_out", t=clip(r["text"], 300))
    elif phase == "observe":
        s["evidence"].append(clip(s["raw"], 4000))
        s["evidence"] = s["evidence"][-5:]
        s["obs"].append(clip(s["raw"], 2000))
        s["hist"].append({"phase": "observe", "text": clip(s["raw"], 250)})
        s["phase"] = "reflect"
        out = tpl("observe_out", n=len(s["raw"]))
    elif phase == "reflect":
        w = wk(s)
        system = tpl("review_system", goal=s["goal"])
        v = jcall(s, "worker", system, tpl("review_user", hist=hist(s), obs=clip(s["raw"], 1500)), "评审")
        decision = v.get("decision", "continue")
        if need_write(s) and decision == "finish":
            decision = "continue"
            v["summary"] = T["review_rewrite_write"]
        recent = " ".join(clip(e, 500) for e in s.get("evidence", [])[-5:])
        active_text = s.get("active", {}).get("text", "") if s.get("active") else ""
        check_text = active_text.lower() if LANG == "en" else active_text
        if s.get("active") and T["task_write_kw"] in check_text and (T["mark_written_verified"] in recent or T["mark_written_ok"] in recent):
            s["active"]["status"] = "done"
        has_pending_tasks = any(t.get("status") == "pending" for t in s.get("tasks", []))
        if has_pending_tasks:
            decision = "continue"
            v["summary"] = T["review_pending"]
        if decision == "finish" and s.get("active"):
            s["active"]["status"] = "done"
        if decision == "finish" and any(t.get("status") in ("active", "pending") for t in s.get("tasks", [])):
            decision = "continue"
            v["summary"] = T["review_pending"]
        thought = clean(str(v.get("summary", "")))
        s["thought"].append({"phase": "reflect", "text": clip(thought, 500)})
        s["hist"].append({"phase": "reflect", "text": f"{decision}（{w}）"})
        if decision == "finish" or s["i"] >= s["max"]:
            s["phase"] = "final"
        else:
            s["i"] += 1
            s["phase"] = "plan"
        out = tpl("review_out", d=decision, w=w)
    else:
        if not s.get("final"):
            s["models"].setdefault("output", s["models"]["head"])
            system = T["output_system"]
            user = tpl("output_user", goal=s["goal"], brief=s["brief"],
                       evidence=chr(10).join(clip(e, 2000) for e in s["evidence"]) or T["none"])
            answer = clean(call(s, "output", system, user))
            if len(answer) < 2 or answer.startswith("{"):
                answer = clean(call(s, "output", system + T["output_retry"], user))
            s["final"] = answer or T["output_none"]
        s["done"] = True
        s["hist"].append({"phase": "final", "text": T["final_delivered"]})
        out = T["final_out"] + s["final"]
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
                print(f"[{T['tag_handoff']}] #{h['step']} {h['from']}→{h['to']}{T['bar']}{h['subtask']}")
        save(p, s)
        if thought:
            print(f"[{T['tag_thought']}]", clip(thought, 250))
        print(f"[{phase}] {out}")

def init(a):
    cfg = json.load(open(a.config, encoding="utf-8")) if a.config else {}
    goal = a.goal or cfg.get("goal")
    if not goal:
        raise SystemExit(T["no_goal"])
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
            raise SystemExit(T["openai_head"])
        models = {"head": head, "output": head, "worker": head}
    else:
        names = [m["name"] for m in json.load(urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=10))["models"]]
        if not names:
            raise SystemExit(T["no_models"])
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
        "goal": goal, "role": a.role or cfg.get("role", T["default_role"]), "url": url,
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
    system = T["split_system"]
    raw = jcall(s, "head", system, tpl("split_user", goal=goal), "拆任务").get("tasks") or []
    pool = s["pool"] if s["sub"] else []
    for t in raw:
        if isinstance(t, dict) and t.get("text"):
            t["model"] = t.get("model") if t.get("model") in pool else (pool[s["k"] % len(pool)] if pool else s["models"]["head"])
            s["k"] += 1
            t["status"] = "pending"
            s["tasks"].append(t)
    os.makedirs(s["root"], exist_ok=True)
    save(sp(a.state), s)
    print(tpl("init_done", state=sp(a.state), goal=goal, head=models["head"],
              sub=T["show_on"] if sub else T["show_off"], pool=pool, mode=mode,
              prov=provider, script=T["init_next_script"]))

def show(a):
    s = load(sp(a.state))
    print(T["show_phase"].replace("__PHASE__", s["phase"]).replace("__I__", str(s["i"]))
          .replace("__STATUS__", T["show_status_done"] if s["done"] else T["show_status_run"]))
    print(T["show_models"].replace("__HEAD__", s["models"]["head"])
          .replace("__SUB__", T["show_on"] if s["sub"] else T["show_off"]).replace("__POOL__", str(s["pool"]))
          .replace("__JOIN__", T["show_yes"] if s["join"] else T["show_no"]))
    print(tpl("show_shell", mode=s.get("shell_mode", "confirm")))
    key = s.get("api_key", "")
    masked = ("sk-..." + key[-4:]) if key else T["show_key_unset"]
    print(tpl("show_api", prov=s.get("api_provider", "ollama"), base=s.get("api_base", ""), key=masked))
    if not s["mock"]:
        v = vr(s)
        print(T["show_vram"].replace("__TOTAL__", str(v["total"])).replace("__USED__", str(v["used"]))
              .replace("__RESERVE__", str(v["reserve"])).replace("__HEAD__", str(v["head"]))
              .replace("__FREE__", str(v["free"])))
        print(T["show_est"] + ", ".join(f"{k}:{n}" for k, n in v["est"].items()))
    print(T["show_brief"] + clip(s["brief"], 300))
    if s["final"]:
        print(T["show_output"] + s["final"])
    print(T["show_handoffs"] + "\n".join(f"#{h['step']} {h['from']}→{h['to']}{T['bar']}{h['subtask']}" for h in s["handoffs"][-5:]))
    print(T["show_thoughts"] + "\n".join(f"{t['phase']}: {clip(t['text'], 150)}" for t in s["thought"][-10:]))


def main():
    p = argparse.ArgumentParser(description=T["argparse_desc"], epilog=T["argparse_epilog"])
    p.add_argument("--lang", choices=("zh", "en"), default=LANG, help="language pack / 语言包")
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
    for cmd, help_text in (("next", T["help_next"]), ("auto", T["help_auto"]),
                           ("show", T["help_show"]), ("reset", T["help_reset"])):
        q = sub.add_parser(cmd, help=help_text)
        q.add_argument("--state")
        q.add_argument("--steps", type=int, default=30)
    a = p.parse_args()
    if a.lang != LANG:
        set_lang(a.lang)
    try:
        if a.cmd == "init":
            init(a)
        elif a.cmd == "reset":
            path = sp(a.state)
            if os.path.exists(path):
                os.remove(path)
            print(T["reset_done"])
        elif a.cmd == "show":
            show(a)
        else:
            run(a, 1 if a.cmd == "next" else a.steps)
    except Exception as exc:
        print(T["error_prefix"] + str(exc), file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    set_lang("zh")
    main()
