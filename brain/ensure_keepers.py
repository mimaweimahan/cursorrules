# -*- coding: utf-8 -*-
"""Ensure brain tunnel + XERJ + Hindsight sidecar watchers are registered and running.

No manual schtasks /Run for the user: call ensure_all() from client or bootstraps.
Idempotent: Safe to call every request; cheap when already healthy.
"""
from __future__ import print_function

import os
import subprocess
import sys
import time

try:
    from urllib.request import urlopen
except ImportError:
    from urllib2 import urlopen

ROOT = os.path.dirname(os.path.abspath(__file__))
PYTHON = os.environ.get("BRAIN_PYTHON", sys.executable)
if PYTHON.lower().endswith("pythonw.exe"):
    PYTHON = PYTHON[:-11] + "python.exe"
PYTHONW = PYTHON
if PYTHONW.lower().endswith("python.exe"):
    cand = PYTHONW[:-10] + "pythonw.exe"
    if os.path.isfile(cand):
        PYTHONW = cand

BRAIN_HEALTH = os.environ.get("BRAIN_URL", "http://127.0.0.1:18099").rstrip("/") + "/health"
XERJ_HEALTH = os.environ.get("BRAIN_XERJ_URL", "http://127.0.0.1:9200").rstrip("/") + "/"
HINDSIGHT_HEALTH = (
    os.environ.get("BRAIN_HINDSIGHT_URL", "http://127.0.0.1:8888").rstrip("/") + "/health"
)
TUNNEL_TASK = "BenjiBrainTunnel"
XERJ_TASK = "BenjiXerjKeep"
HINDSIGHT_TASK = "BenjiHindsightKeep"


def _ok(url, needle=None):
    try:
        resp = urlopen(url, timeout=2)
        raw = resp.read()
        resp.close()
        if needle:
            return needle in raw
        return True
    except Exception:
        return False


def brain_ok():
    return _ok(BRAIN_HEALTH, b"/var/lib/brain") or _ok(BRAIN_HEALTH, b'"ok"')


def xerj_ok():
    return _ok(XERJ_HEALTH)


def hindsight_ok():
    return _ok(HINDSIGHT_HEALTH) or _ok(
        HINDSIGHT_HEALTH.replace("/health", "/version")
    )


def _schtasks_run(name):
    if os.name != "nt":
        return
    try:
        subprocess.call(
            ["schtasks", "/Run", "/TN", name],
            stdout=open(os.devnull, "w"),
            stderr=subprocess.STDOUT,
        )
    except Exception:
        pass


def _spawn_watcher(script_name):
    script = os.path.join(ROOT, script_name)
    if not os.path.isfile(script):
        return
    kwargs = {
        "cwd": ROOT,
        "stdout": open(os.devnull, "w"),
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([PYTHONW, script], **kwargs)
    except Exception:
        try:
            subprocess.Popen([PYTHON, script], **kwargs)
        except Exception:
            pass


def _register_watchers():
    """Import ensure_task from keepers (registers logon+interval triggers)."""
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    try:
        import keep_tunnel

        keep_tunnel.ensure_task()
    except Exception:
        pass
    try:
        import keep_xerj

        keep_xerj.ensure_task()
    except Exception:
        pass
    try:
        import keep_hindsight

        keep_hindsight.ensure_task()
    except Exception:
        pass


def ensure_tunnel(wait_seconds=20):
    """Make sure BenjiBrainTunnel is registered, kicked, and brain health returns."""
    if brain_ok():
        return True
    _register_watchers()
    _schtasks_run(TUNNEL_TASK)
    _spawn_watcher("keep_tunnel.py")
    deadline = time.time() + max(0, int(wait_seconds))
    while time.time() < deadline:
        if brain_ok():
            return True
        time.sleep(2)
        _schtasks_run(TUNNEL_TASK)
    return brain_ok()


def ensure_xerj(wait_seconds=15):
    """Make sure BenjiXerjKeep is registered, kicked, and :9200 answers."""
    if xerj_ok():
        return True
    _register_watchers()
    _schtasks_run(XERJ_TASK)
    _spawn_watcher("keep_xerj.py")
    deadline = time.time() + max(0, int(wait_seconds))
    while time.time() < deadline:
        if xerj_ok():
            return True
        time.sleep(2)
        _schtasks_run(XERJ_TASK)
    return xerj_ok()


def ensure_hindsight(wait_seconds=20):
    """Register BenjiHindsightKeep; health via tunnel :8888 (Hindsight on VPS)."""
    if hindsight_ok():
        return True
    _register_watchers()
    _schtasks_run(HINDSIGHT_TASK)
    _spawn_watcher("keep_hindsight.py")
    deadline = time.time() + max(0, int(wait_seconds))
    while time.time() < deadline:
        if hindsight_ok():
            return True
        time.sleep(3)
        _schtasks_run(HINDSIGHT_TASK)
    return hindsight_ok()


def ensure_all(wait_tunnel=20, wait_xerj=15, wait_hindsight=20):
    t_ok = ensure_tunnel(wait_tunnel)
    x_ok = ensure_xerj(wait_xerj)
    h_ok = ensure_hindsight(wait_hindsight)
    return {"brain": t_ok, "xerj": x_ok, "hindsight": h_ok}


if __name__ == "__main__":
    # Bootstrap once: register interval tasks and start watchers. No user action needed after.
    print(ensure_all())
