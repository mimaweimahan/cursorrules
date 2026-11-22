# -*- coding: utf-8 -*-
"""XERJ retrieval sidecar for Benji brain.

Authority stays on VPS brain.db via http://127.0.0.1:18099.
This script only builds a local read-only corpus and queries XERJ (BM25/hybrid/ES).
It never replaces client.py remember / SessionCase write paths.
Uses open-source engine surfaces only (no Query-1 /_facts binding).
"""
from __future__ import print_function

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time

try:
    from urllib.error import HTTPError, URLError
    from urllib.parse import quote, urlencode
    from urllib.request import Request, urlopen
except ImportError:
    from urllib import quote, urlencode
    from urllib2 import HTTPError, Request, URLError, urlopen

ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BRAIN = os.environ.get("BRAIN_URL", "http://127.0.0.1:18099").rstrip("/")
DEFAULT_XERJ = os.environ.get("BRAIN_XERJ_URL", "http://127.0.0.1:9200").rstrip("/")
CORPUS_DIR = os.environ.get(
    "BRAIN_XERJ_CORPUS", os.path.join(ROOT, "data", "xerj_corpus")
)
XERJ_DATA_DIR = os.environ.get(
    "BRAIN_XERJ_DATA", os.path.join(ROOT, "data", "xerj_data")
)
LOCAL_SQLITE = os.environ.get(
    "BRAIN_SQLITE_RO", os.path.join(ROOT, "data", "brain.db")
)
DEFAULT_TRANSCRIPTS = os.path.join(
    os.path.expanduser("~"),
    ".cursor",
    "projects",
    "c-benji",
    "agent-transcripts",
)
INDEX_PREFIX = os.environ.get("BRAIN_XERJ_PREFIX", "brain")


def _http_json(method, url, body=None, timeout=20):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers)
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


def brain_health(brain_url):
    return _http_json("GET", brain_url.rstrip("/") + "/health", timeout=5)


def xerj_health(xerj_url):
    return _http_json("GET", xerj_url.rstrip("/") + "/", timeout=3)


def _ensure_dir(path):
    if not os.path.isdir(path):
        os.makedirs(path)


def _safe_name(text, fallback="item"):
    text = re.sub(r"[^\w.\-]+", "_", (text or "").strip(), flags=re.UNICODE)
    text = text.strip("._") or fallback
    return text[:80]


def export_via_api(brain_url, kind=None, page_size=50, retries=3):
    """Prefer live /v1/export (read-only). Returns list or None if unavailable.

    Small pages + retries: SSH tunnel often resets on large JSON payloads.
    """
    items = []
    after = 0
    page_size = max(1, min(int(page_size or 50), 200))
    while True:
        query = {"after": str(after), "limit": str(page_size)}
        if kind:
            query["kind"] = kind
        url = brain_url.rstrip("/") + "/v1/export?" + urlencode(query)
        pack = None
        last_err = None
        for attempt in range(max(1, int(retries))):
            try:
                pack = _http_json("GET", url, timeout=60)
                last_err = None
                break
            except HTTPError as exc:
                if exc.code == 404:
                    return None
                last_err = exc
            except (URLError, OSError, ConnectionError) as exc:
                last_err = exc
            time.sleep(0.4 * (attempt + 1))
        if pack is None:
            if not items:
                return None
            sys.stderr.write(
                "warn: /v1/export interrupted after %d items (%s); returning partial\n"
                % (len(items), last_err)
            )
            break
        batch = pack.get("items") or []
        items.extend(batch)
        if pack.get("done") or not batch:
            break
        next_after = pack.get("next_after") or after
        if next_after == after:
            break
        after = next_after
    return items


def export_via_sqlite(db_path, kind=None):
    """Read-only local replica. Never opens for write."""
    if not os.path.isfile(db_path):
        raise IOError("sqlite not found: %s" % db_path)
    uri = "file:%s?mode=ro" % db_path.replace("\\", "/")
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        sql = "SELECT * FROM memories"
        args = []
        if kind:
            sql += " WHERE kind=?"
            args.append(kind)
        sql += " ORDER BY id ASC"
        rows = conn.execute(sql, args).fetchall()
        out = []
        for row in rows:
            out.append({
                "id": row["id"],
                "kind": row["kind"],
                "title": row["title"],
                "body": row["body"],
                "source": row["source"],
                "tags": row["tags"],
                "salience": row["salience"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            })
        return out
    finally:
        conn.close()


def write_memories_jsonl(items, out_dir):
    path = os.path.join(out_dir, "memories.jsonl")
    with open(path, "w", encoding="utf-8") as handle:
        for item in items:
            # Flatten for BM25: title+body as text; keep structured fields.
            doc = dict(item)
            doc["text"] = "%s\n%s" % (item.get("title") or "", item.get("body") or "")
            handle.write(json.dumps(doc, ensure_ascii=False) + "\n")
    return path


def export_session_cases(cases_dir, out_dir, limit=200):
    if not os.path.isdir(cases_dir):
        return 0
    _ensure_dir(out_dir)
    names = sorted(
        (n for n in os.listdir(cases_dir) if n.endswith(".json")),
        key=lambda n: os.path.getmtime(os.path.join(cases_dir, n)),
        reverse=True,
    )
    written = 0
    for name in names[:limit]:
        src = os.path.join(cases_dir, name)
        try:
            with open(src, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (IOError, ValueError, TypeError):
            continue
        case_id = data.get("case_id") or name
        status = data.get("status") or ""
        goals = data.get("goals") or {}
        goal_lines = []
        if isinstance(goals, dict):
            for gid, goal in list(goals.items())[:40]:
                if not isinstance(goal, dict):
                    continue
                title = goal.get("title") or goal.get("summary") or gid
                goal_lines.append("- %s: %s" % (gid, title))
        outcomes = data.get("outcomes") or data.get("result") or ""
        if isinstance(outcomes, (dict, list)):
            outcomes = json.dumps(outcomes, ensure_ascii=False)[:2000]
        body = "\n".join([
            "# SessionCase %s" % case_id,
            "status: %s" % status,
            "closed_at: %s" % (data.get("closed_at") or ""),
            "source_channel: %s" % (data.get("source_channel") or ""),
            "",
            "## Goals",
            "\n".join(goal_lines) if goal_lines else "(none)",
            "",
            "## Outcomes",
            str(outcomes)[:2000] or "(none)",
        ])
        dest = os.path.join(out_dir, _safe_name(case_id, "case") + ".md")
        with open(dest, "w", encoding="utf-8") as handle:
            handle.write(body)
        written += 1
    return written


def export_transcripts(src_dir, out_dir, limit=30, max_bytes=400000):
    if not os.path.isdir(src_dir):
        return 0
    _ensure_dir(out_dir)
    names = []
    for root, _dirs, files in os.walk(src_dir):
        for name in files:
            if name.endswith(".jsonl"):
                path = os.path.join(root, name)
                names.append(path)
    names.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    written = 0
    for path in names[:limit]:
        try:
            size = os.path.getsize(path)
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                raw = handle.read(max_bytes)
        except IOError:
            continue
        # Strip obvious secrets-looking lines; keep searchable text.
        lines = []
        for line in raw.splitlines():
            low = line.lower()
            if any(k in low for k in ("password", "api_key", "apikey", "secret", "token=", "begin private")):
                continue
            lines.append(line[:2000])
        stem = _safe_name(os.path.splitext(os.path.basename(path))[0], "transcript")
        dest = os.path.join(out_dir, stem + ".txt")
        with open(dest, "w", encoding="utf-8") as handle:
            handle.write("# transcript %s (%d bytes, truncated=%s)\n" % (
                os.path.basename(path), size, "yes" if size > max_bytes else "no"
            ))
            handle.write("\n".join(lines))
        written += 1
    return written


def write_corpus_readme(corpus_dir, meta):
    path = os.path.join(corpus_dir, "CORPUS.txt")
    lines = [
        "Benji brain -> XERJ sidecar corpus (read-only index input)",
        "Authority: VPS /var/lib/brain/brain.db via BRAIN_URL (never this folder).",
        "Writes still go through client.py remember / hooks / SessionCase.",
        "",
        "meta: " + json.dumps(meta, ensure_ascii=False),
        "",
        "Start XERJ (open-source engine only; no Query-1 required):",
        "  xerj --insecure --data-dir %s --port 9200 --detach" % XERJ_DATA_DIR,
        "  (use --port 9200 so REST does not fight whatever owns :8080)",
        "Index this folder (data-dir must stay OUTSIDE corpus):",
        "  xerj autoindex --prefix %s --url %s %s"
        % (INDEX_PREFIX, DEFAULT_XERJ, corpus_dir),
        "Query:",
        "  curl \"%s/%s-*/_search?q=brain+tunnel\"" % (DEFAULT_XERJ, INDEX_PREFIX),
        "",
        "License boundary: engine Apache-2.0; Query-1 proprietary — do not bind product to /_facts.",
    ]
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def cmd_export(args):
    brain_url = args.brain_url.rstrip("/")
    corpus = args.corpus or CORPUS_DIR
    mem_dir = os.path.join(corpus, "memories")
    case_dir = os.path.join(corpus, "session_cases")
    tr_dir = os.path.join(corpus, "transcripts")
    _ensure_dir(mem_dir)

    source = "api"
    items = export_via_api(brain_url, kind=args.kind, page_size=40, retries=5)
    if items is None:
        source = "sqlite_ro"
        try:
            items = export_via_sqlite(args.sqlite, kind=args.kind)
            sys.stderr.write(
                "note: /v1/export unavailable; used read-only local sqlite %s\n"
                % args.sqlite
            )
        except (IOError, OSError, sqlite3.Error) as exc:
            sys.stderr.write(
                "error: /v1/export unavailable and sqlite unusable (%s). "
                "Pull a fresh replica (sync_cursorrules fetch) or fix the tunnel.\n"
                % exc
            )
            raise SystemExit(2)

    prev_jsonl = os.path.join(mem_dir, "memories.jsonl")
    prev_n = 0
    if os.path.isfile(prev_jsonl):
        try:
            with open(prev_jsonl, "r", encoding="utf-8") as handle:
                prev_n = sum(1 for _ in handle)
        except IOError:
            prev_n = 0
    # Refuse to clobber a richer corpus with a truncated API page dump.
    if prev_n > 0 and items is not None and len(items) < max(50, int(prev_n * 0.5)):
        sys.stderr.write(
            "error: export returned only %d memories but existing corpus has %d; "
            "refusing overwrite (retry when tunnel is stable).\n"
            % (len(items), prev_n)
        )
        raise SystemExit(3)

    mem_path = write_memories_jsonl(items, mem_dir)
    cases_n = 0
    if not args.skip_cases:
        cases_n = export_session_cases(
            os.path.join(ROOT, "data", "session_cases"), case_dir
        )
    tr_n = 0
    if args.with_transcripts:
        tr_n = export_transcripts(args.transcripts, tr_dir, limit=args.transcript_limit)

    meta = {
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": source,
        "memories": len(items),
        "session_cases": cases_n,
        "transcripts": tr_n,
        "brain_url": brain_url,
        "corpus": corpus,
        "index_prefix": INDEX_PREFIX,
    }
    write_corpus_readme(corpus, meta)
    print(json.dumps({"ok": True, "meta": meta, "memories_path": mem_path}, ensure_ascii=False, indent=2))


def cmd_status(args):
    out = {"brain_url": args.brain_url, "xerj_url": args.xerj_url}
    try:
        out["brain"] = brain_health(args.brain_url)
    except Exception as exc:
        out["brain"] = {"ok": False, "error": str(exc)}
    try:
        out["xerj"] = xerj_health(args.xerj_url)
    except Exception as exc:
        out["xerj"] = {"ok": False, "error": str(exc), "hint": "install: irm https://xerj.org/get.ps1 | iex"}
    out["corpus_exists"] = os.path.isdir(args.corpus or CORPUS_DIR)
    out["corpus"] = args.corpus or CORPUS_DIR
    out["xerj_data"] = XERJ_DATA_DIR
    out["rustc"] = shutil.which("rustc")
    out["cargo"] = shutil.which("cargo")
    out["xerj_bin"] = shutil.which("xerj") or shutil.which("xerj.exe")
    print(json.dumps(out, ensure_ascii=False, indent=2))


def xerj_search(xerj_url, query, prefix=INDEX_PREFIX, limit=8):
    """Open-source ES-compatible search only (no /_facts)."""
    index = "%s-*" % prefix
    url = xerj_url.rstrip("/") + "/%s/_search" % index
    body = {
        "size": max(1, min(int(limit), 30)),
        "query": {
            "multi_match": {
                "query": query,
                "fields": ["title^2", "body", "text", "content", "kind", "tags", "source"],
            }
        },
        "_source": ["title", "body", "text", "kind", "source", "tags", "id", "ax_path"],
        "fields": ["_passage"],
    }
    try:
        return _http_json("POST", url, body=body, timeout=15)
    except HTTPError:
        # Fallback: URI query string search
        qurl = xerj_url.rstrip("/") + "/%s/_search?q=%s&size=%d" % (
            index, quote(query), max(1, min(int(limit), 30))
        )
        return _http_json("GET", qurl, timeout=15)


def format_hits(pack):
    hits = (((pack or {}).get("hits") or {}).get("hits")) or []
    lines = []
    for hit in hits:
        src = hit.get("_source") or {}
        title = src.get("title") or src.get("ax_path") or hit.get("_id") or "?"
        body = src.get("body") or src.get("text") or src.get("content") or ""
        passage = ""
        fields = hit.get("fields") or {}
        if fields.get("_passage"):
            try:
                passage = fields["_passage"][0].get("text") or ""
            except (IndexError, AttributeError, TypeError):
                passage = ""
        snippet = (passage or body or "")[:220]
        kind = src.get("kind") or "xerj"
        lines.append({
            "id": src.get("id") or hit.get("_id"),
            "kind": kind,
            "title": title,
            "snippet": snippet,
            "score": hit.get("_score"),
            "index": hit.get("_index"),
        })
    return lines


def cmd_search(args):
    pack = xerj_search(args.xerj_url, args.q, prefix=args.prefix, limit=args.limit)
    hits = format_hits(pack)
    print(json.dumps({"ok": True, "q": args.q, "hits": hits}, ensure_ascii=False, indent=2))


def cmd_print_index_cmds(args):
    corpus = args.corpus or CORPUS_DIR
    xerj_url = args.xerj_url or DEFAULT_XERJ
    print("# 1) Start open-source XERJ node (loopback, no auth)")
    print(
        "xerj --insecure --data-dir \"%s\" --port 9200 --detach"
        % XERJ_DATA_DIR
    )
    print("# (--port 9200 avoids default native REST colliding with :8080)")
    print("")
    print("# 2) Index corpus (keep data-dir OUTSIDE corpus)")
    print(
        "xerj autoindex --prefix %s --url %s \"%s\""
        % (INDEX_PREFIX, xerj_url, corpus)
    )
    print("")
    print("# 3) Enable expanded recall in brain client")
    print("set BRAIN_XERJ_URL=%s" % xerj_url)
    print("python \"%s\" context --task \"your task\"" % os.path.join(ROOT, "client.py"))
    print("")
    print("# Disable: unset BRAIN_XERJ_URL  (or set BRAIN_XERJ=0)")
    print("")
    print("# One-shot closed loop:")
    print("python \"%s\" bringup --with-transcripts" % os.path.join(ROOT, "xerj_sidecar.py"))
    print("")
    print("# From source (needs Rust):")
    print("cd engine && cargo build --release -p xerj-server")
    print(
        ".\\target\\release\\xerj --insecure --data-dir \"%s\" --port 9200"
        % XERJ_DATA_DIR
    )


def ensure_xerj_running(xerj_url, data_dir=None):
    """Start detached local xerj on :9200 if health check fails. Returns status dict."""
    data_dir = data_dir or XERJ_DATA_DIR
    _ensure_dir(data_dir)
    try:
        info = xerj_health(xerj_url)
        return {"ok": True, "started": False, "info": info}
    except Exception:
        pass
    xerj_bin = shutil.which("xerj") or shutil.which("xerj.exe")
    if not xerj_bin:
        local = os.path.join(
            os.environ.get("LOCALAPPDATA", ""), "Programs", "xerj", "xerj.exe"
        )
        if os.path.isfile(local):
            xerj_bin = local
    if not xerj_bin:
        return {
            "ok": False,
            "started": False,
            "error": "xerj binary missing; install: irm https://xerj.org/get.ps1 | iex",
        }
    import subprocess

    env = os.environ.copy()
    env["XERJ_DISABLE_FEEDBACK"] = "true"
    cmd = [
        xerj_bin,
        "--insecure",
        "--data-dir",
        data_dir,
        "--port",
        "9200",
        "--detach",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
    # Wait briefly for listeners
    for _ in range(20):
        time.sleep(0.5)
        try:
            info = xerj_health(xerj_url)
            return {
                "ok": True,
                "started": True,
                "info": info,
                "stdout": (proc.stdout or "")[-500:],
            }
        except Exception:
            continue
    return {
        "ok": False,
        "started": True,
        "error": "xerj detach ran but %s not healthy" % xerj_url,
        "stdout": (proc.stdout or "")[-500:],
        "stderr": (proc.stderr or "")[-500:],
        "returncode": proc.returncode,
    }


def run_autoindex(corpus, xerj_url, prefix=INDEX_PREFIX):
    import subprocess

    xerj_bin = shutil.which("xerj") or shutil.which("xerj.exe")
    if not xerj_bin:
        local = os.path.join(
            os.environ.get("LOCALAPPDATA", ""), "Programs", "xerj", "xerj.exe"
        )
        if os.path.isfile(local):
            xerj_bin = local
    if not xerj_bin:
        raise SystemExit("xerj binary missing")
    env = os.environ.copy()
    env["XERJ_DISABLE_FEEDBACK"] = "true"
    cmd = [
        xerj_bin,
        "autoindex",
        "--prefix",
        prefix,
        "--url",
        xerj_url,
        corpus,
    ]
    proc = subprocess.run(cmd, env=env, timeout=600)
    return proc.returncode


def cmd_bringup(args):
    """Closed loop: export → ensure xerj → autoindex → smoke search."""
    brain_url = args.brain_url.rstrip("/")
    xerj_url = args.xerj_url.rstrip("/")
    report = {"steps": []}

    try:
        health = brain_health(brain_url)
        report["steps"].append({"brain_health": health})
    except Exception as exc:
        report["ok"] = False
        report["error"] = "brain unreachable: %s" % exc
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise SystemExit(1)

    # Reuse export args shape
    class _E(object):
        pass

    eargs = _E()
    eargs.brain_url = brain_url
    eargs.corpus = args.corpus or CORPUS_DIR
    eargs.sqlite = args.sqlite
    eargs.kind = args.kind or ""
    eargs.skip_cases = False
    eargs.with_transcripts = bool(args.with_transcripts)
    eargs.transcripts = args.transcripts
    eargs.transcript_limit = args.transcript_limit
    try:
        cmd_export(eargs)
        report["steps"].append({"export": "ok", "corpus": eargs.corpus})
    except SystemExit as exc:
        report["ok"] = False
        report["error"] = "export failed exit=%s" % exc.code
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise

    started = ensure_xerj_running(xerj_url)
    report["steps"].append({"xerj": started})
    if not started.get("ok"):
        report["ok"] = False
        report["error"] = started.get("error") or "xerj not up"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise SystemExit(1)

    if not args.skip_index:
        code = run_autoindex(eargs.corpus, xerj_url, prefix=args.prefix)
        report["steps"].append({"autoindex_exit": code})
        if code != 0:
            report["ok"] = False
            report["error"] = "autoindex exit %s" % code
            print(json.dumps(report, ensure_ascii=False, indent=2))
            raise SystemExit(code)

    pack = xerj_search(xerj_url, args.smoke_q, prefix=args.prefix, limit=5)
    hits = format_hits(pack)
    report["steps"].append({"smoke_q": args.smoke_q, "hits": len(hits), "sample": hits[:3]})
    report["ok"] = True
    report["BRAIN_XERJ_URL"] = xerj_url
    report["hint"] = (
        "set BRAIN_XERJ_URL=%s then: python client.py context --task \"…\""
        % xerj_url
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="XERJ sidecar for Benji brain")
    sub = parser.add_subparsers(dest="cmd")
    sub.required = True

    p_ex = sub.add_parser("export", help="Export read-only corpus for xerj autoindex")
    p_ex.add_argument("--brain-url", default=DEFAULT_BRAIN)
    p_ex.add_argument("--corpus", default=CORPUS_DIR)
    p_ex.add_argument("--sqlite", default=LOCAL_SQLITE, help="RO fallback sqlite path")
    p_ex.add_argument("--kind", default="")
    p_ex.add_argument("--skip-cases", action="store_true")
    p_ex.add_argument("--with-transcripts", action="store_true")
    p_ex.add_argument("--transcripts", default=DEFAULT_TRANSCRIPTS)
    p_ex.add_argument("--transcript-limit", type=int, default=30)

    p_st = sub.add_parser("status", help="Brain + XERJ health and tool presence")
    p_st.add_argument("--brain-url", default=DEFAULT_BRAIN)
    p_st.add_argument("--xerj-url", default=DEFAULT_XERJ)
    p_st.add_argument("--corpus", default=CORPUS_DIR)

    p_se = sub.add_parser("search", help="Query XERJ ES API (open-source path)")
    p_se.add_argument("q")
    p_se.add_argument("--xerj-url", default=DEFAULT_XERJ)
    p_se.add_argument("--prefix", default=INDEX_PREFIX)
    p_se.add_argument("--limit", type=int, default=8)

    p_ix = sub.add_parser("index-cmds", help="Print xerj start/index/env commands")
    p_ix.add_argument("--corpus", default=CORPUS_DIR)
    p_ix.add_argument("--xerj-url", default=DEFAULT_XERJ)

    p_br = sub.add_parser(
        "bringup",
        help="Closed loop: export → start xerj → autoindex → smoke search",
    )
    p_br.add_argument("--brain-url", default=DEFAULT_BRAIN)
    p_br.add_argument("--xerj-url", default=DEFAULT_XERJ)
    p_br.add_argument("--corpus", default=CORPUS_DIR)
    p_br.add_argument("--sqlite", default=LOCAL_SQLITE)
    p_br.add_argument("--kind", default="")
    p_br.add_argument("--prefix", default=INDEX_PREFIX)
    p_br.add_argument("--with-transcripts", action="store_true")
    p_br.add_argument("--transcripts", default=DEFAULT_TRANSCRIPTS)
    p_br.add_argument("--transcript-limit", type=int, default=30)
    p_br.add_argument("--skip-index", action="store_true")
    p_br.add_argument("--smoke-q", default="xerj 侧车 brain 隧道")

    args = parser.parse_args()
    {
        "export": cmd_export,
        "status": cmd_status,
        "search": cmd_search,
        "index-cmds": cmd_print_index_cmds,
        "bringup": cmd_bringup,
    }[args.cmd](args)


if __name__ == "__main__":
    main()
