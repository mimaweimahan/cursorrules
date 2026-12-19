# 大脑栈复刻手册（换电脑 / 换 VPS）

本文是**现网已装清单 + 按序安装步骤**。照做应能复刻到与 2026-12-11 同等能力。  
权威写入口永远只有一份：`VPS /var/lib/brain/brain.db`，接口 `127.0.0.1:18099`（本机经隧道）。

仓库灾备：[mimaweimahan/cursorrules](https://github.com/mimaweimahan/cursorrules)（`brain/` 源码；`brain.db` 可能因 Push Protection 过期，以 VPS 库为准）。

---

## 0. 架构一览（装了什么、在哪）

```
                    ┌─────────────────────────────────────────┐
                    │  VPS ayang.hou  72.62.244.212:22456       │
                    │  Tailscale 100.114.57.70                  │
                    │                                           │
                    │  brain.service → /opt/brain/server.py     │
                    │    库: /var/lib/brain/brain.db             │
                    │    听: 127.0.0.1:18099 (+ TS serve)       │
                    │                                           │
                    │  Docker: hindsight (host 网)              │
                    │    API 8888 / UI 9999                     │
                    │    LLM → Ollama 127.0.0.1:11434           │
                    │         model qwen2.5:1.5b                │
                    │    env: /etc/hindsight.env                │
                    │    up:  /opt/brain/hindsight_up.sh        │
                    │                                           │
                    │  旁路（非脑写入口）: new-api :3002         │
                    └──────────────────▲────────────────────────┘
                                       │ SSH 本地转发
                    ┌──────────────────┴────────────────────────┐
                    │  本机 Windows（会关机）                     │
                    │  BenjiBrainTunnel → keep_tunnel.py         │
                    │    18099→脑  8888→Hindsight  9999→UI      │
                    │  BenjiXerjKeep → xerj :9200（本机索引）    │
                    │  BenjiHindsightKeep → 探活+SSH 重启容器    │
                    │  BenjiBrain = Disabled（禁止本机起主库）   │
                    │  BenjiBrainSync 23:50 → cursorrules push   │
                    └───────────────────────────────────────────┘
```

| 组件 | 机器 | 作用 | 是否权威写 |
|------|------|------|------------|
| `brain.service` + `brain.db` | VPS | 永久记忆 FTS/向量 | **是（唯一）** |
| Hindsight Docker | VPS | retain/recall 增强 | 否（侧车） |
| Ollama `qwen2.5:1.5b` | VPS | 给 Hindsight 抽事实 | 否 |
| Docker CE | VPS | 跑 Hindsight | — |
| `new-api` :3002 | VPS | BYOK/网关（旁路） | 否 |
| SSH 隧道 | 本机 | 把 VPS 回环接到本机 | — |
| XERJ :9200 | 本机 | BM25 语料扩召回 | 否 |
| Cursor hooks / rules | 本机 | 会话读写脑 | 客户端 |

---

## 1. 现网清单（盘点用）

### 1.1 VPS（hostname `ayang.hou`）

| 项 | 现网值 |
|----|--------|
| OS | CentOS Stream 9 |
| SSH | `72.62.244.212` 端口 `22456`，用户 `root` |
| Tailscale | `100.114.57.70`；`tailscale serve` TCP 18099→本机回环 |
| 脑代码 | `/opt/brain/`（`server.py` `client.py` `session_case.py` …） |
| 主库 | `/var/lib/brain/brain.db` |
| 备份 | crontab `50 23 * * * /opt/brain/scripts/daily_backup.sh` → `/var/lib/brain/backups/` |
| systemd | `brain.service` **active+enabled** |
| Docker | installed，**active+enabled** |
| 容器 | `hindsight`，镜像 `images.hindsight.ai/hindsight:latest`，`--network host`，`--restart unless-stopped` |
| Hindsight 配置 | `/etc/hindsight.env`（勿提交）；启动 `/opt/brain/hindsight_up.sh`；防火墙辅助 `/opt/brain/hindsight_firewall.sh` |
| systemd 单元 | `hindsight.service`（oneshot，enabled；日常靠 docker restart） |
| Ollama | **active+enabled**，只听 `127.0.0.1:11434`，模型 `qwen2.5:1.5b` |
| 端口 | `127.0.0.1:18099` 脑；`0.0.0.0:8888/9999` Hindsight（用 iptables 丢非 lo）；`*:3002` new-api |

验收：

```bash
systemctl is-active brain docker ollama
curl -s http://127.0.0.1:18099/health
curl -s http://127.0.0.1:8888/health
docker ps --filter name=hindsight
ollama list
```

### 1.2 本机 Windows

| 项 | 现网值 |
|----|--------|
| 源码 | `C:\benji\brain\` |
| 灾备仓 clone | `C:\benji\cursorrules\` → `git@github.com:mimaweimahan/cursorrules.git` |
| 隧道凭据 | `C:\benji\brain\data\vps_tunnel.env`（`VPS_HOST` `VPS_PORT` `VPS_USER` `VPS_SSH_PASSWORD`；**勿提交**） |
| SSH 代理 | QuickQ SOCKS `127.0.0.1:10020`（`tunnel_to_primary._socks_sock`） |
| SSH 钥（可选） | `~/.ssh/id_ed25519` |
| Python | 系统 Python（计划任务里常见 `C:\Program Files\python\python.exe`） |
| XERJ 二进制 | `%LOCALAPPDATA%\Programs\xerj\xerj.exe`（预编译） |
| XERJ 语料/索引 | `data\xerj_corpus\` / `data\xerj_data\` |
| 侧车 env | `data\xerj_sidecar.env`、`data\hindsight_sidecar.env`（URL 指向本机隧道口） |

计划任务：

| 任务名 | 状态目标 | 命令 |
|--------|----------|------|
| `BenjiBrain` | **Disabled** | 禁止本机 `keep.py`/server 抢主库 |
| `BenjiBrainTunnel` | Running | `keep_tunnel.py` → 转发 18099/8888/9999 |
| `BenjiXerjKeep` | Running | `keep_xerj.py` → 保活 `:9200` |
| `BenjiHindsightKeep` | Running | `keep_hindsight.py` → 探活隧道；挂了 SSH 重启 VPS 容器 |
| `BenjiBrainSync` | Ready | 每天 23:50 `sync_cursorrules.py push` |

本机验收：

```powershell
python C:\benji\brain\client.py health
python C:\benji\brain\hindsight_sidecar.py status
python C:\benji\brain\xerj_sidecar.py status
python C:\benji\brain\ensure_keepers.py
python C:\benji\brain\client.py context --task "复刻验收"
# 应同时看到主脑记忆 +「XERJ 扩召回」+「Hindsight 扩召回」
```

---

## 2. 换一台新 VPS（主脑 + Hindsight）

前提：能 SSH；建议先装 Tailscale；**不要**在公网裸奔无鉴权的 18099。

### 2.1 拉代码到新机（或从旧机 scp）

```bash
# 在有密钥的管理机上：
git clone git@github.com:mimaweimahan/cursorrules.git
# 或从旧 VPS: scp -r /opt/brain ...
```

### 2.2 部署主脑

本机（有 `vps_tunnel.env` 或 `VPS_SSH_PASSWORD`）：

```powershell
python C:\benji\brain\deploy_vps.py
```

手工等价要点：

1. 代码落到 `/opt/brain`
2. 数据目录 `/var/lib/brain`，权限仅 root
3. 安装 `brain.service`（只绑 `127.0.0.1:18099`）
4. **迁库**：把旧 `/var/lib/brain/brain.db` 拷过去（唯一真源）；空库会失忆
5. `systemctl enable --now brain`
6. crontab 日备：`/opt/brain/scripts/daily_backup.sh`
7. Tailscale：`tailscale serve --bg tcp:18099 tcp://127.0.0.1:18099`（其它已入网设备可打 `100.x:18099`）

### 2.3 部署 Hindsight（禁止在 Windows 本机 Docker）

```powershell
python C:\benji\brain\deploy_hindsight_vps.py
# 或
python C:\benji\brain\hindsight_sidecar.py up
```

脚本会做：

1. 装 Docker CE（若无）
2. 确认 Ollama + `ollama pull qwen2.5:1.5b`
3. 写 `/etc/hindsight.env`：
   - `HINDSIGHT_API_LLM_PROVIDER=ollama`
   - `HINDSIGHT_API_LLM_BASE_URL=http://127.0.0.1:11434/v1`
   - `HINDSIGHT_API_LLM_MODEL=qwen2.5:1.5b`
   - `HINDSIGHT_API_WORKER_ID=hindsight`
4. `/opt/brain/hindsight_up.sh`：`docker run --network host --restart unless-stopped …`
5. `/opt/brain/hindsight_firewall.sh`：iptables 丢弃非 lo 的 8888/9999
6. `systemctl enable hindsight.service`

**注意：** Ollama 只听 `127.0.0.1`，容器必须 `--network host`，不能指望 `172.17.0.1`。

冒烟：

```bash
curl -s http://127.0.0.1:8888/health
curl -s -X POST http://127.0.0.1:8888/v1/default/banks/benji-brain/memories \
  -H 'Content-Type: application/json' \
  -d '{"items":[{"content":"recreate smoke"}],"async":false}'
```

### 2.4 换 VPS 后必改本机

1. 改 `data\vps_tunnel.env` 的 `VPS_HOST` / `VPS_PORT` / 密码或钥  
2. 重启 `BenjiBrainTunnel`  
3. `client.py health` 的 `db` 路径必须仍是 `/var/lib/brain/...`  
4. 若 Tailscale IP 变了，更新规则/文档里的 `100.x`

---

## 3. 换一台新 Windows 电脑（只当客户端）

### 3.1 基础

1. 装 Python 3（计划任务用绝对路径）  
2. 装 Git；能 `git clone git@github.com:mimaweimahan/cursorrules.git`  
3. 装 Cursor；能连 GitHub  
4. 装 QuickQ（或等价 SOCKS），保证 `127.0.0.1:10020` 可代理 SSH（现网隧道硬依赖）  
5. （可选）Tailscale；本机若 DERP/userspace 不稳，**仍以隧道为准**，不要起第二份 `server.py`

### 3.2 拉源码与 hooks

```powershell
# 源码工作区
git clone git@github.com:mimaweimahan/cursorrules.git C:\benji\cursorrules
# 运行副本（与现网一致路径）
Copy-Item -Recurse C:\benji\cursorrules\brain C:\benji\brain

# 脑同步：规则 / hooks / skills
python C:\benji\brain\sync_cursorrules.py pull
```

把 `cursor/user-rules`、`hooks` 按 pull 结果装到 `%USERPROFILE%\.cursor\`。  
工作区规则：`C:\benji\.cursor\rules\brain-first.mdc`（唯一写入口说明）。

### 3.3 隧道凭据（勿提交）

新建 `C:\benji\brain\data\vps_tunnel.env`：

```env
VPS_HOST=72.62.244.212
VPS_PORT=22456
VPS_USER=root
VPS_SSH_PASSWORD=...
```

或配置 `~/.ssh/id_ed25519` 免密（隧道脚本优先钥）。

### 3.4 一键看门狗

```powershell
# 禁止本机主脑
schtasks /Change /TN BenjiBrain /DISABLE 2>$null

python C:\benji\brain\ensure_keepers.py
# 注册并拉起: BenjiBrainTunnel / BenjiXerjKeep / BenjiHindsightKeep
```

隧道默认转发：`18099`（脑）、`8888`（Hindsight API）、`9999`（UI）。

### 3.5 XERJ（本机侧车）

```powershell
# TLS 旧系统先:
# [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
irm https://xerj.org/get.ps1 | iex

python C:\benji\brain\xerj_sidecar.py bringup --with-transcripts
# 写出 data\xerj_sidecar.env → BRAIN_XERJ_URL=http://127.0.0.1:9200
```

### 3.6 Hindsight 客户端（不装 Docker）

隧道通后：

```powershell
python C:\benji\brain\hindsight_sidecar.py status
python C:\benji\brain\hindsight_sidecar.py sync --limit 20
# 自动写出 data\hindsight_sidecar.env（含 BRAIN_HINDSIGHT_MIRROR=1）与增量游标 data\hindsight_sync_state.json
```

`BRAIN_HINDSIGHT_MIRROR=1` 默认开启：`client.py remember` 写入主脑后异步镜像高价值记忆到 Hindsight（跳过原始 `episode` 流水）；`BenjiXerjKeep` 与 `BenjiHindsightKeep` 看门狗每 30 分钟自动增量同步侧车索引。

### 3.7 每日 GitHub 备份任务

```powershell
python C:\benji\brain\sync_cursorrules.py ensure-task
# 或依赖脚本内注册的 BenjiBrainSync 23:50
```

**推送策略：**

- 日常代码：`python sync_cursorrules.py push --code-only`（避开脏 `brain.db` 触发 Push Protection）  
- 全量含库：先洗密钥再 push；失败见坑「cursorrules推送被brain.db密钥拦截」

---

## 4. 关键路径速查

| 路径 | 说明 |
|------|------|
| VPS `/opt/brain` | 运行代码 |
| VPS `/var/lib/brain/brain.db` | **唯一主库** |
| VPS `/etc/hindsight.env` | Hindsight LLM 配置 |
| VPS `/opt/brain/hindsight_up.sh` | 拉起容器 |
| 本机 `C:\benji\brain\` | 客户端脚本 |
| 本机 `data\vps_tunnel.env` | SSH 凭据 |
| 本机 `data\*_sidecar.env` | 侧车 URL |
| 本机 `C:\benji\cursorrules\` | Git 灾备仓 |

脚本入口：

| 脚本 | 用途 |
|------|------|
| `deploy_vps.py` | 装/更新 VPS 主脑 |
| `deploy_hindsight_vps.py` | 装 Docker+Hindsight+Ollama 接线 |
| `tunnel_to_primary.py` / `keep_tunnel.py` | 本机多端口隧道 |
| `ensure_keepers.py` | 注册全部看门狗 |
| `xerj_sidecar.py` | 本机 XERJ |
| `hindsight_sidecar.py` | 本机调 VPS Hindsight |
| `sync_cursorrules.py` | pull/push 灾备 |
| `client.py` | health / context / remember |

---

### 记忆去重（2026-12-19 起）

`server.py` 写入时自动去重：常识/事实/决策/偏好/坑/技能同类型同标题直接覆盖旧条；来源为 `session:` / `session_case:` / `distill:` 的会话蒸馏只合并正文完全相同的。历史重复清理（先备份，默认只统计）：

```bash
cd /opt/brain && BRAIN_DB=/var/lib/brain/brain.db python3 server.py dedupe          # 预演
cd /opt/brain && BRAIN_DB=/var/lib/brain/brain.db python3 server.py dedupe --apply  # 执行
curl -s -X POST http://127.0.0.1:18099/v1/reindex -d '{}'                            # 重建向量
```

### 自我进化四闭环（2026-12-19 起）

1. **按需精准召回（`postToolUse` 钩子）**：每轮首次调用工具时，自动取当轮用户提问执行 `client.build_full_context`（主脑 2800 字预算 + 防注入声明 + XERJ 扩召回 + Hindsight 语义扩召回），注入 `additional_context`，并记录本轮召回的 `memory_ids` 与 `skills`。
2. **结果验真与优胜劣汰（`POST /v1/feedback` + 每日衰减）**：
   - 被动召回未验真涨幅封顶 `3.2`；只有下一轮用户未纠错（顺畅推进）才记 `helpful`（`+0.35` 直至 `5.0`，并给命中的 `skill` 累加 `success_count`）。
   - 若下一轮命中用户纠错词，上一轮召回记忆记 `harmful`（`-0.65`）；`harmful_count >= helpful_count + 2` 或 `salience < 0.4` 的条目自动从 `context_pack` 屏蔽。
   - 每日懒触发 `maybe_decay`：超过 21 天未召回且无 `helpful` 背书的旧记忆温和降权 `-0.12`（保底 `1.0`）。
3. **Ollama 结论级真蒸馏（`POST /v1/distill`）**：`session_case.py` 在回合结束时不再截取前 500 字充当假常识，而是请求 VPS 本机 `Ollama (qwen2.5:1.5b)` 判别闲聊（`worth=false` 跳过），提炼出带具体结论标题的 `pitfall / decision / common_sense`（`source="evo_case"` 支持同题覆盖进化）。
4. **侧车常新与跨记忆反思**：`remember` 与 `evo_case` 默认异步镜像 Hindsight（`async=true`）；`keep_xerj.py` / `keep_hindsight.py` 每 30 分钟增量同步；支持 `python hindsight_sidecar.py reflect "主题" [--promote]` 跨记忆归纳。状态巡检：`python client.py evo-stats`。

## 5. 硬约束（复刻时不要踩）

1. **禁止**本机 `server.py` / 启用 `BenjiBrain` 当第二主库  
2. **禁止**本机 Docker 跑 Hindsight（关机即挂；已定决策：只上 72）  
3. **禁止**把密钥、密码、完整私钥写进 `remember` / 提交 `*.env` / 提交脏 `brain.db`  
4. Hindsight / XERJ **默认不自动写入**主脑；写只走 `client.py remember` / hooks / SessionCase  
5. 换机口令：「脑同步」→ 先 `pull` 再按本文起隧道与 keepers  

---

## 6. 最小验收清单（换机后打勾）

- [ ] `curl/client health` → `ok`，`db` 含 `/var/lib/brain`  
- [ ] `hindsight_sidecar status` → `healthy: true`  
- [ ] `xerj_sidecar status` → `:9200` 有节点  
- [ ] `context --task "复刻"` 三段都有：主脑 / XERJ / Hindsight  
- [ ] `schtasks`：`BenjiBrain` Disabled；Tunnel/Xerj/Hindsight Running  
- [ ] VPS：`brain` `docker` `ollama` active；`docker ps` 有 `hindsight`  
- [ ] 一次 `remember` + 再 `context` 能召回  
