# Hindsight 记忆增强层（不替换主脑）

```
写路径:  Cursor/hooks → client.py remember / SessionCase → VPS brain.db (:18099)
读增强:  可选 BRAIN_HINDSIGHT_URL → Hindsight retain/recall → 合并到 context
学记忆:  可选 BRAIN_HINDSIGHT_MIRROR=1 → remember 成功后镜像 retain（默认关）
```

**关系一句话：** Hindsight 做「可学的长期记忆」增强；唯一权威写仍是 VPS `/var/lib/brain/brain.db`。

和 XERJ 分工：XERJ = 大批量语料 BM25 检索；Hindsight = retain/recall/reflect 学习型记忆。

源码：https://github.com/hindsightai/hindsight（MIT）

换机完整清单见 [`RECREATE.md`](./RECREATE.md)。

## 部署位置（强制 VPS，禁止本机 Docker）

Hindsight **跑在 72.62**（与主脑同机）。本机 Windows 会关机，**不要**在本机起 Docker。

| 组件 | 位置 |
|------|------|
| 容器 `hindsight` | VPS Docker，`--network host`，`--restart unless-stopped` |
| API / UI | VPS `127.0.0.1:8888` / `:9999`（iptables 丢弃非 lo 入站） |
| LLM | 同机 Ollama `qwen2.5:1.5b`（`/etc/hindsight.env`） |
| 本机访问 | `BenjiBrainTunnel` 转发 `8888`（+可选 `9999`）→ `http://127.0.0.1:8888` |
| 看门狗 | `BenjiHindsightKeep`：经隧道探活；挂了则 **SSH 重启 VPS 容器**，不碰本机 Docker |

```powershell
python C:\benji\brain\deploy_hindsight_vps.py   # 或 hindsight_sidecar.py up
python C:\benji\brain\hindsight_sidecar.py status
python C:\benji\brain\ensure_keepers.py
```

systemd：`hindsight.service` → `/opt/brain/hindsight_up.sh`  
环境：`/etc/hindsight.env`（勿提交）

## 同步主脑短结论 → Hindsight

```powershell
python C:\benji\brain\hindsight_sidecar.py sync --limit 200
python C:\benji\brain\hindsight_sidecar.py recall "隧道 brain"
```

## 开 / 关增强

| 状态 | 做法 |
|------|------|
| **关（默认）** | 不设 `BRAIN_HINDSIGHT_URL`，或 `BRAIN_HINDSIGHT=0` |
| **开扩召回** | `BRAIN_HINDSIGHT_URL=http://127.0.0.1:8888`（`up` 已写 env，client 自动读） |
| **开镜像 retain** | 另设 `BRAIN_HINDSIGHT_MIRROR=1`（remember 后侧车 retain；**仍不替代**主库写） |

## 禁止

- 不要在本机 `docker run` Hindsight
- 不要把 Hindsight 当第二套永久记忆写入口替代 `remember`
- 不要起本机 `brain/server.py` 抢 18099
- 密钥不要写进 remember / 不要提交 `*.env`
