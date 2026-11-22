# XERJ 检索侧车（不替换主脑）

```
写路径:  Cursor/hooks → client.py remember / SessionCase → VPS brain.db (:18099)
读增强:  可选 BRAIN_XERJ_URL → 本机 XERJ 索引副本 → 合并到 context 展示
```

**关系一句话：** XERJ 只做本机检索增强层；唯一权威记忆仍是 VPS `/var/lib/brain/brain.db`，写只走 `client.py remember` / hooks / SessionCase。

## 开源 / 专有边界

- **可用（开源引擎 Apache-2.0）：** `xerj-server`、BM25 / 向量 / hybrid、`autoindex`、MCP `xerj mcp`、Elasticsearch 兼容 `_search`。
- **不要绑产品：** 发布二进制里的 **XERJ Query-1**（`/_facts`、`xerj-infer`）是专有的；源码构建的节点没有该能力。本对接只用 `_search` / `autoindex`。

源码仓库：https://github.com/xerj-org/xerj  
从源码构建：`cd engine && cargo build --release -p xerj-server`  
运行：`./target/release/xerj --data-dir ./data --insecure`（默认 `127.0.0.1:9200`）

## 本机安装（优先预编译，不必有 Rust）

PowerShell（Win10 旧版若 TLS 失败，先执行 `[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12`）：

```powershell
irm https://xerj.org/get.ps1 | iex
# 二进制通常在 %LOCALAPPDATA%\Programs\xerj
```

本机若无 Rust/cargo，可装预编译二进制；从源码构建需 [rustup](https://rustup.rs/)。

## 一键闭环（推荐）

```powershell
python C:\benji\brain\xerj_sidecar.py bringup --with-transcripts
# 成功后：
$env:BRAIN_XERJ_URL='http://127.0.0.1:9200'
python C:\benji\brain\client.py context --task "你的任务"
```

`bringup` = 导出语料 → 若 :9200 未起则 `xerj --port 9200 --detach` → `autoindex` → smoke search。

## 导出语料 → 启动 → 建索引（分步）

```powershell
# 1) 从大脑 API 或本地只读 sqlite 导出（不写主库）
python C:\benji\brain\xerj_sidecar.py export
# 可选 transcript：
python C:\benji\brain\xerj_sidecar.py export --with-transcripts

# 语料目录（勿与 xerj data-dir 重叠）
#   C:\benji\brain\data\xerj_corpus\
# 索引数据目录
#   C:\benji\brain\data\xerj_data\

# 2) 启动节点（--port 9200：本机 :8080 常被占用，默认 native REST 会撞车）
xerj --insecure --data-dir C:\benji\brain\data\xerj_data --port 9200 --detach

# 3) 建索引（prefix=brain → 索引名 brain-*）
xerj autoindex --prefix brain --url http://127.0.0.1:9200 C:\benji\brain\data\xerj_corpus

# 4) 自检
python C:\benji\brain\xerj_sidecar.py status
python C:\benji\brain\xerj_sidecar.py search "隧道 brain"
```

打印完整命令：`python C:\benji\brain\xerj_sidecar.py index-cmds`

## 开 / 关扩召回

| 状态 | 做法 |
|------|------|
| **关（默认，与从前完全一致）** | 不设 `BRAIN_XERJ_URL`，或 `set BRAIN_XERJ=0` |
| **开** | `set BRAIN_XERJ_URL=http://127.0.0.1:9200` 后跑 `client.py context` |
| **单次** | `python client.py context --task "…" --xerj-url http://127.0.0.1:9200` |

开时：先走原 brain `/v1/context`，再向 XERJ 查，合并去重后展示。长尾命中只提示可 `remember`，**默认不自动写入主库**（即使设 `BRAIN_XERJ_AUTO_REMEMBER=1` 也只提示，不自动 POST）。

## 环境变量

| 变量 | 含义 |
|------|------|
| `BRAIN_URL` | 主脑 API（默认 `http://127.0.0.1:18099` 隧道） |
| `BRAIN_XERJ_URL` | 侧车；空=关闭 |
| `BRAIN_XERJ` | `0`/`false`/`off` 强制关 |
| `BRAIN_XERJ_PREFIX` | 索引前缀，默认 `brain` |
| `BRAIN_XERJ_CORPUS` | 导出语料目录 |
| `BRAIN_XERJ_DATA` | xerj `--data-dir`（必须在 corpus 外） |
| `BRAIN_SQLITE_RO` | API 无 `/v1/export` 时的只读本地副本 |

## 查询接口形状（对接用）

```http
POST http://127.0.0.1:9200/brain-*/_search
Content-Type: application/json

{"query":{"multi_match":{"query":"…","fields":["title","body","text"]}},"size":8}
```

MCP（可选）：节点已启动后，`xerj mcp` + `XERJ_URL=http://127.0.0.1:9200`。

## `/v1/export` 说明

`server.py` 已增加只读分页导出；**VPS 现网已同步**（`GET /v1/export` → 200）。导出用小分页（默认 40）+ 重试，避免 SSH 隧道被大 JSON 掐断。若仍失败，sidecar 才回退本机 `data/brain.db` 只读副本。部分导出若明显少于已有语料，会拒绝覆盖。不要因此启动本机 `keep.py`/`server.py` 当第二主脑。

## 常驻

XERJ 节点用 `--detach` 后独立于终端；重启本机后需再跑一次 `bringup` 或：

```powershell
xerj --insecure --data-dir C:\benji\brain\data\xerj_data --port 9200 --detach
```

主脑隧道仍靠计划任务 `BenjiBrainTunnel`。
