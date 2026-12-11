# -*- coding: utf-8 -*-
"""Deploy Hindsight on VPS 72.62 (Docker). Local PC only tunnels — no local Docker.

Listens on VPS 127.0.0.1:8888 (API) and :9999 (UI).
LLM: local Ollama qwen2.5:1.5b (no external key required).
"""
from __future__ import print_function

import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import tunnel_to_primary as tun  # noqa: E402

CONTAINER = "hindsight"
IMAGE = os.environ.get("BRAIN_HINDSIGHT_IMAGE", "images.hindsight.ai/hindsight:latest")
MODEL = os.environ.get("BRAIN_HINDSIGHT_MODEL", "qwen2.5:1.5b")
def run(client, cmd, timeout=600):
    print("$", cmd[:200])
    _, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    if out.strip():
        print(out[:4000])
    if err.strip() and code != 0:
        print("STDERR:", err[:2000])
    return code, out, err


def ensure_docker(client):
    code, out, _ = run(client, "command -v docker && docker --version")
    if code == 0 and "Docker" in out:
        return True
    print("installing docker...")
    script = """#!/bin/bash
set -e
if ! command -v docker >/dev/null 2>&1; then
  dnf -y install dnf-plugins-core || true
  dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo || true
  dnf -y install docker-ce docker-ce-cli containerd.io docker-compose-plugin || \
    (curl -fsSL https://get.docker.com | sh)
  systemctl enable --now docker
fi
docker --version
"""
    sftp = client.open_sftp()
    with sftp.file("/tmp/install_docker_hindsight.sh", "w") as handle:
        handle.write(script)
    sftp.chmod("/tmp/install_docker_hindsight.sh", 0o755)
    sftp.close()
    code, _, _ = run(client, "bash /tmp/install_docker_hindsight.sh", timeout=900)
    return code == 0


def write_env_and_unit(client):
    # host network: Ollama listens 127.0.0.1 only. Public 8888/9999 blocked by
    # /opt/brain/hindsight_firewall.sh; PC reaches via SSH tunnel.
    env = """# Hindsight on VPS — do not commit
HINDSIGHT_API_LLM_PROVIDER=ollama
HINDSIGHT_API_LLM_BASE_URL=http://127.0.0.1:11434/v1
HINDSIGHT_API_LLM_MODEL={model}
HINDSIGHT_API_WORKER_ID=hindsight
""".format(
        model=MODEL
    )
    sftp = client.open_sftp()
    with sftp.file("/etc/hindsight.env", "w") as handle:
        handle.write(env)
    sftp.chmod("/etc/hindsight.env", 0o600)
    helper = r"""#!/bin/bash
set -euo pipefail
set -a
source /etc/hindsight.env
set +a
docker rm -f hindsight 2>/dev/null || true
docker pull {image}
docker run -d --name hindsight --restart unless-stopped \
  --network host \
  -e HINDSIGHT_API_LLM_PROVIDER="$HINDSIGHT_API_LLM_PROVIDER" \
  -e HINDSIGHT_API_LLM_BASE_URL="$HINDSIGHT_API_LLM_BASE_URL" \
  -e HINDSIGHT_API_LLM_MODEL="$HINDSIGHT_API_LLM_MODEL" \
  -e HINDSIGHT_API_WORKER_ID="$HINDSIGHT_API_WORKER_ID" \
  -v hindsight-data:/home/hindsight/.pg0 \
  {image}
bash /opt/brain/hindsight_firewall.sh 2>/dev/null || true
sleep 2
docker ps --filter name=hindsight --format '{{.Names}} {{.Status}} {{.Ports}}'
""".format(
        image=IMAGE
    )
    fw = """#!/bin/bash
set -e
if command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active firewalld >/dev/null 2>&1; then
  firewall-cmd --permanent --remove-port=8888/tcp 2>/dev/null || true
  firewall-cmd --permanent --remove-port=9999/tcp 2>/dev/null || true
  firewall-cmd --reload || true
elif command -v iptables >/dev/null 2>&1; then
  iptables -C INPUT -p tcp --dport 8888 ! -i lo -j DROP 2>/dev/null || iptables -I INPUT -p tcp --dport 8888 ! -i lo -j DROP
  iptables -C INPUT -p tcp --dport 9999 ! -i lo -j DROP 2>/dev/null || iptables -I INPUT -p tcp --dport 9999 ! -i lo -j DROP
fi
"""
    with sftp.file("/opt/brain/hindsight_firewall.sh", "w") as handle:
        handle.write(fw)
    sftp.chmod("/opt/brain/hindsight_firewall.sh", 0o755)
    with sftp.file("/opt/brain/hindsight_up.sh", "w") as handle:
        handle.write(helper)
    sftp.chmod("/opt/brain/hindsight_up.sh", 0o755)
    unit = """[Unit]
Description=Hindsight agent memory (enhancement for Benji brain)
After=network-online.target docker.service ollama.service
Wants=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/opt/brain/hindsight_up.sh
ExecStop=/usr/bin/docker stop hindsight
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
"""
    with sftp.file("/etc/systemd/system/hindsight.service", "w") as handle:
        handle.write(unit)
    sftp.close()


def main():
    client = tun._connect_client()
    try:
        run(client, "mkdir -p /opt/brain /var/lib/hindsight")
        if not ensure_docker(client):
            print("FAIL: docker install")
            return 1
        # ensure ollama model present
        run(
            client,
            "systemctl is-active ollama; ollama list | head -5; "
            "ollama list | grep -q qwen2.5:1.5b || ollama pull qwen2.5:1.5b",
            timeout=900,
        )
        write_env_and_unit(client)
        run(client, "systemctl daemon-reload")
        run(client, "systemctl enable hindsight.service")
        code, _, _ = run(client, "bash /opt/brain/hindsight_up.sh", timeout=900)
        if code != 0:
            print("FAIL: hindsight_up")
            return 1
        # wait health on loopback
        ok = False
        for i in range(45):
            time.sleep(4)
            c2, out, _ = run(
                client,
                "curl -s -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:8888/health "
                "|| curl -s -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:8888/version "
                "|| echo 000",
            )
            print("health try", i, out.strip())
            if "200" in out:
                ok = True
                break
        run(
            client,
            "ss -lntp | grep -E ':8888|:9999' || true; docker logs hindsight 2>&1 | tail -n 40",
        )
        if not ok:
            print("WARN: container up but health not 200 yet — check docker logs")
            return 2
        print("OK: Hindsight on VPS 127.0.0.1:8888 (tunnel from PC)")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
