# -*- coding: utf-8 -*-
"""把本机端口转到 VPS 回环（paramiko 本地转发）。

默认转发：
  18099 → 主脑 brain
  8888  → Hindsight API
  9999  → Hindsight UI（可用 BRAIN_TUNNEL_HINDSIGHT_UI=0 关掉）

用法：先停本机 brain/keep，再：
  python C:\\benji\\brain\\tunnel_to_primary.py

凭据读 data\\vps_tunnel.env。勿在本机起第二份 brain/server。
"""
from __future__ import print_function

import os
import select
import socket
import sys
import threading
import time

import paramiko

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(ROOT, "data", "vps_tunnel.env")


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


load_env_file()

VPS_HOST = os.environ.get("VPS_HOST", "72.62.244.212")
VPS_PORT = int(os.environ.get("VPS_PORT", "22456"))
VPS_USER = os.environ.get("VPS_USER", "root")
LOCAL_PORT = int(os.environ.get("BRAIN_LOCAL_PORT", "18099"))
REMOTE_HOST = "127.0.0.1"
REMOTE_PORT = 18099

# Extra forwards: local:remote pairs. Default adds Hindsight API (:8888).
# Override with BRAIN_TUNNEL_FORWARDS=18099:18099,8888:8888,9999:9999
def _parse_forwards():
    raw = os.environ.get("BRAIN_TUNNEL_FORWARDS", "").strip()
    if raw:
        pairs = []
        for part in raw.split(","):
            part = part.strip()
            if not part or ":" not in part:
                continue
            left, right = part.split(":", 1)
            pairs.append((int(left), int(right)))
        if pairs:
            return pairs
    # brain + hindsight API (+ UI optional)
    base = [(LOCAL_PORT, REMOTE_PORT), (8888, 8888)]
    if os.environ.get("BRAIN_TUNNEL_HINDSIGHT_UI", "1").strip() not in ("0", "false", "no"):
        base.append((9999, 9999))
    # de-dupe by local port
    seen = set()
    out = []
    for loc, rem in base:
        if loc in seen:
            continue
        seen.add(loc)
        out.append((loc, rem))
    return out


FORWARDS = _parse_forwards()


def forward(chan, sock):
    while True:
        r, _, _ = select.select([sock, chan], [], [], 60)
        if sock in r:
            data = sock.recv(65536)
            if not data:
                break
            chan.sendall(data)
        if chan in r:
            data = chan.recv(65536)
            if not data:
                break
            sock.sendall(data)
    try:
        chan.close()
    except Exception:
        pass
    try:
        sock.close()
    except Exception:
        pass


def accept(client, local_sock, remote_port):
    while True:
        try:
            sock, addr = local_sock.accept()
        except Exception:
            break
        try:
            transport = client.get_transport()
            chan = transport.open_channel(
                "direct-tcpip",
                (REMOTE_HOST, remote_port),
                addr,
            )
        except Exception as exc:
            sys.stderr.write("open channel failed (remote %s): %s\n" % (remote_port, exc))
            sock.close()
            continue
        t = threading.Thread(target=forward, args=(chan, sock))
        t.daemon = True
        t.start()


def _socks_sock():
    """本机连 VPS 必须经 QuickQ SOCKS5 127.0.0.1:10020。"""
    import socks

    sock = socks.socksocket()
    sock.set_proxy(socks.SOCKS5, "127.0.0.1", 10020)
    sock.settimeout(45)
    sock.connect((VPS_HOST, VPS_PORT))
    return sock


def _connect_client():
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    sock = _socks_sock()
    key_path = os.path.expanduser("~/.ssh/id_ed25519")
    kwargs = dict(
        hostname=VPS_HOST,
        port=VPS_PORT,
        username=VPS_USER,
        sock=sock,
        timeout=45,
        allow_agent=False,
        look_for_keys=False,
    )
    if os.path.isfile(key_path):
        try:
            kwargs["pkey"] = paramiko.Ed25519Key.from_private_key_file(key_path)
            client.connect(**kwargs)
            return client
        except Exception as exc:
            sys.stderr.write("key auth failed, try password: %s\n" % exc)
            sock = _socks_sock()
            kwargs["sock"] = sock
            kwargs.pop("pkey", None)
    password = os.environ.get("VPS_SSH_PASSWORD")
    if not password:
        sys.stderr.write("请先设置 VPS_SSH_PASSWORD（或配好 ~/.ssh/id_ed25519）\n")
        sys.exit(1)
    kwargs["password"] = password
    client.connect(**kwargs)
    return client


def main():
    client = _connect_client()
    socks_list = []
    for local_port, remote_port in FORWARDS:
        local_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        local_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        local_sock.bind(("127.0.0.1", local_port))
        local_sock.listen(64)
        socks_list.append((local_sock, remote_port))
        print(
            "tunnel 127.0.0.1:%s -> %s:%s (VPS %s:%s)"
            % (local_port, REMOTE_HOST, remote_port, VPS_HOST, VPS_PORT),
            flush=True,
        )
        t = threading.Thread(target=accept, args=(client, local_sock, remote_port))
        t.daemon = True
        t.start()
    try:
        while True:
            # keep process alive; accept threads do the work
            if not client.get_transport() or not client.get_transport().is_active():
                sys.stderr.write("ssh transport died\n")
                break
            time.sleep(5)
    finally:
        client.close()
        for local_sock, _ in socks_list:
            try:
                local_sock.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
