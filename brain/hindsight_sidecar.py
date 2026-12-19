# -*- coding: utf-8 -*-
"""Hindsight agent-memory sidecar for Benji brain.

Authority stays on VPS brain.db via http://127.0.0.1:18099.
This module only talks to a Hindsight server (retain/recall) as an enhancement
layer. It never replaces client.py remember / SessionCase write paths.

REST (no hindsight-client required):
  GET  /health  or /version
  POST /v1/default/banks/{bank_id}/memories          # retain
  POST /v1/default/banks/{bank_id}/memories/recall   # recall
"""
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

ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BRAIN = os.environ.get("BRAIN_URL", "http://127.0.0.1:18099").rstrip("/")
DEFAULT_HS = os.environ.get("BRAIN_HINDSIGHT_URL", "http://127.0.0.1:8888").rstrip("/")
BANK_ID = os.environ.get("BRAIN_HINDSIGHT_BANK", "benji-brain").strip() or "benji-brain"
ENV_FILE = os.path.join(ROOT, "data", "hindsight_sidecar.env")
SYNC_STATE_FILE = os.path.join(ROOT, "data", "hindsight_sync_state.json")
HIGH_SIGNAL_KINDS = ("decision", "pitfall", "common_sense", "skill", "fact", "preference")
DOCKER_IMAGE = os.environ.get(
    "BRAIN_HINDSIGHT_IMAGE", "images.hindsight.ai/hindsight:latest"
)
CONTAINER = os.environ.get("BRAIN_HINDSIGHT_CONTAINER", "hindsight")


def _http_json(method, url, body=None, timeout=30, headers=None):
    data = None
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    api_key = os.environ.get("BRAIN_HINDSIGHT_API_KEY", "").strip()
    if api_key and "Authorization" not in hdrs:
        hdrs["Authorization"] = "Bearer " + api_key
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=hdrs)
    if hasattr(req, "get_method"):
        req.get_method = lambda: method
    resp = urlopen(req, timeout=timeout)
    try:
        raw = resp.read().decode("utf-8")
        if not raw:
            return {}
        return json.loads(raw)
    finally:
        resp.close()


def write_env_file(base_url, bank_id=None, mirror="1"):
    folder = os.path.dirname(ENV_FILE)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    bank = bank_id or BANK_ID
    body = (
        "# written by hindsight_sidecar.py — do not commit secrets\n"
        "BRAIN_HINDSIGHT_URL=%s\n"
        "BRAIN_HINDSIGHT_BANK=%s\n"
        "BRAIN_HINDSIGHT_MIRROR=%s\n"
        % (base_url.rstrip("/"), bank, mirror)
    )
    with open(ENV_FILE, "w", encoding="utf-8") as handle:
        handle.write(body)


def healthy(base_url=None):
    base = (base_url or DEFAULT_HS).rstrip("/")
    for path in ("/health", "/health/ready", "/version"):
        try:
            pack = _http_json("GET", base + path, timeout=3)
            if path == "/version" or pack.get("status") in ("ok", "ready", True) or pack:
                return True, pack
        except Exception:
            continue
    return False, None


def ensure_bank(base_url=None, bank_id=None):
    """Best-effort create bank. Retain often auto-creates; ignore 4xx conflicts."""
    base = (base_url or DEFAULT_HS).rstrip("/")
    bank = bank_id or BANK_ID
    body = {
        "name": "Benji brain sidecar",
        "mission": (
            "Enhancement memory for Benji permanent brain. "
            "Authoritative writes stay on BRAIN_URL / brain.db."
        ),
    }
    # Try a few shapes used across versions.
    attempts = [
        ("POST", base + "/v1/default/banks", dict(body, bank_id=bank, id=bank)),
        ("PUT", base + "/v1/default/banks/" + bank, body),
        ("POST", base + "/v1/default/banks/" + bank, body),
    ]
    last = None
    for method, url, payload in attempts:
        try:
            last = _http_json(method, url, body=payload, timeout=20)
            return {"ok": True, "via": method + " " + url, "resp": last}
        except HTTPError as exc:
            last = {"http": exc.code}
            if exc.code in (409, 400, 422, 405):
                continue
        except (URLError, OSError, ValueError) as exc:
            last = {"error": str(exc)}
            continue
    return {"ok": False, "detail": last, "hint": "bank may auto-create on first retain"}


def retain(content, context="", base_url=None, bank_id=None, document_id=None, metadata=None, async_mode=False):
    base = (base_url or DEFAULT_HS).rstrip("/")
    bank = bank_id or BANK_ID
    item = {"content": content}
    if context:
        item["context"] = context
    if document_id:
        item["document_id"] = document_id
    if metadata:
        clean_meta = {
            str(k): str(v)
            for k, v in metadata.items()
            if v is not None and str(v) != ""
        }
        if clean_meta:
            item["metadata"] = clean_meta
    url = base + "/v1/default/banks/%s/memories" % bank
    timeout = 12 if async_mode else 60
    return _http_json("POST", url, body={"items": [item], "async": bool(async_mode)}, timeout=timeout)


def reflect(query, base_url=None, bank_id=None, budget="low", max_tokens=1536):
    base = (base_url or DEFAULT_HS).rstrip("/")
    bank = bank_id or BANK_ID
    url = base + "/v1/default/banks/%s/reflect" % bank
    body = {
        "query": query,
        "budget": budget,
        "max_tokens": max(256, min(int(max_tokens), 4096)),
        "reflect_search_observations_include_entities": False,
    }
    return _http_json("POST", url, body=body, timeout=90)


def recall(query, base_url=None, bank_id=None, budget="low", max_tokens=2048):
    base = (base_url or DEFAULT_HS).rstrip("/")
    bank = bank_id or BANK_ID
    url = base + "/v1/default/banks/%s/memories/recall" % bank
    body = {
        "query": query,
        "budget": budget,
        "max_tokens": max(256, min(int(max_tokens), 8192)),
    }
    return _http_json("POST", url, body=body, timeout=45)


def recall_hits(query, limit=5, base_url=None, bank_id=None, budget="low"):
    """Normalize recall response into [{kind,title,snippet,id}] for client merge."""
    try:
        pack = recall(query, base_url=base_url, bank_id=bank_id, budget=budget)
    except Exception:
        return []
    results = (pack or {}).get("results") or []
    out = []
    for item in results[: max(1, min(int(limit), 20))]:
        text = (
            item.get("text")
            or item.get("content")
            or item.get("label")
            or ""
        )
        title = (text.split("\n", 1)[0] or "hindsight")[:80]
        out.append({
            "kind": item.get("type") or item.get("fact_type") or "hindsight",
            "title": title,
            "snippet": (text or "")[:220],
            "id": item.get("id") or "",
        })
    return out


def _load_sync_cursor():
    if not os.path.isfile(SYNC_STATE_FILE):
        return 0
    try:
        with open(SYNC_STATE_FILE, "r", encoding="utf-8") as handle:
            return int((json.load(handle) or {}).get("last_after_id") or 0)
    except Exception:
        return 0


def _save_sync_cursor(after_id):
    folder = os.path.dirname(SYNC_STATE_FILE)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    with open(SYNC_STATE_FILE, "w", encoding="utf-8") as handle:
        json.dump(
            {"last_after_id": int(after_id), "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
            handle,
            ensure_ascii=False,
        )


def sync_from_brain(brain_url=None, base_url=None, bank_id=None, limit=200, kind=None, incremental=True, async_mode=True):
    """Pull memories from brain /v1/export and retain high-signal items into Hindsight."""
    brain = (brain_url or DEFAULT_BRAIN).rstrip("/")
    items = []
    start_after = _load_sync_cursor() if (incremental and not kind) else 0
    cold_bootstrap = bool(incremental and not kind and start_after == 0)
    after = start_after
    last_seen = after
    while cold_bootstrap or len(items) < limit:
        page = 200 if cold_bootstrap else min(50, max(10, limit - len(items)))
        query = {"after": str(after), "limit": str(page)}
        if kind:
            query["kind"] = kind
        url = brain + "/v1/export?" + urlencode(query)
        try:
            pack = _http_json("GET", url, timeout=60)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "retained": 0}
        batch = pack.get("items") or []
        if not batch:
            break
        for mem in batch:
            last_seen = max(last_seen, int(mem.get("id") or 0))
            if kind or (mem.get("kind") in HIGH_SIGNAL_KINDS):
                items.append(mem)
                if not cold_bootstrap and len(items) >= limit:
                    break
        if cold_bootstrap and len(items) > limit * 2:
            items = items[-limit:]
        if pack.get("done"):
            break
        after = pack.get("next_after") or after
        if not after:
            break
    if cold_bootstrap and len(items) > limit:
        items = items[-limit:]
    ensure_bank(base_url=base_url, bank_id=bank_id)
    retained = 0
    errors = []
    max_retained_id = start_after
    for mem in items:
        content = "[%s] %s\n%s" % (mem.get("kind") or "", mem.get("title") or "", (mem.get("body") or "")[:1200])
        ctx = "kind=%s source=%s" % (mem.get("kind") or "", mem.get("source") or "")
        try:
            retain(
                content.strip(),
                context=ctx,
                base_url=base_url,
                bank_id=bank_id,
                document_id="brain-%s" % mem.get("id"),
                metadata={
                    "brain_id": mem.get("id"),
                    "kind": mem.get("kind"),
                    "source": mem.get("source"),
                },
                async_mode=async_mode,
            )
            retained += 1
            max_retained_id = max(max_retained_id, int(mem.get("id") or 0))
        except Exception as exc:
            errors.append(str(exc)[:160])
            if len(errors) > 8:
                break
    new_cursor = last_seen if not errors else max_retained_id
    if incremental and not kind and new_cursor > start_after:
        _save_sync_cursor(new_cursor)
    return {
        "ok": retained > 0 or not items,
        "start_after": start_after,
        "cursor": new_cursor,
        "exported": len(items),
        "retained": retained,
        "async": async_mode,
        "errors": errors[:5],
        "bank": bank_id or BANK_ID,
    }


def docker_up(llm_api_key=None):
    """Deploy Hindsight on VPS 72.62 — never local Docker.

    llm_api_key is ignored when VPS uses Ollama; kept for API compat.
    """
    del llm_api_key  # VPS path uses /etc/hindsight.env (Ollama)
    deploy = os.path.join(ROOT, "deploy_hindsight_vps.py")
    if not os.path.isfile(deploy):
        return {"ok": False, "error": "missing deploy_hindsight_vps.py"}
    proc = subprocess.run(
        [sys.executable, deploy],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=1200,
    )
    return {
        "ok": proc.returncode == 0,
        "stdout": (proc.stdout or "").strip()[-800:],
        "stderr": (proc.stderr or "").strip()[-400:],
        "returncode": proc.returncode,
        "target": "vps",
    }


def cmd_status(args):
    ok, pack = healthy(args.url)
    out = {
        "url": args.url,
        "bank": args.bank,
        "healthy": ok,
        "detail": pack,
        "env_file": ENV_FILE,
        "docker_container": CONTAINER,
        "deploy_target": "vps",
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def cmd_up(args):
    result = docker_up(llm_api_key=args.llm_key)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result.get("ok"):
        return 1
    # Wait for health via tunnel (caller must have BenjiBrainTunnel with :8888)
    for _ in range(90):
        time.sleep(2)
        ok, _ = healthy(args.url)
        if ok:
            write_env_file(args.url, args.bank)
            ensure_bank(args.url, args.bank)
            print(json.dumps({"healthy": True, "url": args.url, "bank": args.bank, "target": "vps"}, ensure_ascii=False))
            return 0
    write_env_file(args.url, args.bank)
    print(
        json.dumps(
            {
                "healthy": False,
                "hint": "VPS deploy finished but tunnel :8888 /health not ready — restart BenjiBrainTunnel",
                "target": "vps",
            },
            ensure_ascii=False,
        )
    )
    return 2


def cmd_retain(args):
    ensure_bank(args.url, args.bank)
    pack = retain(args.content, context=args.context, base_url=args.url, bank_id=args.bank)
    write_env_file(args.url, args.bank)
    print(json.dumps(pack, ensure_ascii=False, indent=2))
    return 0


def cmd_recall(args):
    hits = recall_hits(args.q, limit=args.limit, base_url=args.url, bank_id=args.bank, budget=args.budget)
    print(json.dumps({"ok": True, "q": args.q, "hits": hits}, ensure_ascii=False, indent=2))
    return 0


def cmd_sync(args):
    ensure_bank(args.url, args.bank)
    pack = sync_from_brain(
        brain_url=args.brain_url,
        base_url=args.url,
        bank_id=args.bank,
        limit=args.limit,
        kind=args.kind or None,
        incremental=not getattr(args, "from_zero", False),
        async_mode=not getattr(args, "sync_wait", False),
    )
    write_env_file(args.url, args.bank)
    print(json.dumps(pack, ensure_ascii=False, indent=2))
    return 0 if pack.get("ok") else 1


def cmd_reflect(args):
    pack = reflect(args.q, base_url=args.url, bank_id=args.bank, budget=args.budget)
    text = (pack or {}).get("text") or ""
    if args.promote and len(text.strip()) >= 30:
        # 显式开启 --promote 时，将跨记忆归纳写回唯一主脑
        title = ("归纳：" + args.q.strip())[:48]
        saved = _http_json(
            "POST",
            args.brain_url.rstrip("/") + "/v1/remember",
            body={
                "kind": "common_sense",
                "title": title,
                "body": "Hindsight跨记忆归纳：\n" + text.strip()[:900],
                "source": "hindsight_reflect",
                "tags": "reflect,evo",
                "salience": 3.0,
            },
            timeout=20,
        )
        pack["promoted_id"] = saved.get("id")
    print(json.dumps(pack, ensure_ascii=False, indent=2))
    return 0


def cmd_ensure_bank(args):
    pack = ensure_bank(args.url, args.bank)
    write_env_file(args.url, args.bank)
    print(json.dumps(pack, ensure_ascii=False, indent=2))
    return 0 if pack.get("ok") else 0  # soft


def main():
    parser = argparse.ArgumentParser(description="Hindsight sidecar for Benji brain")
    sub = parser.add_subparsers(dest="cmd")
    sub.required = True

    def add_common(p):
        p.add_argument("--url", default=DEFAULT_HS)
        p.add_argument("--bank", default=BANK_ID)

    p_st = sub.add_parser("status", help="Hindsight health")
    add_common(p_st)

    p_up = sub.add_parser("up", help="Deploy Hindsight on VPS 72.62 (no local Docker)")
    add_common(p_up)
    p_up.add_argument("--llm-key", default="", help="HINDSIGHT_API_LLM_API_KEY / OPENAI_API_KEY")

    p_bank = sub.add_parser("ensure-bank", help="Create bank if possible")
    add_common(p_bank)

    p_re = sub.add_parser("retain", help="Retain one content string")
    add_common(p_re)
    p_re.add_argument("--content", required=True)
    p_re.add_argument("--context", default="")

    p_rc = sub.add_parser("recall", help="Recall hits")
    add_common(p_rc)
    p_rc.add_argument("q")
    p_rc.add_argument("--limit", type=int, default=5)
    p_rc.add_argument("--budget", default="low", choices=["low", "mid", "high"])

    p_sy = sub.add_parser("sync", help="Export from brain API → retain into Hindsight")
    add_common(p_sy)
    p_sy.add_argument("--brain-url", default=DEFAULT_BRAIN)
    p_sy.add_argument("--limit", type=int, default=80)
    p_sy.add_argument("--kind", default="")
    p_sy.add_argument("--from-zero", action="store_true", help="Ignore saved sync cursor")
    p_sy.add_argument("--sync-wait", action="store_true", help="Wait synchronous LLM fact extraction")

    p_rf = sub.add_parser("reflect", help="Synthesize insights across Hindsight bank")
    add_common(p_rf)
    p_rf.add_argument("q")
    p_rf.add_argument("--budget", default="low", choices=["low", "mid", "high"])
    p_rf.add_argument("--promote", action="store_true", help="Save synthesized insight back to main brain")
    p_rf.add_argument("--brain-url", default=DEFAULT_BRAIN)

    args = parser.parse_args()
    code = {
        "status": cmd_status,
        "up": cmd_up,
        "ensure-bank": cmd_ensure_bank,
        "retain": cmd_retain,
        "recall": cmd_recall,
        "sync": cmd_sync,
        "reflect": cmd_reflect,
    }[args.cmd](args)
    return code


if __name__ == "__main__":
    sys.exit(main() or 0)
