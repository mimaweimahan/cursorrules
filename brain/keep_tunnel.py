# -*- coding: utf-8 -*-
"""本机→VPS 主脑隧道看门狗。登录计划任务拉起后常驻：health 不通就重启 tunnel。

密码从环境变量或 data/vps_tunnel.env 读取（该文件被 data/.gitignore 忽略，勿提交）。
禁止再拉起本机 server.py。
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
TUNNEL = os.path.join(ROOT, "tunnel_to_primary.py")
LOG_DIR = os.path.join(ROOT, "data")
LOCK_PATH = os.path.join(LOG_DIR, "keep_tunnel.lock")
LOG_PATH = os.path.join(LOG_DIR, "keep_tunnel.log")
ENV_PATH = os.path.join(LOG_DIR, "vps_tunnel.env")
PROBLEMS_PATH = os.path.join(LOG_DIR, "problems.jsonl")
HEALTH = "http://127.0.0.1:18099/health"
PYTHON = os.environ.get("BRAIN_PYTHON", sys.executable)
if PYTHON.lower().endswith("pythonw.exe"):
    PYTHON = PYTHON[:-11] + "python.exe"
TASK_NAME = "BenjiBrainTunnel"
# 已知问题：本机 server 假扮主脑
PROBLEM_LOCAL_IMPOSTOR = "local_server_occupies_18099"


def log(msg):
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = "%s %s\n" % (stamp, msg)
    with open(LOG_PATH, "a") as handle:
        handle.write(line)


def load_env_file():
    if not os.path.isfile(ENV_PATH):
        return
    with open(ENV_PATH, "r") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("'").strip('"')
            if key and key not in os.environ:
                os.environ[key] = val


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


def diagnose():
    """返回 primary_ok | local_impostor | down。"""
    try:
        resp = urlopen(HEALTH, timeout=3)
        raw = resp.read()
        resp.close()
        if b'"ok"' not in raw:
            return "down", raw
        if b"/var/lib/brain" in raw:
            return "primary_ok", raw
        # 能连上但库路径是本机 → 假脑占端口
        if b"C:\\\\benji" in raw or b"C:/benji" in raw or b"brain\\\\data\\\\brain.db" in raw or b"brain/data/brain.db" in raw:
            return "local_impostor", raw
        if b"benji" in raw.lower() and b"/var/lib/brain" not in raw:
            return "local_impostor", raw
        return "down", raw
    except Exception as exc:
        return "down", str(exc).encode("utf-8", "replace")


def healthy():
    status, _ = diagnose()
    return status == "primary_ok"


def record_problem(problem_id, action, detail=""):
    """本地问题流水 + 待写入主脑的自动处理记录。"""
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    event = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "problem_id": problem_id,
        "action": action,
        "detail": detail[:500],
        "reported": False,
    }
    with open(PROBLEMS_PATH, "a") as handle:
        handle.write(json_dumps(event) + "\n")
    log("problem %s action=%s %s" % (problem_id, action, detail[:160]))


def json_dumps(obj):
    try:
        import json
        return json.dumps(obj, ensure_ascii=False)
    except Exception:
        return str(obj)


def flush_problem_reports():
    """主脑通了之后，把未上报的自动处理写进大脑。"""
    if not os.path.isfile(PROBLEMS_PATH):
        return
    try:
        import json
        from urllib.request import Request, urlopen as urlopen2
    except ImportError:
        from urllib2 import Request, urlopen as urlopen2
        import json
    lines = open(PROBLEMS_PATH, "r").read().splitlines()
    kept = []
    changed = False
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            kept.append(line)
            continue
        if ev.get("reported"):
            kept.append(json.dumps(ev, ensure_ascii=False))
            continue
        title = "自动处理:" + (ev.get("problem_id") or "unknown")
        body = (
            "常识：问题 %s 已由 keep_tunnel 自动处理。action=%s。detail=%s。"
            "单脑在 VPS /var/lib/brain；本机不得再起 server.py。"
            % (ev.get("problem_id"), ev.get("action"), ev.get("detail") or "")
        )
        try:
            payload = json.dumps({
                "kind": "pitfall",
                "title": title[:80],
                "body": body[:700],
                "source": "keep_tunnel:auto",
                "tags": "auto_remediation,tunnel",
                "salience": 4,
            }, ensure_ascii=False).encode("utf-8")
            req = Request(
                HEALTH.replace("/health", "/v1/remember"),
                data=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            req.get_method = lambda: "POST"
            resp = urlopen2(req, timeout=8)
            resp.read()
            resp.close()
            ev["reported"] = True
            changed = True
            log("reported problem to brain: %s" % ev.get("problem_id"))
        except Exception as exc:
            log("report problem failed: %s" % exc)
        kept.append(json.dumps(ev, ensure_ascii=False))
    if changed:
        with open(PROBLEMS_PATH, "w") as handle:
            handle.write("\n".join(kept) + "\n")


def local_server_running():
    if os.name != "nt":
        return False
    try:
        out = subprocess.check_output(
            'wmic process where "CommandLine like \'%%brain\\\\server.py%%\'" get ProcessId /VALUE',
            shell=True,
            stderr=subprocess.STDOUT,
        ).decode("utf-8", "replace")
        return "ProcessId=" in out
    except Exception:
        return False


def kill_by_cmdline(fragment, label):
    """Kill processes whose command line contains fragment (Windows wmic)."""
    if os.name != "nt":
        return
    # Avoid killing this watcher itself
    if "keep_tunnel.py" in fragment:
        return
    log("killing %s matching %s" % (label, fragment))
    subprocess.call(
        'wmic process where "CommandLine like \'%%%s%%\'" call terminate' % fragment.replace("'", ""),
        shell=True,
        stdout=open(os.devnull, "w"),
        stderr=subprocess.STDOUT,
    )


def kill_local_impostor():
    """发现问题：本机 server/keep 占 18099 → 自动杀掉。"""
    record_problem(
        PROBLEM_LOCAL_IMPOSTOR,
        "kill_local_server",
        "detected local impostor or server.py on 18099; killing server/keep",
    )
    kill_by_cmdline("brain\\\\server.py", "local brain server")
    kill_by_cmdline("brain/server.py", "local brain server")
    kill_by_cmdline("brain\\\\keep.py", "local brain keep")
    kill_by_cmdline("brain/keep.py", "local brain keep")
    # 确保旧 BenjiBrain 不会再拉起
    subprocess.call(
        ["schtasks", "/Change", "/TN", "BenjiBrain", "/DISABLE"],
        stdout=open(os.devnull, "w"),
        stderr=subprocess.STDOUT,
    )


def kill_stale_tunnels(also_impostor=False):
    if also_impostor or local_server_running():
        kill_local_impostor()
    kill_by_cmdline("tunnel_to_primary.py", "stale tunnel")


def ensure_task():
    if os.name != "nt":
        return
    query = subprocess.call(
        ["schtasks", "/Query", "/TN", TASK_NAME],
        stdout=open(os.devnull, "w"),
        stderr=subprocess.STDOUT,
    )
    who = "%s\\%s" % (os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", ""))
    pythonw = PYTHON
    if pythonw.lower().endswith("python.exe"):
        pythonw = pythonw[:-10] + "pythonw.exe"
    if not os.path.isfile(pythonw):
        pythonw = PYTHON
    xml_path = os.path.join(LOG_DIR, "BenjiBrainTunnel.task.xml")
    if not os.path.isdir(LOG_DIR):
        os.makedirs(LOG_DIR)
    xml = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>SSH tunnel brain:18099 + Hindsight:8888/9999 to VPS. Restarts if watcher exits.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>%s</UserId>
    </LogonTrigger>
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
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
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
""" % (who, who, pythonw, os.path.join(ROOT, "keep_tunnel.py"), ROOT)
    with open(xml_path, "wb") as handle:
        handle.write(xml.encode("utf-16"))
    # Always refresh task definition
    code = subprocess.call(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", xml_path, "/F"])
    log("ensure task %s exit=%s" % (TASK_NAME, code))
    if query != 0:
        log("created new task %s" % TASK_NAME)


def main():
    load_env_file()
    lock = hold_lock()
    if lock is None and msvcrt is not None:
        return 0
    log("tunnel watcher start pid=%s" % os.getpid())
    ensure_task()
    if not os.environ.get("VPS_SSH_PASSWORD"):
        log("missing VPS_SSH_PASSWORD (set env or data/vps_tunnel.env)")
    child = None
    misses = 0
    last_report_flush = 0
    # 启动：若有本机假脑先清掉并记问题，再拉隧道
    status0, raw0 = diagnose()
    if status0 == "local_impostor" or local_server_running():
        kill_local_impostor()
        time.sleep(1)
    kill_stale_tunnels(also_impostor=False)
    time.sleep(1)
    tunnel_log = open(os.path.join(LOG_DIR, "tunnel.log"), "a")
    child = subprocess.Popen(
        [PYTHON, TUNNEL],
        cwd=ROOT,
        stdout=tunnel_log,
        stderr=tunnel_log,
        env=os.environ.copy(),
    )
    time.sleep(6)
    while True:
        status, raw = diagnose()
        if status == "primary_ok":
            misses = 0
            if child is not None and child.poll() is not None:
                child = None
            if time.time() - last_report_flush > 60:
                flush_problem_reports()
                last_report_flush = time.time()
            time.sleep(8)
            continue
        if status == "local_impostor":
            # 已知问题：自动处理，不必先把隧道打到 miss 15
            log("detected local_impostor; auto-remediating")
            kill_local_impostor()
            time.sleep(2)
            # 假脑清掉后若隧道还在，下一轮应变 primary_ok；否则再拉隧道
            if not healthy():
                misses += 1
                if child is not None and child.poll() is None:
                    try:
                        child.terminate()
                    except Exception:
                        pass
                kill_stale_tunnels(also_impostor=False)
                time.sleep(1)
                tunnel_log = open(os.path.join(LOG_DIR, "tunnel.log"), "a")
                child = subprocess.Popen(
                    [PYTHON, TUNNEL],
                    cwd=ROOT,
                    stdout=tunnel_log,
                    stderr=tunnel_log,
                    env=os.environ.copy(),
                )
                time.sleep(min(5 * max(misses, 1), 30))
            continue
        misses += 1
        log("health down (miss %s) status=%s, restart tunnel" % (misses, status))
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
        kill_stale_tunnels(also_impostor=local_server_running())
        time.sleep(2)
        tunnel_log = open(os.path.join(LOG_DIR, "tunnel.log"), "a")
        child = subprocess.Popen(
            [PYTHON, TUNNEL],
            cwd=ROOT,
            stdout=tunnel_log,
            stderr=tunnel_log,
            env=os.environ.copy(),
        )
        time.sleep(min(5 * misses, 60))
    return 0


if __name__ == "__main__":
    sys.exit(main())
