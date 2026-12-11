# 永久大脑（最小可用）

记忆放 SQLite，服务放 VPS，Cursor / OpenClaw 只是手和脚。删软件不等于删脑子。

**换电脑 / 换 VPS 复刻：** 先看 [`RECREATE.md`](./RECREATE.md)（现网已装清单 + 按序安装步骤）。

## 本机先跑通

```powershell
python C:\benji\brain\seed.py
python C:\benji\brain\server.py
```

另开一个终端：

```powershell
python C:\benji\brain\client.py health
python C:\benji\brain\client.py context --task "Cursor 上下文不够"
python C:\benji\brain\client.py remember --kind decision --title "示例" --body "可复用的结论" --source "手工"
python C:\benji\brain\client.py route "改 admin_panel 接口"
```

## 接到 VPS（关电脑也不丢）

```powershell
$env:VPS_SSH_PASSWORD='你的密码'
python C:\benji\brain\deploy_vps.py
```

然后把 `openclaw-brain.md` 里的段落贴进 VPS 工作区 `AGENTS.md`。

本机 Cursor 访问 VPS 大脑（与现有 18080 隧道同类）：

```powershell
ssh -p 22456 -L 18099:127.0.0.1:18099 root@72.62.244.212
```

每日备份（VPS 已装 crontab 23:50 CST）：`/opt/brain/scripts/daily_backup.sh`  
→ `/var/lib/brain/backups/brain-YYYY-MM-DD.db`（留 14 天）。主库只在 VPS，各端写入都汇到这里。  
GitHub `cursorrules` 仍可由本机 `BenjiBrainSync` 23:50 先拉 VPS 主库再 push；VPS 直推需把 `/root/.ssh/brain_github_deploy.pub` 加为仓库 Deploy key。

## XERJ 检索侧车（可选）

增强召回、不换主库。细节见 [`xerj-sidecar.md`](./xerj-sidecar.md)。

```powershell
python C:\benji\brain\ensure_keepers.py
python C:\benji\brain\xerj_sidecar.py bringup --with-transcripts
python C:\benji\brain\client.py context --task "示例"
```

## Hindsight 记忆增强层（可选）

retain/recall 学习型记忆，不换主库。**跑在 VPS 72.62**（Ollama），本机只经隧道 `:8888`，禁止本机 Docker。细节见 [`hindsight-sidecar.md`](./hindsight-sidecar.md)。

```powershell
python C:\benji\brain\deploy_hindsight_vps.py   # 或 hindsight_sidecar.py up
python C:\benji\brain\hindsight_sidecar.py status
python C:\benji\brain\hindsight_sidecar.py sync --limit 200
python C:\benji\brain\ensure_keepers.py
# 可选：$env:BRAIN_HINDSIGHT_MIRROR='1'
```

## 不要做的

- 不要把 API Key、密码写进 remember
- 不要指望对话自动微调模型；进化靠记忆 + 技能 success 计数
- 不要把大脑绑在 Cursor AppData
- 不要用 XERJ / Hindsight / 本机 sqlite 当第二写入口；写只走 `client.py remember` / hooks / SessionCase → VPS `brain.db`
