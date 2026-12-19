# -*- coding: utf-8 -*-
"""用户级进化钩子：
1. sessionStart：开场注入固定抉择
2. prompt：判别用户是否纠错上一轮 → 自动给上一轮召回记忆加/扣信用（优胜劣汰）
3. preTool：记工具清单 + 推广角色门禁
4. postTool：本轮首次工具调用后，按用户当轮原话自动做「主脑 + XERJ + Hindsight」三层精准注入
5. response / stop：写 SessionCase + 调 VPS Ollama 提炼结论标题规则 + 异步镜像 Hindsight
失败一律放行，不阻断会话。
"""
from __future__ import print_function

import json
import os
import re
import sys

try:
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
except ImportError:
    from urllib import urlencode
    from urllib2 import Request, urlopen

RULES = os.path.join(os.path.expanduser("~"), ".cursor", "rules")
PROMO_RE = re.compile(u"推广|引流|获客|私域|收录|怎么推|找到我")
PROMO_ROLES = (
    "growth-hacker.mdc",
    "baidu-seo-specialist.mdc",
    "private-domain-operator.mdc",
)
EXTRA_ROLES = (
    (u"抖音", "douyin-strategist.mdc"),
    (u"小红书", "xiaohongshu-specialist.mdc"),
    (u"公众号", "wechat-official-account-manager.mdc"),
    (u"淘宝", "china-e-commerce-operator.mdc"),
    (u"京东", "china-e-commerce-operator.mdc"),
    (u"拼多多", "china-e-commerce-operator.mdc"),
    (u"上架", "china-e-commerce-operator.mdc"),
)

DEFAULT_BRAIN_HOME = "/opt/brain" if os.name != "nt" else r"C:\benji\brain"
BRAIN = os.environ.get("BRAIN_HOME", DEFAULT_BRAIN_HOME)
BASE = os.environ.get("BRAIN_URL", "http://127.0.0.1:18099").rstrip("/")
SESSION_DIR = os.path.join(BRAIN, "data", "sessions")
CURRENT = os.path.join(SESSION_DIR, "current.txt")
SECRET_RE = re.compile(
    r"ghp_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9]{10,}|"
    r"AKIA[0-9A-Z]{16}|BEGIN (OPENSSH |RSA )?PRIVATE KEY|Bearer\s+\S+"
)
QUERY_TAG_RE = re.compile(r"<user_query>\s*(.*?)\s*</user_query>", re.S)
CORRECT_RE = re.compile(
    u"(你没听懂|不是这样|说错了|理解错了|纠正|我的意思是|不是双脑|不是两个|搞错了|不对[，,。！!]|重来|别瞎)"
)


def emit(payload):
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8", "replace")
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(raw)
        buf.flush()
    else:
        sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
        sys.stdout.flush()


def log(msg):
    try:
        if not os.path.isdir(os.path.join(BRAIN, "data")):
            os.makedirs(os.path.join(BRAIN, "data"))
        with open(os.path.join(BRAIN, "data", "hook.log"), "a", encoding="utf-8") as handle:
            handle.write(clean(msg) + "\n")
    except Exception:
        pass


def read_input():
    stream = getattr(sys.stdin, "buffer", None)
    raw = stream.read() if stream is not None else sys.stdin.read().encode("utf-8", "replace")
    if not raw or not raw.strip():
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}


def redact(text):
    text = text or ""
    return SECRET_RE.sub("REDACTED", text)


def http_json(method, path, body=None, timeout=8):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(BASE + path, data=data, headers=headers)
    req.get_method = lambda: method
    resp = urlopen(req, timeout=timeout)
    try:
        return json.loads(resp.read().decode("utf-8"))
    finally:
        resp.close()


def session_id(payload):
    for key in ("session_id", "conversation_id", "composer_id"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def ensure_dir():
    if not os.path.isdir(SESSION_DIR):
        os.makedirs(SESSION_DIR)


def current_id():
    try:
        with open(CURRENT, "r", encoding="utf-8") as handle:
            return handle.read().strip()
    except Exception:
        return ""


def set_current(sid):
    ensure_dir()
    with open(CURRENT, "w", encoding="utf-8") as handle:
        handle.write(sid)


def state_path(sid):
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", sid)[:80]
    return os.path.join(SESSION_DIR, safe + ".json")


def _default_state(sid):
    return {
        "id": sid,
        "prompts": [],
        "responses": [],
        "tool_calls": [],
        "recalled_ids": [],
        "routed_skills": [],
        "turn_injected": False,
        "turn_responded": False,
        "feedback_settled": True,
    }


def load_state(sid):
    path = state_path(sid)
    if not os.path.isfile(path):
        return _default_state(sid)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        data = _default_state(sid)
    for k, v in _default_state(sid).items():
        data.setdefault(k, v)
    return data


def save_state(state):
    ensure_dir()
    path = state_path(state["id"])
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)


def clean(text):
    if not isinstance(text, str):
        return ""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "replace").decode("utf-8")


def extract_query(raw):
    raw = clean(raw)
    m = QUERY_TAG_RE.search(raw)
    if m:
        return m.group(1).strip()
    return raw.strip()


def clip(text, limit):
    text = redact(clean(text)).strip()
    if len(text) > limit:
        return text[:limit]
    return text


def on_start(payload):
    sid = session_id(payload) or "session"
    set_current(sid)
    save_state(_default_state(sid))
    text = ""
    try:
        pack = http_json("GET", "/v1/context?" + urlencode({"task": "", "limit": "4"}))
        text = pack.get("text") or ""
    except Exception as exc:
        text = "大脑暂时连不上（%s）。有仓库就执行：python %s pull" % (
            exc, os.path.join(BRAIN, "sync_cursorrules.py")
        )
    extra = (
        "永久记忆在唯一主脑。本轮首次调用工具时会自动按你的任务补充 主脑+XERJ+Hindsight 三层精准召回。"
        "本场结束自动用模型提炼规律入库，不要把密钥写进记忆。用户说「脑同步」时先 pull 再 push。"
    )
    emit({"additional_context": (text + "\n" + extra).strip()})


def promo_roles(prompt):
    prompt = clean(prompt)
    if not prompt or not PROMO_RE.search(prompt):
        return []
    names = list(PROMO_ROLES)
    for word, filename in EXTRA_ROLES:
        if word in prompt and filename not in names:
            names.append(filename)
    paths = []
    for name in names:
        path = os.path.join(RULES, name)
        if os.path.isfile(path):
            paths.append(path)
    return paths


FOLLOWUP_MARK = u"【先读角色】"


def role_bundle(paths):
    parts = []
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                body = handle.read().strip()
        except Exception:
            body = ""
        if body:
            parts.append("## " + os.path.basename(path) + "\n" + body)
    return "\n\n".join(parts)


def deliver_roles(paths):
    bundle = role_bundle(paths)
    if not bundle:
        bundle = "\n".join(paths)
    return (
        "下面是必须遵守的角色全文。按这些角色回答用户原来的问题，并继续查网站。"
        "不要写一份没用到这些角色的泛泛方案。\n\n" + bundle
    )


def settle_previous_turn_feedback(state, new_user_text):
    """优胜劣汰：若上一轮注入过记忆且已回复，按用户下一句是否纠错给记忆加减信用。"""
    if state.get("feedback_settled"):
        return
    mids = state.get("recalled_ids") or []
    skills = state.get("routed_skills") or []
    if not state.get("turn_responded") or (not mids and not skills):
        state["feedback_settled"] = True
        return
    outcome = "harmful" if CORRECT_RE.search(new_user_text or "") else "helpful"
    try:
        res = http_json("POST", "/v1/feedback", {
            "memory_ids": mids,
            "outcome": outcome,
            "skills": skills if outcome == "helpful" else [],
        }, timeout=5)
        log("evo_feedback: %s ids=%s updated=%s" % (outcome, mids[:6], (res or {}).get("updated")))
    except Exception as exc:
        log("evo_feedback skip: %s" % exc)
    state["feedback_settled"] = True


def on_prompt(payload):
    sid = session_id(payload) or current_id() or "session"
    raw_prompt = payload.get("prompt") or payload.get("text") or ""
    q_text = extract_query(raw_prompt)
    if q_text:
        state = load_state(sid)
        if not q_text.startswith(FOLLOWUP_MARK):
            settle_previous_turn_feedback(state, q_text)
        state["prompts"].append(clip(q_text, 1500))
        state["prompts"] = state["prompts"][-30:]
        state["turn_injected"] = False
        state["turn_responded"] = False
        state["recalled_ids"] = []
        state["routed_skills"] = []
        if not q_text.startswith(FOLLOWUP_MARK):
            roles = promo_roles(q_text)
            if roles:
                state["pending_roles"] = roles
                state["roles_delivered"] = False
            else:
                state["pending_roles"] = []
        save_state(state)
        set_current(sid)
    emit({"continue": True})


def tool_path(tool_input):
    if not isinstance(tool_input, dict):
        return ""
    for key in ("path", "file_path", "target_file", "file"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def record_tool(state, payload):
    """凡调用必记，供 SessionCase 工具清单。"""
    name = payload.get("tool_name") or payload.get("tool") or payload.get("name") or "unknown"
    if not isinstance(name, str):
        name = "unknown"
    inp = payload.get("tool_input") or payload.get("input") or payload.get("arguments") or {}
    if isinstance(inp, str):
        try:
            inp = json.loads(inp)
        except Exception:
            inp = {"raw": clip(inp, 200)}
    if not isinstance(inp, dict):
        inp = {"raw": clip(str(inp), 200)}
    digest_parts = []
    for key in ("command", "path", "file_path", "pattern", "query", "namespace", "toolName", "tool"):
        if key in inp and inp[key] is not None:
            digest_parts.append("%s=%s" % (key, clip(str(inp[key]), 80)))
    args_digest = "; ".join(digest_parts) if digest_parts else clip(json.dumps(inp, ensure_ascii=False), 120)
    category = "other"
    lname = name.lower()
    if name in ("Shell", "Bash") or "shell" in lname:
        category = "shell_cli"
    elif name in ("Read",):
        category = "editor_read"
    elif name in ("Write", "StrReplace", "Delete", "EditNotebook"):
        category = "editor_write"
    elif name in ("Glob", "Grep", "SemanticSearch"):
        category = "search"
    elif "mcp" in lname or name in ("CallDynamicTool", "GetDynamicTools") or inp.get("namespace"):
        category = "mcp"
    elif name.startswith("browser_") or "Browser" in name:
        category = "browser"
    elif name.startswith("computer_"):
        category = "computer_use"
    elif name == "Task":
        category = "subagent"
    entry = {
        "tool_call_id": "hook_%s" % (len(state.get("tool_calls") or []) + 1),
        "name": name,
        "category": category,
        "args_digest": args_digest,
        "result_status": "unknown",
        "provider": "cursor_builtin",
        "mcp_namespace": inp.get("namespace") if isinstance(inp.get("namespace"), str) else None,
        "mcp_tool": inp.get("toolName") or inp.get("tool"),
        "raw_ref": "hook:preTool",
    }
    state.setdefault("tool_calls", []).append(entry)
    state["tool_calls"] = state["tool_calls"][-200:]


def on_pre_tool(payload):
    sid = session_id(payload) or current_id()
    if not sid:
        emit({"permission": "allow"})
        return
    state = load_state(sid)
    try:
        record_tool(state, payload)
        save_state(state)
    except Exception as exc:
        log("record_tool failed: " + str(exc))
    pending = [path for path in (state.get("pending_roles") or []) if os.path.isfile(path)]
    if not pending:
        emit({"permission": "allow"})
        return
    raw = tool_path(payload.get("tool_input") or {})
    folded = raw.replace("/", "\\").lower()
    kept = []
    for path in pending:
        if os.path.basename(path).lower() in folded:
            continue
        kept.append(path)
    if not kept or len(kept) < len(pending):
        state["pending_roles"] = kept
        save_state(state)
        emit({"permission": "allow"})
        return
    state["pending_roles"] = []
    state["roles_delivered"] = True
    save_state(state)
    emit({
        "permission": "deny",
        "agent_message": deliver_roles(kept),
    })


def on_post_tool(payload):
    """本轮首次工具调用完成时，按当轮提问精准召回三层记忆注入上下文，并记录召回 ID 待下轮验真。"""
    sid = session_id(payload) or current_id()
    if not sid:
        emit({})
        return
    state = load_state(sid)
    if state.get("turn_injected") or not state.get("prompts"):
        emit({})
        return
    latest_prompt = state["prompts"][-1]
    if len(latest_prompt) < 2:
        state["turn_injected"] = True
        save_state(state)
        emit({})
        return
    inp = payload.get("tool_input") or payload.get("input") or {}
    cmd_str = inp.get("command", "") if isinstance(inp, dict) else str(inp)
    already_manual_ctx = ("client.py" in cmd_str and "context" in cmd_str)
    try:
        if BRAIN not in sys.path:
            sys.path.insert(0, BRAIN)
        import client as brain_client

        built = brain_client.build_full_context(
            latest_prompt[:240],
            limit=5,
            xerj_limit=3,
            hindsight_limit=3,
        )
        state["turn_injected"] = True
        state["recalled_ids"] = built.get("memory_ids") or []
        state["routed_skills"] = built.get("skills") or []
        state["feedback_settled"] = False
        save_state(state)
        log("turn_inject: prompt=%s ids=%s manual=%s" % (
            latest_prompt[:28], state["recalled_ids"][:6], already_manual_ctx
        ))
        if already_manual_ctx:
            emit({})
            return
        emit({"additional_context": built["text"].strip()})
        return
    except Exception as exc:
        state["turn_injected"] = True
        save_state(state)
        log("turn_inject skip: %s" % exc)
        emit({})


def on_response(payload):
    sid = session_id(payload) or current_id() or "session"
    text = payload.get("text") or ""
    if isinstance(text, str) and text.strip():
        state = load_state(sid)
        state["responses"].append(clip(text, 1500))
        state["responses"] = state["responses"][-30:]
        state["turn_responded"] = True
        save_state(state)
    emit({})


def role_followup(state, payload):
    if state.get("roles_delivered"):
        return ""
    pending = [path for path in (state.get("pending_roles") or []) if os.path.isfile(path)]
    if not pending:
        return ""
    try:
        loop_count = int(payload.get("loop_count") or 0)
    except (TypeError, ValueError):
        loop_count = 0
    state["pending_roles"] = []
    state["roles_delivered"] = True
    save_state(state)
    if loop_count >= 1:
        return ""
    return FOLLOWUP_MARK + deliver_roles(pending)


def on_stop(payload):
    if payload.get("status") not in (None, "", "completed"):
        emit({})
        return
    sid = session_id(payload) or current_id()
    if not sid:
        emit({})
        return
    state = load_state(sid)
    if not state["prompts"] and not state["responses"]:
        emit({})
        return
    followup = role_followup(state, payload)
    if followup:
        emit({"followup_message": followup})
        return
    try:
        http_json("POST", "/v1/session", {
            "session_id": sid,
            "prompts": state["prompts"],
            "responses": state["responses"],
            "auto_distill": False,
        }, timeout=15)
    except Exception as exc:
        log("stop failed: " + str(exc))
    try:
        if BRAIN not in sys.path:
            sys.path.insert(0, BRAIN)
        import session_case  # noqa: E402
        runtime = "ssh_remote" if os.name != "nt" and os.path.isdir("/opt/brain") else "local_cursor"
        result, _case = session_case.organize_and_publish(state, runtime=runtime)
        log("session_case: %s" % json.dumps({
            "ok": result.get("ok"),
            "case_id": result.get("case_id"),
            "status": result.get("status"),
            "completeness": result.get("completeness"),
            "written": [w.get("kind") + ":" + (w.get("title") or "")[:24] for w in (result.get("written") or [])],
        }, ensure_ascii=False))
    except Exception as exc:
        log("session_case failed: " + str(exc))
    emit({})


def main():
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    payload = read_input()
    try:
        if event == "sessionStart":
            on_start(payload)
        elif event == "prompt":
            on_prompt(payload)
        elif event == "preTool":
            on_pre_tool(payload)
        elif event == "postTool":
            on_post_tool(payload)
        elif event == "response":
            on_response(payload)
        elif event == "stop":
            on_stop(payload)
        else:
            emit({})
    except Exception as exc:
        log(event + " error: " + str(exc))
        if event == "prompt":
            emit({"continue": True})
        elif event == "preTool":
            emit({"permission": "allow"})
        else:
            emit({})
    return 0


if __name__ == "__main__":
    sys.exit(main())
