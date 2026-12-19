# -*- coding: utf-8 -*-
"""Hindsight VPS watchdog (no local Docker).

Hindsight runs on VPS 72.62 (Docker + Ollama). This PC only reaches it via
BenjiBrainTunnel (127.0.0.1:8888). On health miss, SSH-restart the remote
container — never docker run on the laptop.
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

try:
    import msvcrt
except ImportError:
    msvcrt = None

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(ROOT, "data")
LOCK_PATH = os.path.join(LOG_DIR, "keep_hindsight.lock")
LOG_PATH = os.path.join(LOG_DIR, "keep_hindsight.log")
CONTAINER = os.environ.get("BRAIN_HINDSIGHT_CONTAINER", "hindsight")
HEALTH = os.environ.get("BRAIN_HINDSIGHT_URL", "http://127.0.0.1:8888").rstrip("/") + "/health"
PYTHON = os.environ.get("BRAIN_PYTHON", sys.executable)
if PYTHON.lower().endswith("pythonw.exe"):
    PYTHON = PYTHON[:-11] + "python.exe"
TASK_NAME = "BenjiHindsightKeep"


def log(msg):
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG_PATH, "a") as handle:
        handle.write("%s %s\n" % (stamp, msg))


def hold_lock():
    if msvcrt is None:
        return None
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    handle = open(LOCK_PATH, "a+")
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except (IOError, OSError):
        handle.close()
        return None
    return handle


def healthy():
    try:
        resp = urlopen(HEALTH, timeout=4)
        raw = resp.read()
        resp.close()
        return bool(raw)
    except Exception:
        try:
            resp = urlopen(HEALTH.replace("/health", "/version"), timeout=4)
            raw = resp.read()
            resp.close()
            return bool(raw)
        except Exception:
            return False


def _remote_restart():
    """SSH to VPS and start/restart hindsight container (via tunnel_to_primary helpers)."""
    sys.path.insert(0, ROOT)
    try:
        import tunnel_to_primary as tun
    except Exception as exc:
        log("import tunnel_to_primary failed: %s" % exc)
        return False
    try:
        client = tun._connect_client()
    except Exception as exc:
        log("ssh connect failed: %s" % exc)
        return False
    try:
        cmd = (
            "docker start %s 2>/dev/null || "
            "systemctl start hindsight.service 2>/dev/null || "
            "bash /opt/brain/hindsight_up.sh"
        ) % CONTAINER
        _, stdout, stderr = client.exec_command(cmd, timeout=180)
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        code = stdout.channel.recv_exit_status()
        log("remote restart exit=%s out=%s err=%s" % (code, out[-200:], err[-200:]))
        return code == 0
    except Exception as exc:
        log("remote restart error: %s" % exc)
        return False
    finally:
        try:
            client.close()
        except Exception:
            pass


def ensure_task():
    if os.name != "nt":
        return
    who = "%s\\%s" % (os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", ""))
    pythonw = PYTHON
    if pythonw.lower().endswith("python.exe"):
        pythonw = pythonw[:-10] + "pythonw.exe"
    if not os.path.isfile(pythonw):
        pythonw = PYTHON
    xml_path = os.path.join(LOG_DIR, "BenjiHindsightKeep.task.xml")
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    xml = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Keep Hindsight on VPS via tunnel :8888. Logon + 5min; SSH restart if down. No local Docker.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>%s</UserId>
    </LogonTrigger>
    <CalendarTrigger>
      <Repetition>
        <Interval>PT5M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>%s</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>%s</Command>
      <Arguments>%s</Arguments>
      <WorkingDirectory>%s</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
""" % (who, who, pythonw, os.path.join(ROOT, "keep_hindsight.py"), ROOT)
    with open(xml_path, "wb") as handle:
        handle.write(xml.encode("utf-16"))
    code = subprocess.call(
        ["schtasks", "/Create", "/TN", TASK_NAME, "/XML", xml_path, "/F"]
    )
    log("ensure task %s exit=%s" % (TASK_NAME, code))
    try:
        subprocess.call(
            ["schtasks", "/Run", "/TN", TASK_NAME],
            stdout=open(os.devnull, "w"),
            stderr=subprocess.STDOUT,
        )
        log("auto-run %s" % TASK_NAME)
    except Exception as exc:
        log("auto-run failed: %s" % exc)


def main():
    lock = hold_lock()
    if lock is None and msvcrt is not None:
        return 0
    log("hindsight VPS watcher start pid=%s" % os.getpid())
    ensure_task()
    misses = 0
    last_sync = 0.0
    sync_interval = int(os.environ.get("BRAIN_HINDSIGHT_SYNC_SEC", "1800"))
    while True:
        if healthy():
            misses = 0
            now = time.time()
            if now - last_sync >= sync_interval:
                last_sync = now
                try:
                    if ROOT not in sys.path:
                        sys.path.insert(0, ROOT)
                    import hindsight_sidecar as hs

                    hs.write_env_file(hs.DEFAULT_HS, hs.BANK_ID, mirror="1")
                    pack = hs.sync_from_brain(limit=15, incremental=True, async_mode=True)
                    log("periodic hindsight sync retained=%s cursor=%s" % (pack.get("retained"), pack.get("cursor")))
                except Exception as exc:
                    log("periodic hindsight sync skip: %s" % exc)
            time.sleep(30)
            continue
        misses += 1
        log("hindsight down via tunnel (miss %s), SSH restart on VPS" % misses)
        _remote_restart()
        time.sleep(min(15 * misses, 180))
    return 0


if __name__ == "__main__":
    sys.exit(main())
