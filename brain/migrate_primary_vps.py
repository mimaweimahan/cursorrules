# -*- coding: utf-8 -*-
"""把本机大脑迁为 VPS 唯一主库（不写密码进仓库）。

环境变量：VPS_SSH_PASSWORD、VPS_HOST、VPS_PORT、VPS_USER
动作：上传代码 + 本机 brain.db → /var/lib/brain；启用 systemd；装 Remote 钩子。
不跑 seed 覆盖库。Tailscale 若未装会尝试安装包，仍需人工 tailscale up。
"""
from __future__ import print_function

import os
import posixpath
import sqlite3
import sys
import tempfile

import paramiko

VPS_HOST = os.environ.get("VPS_HOST", "72.62.244.212")
VPS_PORT = int(os.environ.get("VPS_PORT", "22456"))
VPS_USER = os.environ.get("VPS_USER", "root")
REMOTE_DIR = "/opt/brain"
REMOTE_DB = "/var/lib/brain/brain.db"
FILES = (
    "server.py",
    "client.py",
    "seed.py",
    "vectors.py",
    "brain.service",
    "openclaw-brain.md",
    "SESSION_CASE_SPEC.md",
    "session_case.py",
)


def run(client, cmd, timeout=120):
    print("$", cmd)
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return code, out, err


def backup_db(src, dest):
    if os.path.isfile(dest):
        os.remove(dest)
    s = sqlite3.connect(src)
    d = sqlite3.connect(dest)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def write_remote_text(sftp, path, text):
    folder = posixpath.dirname(path)
    try:
        sftp.stat(folder)
    except IOError:
        run_mkdir = getattr(sftp, "mkdir", None)
        # parent may already exist via ssh mkdir -p
    bio = tempfile.NamedTemporaryFile(delete=False)
    try:
        bio.write(text.encode("utf-8"))
        bio.close()
        sftp.put(bio.name, path)
    finally:
        try:
            os.unlink(bio.name)
        except OSError:
            pass


def main():
    password = os.environ.get("VPS_SSH_PASSWORD")
    if not password:
        sys.stderr.write("请先设置 VPS_SSH_PASSWORD\n")
        sys.exit(1)
    here = os.path.dirname(os.path.abspath(__file__))
    local_db = os.path.join(here, "data", "brain.db")
    if not os.path.isfile(local_db):
        sys.stderr.write("missing " + local_db + "\n")
        sys.exit(1)

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        VPS_HOST,
        port=VPS_PORT,
        username=VPS_USER,
        password=password,
        timeout=45,
        allow_agent=False,
        look_for_keys=False,
    )
    sftp = client.open_sftp()

    run(client, "mkdir -p /opt/brain /var/lib/brain /root/.cursor/hooks /root/.cursor/rules")
    run(client, "test -f /etc/brain.env || printf 'BRAIN_TOKEN=\\n' > /etc/brain.env")
    run(client, "systemctl stop brain.service 2>/dev/null || true")

    for name in FILES:
        local = os.path.join(here, name)
        if not os.path.isfile(local):
            print("skip missing", name)
            continue
        remote = posixpath.join(REMOTE_DIR, name)
        sftp.put(local, remote)
        print("uploaded", remote)

    tmp_db = os.path.join(here, "data", "_migrate_upload.db")
    backup_db(local_db, tmp_db)
    sftp.put(tmp_db, REMOTE_DB)
    print("uploaded", REMOTE_DB)
    try:
        os.remove(tmp_db)
    except OSError:
        pass

    # Remote hooks: same brain_hook.py, Linux launcher, BRAIN_URL=localhost
    hook_py = os.path.join(os.environ.get("USERPROFILE", ""), ".cursor", "hooks", "brain_hook.py")
    if os.path.isfile(hook_py):
        sftp.put(hook_py, "/root/.cursor/hooks/brain_hook.py")
        print("uploaded /root/.cursor/hooks/brain_hook.py")
    hooks_json = """{
  "version": 1,
  "hooks": {
    "sessionStart": [{"command": "hooks/brain.sh sessionStart", "timeout": 15}],
    "beforeSubmitPrompt": [{"command": "hooks/brain.sh prompt", "timeout": 8}],
    "preToolUse": [{"command": "hooks/brain.sh preTool", "timeout": 8}],
    "postToolUse": [{"command": "hooks/brain.sh postTool", "timeout": 10}],
    "afterAgentResponse": [{"command": "hooks/brain.sh response", "timeout": 8}],
    "stop": [{"command": "hooks/brain.sh stop", "timeout": 25, "loop_limit": 1}]
  }
}
"""
    write_remote_text(sftp, "/root/.cursor/hooks.json", hooks_json)
    brain_sh = """#!/bin/bash
export BRAIN_HOME=/opt/brain
export BRAIN_URL=http://127.0.0.1:18099
export BRAIN_DB=/var/lib/brain/brain.db
exec python3 /root/.cursor/hooks/brain_hook.py "$1"
"""
    write_remote_text(sftp, "/root/.cursor/hooks/brain.sh", brain_sh)
    run(client, "chmod 755 /root/.cursor/hooks/brain.sh /opt/brain/server.py /opt/brain/client.py")

    # brain-home rule for remote (Linux paths)
    rule = """---
description: 唯一大脑在本机回环，任意 agent 只当客户端
alwaysApply: true
---

# 大脑在哪

唯一运行时大脑：`http://127.0.0.1:18099`（库 `/var/lib/brain/brain.db`）。
不要在本机再起第二份 server，不要把 GitHub 快照当在线接口。

涉及以前做过 / 现网 / 坑 / 选工具时先：

```
python3 /opt/brain/client.py context --task "一句话任务"
```

结束写回（无密钥）：

```
python3 /opt/brain/client.py remember --kind common_sense --title "短标题" --body "常识：……" --source "remote-session"
```

整理规范见 `/opt/brain/SESSION_CASE_SPEC.md`。
"""
    write_remote_text(sftp, "/root/.cursor/rules/brain-home.mdc", rule)

    run(client, "cp /opt/brain/brain.service /etc/systemd/system/brain.service")
    run(client, "systemctl daemon-reload")
    run(client, "systemctl enable --now brain.service")
    run(client, "sleep 1; systemctl --no-pager --full status brain.service | head -n 25")
    code, out, _ = run(client, "python3 /opt/brain/client.py health")
    if code != 0 or '"ok"' not in out.replace(" ", ""):
        # health json may have spaces
        if "ok" not in out:
            sys.stderr.write("health failed\n")
            sftp.close()
            client.close()
            sys.exit(2)

    # Tailscale: install if missing (auth still manual)
    run(client, "command -v tailscale >/dev/null || (curl -fsSL https://tailscale.com/install.sh | sh)")
    run(client, "command -v tailscale && tailscale status || echo TAILSCALE_NEED_UP")

    sftp.close()
    client.close()
    print("PRIMARY brain on VPS 127.0.0.1:18099. Next: local tunnel or Tailscale up; stop local dual-write.")


if __name__ == "__main__":
    main()
