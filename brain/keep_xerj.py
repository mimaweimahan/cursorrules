# -*- coding: utf-8 -*-
"""本机 XERJ 检索侧车看门狗。登录计划任务拉起后常驻：:9200 不通就重启 xerj。

不替换主脑；只保证侧车进程存活。关机再开机 / 进程崩溃后自动检查并拉起。
断网不影响本机 xerj（本地环回）；主脑隧道仍由 keep_tunnel.py / BenjiBrainTunnel 负责。
"""
from __future__ import print_function

import os
import shutil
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
LOCK_PATH = os.path.join(LOG_DIR, "keep_xerj.lock")
LOG_PATH = os.path.join(LOG_DIR, "keep_xerj.log")
XERJ_LOG = os.path.join(LOG_DIR, "xerj_node.log")
DATA_DIR = os.environ.get(
    "BRAIN_XERJ_DATA", os.path.join(ROOT, "data", "xerj_data")
)
ENV_FILE = os.path.join(LOG_DIR, "xerj_sidecar.env")
HEALTH = os.environ.get("BRAIN_XERJ_URL", "http://127.0.0.1:9200").rstrip("/") + "/"
PORT = os.environ.get("BRAIN_XERJ_PORT", "9200")
PYTHON = os.environ.get("BRAIN_PYTHON", sys.executable)
if PYTHON.lower().endswith("pythonw.exe"):
    PYTHON = PYTHON[:-11] + "python.exe"
TASK_NAME = "BenjiXerjKeep"


def log(msg):
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = "%s %s\n" % (stamp, msg)
    with open(LOG_PATH, "a") as handle:
        handle.write(line)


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


def find_xerj_bin():
    for name in ("xerj", "xerj.exe"):
        path = shutil.which(name)
        if path:
            return path
    local = os.path.join(
        os.environ.get("LOCALAPPDATA", ""), "Programs", "xerj", "xerj.exe"
    )
    if os.path.isfile(local):
        return local
    return None


def healthy():
    try:
        resp = urlopen(HEALTH, timeout=3)
        raw = resp.read()
        resp.close()
        # ES-compat root JSON contains cluster_name / tagline
        return b"cluster" in raw or b"xerj" in raw.lower() or b"You Know" in raw
    except Exception:
        return False


def write_sidecar_env():
    """So client.py can auto-enable expand without manual BRAIN_XERJ_URL each reboot."""
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    body = (
        "# written by keep_xerj.py — do not commit secrets here\n"
        "BRAIN_XERJ_URL=http://127.0.0.1:%s\n"
        "BRAIN_XERJ_PREFIX=brain\n"
        % PORT
    )
    with open(ENV_FILE, "w", encoding="utf-8") as handle:
        handle.write(body)


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _silent_kwargs():
    if os.name != "nt":
        return {}
    return {"creationflags": CREATE_NO_WINDOW}


def kill_stale_xerj():
    """Best-effort: stop listeners on ES port / known xerj.exe (Windows)."""
    if os.name != "nt":
        return
    # Kill by image name if our data-dir cmdline is present.
    try:
        subprocess.call(
            [
                "wmic",
                "process",
                "where",
                "name='xerj.exe'",
                "call",
                "terminate",
            ],
            stdout=open(os.devnull, "w"),
            stderr=subprocess.STDOUT,
            **_silent_kwargs()
        )
    except Exception:
        pass
    time.sleep(1)


def start_xerj(xerj_bin):
    if not os.path.isdir(DATA_DIR):
        os.makedirs(DATA_DIR)
    env = os.environ.copy()
    env["XERJ_DISABLE_FEEDBACK"] = "true"
    log_handle = open(XERJ_LOG, "a")
    # No --detach: watcher owns the child and can restart it.
    cmd = [
        xerj_bin,
        "--insecure",
        "--data-dir",
        DATA_DIR,
        "--port",
        str(PORT),
    ]
    child = subprocess.Popen(
        cmd,
        cwd=ROOT,
        stdout=log_handle,
        stderr=log_handle,
        env=env,
        **_silent_kwargs()
    )
    return child


def ensure_task():
    if os.name != "nt":
        return
    who = "%s\\%s" % (os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", ""))
    pythonw = PYTHON
    if pythonw.lower().endswith("python.exe"):
        pythonw = pythonw[:-10] + "pythonw.exe"
    if not os.path.isfile(pythonw):
        pythonw = PYTHON
    xml_path = os.path.join(LOG_DIR, "BenjiXerjKeep.task.xml")
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    # Logon + every 5 min (IgnoreNew + lock => no duplicate watchers).
    # No network required: xerj is loopback-only. Auto /Run after register.
    xml = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Keep XERJ brain sidecar on 127.0.0.1:%s. Logon + 5min self-heal, no manual run.</Description>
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
""" % (
        PORT,
        who,
        who,
        pythonw,
        os.path.join(ROOT, "keep_xerj.py"),
        ROOT,
    )
    with open(xml_path, "wb") as handle:
        handle.write(xml.encode("utf-16"))
    code = subprocess.call(
        ["schtasks", "/Create", "/TN", TASK_NAME, "/XML", xml_path, "/F"]
    )
    log("ensure task %s exit=%s" % (TASK_NAME, code))
    # Always kick once after (re)register so current session needs no manual /Run.
    try:
        subprocess.call(
            ["schtasks", "/Run", "/TN", TASK_NAME],
            stdout=open(os.devnull, "w"),
            stderr=subprocess.STDOUT,
        )
        log("auto-run %s" % TASK_NAME)
    except Exception as exc:
        log("auto-run %s failed: %s" % (TASK_NAME, exc))


def main():
    lock = hold_lock()
    if lock is None and msvcrt is not None:
        return 0
    log("xerj watcher start pid=%s" % os.getpid())
    ensure_task()
    write_sidecar_env()
    xerj_bin = find_xerj_bin()
    if not xerj_bin:
        log("xerj binary missing; install: irm https://xerj.org/get.ps1 | iex")
        # Stay alive and retry so logon task does not exit permanently.
        while True:
            xerj_bin = find_xerj_bin()
            if xerj_bin:
                break
            time.sleep(60)
        log("xerj binary found: %s" % xerj_bin)

    child = None
    misses = 0
    if healthy():
        log("xerj already healthy at %s" % HEALTH)
    else:
        kill_stale_xerj()
        child = start_xerj(xerj_bin)
        time.sleep(4)

    last_sync = 0.0
    sync_interval = int(os.environ.get("BRAIN_XERJ_SYNC_SEC", "1800"))
    while True:
        if healthy():
            misses = 0
            write_sidecar_env()
            if child is not None and child.poll() is not None:
                # Detached leftovers or external start; clear handle.
                child = None
            now = time.time()
            if now - last_sync >= sync_interval:
                last_sync = now
                try:
                    sidecar = os.path.join(ROOT, "xerj_sidecar.py")
                    if os.path.isfile(sidecar):
                        proc = subprocess.run(
                            [PYTHON, sidecar, "bringup", "--with-transcripts"],
                            cwd=ROOT,
                            capture_output=True,
                            text=True,
                            timeout=300,
                            **_silent_kwargs()
                        )
                        log("periodic xerj sync exit=%s" % proc.returncode)
                except Exception as exc:
                    log("periodic xerj sync skip: %s" % exc)
            time.sleep(15)
            continue
        misses += 1
        log("xerj down (miss %s), restart" % misses)
        if child is not None and child.poll() is None:
            try:
                child.terminate()
            except Exception:
                pass
            time.sleep(1)
            if child.poll() is None:
                try:
                    child.kill()
                except Exception:
                    pass
        else:
            kill_stale_xerj()
        child = start_xerj(xerj_bin)
        time.sleep(min(5 * misses, 60))
    return 0


if __name__ == "__main__":
    sys.exit(main())
