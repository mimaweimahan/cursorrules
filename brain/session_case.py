# -*- coding: utf-8 -*-
"""SessionCase 整理器 v0.1：L0 → L1 场次解剖 → 门禁 → L2 写入唯一主脑。

规范：SESSION_CASE_SPEC.md
用法：
  python session_case.py organize --session-id SID
  python session_case.py organize --transcript path.jsonl
  python session_case.py organize --state path.json
钩子 stop 也会调用 organize_and_publish。
"""
from __future__ import print_function

import argparse
import hashlib
import json
import os
import re
import socket
import sys
import time
from collections import Counter
from datetime import datetime

try:
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
except ImportError:
    from urllib import urlencode
    from urllib2 import Request, urlopen

SCHEMA_VERSION = "0.1"
BRAIN_HOME = os.environ.get("BRAIN_HOME", os.path.dirname(os.path.abspath(__file__)))
BRAIN_URL = os.environ.get("BRAIN_URL", "http://127.0.0.1:18099").rstrip("/")
SESSION_DIR = os.path.join(BRAIN_HOME, "data", "sessions")
CASES_DIR = os.path.join(BRAIN_HOME, "data", "session_cases")

SECRET_RE = re.compile(
    r"(ghp_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9]{10,}|"
    r"AKIA[0-9A-Z]{16}|BEGIN (OPENSSH |RSA )?PRIVATE KEY|Bearer\s+\S+|"
    r"(password|passwd|api[_-]?key|secret|token)\s*[:=：]\s*\S+)",
    re.I,
)
QUERY_RE = re.compile(r"<user_query>\s*(.*?)\s*</user_query>", re.S)
CONSTRAIN_RE = re.compile(
    u"(只能|必须|不要|禁止|一定要|严禁|别再|不要再|只能有一个|不要两个)"
)
CORRECT_RE = re.compile(u"(你没听懂|不是这样|说错了|理解错了|纠正|我的意思是|不是双脑|不是两个)")
DONE_HINT_RE = re.compile(u"(已完成|验收通过|PASS|通过|落地|已就绪|已迁)")

TOOL_CATEGORY = {
    "Shell": "shell_cli",
    "Bash": "shell_cli",
    "Read": "editor_read",
    "Write": "editor_write",
    "StrReplace": "editor_write",
    "Delete": "editor_write",
    "EditNotebook": "editor_write",
    "Glob": "search",
    "Grep": "search",
    "SemanticSearch": "search",
    "CallDynamicTool": "mcp",
    "GetDynamicTools": "mcp",
    "Task": "subagent",
    "AwaitShell": "shell_cli",
}


def now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def redact(text):
    return SECRET_RE.sub("REDACTED", text or "")


def clip(text, n):
    text = redact(text).strip()
    return text[:n] if len(text) > n else text


def http_json(method, path, body=None, query=None, timeout=20):
    url = BRAIN_URL + path
    if query:
        url += "?" + urlencode(query)
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers)
    req.get_method = lambda: method
    resp = urlopen(req, timeout=timeout)
    try:
        return json.loads(resp.read().decode("utf-8"))
    finally:
        resp.close()


def clean_user(raw):
    raw = raw or ""
    m = QUERY_RE.search(raw)
    if m:
        raw = m.group(1)
    lines = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("<") and s.endswith(">"):
            continue
        if s.startswith("<timestamp>"):
            continue
        lines.append(s)
    return clip(" ".join(lines), 800)


def speech_acts(text):
    acts = []
    if CORRECT_RE.search(text):
        acts.append("correct")
    if CONSTRAIN_RE.search(text):
        acts.append("constrain")
    if u"不要" in text or u"禁止" in text or u"别" in text:
        acts.append("reject")
    if text.endswith(u"：") or text.endswith("?") or text.endswith(u"？") or u"吗" in text[-4:]:
        acts.append("ask")
    if u"做" in text or u"实现" in text or u"验收" in text or u"部署" in text:
        acts.append("command")
    if not acts:
        acts.append("ask")
    return acts


def categorize_tool(name, inp):
    if name in TOOL_CATEGORY:
        return TOOL_CATEGORY[name]
    if name.startswith("browser_") or "Browser" in name:
        return "browser"
    if name.startswith("computer_"):
        return "computer_use"
    if "mcp" in (name or "").lower() or (isinstance(inp, dict) and inp.get("namespace")):
        return "mcp"
    if name in ("Shell",):
        return "shell_cli"
    return "other"


def digest_args(inp):
    if not isinstance(inp, dict):
        return clip(str(inp), 120)
    parts = []
    for key in ("command", "path", "file_path", "pattern", "query", "namespace", "toolName", "tool"):
        if key in inp and inp[key] is not None:
            parts.append("%s=%s" % (key, clip(str(inp[key]), 80)))
    if not parts:
        parts.append(clip(json.dumps(inp, ensure_ascii=False), 120))
    return "; ".join(parts)


def load_state(path_or_sid):
    if os.path.isfile(path_or_sid):
        with open(path_or_sid, "r", encoding="utf-8") as handle:
            return json.load(handle)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", path_or_sid)[:80]
    path = os.path.join(SESSION_DIR, safe + ".json")
    if not os.path.isfile(path):
        raise IOError("missing state " + path)
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def parse_transcript(path):
    """Return prompts, responses, tool_calls from agent transcript jsonl."""
    prompts = []
    responses = []
    tools = []
    if not path or not os.path.isfile(path):
        return prompts, responses, tools
    with open(path, "r", encoding="utf-8") as handle:
        line_no = 0
        for line in handle:
            line_no += 1
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            role = rec.get("role")
            msg = rec.get("message") or {}
            content = msg.get("content") if isinstance(msg, dict) else rec.get("content")
            if role == "user":
                text = ""
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    for item in content:
                        if isinstance(item, dict) and item.get("type") == "text":
                            text += item.get("text") or ""
                q = clean_user(text)
                if q:
                    prompts.append({"text": q, "raw_ref": "transcript:%s#L%s" % (path, line_no)})
            if role == "assistant":
                texts = []
                if isinstance(content, str):
                    texts.append(content)
                elif isinstance(content, list):
                    for item in content:
                        if not isinstance(item, dict):
                            continue
                        if item.get("type") == "text" and item.get("text"):
                            texts.append(item.get("text"))
                        if item.get("type") in ("tool_use", "tool_call"):
                            name = item.get("name") or "unknown"
                            inp = item.get("input") or item.get("arguments") or {}
                            if isinstance(inp, str):
                                try:
                                    inp = json.loads(inp)
                                except ValueError:
                                    inp = {"raw": inp}
                            tools.append({
                                "tool_call_id": item.get("id") or ("t%s" % len(tools)),
                                "name": name,
                                "category": categorize_tool(name, inp),
                                "args_digest": digest_args(inp if isinstance(inp, dict) else {}),
                                "result_status": "unknown",
                                "raw_ref": "transcript:%s#L%s" % (path, line_no),
                                "provider": "cursor_builtin",
                            })
                blob = clip("\n".join(texts), 1500)
                if blob:
                    responses.append({"text": blob, "raw_ref": "transcript:%s#L%s" % (path, line_no)})
    return prompts, responses, tools


def find_transcript(session_id):
    """Best-effort locate Cursor agent-transcript for session."""
    roots = [
        os.path.join(os.environ.get("USERPROFILE", ""), ".cursor", "projects"),
        os.path.join(os.environ.get("HOME", ""), ".cursor", "projects"),
    ]
    needle = (session_id or "")[:12]
    if not needle:
        return ""
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            if "agent-transcripts" not in dirpath.replace("\\", "/"):
                continue
            for name in filenames:
                if name.endswith(".jsonl") and needle in name:
                    return os.path.join(dirpath, name)
            for name in dirnames:
                if needle in name:
                    cand = os.path.join(dirpath, name, name + ".jsonl")
                    if os.path.isfile(cand):
                        return cand
    return ""


def build_case(state, transcript_path="", runtime="", workspace=""):
    unknown = []
    sid = (state.get("id") or state.get("session_id") or "unknown").strip()
    host = socket.gethostname()
    if not runtime:
        if os.name != "nt" and os.path.isdir("/opt/brain"):
            runtime = "ssh_remote"
        else:
            runtime = "local_cursor"
    prompts = state.get("prompts") or []
    responses = state.get("responses") or []
    hook_tools = state.get("tool_calls") or []

    t_prompts, t_responses, t_tools = parse_transcript(transcript_path) if transcript_path else ([], [], [])
    # Prefer richer transcript texts when available
    discourse_prompts = t_prompts if t_prompts else [{"text": p, "raw_ref": "hook:prompt"} for p in prompts if p]
    discourse_responses = t_responses if t_responses else [{"text": r, "raw_ref": "hook:response"} for r in responses if r]

    # Merge tools: transcript first, then hook-only
    tools = list(t_tools)
    seen = set((t.get("name"), t.get("args_digest")) for t in tools)
    for ht in hook_tools:
        key = (ht.get("name"), ht.get("args_digest"))
        if key not in seen:
            tools.append(ht)
            seen.add(key)

    events = []
    seq = 0

    def add_event(actor, etype, payload_ref="", extra=None):
        nonlocal seq
        seq += 1
        ev = {
            "event_id": "e%s" % seq,
            "seq": seq,
            "sequence_only": True,
            "t": None,
            "actor": actor,
            "type": etype,
            "ref": [],
            "payload_ref": payload_ref,
        }
        if extra:
            ev.update(extra)
        events.append(ev)
        return ev["event_id"]

    turns = []
    n = max(len(discourse_prompts), len(discourse_responses))
    for i in range(n):
        turn = {"turn_index": i}
        if i < len(discourse_prompts):
            ut = discourse_prompts[i]
            text = ut["text"] if isinstance(ut, dict) else str(ut)
            ref = ut.get("raw_ref") if isinstance(ut, dict) else "hook:prompt"
            eid = add_event("user", "utterance", ref)
            turn["user_utterance"] = {
                "raw_ref": ref,
                "text": text,
                "speech_acts": speech_acts(text),
                "event_id": eid,
            }
        if i < len(discourse_responses):
            rt = discourse_responses[i]
            text = rt["text"] if isinstance(rt, dict) else str(rt)
            ref = rt.get("raw_ref") if isinstance(rt, dict) else "hook:response"
            eid = add_event("agent", "utterance", ref)
            turn["agent_reply"] = {
                "raw_ref": ref,
                "summary": clip(text, 400),
                "commitments": [],
                "event_id": eid,
            }
        turns.append(turn)

    # Goals: one per distinct user command/ask turn (simplified)
    goals = []
    for turn in turns:
        uu = turn.get("user_utterance") or {}
        text = uu.get("text") or ""
        if not text:
            continue
        acts = uu.get("speech_acts") or []
        if "command" in acts or "ask" in acts or True:
            gid = "g%s" % (len(goals) + 1)
            goals.append({
                "goal_id": gid,
                "statement": clip(text, 200),
                "priority": "P0" if len(goals) == 0 else "P1",
                "acceptance_criteria": ["unknown"],
                "out_of_scope": [],
                "dependencies": [],
                "status": "unknown",
                "evidence_of_status": [],
                "raw_ref": uu.get("raw_ref"),
            })
            unknown.append("goals.%s.acceptance_criteria" % gid)
            unknown.append("goals.%s.status" % gid)

    # Heuristic goal status from last reply
    last_reply = ""
    if discourse_responses:
        last = discourse_responses[-1]
        last_reply = last["text"] if isinstance(last, dict) else str(last)
    if goals:
        if DONE_HINT_RE.search(last_reply):
            goals[0]["status"] = "done"
            goals[0]["evidence_of_status"] = ["final_answer.summary"]
            goals[0]["acceptance_criteria"] = ["agent claimed done in final answer (claimed)"]
        else:
            goals[0]["status"] = "partial" if last_reply else "open"

    # Tools + steps
    steps = []
    tool_calls = []
    for i, t in enumerate(tools):
        tid = t.get("tool_call_id") or ("tool_%s" % (i + 1))
        cat = t.get("category") or categorize_tool(t.get("name"), {})
        eid = add_event("tool", "tool_call", t.get("raw_ref") or "hook:tool", {"tool_call_id": tid})
        method = "other"
        if cat == "shell_cli":
            method = "exec_cli"
        elif cat == "mcp":
            method = "mcp"
        elif cat == "editor_read":
            method = "read"
        elif cat == "editor_write":
            method = "edit"
        elif cat == "search":
            method = "search"
        elif cat == "browser":
            method = "browser"
        step_id = "s%s" % (i + 1)
        steps.append({
            "step_id": step_id,
            "goal_ids": [goals[0]["goal_id"]] if goals else [],
            "intent": clip(t.get("name") + " " + (t.get("args_digest") or ""), 160),
            "method": method,
            "expected_effect": "unknown",
            "actual_effect": "unknown",
            "status": t.get("result_status") or "unknown",
            "superseded_by": None,
            "parent_step": None,
            "children": [],
        })
        unknown.append("plan.steps.%s.actual_effect" % step_id)
        tool_calls.append({
            "tool_call_id": tid,
            "seq": i + 1,
            "t": None,
            "step_id": step_id,
            "category": cat,
            "name": t.get("name") or "unknown",
            "provider": t.get("provider") or "cursor_builtin",
            "cli_binary": None,
            "command_summary": t.get("args_digest") or "",
            "mcp_namespace": t.get("mcp_namespace"),
            "mcp_tool": t.get("mcp_tool"),
            "targets": [],
            "args_digest": t.get("args_digest") or "",
            "result_status": t.get("result_status") or "unknown",
            "result_digest": t.get("result_digest") or "",
            "related_correction_id": None,
            "event_id": eid,
        })

    by_cat = {}
    for tc in tool_calls:
        c = tc["category"]
        by_cat.setdefault(c, {"count": 0, "ok": 0, "error": 0})
        by_cat[c]["count"] += 1
        if tc["result_status"] == "ok":
            by_cat[c]["ok"] += 1
        if tc["result_status"] == "error":
            by_cat[c]["error"] += 1

    inventory_gap = []
    # If only hooks (no transcript), gap unknown
    if not transcript_path:
        unknown.append("tool_summary.unlisted_detected_in_transcript")
        unlisted = None
    else:
        unlisted = False

    # Errors / corrections from user correct acts
    errors = []
    corrections = []
    for turn in turns:
        uu = turn.get("user_utterance") or {}
        if "correct" in (uu.get("speech_acts") or []):
            eid = "err%s" % (len(errors) + 1)
            errors.append({
                "error_id": eid,
                "symptom": clip(uu.get("text") or "", 200),
                "root_cause_hypothesis": "user correction",
                "root_cause_confirmed": "unknown",
                "failure_type": "misunderstanding",
                "trigger_event_ids": [uu.get("event_id")] if uu.get("event_id") else [],
                "impact": "unknown",
            })
            cid = "cor%s" % (len(corrections) + 1)
            corrections.append({
                "correction_id": cid,
                "fixes_error_ids": [eid],
                "action_step_ids": [],
                "user_driven": True,
                "resolved": "partial" if last_reply else False,
                "lesson": clip(uu.get("text") or "", 200),
            })
            add_event("user", "correction", uu.get("raw_ref") or "")

    # Emphases
    emphases = []
    key_counts = Counter()
    for turn in turns:
        uu = turn.get("user_utterance") or {}
        text = uu.get("text") or ""
        if "constrain" in (uu.get("speech_acts") or []) or CONSTRAIN_RE.search(text):
            key = clip(text, 40)
            # normalize common brain constraint
            if u"一个大脑" in text or u"两个大脑" in text or u"双脑" in text:
                key = "single_brain_only"
            key_counts[key] += 1
    for key, count in key_counts.items():
        emphases.append({
            "text": key,
            "normalized_key": key,
            "count_in_case": count,
            "first_turn": 0,
            "last_turn": 0,
            "force": "hard" if key == "single_brain_only" or count >= 2 else "soft",
        })

    claims = []
    if last_reply:
        claims.append({
            "claim_id": "c1",
            "text": clip(last_reply, 300),
            "confidence": "claimed",
            "evidence_refs": [],
        })

    overall = "unknown"
    if goals and goals[0]["status"] == "done":
        overall = "partial"  # no hard verification yet
    elif last_reply:
        overall = "partial"
    elif not discourse_prompts:
        overall = "aborted"

    case_id = "%s:%s:%s" % (
        host,
        hashlib.sha1((workspace or runtime or "ws").encode("utf-8")).hexdigest()[:8],
        sid[:32],
    )

    case = {
        "case_id": case_id,
        "schema_version": SCHEMA_VERSION,
        "status": "drafting",
        "created_at": now_iso(),
        "closed_at": now_iso(),
        "timezone": "Asia/Shanghai",
        "host": host,
        "runtime": runtime,
        "workspace": workspace or "unknown",
        "agent_identity": state.get("agent_identity") or "unknown",
        "source_channel": "transcript_file" if transcript_path else "cursor_hooks",
        "redaction_level": "secrets_stripped",
        "completeness": 0,
        "unknown_fields": [],
        "identity_weak": len(sid) < 8,
        "session_id": sid,
        "events": events,
        "discourse": {"turns": turns},
        "intent": {
            "motivation": "unknown",
            "goals": goals,
        },
        "plan": {"steps": steps},
        "action_graph": {"step_ids": [s["step_id"] for s in steps]},
        "answer": {
            "final_answer": {
                "summary": clip(last_reply, 500) if last_reply else "unknown",
                "claims": claims,
                "open_questions": [],
                "next_actions": [],
            }
        },
        "outcome": {
            "overall": overall,
            "per_goal": [{"goal_id": g["goal_id"], "status": g["status"]} for g in goals],
            "artifacts": [],
            "verification": [],
            "verification_missing": True,
            "side_effects": [],
            "rollback_needed": "unknown",
        },
        "tools": {
            "tool_calls": tool_calls,
            "tool_summary": {
                "by_category": by_cat,
                "unique_mcp": sorted(set(
                    "%s.%s" % (t.get("mcp_namespace"), t.get("mcp_tool"))
                    for t in tool_calls if t.get("mcp_namespace")
                )),
                "unique_cli": [],
                "unlisted_detected_in_transcript": unlisted,
            },
            "inventory_gap": inventory_gap,
        },
        "errors": errors,
        "corrections": corrections,
        "coordination": {
            "inbound_refs": state.get("inbound_refs") or [],
            "outbound_effects": {"wrote_memory_ids": [], "spawned_session_hints": []},
            "parallel_contexts": [],
            "handoff": "unknown",
            "conflicts": [],
            "related_case_ids": [],
        },
        "emphases": emphases,
        "recurring": [],
    }

    if case["agent_identity"] == "unknown":
        unknown.append("agent_identity")
    if case["workspace"] == "unknown":
        unknown.append("workspace")
    if case["intent"]["motivation"] == "unknown":
        unknown.append("intent.motivation")
    if not case["coordination"]["inbound_refs"]:
        unknown.append("coordination.inbound_refs")
    case["unknown_fields"] = sorted(set(unknown))

    # Open questions for unresolved errors
    for err in errors:
        resolved = any(err["error_id"] in (c.get("fixes_error_ids") or []) and c.get("resolved") in (True, "partial") for c in corrections)
        if not resolved:
            case["answer"]["final_answer"]["open_questions"].append(err["symptom"])

    gates = run_gates(case, has_transcript=bool(transcript_path))
    case["gates"] = gates
    case["completeness"] = gates["score"]
    case["status"] = gates["status"]
    return case


def run_gates(case, has_transcript=False):
    results = []
    hard_fail = False

    def add(gid, ok, hard=False, note=""):
        nonlocal hard_fail
        results.append({"id": gid, "ok": ok, "hard": hard, "note": note})
        if hard and not ok:
            hard_fail = True

    ident_ok = all(case.get(k) for k in ("case_id", "schema_version", "host", "runtime"))
    add("G1", ident_ok, hard=False, note="identity")

    turns = (case.get("discourse") or {}).get("turns") or []
    user_turns = [t for t in turns if t.get("user_utterance")]
    utter_events = [e for e in case.get("events") or [] if e.get("type") == "utterance" and e.get("actor") == "user"]
    add("G2", len(utter_events) >= len(user_turns), hard=False, note="utterance events")

    goals = (case.get("intent") or {}).get("goals") or []
    g3 = True
    for g in goals:
        if g.get("status") in (None, ""):
            g3 = False
        if not g.get("evidence_of_status") and g.get("status") not in ("unknown", "open"):
            # allow unknown explicitly
            pass
        if g.get("status") == "done" and (not g.get("acceptance_criteria") or g["acceptance_criteria"] == ["unknown"]):
            g3 = False
    add("G3", g3 or not goals, hard=False, note="goals status")

    # G4: if no transcript, waive with note (cannot reconcile)
    if not has_transcript:
        add("G4", True, hard=True, note="WAIVE: no transcript to reconcile")
    else:
        gap = (case.get("tools") or {}).get("inventory_gap") or []
        add("G4", len(gap) == 0, hard=True, note="inventory gap=%s" % len(gap))

    steps = (case.get("plan") or {}).get("steps") or []
    g5 = True
    for s in steps:
        if s.get("status") == "failed" and not s.get("superseded_by"):
            # need error link — we don't have yet
            errs = case.get("errors") or []
            if not errs:
                g5 = False
    add("G5", g5, hard=True, note="failed steps")

    g6 = True
    open_questions = ((case.get("answer") or {}).get("final_answer") or {}).get("open_questions") or []
    for err in case.get("errors") or []:
        linked = [c for c in (case.get("corrections") or []) if err["error_id"] in (c.get("fixes_error_ids") or [])]
        open_q = err.get("symptom") in open_questions
        if not linked and not open_q:
            g6 = False
    add("G6", g6, hard=True, note="errors linked")

    g7 = True
    for claim in ((case.get("answer") or {}).get("final_answer") or {}).get("claims") or []:
        if claim.get("confidence") == "observed" and not claim.get("evidence_refs"):
            g7 = False
    add("G7", g7, hard=True, note="observed claims")

    outcome = case.get("outcome") or {}
    g8 = bool(outcome.get("verification")) or bool(outcome.get("verification_missing"))
    add("G8", g8, hard=False, note="verification")

    blob = json.dumps(case, ensure_ascii=False)
    g9 = SECRET_RE.search(blob) is None
    add("G9", g9, hard=True, note="redaction")

    # G10 checked at publish time for L2; mark ok if we will attach derived_from
    add("G10", True, hard=True, note="checked at publish")

    hard_constrains = []
    for t in turns:
        uu = t.get("user_utterance") or {}
        if "constrain" in (uu.get("speech_acts") or []):
            hard_constrains.append(uu.get("text"))
    emph_keys = [e.get("normalized_key") for e in (case.get("emphases") or [])]
    g11 = True
    if hard_constrains and not emph_keys:
        g11 = False
    add("G11", g11, hard=False, note="emphases")

    add("G12", isinstance(case.get("unknown_fields"), list), hard=False, note="unknown_fields listed")

    if hard_fail:
        status = "needs_evidence"
        score = min(69, 40 + 3 * sum(1 for r in results if r["ok"]))
    else:
        status = "complete" if all(r["ok"] for r in results) else "needs_evidence"
        score = 100 if status == "complete" else 70 + sum(1 for r in results if r["ok"])
        score = min(99, score) if status != "complete" else 100

    return {"results": results, "hard_fail": hard_fail, "status": status, "score": score}


def distill_l2(case):
    """Produce L2 memories with derived_from."""
    items = []
    case_id = case["case_id"]
    summary = ((case.get("answer") or {}).get("final_answer") or {}).get("summary") or ""
    goals = (case.get("intent") or {}).get("goals") or []
    title = clip(goals[0]["statement"] if goals else case_id, 80)

    # Episode always
    items.append({
        "kind": "episode",
        "title": title,
        "body": json.dumps(case, ensure_ascii=False)[:12000],
        "source": "session_case:%s" % case_id,
        "tags": "session_case,episode,schema_%s" % SCHEMA_VERSION,
        "salience": 1.5,
        "derived_from": [case_id],
    })

    # Emphases → decision if hard (source=evo_case so repeated turns deduplicate by title)
    for emph in case.get("emphases") or []:
        if emph.get("force") in ("hard", "absolute") and emph.get("count_in_case", 0) >= 1:
            items.append({
                "kind": "decision",
                "title": clip("约束:" + emph.get("normalized_key"), 80),
                "body": "决策：会话中硬约束「%s」（出现%s次）。derived_from=%s" % (
                    emph.get("text"), emph.get("count_in_case"), case_id),
                "source": "evo_case",
                "tags": "session_case,distill,emphasis",
                "salience": 3.0,
                "derived_from": [case_id, "emphases.%s" % emph.get("normalized_key")],
            })

    # Corrections → pitfall
    for cor in case.get("corrections") or []:
        if cor.get("lesson"):
            items.append({
                "kind": "pitfall",
                "title": clip("纠错:" + cor.get("lesson"), 80),
                "body": "坑：%s。resolved=%s。derived_from=%s" % (
                    cor.get("lesson"), cor.get("resolved"), case_id),
                "source": "evo_case",
                "tags": "session_case,distill,correction",
                "salience": 3.0,
                "derived_from": [case_id, cor.get("correction_id")],
            })

    # Ensure G10 (summary distillation now runs via /v1/distill Ollama in publish() to avoid 500-char raw fragments)
    for it in items:
        if not it.get("derived_from"):
            raise ValueError("L2 missing derived_from: " + it.get("title"))
    return items


def save_case_file(case):
    if not os.path.isdir(CASES_DIR):
        os.makedirs(CASES_DIR)
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", case["case_id"])[:120]
    path = os.path.join(CASES_DIR, safe + ".json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(case, handle, ensure_ascii=False, indent=2)
    return path


def _mirror_to_hindsight(kind, title, body, source, mem_id):
    if kind == "episode":
        return
    try:
        if BRAIN_HOME not in sys.path:
            sys.path.insert(0, BRAIN_HOME)
        import client as brain_client

        brain_client.maybe_mirror_hindsight(title, body, kind=kind, source=source, mem_id=mem_id)
    except Exception:
        pass


def publish(case):
    """Write L1 file + L2 to brain (+ Ollama smart distillation). Refuse if G9 failed."""
    gates = case.get("gates") or {}
    for r in gates.get("results") or []:
        if r.get("id") == "G9" and not r.get("ok"):
            return {"ok": False, "error": "G9 redaction failed; refuse publish"}
    path = save_case_file(case)
    items = distill_l2(case)
    # Smart L2 distillation via main brain /v1/distill (VPS Ollama): produces topic-titled rule or skips chitchat
    case_id = case["case_id"]
    summary = ((case.get("answer") or {}).get("final_answer") or {}).get("summary") or ""
    turns = ((case.get("discourse") or {}).get("turns")) or []
    last_user = ""
    for t in reversed(turns):
        txt = ((t.get("user_utterance") or {}).get("text") or "").strip()
        if txt:
            last_user = txt
            break
    corr_lessons = [c.get("lesson") for c in (case.get("corrections") or []) if c.get("lesson")]
    if last_user and summary and summary != "unknown" and len(summary) >= 40 and case.get("outcome", {}).get("overall") != "aborted":
        try:
            dpack = http_json("POST", "/v1/distill", body={
                "prompt": last_user,
                "reply": summary,
                "corrections": corr_lessons,
                "persist": False,
            }, timeout=16)
            lesson = (dpack or {}).get("lesson") if (dpack or {}).get("worth") else None
            if lesson and lesson.get("title") and lesson.get("body"):
                items.append({
                    "kind": lesson["kind"],
                    "title": clip(lesson["title"], 80),
                    "body": "%s（derived_from=%s）" % (clip(lesson["body"], 500), case_id),
                    "source": "evo_case",
                    "tags": "session_case,evo_distill",
                    "salience": float(lesson.get("salience") or 2.6),
                    "derived_from": [case_id, "answer.final_answer.summary"],
                })
        except Exception:
            pass
    written = []
    for it in items:
        res = http_json("POST", "/v1/remember", body={
            "kind": it["kind"],
            "title": it["title"],
            "body": it["body"],
            "source": it["source"],
            "tags": it["tags"],
            "salience": it["salience"],
        })
        mid = res.get("id")
        written.append({"kind": it["kind"], "id": mid, "title": it["title"]})
        _mirror_to_hindsight(it["kind"], it["title"], it["body"], it["source"], mid)
    return {
        "ok": True,
        "case_id": case["case_id"],
        "status": case.get("status"),
        "completeness": case.get("completeness"),
        "case_path": path,
        "written": written,
        "gates": gates.get("results"),
    }


def organize_and_publish(state, transcript_path="", runtime="", workspace=""):
    if isinstance(state, str):
        state = load_state(state)
    if not transcript_path:
        transcript_path = find_transcript(state.get("id") or "")
    case = build_case(state, transcript_path=transcript_path, runtime=runtime, workspace=workspace)
    return publish(case), case


def main():
    parser = argparse.ArgumentParser(description="SessionCase 整理器")
    sub = parser.add_subparsers(dest="cmd")
    sub.required = True
    p = sub.add_parser("organize")
    p.add_argument("--session-id", default="")
    p.add_argument("--state", default="")
    p.add_argument("--transcript", default="")
    p.add_argument("--runtime", default="")
    p.add_argument("--workspace", default="")
    p.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.state:
        state = load_state(args.state)
    elif args.session_id:
        state = load_state(args.session_id)
    else:
        sys.stderr.write("need --session-id or --state\n")
        return 2
    transcript = args.transcript or find_transcript(state.get("id") or args.session_id)
    case = build_case(
        state,
        transcript_path=transcript,
        runtime=args.runtime,
        workspace=args.workspace,
    )
    if args.dry_run:
        path = save_case_file(case)
        print(json.dumps({
            "case_id": case["case_id"],
            "status": case["status"],
            "completeness": case["completeness"],
            "gates": case.get("gates"),
            "tools": len((case.get("tools") or {}).get("tool_calls") or []),
            "unknown_fields": len(case.get("unknown_fields") or []),
            "path": path,
        }, ensure_ascii=False, indent=2))
        return 0
    result = publish(case)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
