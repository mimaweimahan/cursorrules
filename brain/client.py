# -*- coding: utf-8 -*-
"""大脑命令行。Cursor / 脚本用这个，不要直接改 sqlite。"""
from __future__ import print_function

import argparse
import json
import os
import subprocess
import sys
import time

try:
    from urllib.error import HTTPError, URLError
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
except ImportError:
    from urllib import urlencode
    from urllib2 import HTTPError, Request, URLError, urlopen

DEFAULT_URL = os.environ.get("BRAIN_URL", "http://127.0.0.1:18099")
TOKEN = os.environ.get("BRAIN_TOKEN", "").strip()


def _load_sidecar_env_file(name):
    """keep_*.py / *_sidecar.py write data/*.env so reboot still enables expand."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", name)
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip("'").strip('"')
                if key and key not in os.environ:
                    os.environ[key] = val
    except (IOError, OSError):
        pass


_load_sidecar_env_file("xerj_sidecar.env")
_load_sidecar_env_file("hindsight_sidecar.env")
# Optional XERJ sidecar (ES-compatible). Empty / BRAIN_XERJ=0 => identical to pre-sidecar.
XERJ_URL = os.environ.get("BRAIN_XERJ_URL", "").strip()
XERJ_PREFIX = os.environ.get("BRAIN_XERJ_PREFIX", "brain").strip() or "brain"
# Optional Hindsight agent-memory sidecar. Empty / BRAIN_HINDSIGHT=0 => off.
HINDSIGHT_URL = os.environ.get("BRAIN_HINDSIGHT_URL", "").strip()
HINDSIGHT_BANK = os.environ.get("BRAIN_HINDSIGHT_BANK", "benji-brain").strip() or "benji-brain"
_START_TRIED = False


def xerj_enabled(explicit=None):
    """Sidecar on only when BRAIN_XERJ_URL is set and BRAIN_XERJ is not 0/false/off."""
    if os.environ.get("BRAIN_XERJ", "1").strip().lower() in ("0", "false", "off", "no"):
        return False
    url = (explicit if explicit is not None else XERJ_URL) or ""
    return bool(url.strip())


def xerj_search_hits(query, limit=5, xerj_url=None, prefix=None):
    """Query open-source XERJ ES API. Failures return [] (brain context still wins)."""
    base = (xerj_url or XERJ_URL).rstrip("/")
    if not base:
        return []
    pref = (prefix or XERJ_PREFIX).strip() or "brain"
    index = "%s-*" % pref
    body = {
        "size": max(1, min(int(limit), 20)),
        "query": {
            "multi_match": {
                "query": query,
                "fields": ["title^2", "body", "text", "content", "kind", "tags"],
            }
        },
        "_source": ["title", "body", "text", "kind", "source", "id", "ax_path"],
        "fields": ["_passage"],
    }
    url = base + "/%s/_search" % index
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=data, headers={
        "Accept": "application/json",
        "Content-Type": "application/json",
    })
    try:
        req.get_method = lambda: "POST"
        resp = urlopen(req, timeout=8)
        try:
            pack = json.loads(resp.read().decode("utf-8"))
        finally:
            resp.close()
    except (HTTPError, URLError, ValueError, OSError):
        return []
    hits = (((pack or {}).get("hits") or {}).get("hits")) or []
    out = []
    for hit in hits:
        src = hit.get("_source") or {}
        title = src.get("title") or src.get("ax_path") or hit.get("_id") or "?"
        body_txt = src.get("body") or src.get("text") or ""
        passage = ""
        fields = hit.get("fields") or {}
        try:
            if fields.get("_passage"):
                passage = fields["_passage"][0].get("text") or ""
        except (IndexError, AttributeError, TypeError, KeyError):
            passage = ""
        snippet = (passage or body_txt or "")[:220]
        out.append({
            "kind": src.get("kind") or "xerj",
            "title": title,
            "snippet": snippet,
            "id": src.get("id") or hit.get("_id"),
        })
    return out


def hindsight_enabled(explicit=None):
    if os.environ.get("BRAIN_HINDSIGHT", "1").strip().lower() in ("0", "false", "off", "no"):
        return False
    url = (explicit if explicit is not None else HINDSIGHT_URL) or ""
    return bool(url.strip())


def merge_sidecar_hits(brain_text, hits, brain_memories=None, section_title="扩召回"):
    """Append sidecar hits; never auto-write to main brain."""
    brain_memories = brain_memories or []
    seen = set()
    for mem in brain_memories:
        seen.add((mem.get("title") or "").strip())
        seen.add(str(mem.get("id") or ""))
    lines = [brain_text.rstrip()]
    extra = []
    for hit in hits or []:
        title = (hit.get("title") or "").strip()
        mid = str(hit.get("id") or "")
        if title and title in seen:
            continue
        if mid and mid in seen:
            continue
        if title:
            seen.add(title)
        extra.append(
            "- [%s] %s — %s"
            % (hit.get("kind") or "sidecar", title, hit.get("snippet") or "")
        )
    if extra:
        lines.append("%s（侧车，非主库；默认不自动写入主脑）:" % section_title)
        lines.extend(extra)
    return "\n".join(lines) + "\n"


def merge_context_text(brain_text, task, xerj_hits, brain_memories=None):
    """Append XERJ-only hits; never auto-write to main brain."""
    text = merge_sidecar_hits(
        brain_text, xerj_hits, brain_memories, section_title="XERJ 扩召回"
    )
    if os.environ.get("BRAIN_XERJ_AUTO_REMEMBER", "").strip().lower() in ("1", "true", "yes"):
        if "XERJ 扩召回" in text:
            text = text.rstrip() + "\n（BRAIN_XERJ_AUTO_REMEMBER 已开，但仍未自动写入；请显式 client.py remember）\n"
    return text


def maybe_mirror_hindsight(title, body, kind="", source=""):
    """Optional retain into Hindsight after brain remember. Off by default."""
    if os.environ.get("BRAIN_HINDSIGHT_MIRROR", "").strip().lower() not in (
        "1", "true", "yes", "on",
    ):
        return
    if not hindsight_enabled():
        return
    try:
        import hindsight_sidecar as hs

        content = "%s\n%s" % (title or "", body or "")
        hs.retain(
            content.strip(),
            context="kind=%s source=%s" % (kind or "", source or ""),
            base_url=HINDSIGHT_URL,
            bank_id=HINDSIGHT_BANK,
            metadata={"kind": kind, "source": source, "mirrored_from": "brain"},
        )
    except Exception as exc:
        sys.stderr.write("hindsight mirror skip: %s\n" % exc)


def _health_once():
    req = Request(DEFAULT_URL.rstrip("/") + "/health", headers={"Accept": "application/json"})
    resp = urlopen(req, timeout=2)
    try:
        return json.loads(resp.read().decode("utf-8"))
    finally:
        resp.close()


def ensure_server():
    """连不上时：主库在 VPS 则禁止拉起本机第二脑；仅非 primary-remote 时才本地拉起。"""
    global _START_TRIED
    try:
        data = _health_once()
        if data.get("ok"):
            return True
    except (HTTPError, URLError, ValueError, OSError):
        pass
    # 单脑模式：本机只当客户端（隧道/Tailscale），绝不再起本地 server
    if os.environ.get("BRAIN_PRIMARY", "remote").strip().lower() in ("remote", "vps"):
        sys.stderr.write(
            "大脑连不上 %s。主库在 VPS：请先跑 tunnel_to_primary.py 或接通 Tailscale，不要起本机 server。\n"
            % DEFAULT_URL
        )
        return False
    if _START_TRIED:
        return False
    _START_TRIED = True
    here = os.path.dirname(os.path.abspath(__file__))
    script = os.path.join(here, "server.py")
    log_dir = os.path.join(here, "data")
    if not os.path.isdir(log_dir):
        os.makedirs(log_dir)
    log_handle = open(os.path.join(log_dir, "server.log"), "a")
    kwargs = {
        "cwd": here,
        "stdout": log_handle,
        "stderr": log_handle,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000200 | 0x08000000
    else:
        kwargs["start_new_session"] = True
    sys.stderr.write("大脑未启动，正在拉起 %s\n" % script)
    subprocess.Popen([sys.executable, script], **kwargs)
    deadline = time.time() + 8
    while time.time() < deadline:
        try:
            data = _health_once()
            if data.get("ok"):
                sys.stderr.write("大脑已就绪 %s\n" % DEFAULT_URL)
                return True
        except (HTTPError, URLError, ValueError, OSError):
            time.sleep(0.3)
    return False


def load_token():
    if TOKEN:
        return TOKEN
    key_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".cursor", "model_api_key.txt")
    if os.path.isfile(key_path):
        with open(key_path, "r") as handle:
            return handle.read().strip()
    return ""


def request(method, path, query=None, body=None, _retry=True):
    url = DEFAULT_URL.rstrip("/") + path
    if query:
        url += "?" + urlencode(query)
    data = None
    headers = {"Accept": "application/json"}
    token = load_token()
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers)
    try:
        req.get_method = lambda: method  # Py3.8
        resp = urlopen(req, timeout=20)
        raw = resp.read().decode("utf-8")
        return json.loads(raw)
    except HTTPError as exc:
        raw = exc.read().decode("utf-8")
        sys.stderr.write("HTTP %s %s\n" % (exc.code, raw))
        sys.exit(1)
    except URLError as exc:
        if _retry and ensure_server():
            return request(method, path, query=query, body=body, _retry=False)
        sys.stderr.write("连不上大脑 %s（%s）。启动失败，看 brain/data/server.log\n" % (DEFAULT_URL, exc.reason))
        sys.exit(2)


def cmd_health(_args):
    print(json.dumps(request("GET", "/health"), ensure_ascii=False, indent=2))


def cmd_remember(args):
    payload = {
        "kind": args.kind,
        "title": args.title,
        "body": args.body,
        "source": args.source or "",
        "tags": args.tags or "",
        "salience": args.salience,
    }
    saved = request("POST", "/v1/remember", body=payload)
    print(json.dumps(saved, ensure_ascii=False, indent=2))
    maybe_mirror_hindsight(
        args.title, args.body, kind=args.kind, source=args.source or ""
    )


def cmd_recall(args):
    query = {"q": args.q, "limit": str(args.limit)}
    if args.kind:
        query["kind"] = args.kind
    print(json.dumps(request("GET", "/v1/recall", query=query), ensure_ascii=False, indent=2))


def cmd_context(args):
    pack = request("GET", "/v1/context", query={"task": args.task, "limit": str(args.limit)})
    text = pack.get("text", "")
    memories = pack.get("memories") or []
    xerj_url = (getattr(args, "xerj_url", None) or "").strip() or XERJ_URL
    if xerj_enabled(xerj_url):
        hits = xerj_search_hits(
            args.task,
            limit=getattr(args, "xerj_limit", 5) or 5,
            xerj_url=xerj_url,
            prefix=getattr(args, "xerj_prefix", None) or XERJ_PREFIX,
        )
        if hits:
            text = merge_context_text(text, args.task, hits, memories)
    hs_url = (getattr(args, "hindsight_url", None) or "").strip() or HINDSIGHT_URL
    if hindsight_enabled(hs_url):
        try:
            import hindsight_sidecar as hs

            hs_hits = hs.recall_hits(
                args.task,
                limit=getattr(args, "hindsight_limit", 5) or 5,
                base_url=hs_url,
                bank_id=getattr(args, "hindsight_bank", None) or HINDSIGHT_BANK,
                budget=getattr(args, "hindsight_budget", None) or "low",
            )
            if hs_hits:
                text = merge_sidecar_hits(
                    text, hs_hits, memories, section_title="Hindsight 扩召回"
                )
        except Exception as exc:
            sys.stderr.write("hindsight recall skip: %s\n" % exc)
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def cmd_route(args):
    print(json.dumps(request("GET", "/v1/route", query={"intent": args.intent}), ensure_ascii=False, indent=2))


def cmd_skill(args):
    payload = {
        "name": args.name,
        "when_to_use": args.when,
        "how": args.how,
        "hand": args.hand,
    }
    print(json.dumps(request("POST", "/v1/skill", body=payload), ensure_ascii=False, indent=2))


def cmd_success(args):
    print(json.dumps(request("POST", "/v1/skill/success", body={"name": args.name}), ensure_ascii=False, indent=2))


def cmd_reindex(_args):
    print(json.dumps(request("POST", "/v1/reindex", body={}), ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="永久记忆库客户端")
    sub = parser.add_subparsers(dest="cmd")
    sub.required = True

    sub.add_parser("health")

    p_remember = sub.add_parser("remember")
    p_remember.add_argument("--kind", default="common_sense", choices=[
        "common_sense", "fact", "decision", "preference", "pitfall", "episode", "skill", "file_touch", "route",
    ])
    p_remember.add_argument("--title", required=True)
    p_remember.add_argument("--body", required=True)
    p_remember.add_argument("--source", default="")
    p_remember.add_argument("--tags", default="")
    p_remember.add_argument("--salience", type=float, default=1.0)

    p_recall = sub.add_parser("recall")
    p_recall.add_argument("q")
    p_recall.add_argument("--kind")
    p_recall.add_argument("--limit", type=int, default=8)

    p_ctx = sub.add_parser("context")
    p_ctx.add_argument("--task", required=True)
    p_ctx.add_argument("--limit", type=int, default=6)
    p_ctx.add_argument(
        "--xerj-url",
        default="",
        help="Optional XERJ ES URL; overrides BRAIN_XERJ_URL for this call",
    )
    p_ctx.add_argument("--xerj-limit", type=int, default=5)
    p_ctx.add_argument("--xerj-prefix", default="", help="Index prefix (default BRAIN_XERJ_PREFIX/brain)")
    p_ctx.add_argument(
        "--hindsight-url",
        default="",
        help="Optional Hindsight API URL; overrides BRAIN_HINDSIGHT_URL",
    )
    p_ctx.add_argument("--hindsight-limit", type=int, default=5)
    p_ctx.add_argument("--hindsight-bank", default="", help="Bank id (default benji-brain)")
    p_ctx.add_argument("--hindsight-budget", default="low", choices=["low", "mid", "high"])

    p_route = sub.add_parser("route")
    p_route.add_argument("intent")

    p_skill = sub.add_parser("skill")
    p_skill.add_argument("--name", required=True)
    p_skill.add_argument("--when", required=True)
    p_skill.add_argument("--how", required=True)
    p_skill.add_argument("--hand", default="llm")

    p_ok = sub.add_parser("success")
    p_ok.add_argument("name")

    sub.add_parser("reindex")

    args = parser.parse_args()
    {
        "health": cmd_health,
        "remember": cmd_remember,
        "recall": cmd_recall,
        "context": cmd_context,
        "route": cmd_route,
        "skill": cmd_skill,
        "success": cmd_success,
        "reindex": cmd_reindex,
    }[args.cmd](args)


if __name__ == "__main__":
    main()
