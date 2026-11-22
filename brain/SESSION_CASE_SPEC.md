# SessionCase 场次解剖规范 v0.1

状态：已定决策草案（实现必须遵守；达不到完整度门禁不得标 `complete`）  
目标：任意 agent 的一场会话，经「采集 → 整理 → 入库 → 召回」后，留下**可审计、可复述、可跨会话串联**的严密档案。  
禁止：只存截断问答、只留一句「常识」、工具用过却未入清单、纠错无因果对。

---

## 0. 三层产物（缺一层即不合格）

| 层 | 名称 | 载体 | 能否删细节 |
|----|------|------|------------|
| L0 | RawCapture | transcript / hook 原始事件流 | 否（可归档压缩，不可丢事件 ID） |
| L1 | SessionCase | 结构化 JSON（本规范） | 否：未知必须显式 `unknown`，禁止省略必填块 |
| L2 | Distill | `decision` / `pitfall` / `common_sense` / 习惯抉择 | 可以压缩，但必须带 `derived_from[]` 指回 L1 |

关系：L2 只能从 L1 推导；L1 只能从 L0 举证。无证据的断言标 `confidence=claimed` 且不得升格为高 salience 抉择。

---

## 1. 元数据 Identity（必填）

```text
case_id            稳定 ID：{host}:{workspace_hash}:{session_id}
schema_version     本文件版本，如 "0.1"
status             drafting | needs_evidence | complete | sealed
created_at / closed_at   ISO-8601
timezone           如 Asia/Shanghai
host               机器名或 IP（如 ayang.hou / desktop-…）
runtime            local_cursor | ssh_remote | openclaw | other_agent
workspace          绝对路径或 remote URI
agent_identity     模型名、agent 产品名、版本（能采则采）
source_channel     cursor_hooks | transcript_file | mcp_client | manual
redaction_level    none | secrets_stripped | aggressive
completeness       见 §12 门禁分数 0–100
unknown_fields[]   所有填 unknown 的字段路径列表
```

规则：
- `session_id` 缺失 → `case_id` 用 transcript 文件名哈希；并记 `identity_weak=true`。
- Remote 与本机同逻辑任务必须能通过 §9 链接，不得当无关两案。

---

## 2. 时间模型 Timeline（必填）

事件有序表 `events[]`，每条：

```text
event_id           单调或 UUID
t                  时间戳（无则 sequence_only=true + seq 整数）
actor              user | agent | system | tool | human_operator
type               utterance | intent_update | tool_call | tool_result
                   | file_change | assertion | correction | handoff
                   | emphasis | outcome | note
ref[]              指向其它 event_id / tool_call_id / memory_id
payload_ref        指向 L0 偏移或 transcript 行号（可审计）
```

规则：
- 用户每一轮原话、agent 每一段可见回复、每一次工具调用与返回，至少各有一条 event。
- 禁止把多轮用户话合并成一句「用户想要…」而不保留原话引用。

---

## 3. 话语层 Discourse（对应「说了什么」）

`discourse.turns[]`：

```text
turn_index
user_utterance.raw_ref     → L0
user_utterance.text        清洗后原文（去 UI 壳，保留语义）
user_utterance.speech_acts[]   ask | command | constrain | correct
                               | confirm | reject | clarify | meta
agent_reply.raw_ref
agent_reply.summary        该轮对外结论（≠ 工具过程流水）
agent_reply.commitments[]  本轮承诺要做/不做的事
user_revisions[]           相对前轮的改口、追加约束、否定
```

严密性：
- `constrain` / `reject` 类发言必须进入 §10「反复强调」候选。
- 用户纠正 agent（「你没听懂」「不是双脑」）必须同时生成 §8 Correction 种子。

---

## 4. 诉求层 Intent（对应「要求做什么」）

允许一轮多目标，但必须拆成 `goals[]`：

```text
goal_id
statement              规范化目标句（仍保留 raw_ref）
priority               P0 | P1 | P2
acceptance_criteria[]  可判定条件（布尔/命令/观测）
out_of_scope[]         明确不要做的
dependencies[]         依赖其它 goal_id 或外部前提
status                 open | in_progress | done | failed | cancelled | deferred
evidence_of_status[]   指向 Outcome / ToolResult
```

规则：
- 无 `acceptance_criteria` 的 goal 不得标 `done`。
- 「方便连 VPS」这类动机进 `motivation`，与可验收 goal 分离。

---

## 5. 执行层 Plan & Action Graph（对应「怎么做」）

`plan.steps[]` 与 `action_graph`：

```text
step_id
goal_ids[]             服务哪些目标
intent                 本步意图（一句话）
method                 选用手段类别：read | search | recall_brain | edit
                       | exec_cli | mcp | browser | deploy | ask_user | other
expected_effect
actual_effect
status                 planned | running | ok | failed | skipped | superseded
superseded_by          step_id（若被替代）
parent_step / children[]   形成树或 DAG，禁止无父悬挂（根除外）
```

规则：
- 每个成功/失败的工具调用必须挂到某个 `step_id`。
- 「试了 A 不行改 B」必须：A=`failed`，B 新 step，`A.superseded_by=B`，并链到 §8。

---

## 6. 回答层 Answer（对应「怎么回答」）

与工具过程分离：

```text
final_answer.summary           终局对用户可见结论
final_answer.claims[]          原子断言
  claim_id
  text
  confidence                   observed | inferred | claimed
  evidence_refs[]              ToolResult / 文件 / health 输出
final_answer.open_questions[]  未决问题
final_answer.next_actions[]    明确交给用户或下一会话的动作
```

规则：
- `claimed` 且无 evidence 的断言不得单独蒸馏成 `decision`。
- 终局结论必须能映射回至少一个 `goal_id` 的 status。

---

## 7. 结果层 Outcome（对应「结果如何」）

```text
overall                    success | partial | failure | aborted | unknown
per_goal[]                 goal_id → status + evidence
artifacts[]                路径、URL、服务状态、commit、配置项（脱敏）
verification[]             验收动作：命令、期望、实际、pass/fail
side_effects[]             非目标但发生的变更（尤指现网）
rollback_needed            true/false/unknown
```

规则：
- 动现网（部署、systemd、nginx、数据库）必须有 `verification` 或显式 `verification_missing=true`（降低完整度）。
- `partial` 必须列出已完成与未完成子集。

---

## 8. 工具层 Tool Inventory（对应「用了哪些工具」）

**凡调用必登记。** 漏登直接门禁失败。

### 8.1 分类枚举（闭合集，新增只能改规范版本）

`shell_cli` | `mcp` | `editor_read` | `editor_write` | `search` | `browser`  
| `computer_use` | `subagent` | `brain_api` | `ssh_remote` | `other`

### 8.2 每条 `tool_calls[]`

```text
tool_call_id
seq / t
step_id
category               上表
name                   如 Shell / CallDynamicTool / Read
provider               cursor_builtin | mcp:<namespace> | system
cli_binary             若 category=shell_cli：python/ssh/git/…
command_summary        脱敏后摘要（禁止密钥、密码、token 全文）
mcp_namespace / mcp_tool
targets[]              路径、主机、URL 主机名（去 query 密钥）
args_digest            稳定哈希或脱敏关键参数
result_status          ok | error | timeout | denied | unknown
result_digest          退出码、关键 stdout/stderr 行、JSON 关键字段
bytes_or_lines         可选规模
retries                次数
related_correction_id  若属于纠错尝试
```

### 8.3 汇总 `tool_summary`

```text
by_category: { category: { count, ok, error } }
unique_mcp: [ "user-runpod.list-pods", ... ]
unique_cli: [ "ssh", "python", ... ]
unlisted_detected_in_transcript: bool   # 对账用
```

对账规则：
- L0 transcript 中所有 `tool_use` / MCP 调用集合 ⊆ `tool_calls` 名称集合。
- 多出来的 L0 调用必须补登或写入 `inventory_gap[]` 并扣完整度。

---

## 9. 错误与纠正 Error–Correction Graph（对应「做错了 / 怎么纠正」）

`errors[]` 与 `corrections[]` 成对，允许一对多。

### 9.1 Error

```text
error_id
symptom                可观察现象
root_cause_hypothesis  当时假设
root_cause_confirmed   true/false/unknown
severity_type             misunderstanding | wrong_plan | wrong_tool
                       | bad_assumption | env_gap | auth_gap
                       | incomplete_verify | process_skip | other
trigger_event_ids[]
impact                 对 goals / 现网的影响
```

### 9.2 Correction

```text
correction_id
fixes_error_ids[]
action_step_ids[]
user_driven            是否由用户纠正触发
resolved               true/false/partial
lesson                 可复述教训（候选 pitfall）
```

规则：
- 用户说「你没听懂」类 → 至少 1 个 Error(`misunderstanding`) + 后续 Correction。
- 同一 `failure_type` 在本 case 出现 ≥2 次 → 进入 §11 反复错误。
- 未 resolved 的 Error 必须出现在 `final_answer.open_questions` 或 `overall≠success`。

---

## 10. 跨会话协调 Coordination（对应「会话之间如何沟通」）

```text
inbound_refs[]
  ref_type             brain_memory | session_case | transcript | human_note
  id / title
  used_as              premise | constraint | prior_attempt | counterexample
outbound_effects[]
  wrote_memory_ids[]
  spawned_session_hints[]
parallel_contexts[]    同时存在的窗口：local / remote / telegram …
handoff                谁交给谁、交接了什么结论、缺什么证据
conflicts[]            与旧记忆冲突及如何裁决
```

规则：
- 调用了 `/v1/context` 或 `client.py context` → 必须把返回的高 salience 条目记入 `inbound_refs`。
- 本机与 Remote 讨论同一主题 → 两边 case 互写 `related_case_ids`（双向）。

---

## 11. 强调与反复 Emphasis & Recurrence

### 11.1 本场强调 `emphases[]`

```text
text / normalized_key
count_in_case
first_turn / last_turn
force                    soft | hard | absolute
```

归一化：同义合并（「只能一个大脑」「不要两个大脑」→ 同一 `normalized_key`）。

### 11.2 跨场反复 `recurring[]`（整理器查库后填写）

```text
normalized_key
prior_case_ids[] / prior_memory_ids[]
occurrence_total
kind_hint              constraint | failure | preference | open_loop
promotion              none | suggest_habit | must_habit | must_pitfall
```

升格规则（默认，可调）：
- 硬约束同类 ≥3 场 → `must_habit`（固定抉择）
- 同类失败 ≥2 场且未闭环 → `must_pitfall`
- 升格条目必须 `derived_from` 列出 case_id，禁止无来源喊「一直如此」。

---

## 12. 完整度门禁 Completeness Gate

整理结束必须跑检查表；`status=complete` 当且仅当全部 PASS（或显式 WAIVE 带理由）。

| ID | 检查项 | 失败效果 |
|----|--------|----------|
| G1 | Identity 必填齐全 | 不可 sealed |
| G2 | 每一用户轮次有 utterance 事件 | 扣分 + needs_evidence |
| G3 | 每一 goal 有 status 与证据或显式 unknown | 不可 overall=success |
| G4 | transcript 工具集合 ⊆ inventory | **硬失败** |
| G5 | 每个 failed step 有 error 或 superseded | 硬失败 |
| G6 | 每个 error 有 correction 或 open | 硬失败 |
| G7 | final claims 的 observed 均有 evidence | 硬失败 |
| G8 | 现网变更有 verification 或 verification_missing | 警告/扣分 |
| G9 | 敏感信息已脱敏 | 硬失败（拒写入共享脑） |
| G10 | L2 distill 均有 derived_from → L1 | 硬失败 |
| G11 | emphases 覆盖所有 hard constrain 发言 | 扣分 |
| G12 | unknown_fields 已列出 | 形式检查 |

`completeness` 计分：硬失败项任一触发 → `status=needs_evidence`，最高分 69；全 PASS → 100。

---

## 13. 蒸馏规则 Distill（L1→L2）

允许写入共享脑的 L2 类型与映射：

| 源 | 目标 kind | 条件 |
|----|-----------|------|
| 已确认约束 / 升格习惯 | `decision` | promotion≥must_habit 或用户明示 |
| 已确认失败教训 | `pitfall` | resolved 或反复失败 |
| 可复述操作事实 | `common_sense` | observed 证据 |
| 整案 | `episode` | body=SessionCase JSON 或等价结构化文本 |
| 路由成功经验 | `skill` + success | route 命中且 overall 非 failure |

禁止：
- 把工具流水全文当 decision。
- 把密钥、密码、完整 token、私钥写入任何层。
- 无 derived_from 的「总结」。

每条 L2：

```text
title
body                 可执行可复述短句（中文）
salience             按门禁与反复次数
source               session_case:{case_id}
tags                 distill, session_case, …
derived_from[]       case_id + 字段路径 / error_id / goal_id
```

---

## 14. 采集责任矩阵（谁保证有数据）

| 数据 | 首选采集 | 回退 |
|------|----------|------|
| 用户原话/回复 | hooks prompt/response | transcript |
| 工具调用 | preTool + transcript tool_use | 仅 transcript |
| 工具结果 | 工具返回钩子 / transcript | 标记 result unknown |
| 大脑召回 | brain_api 客户端包装 | 解析 Shell 命令行 |
| 跨会话 | case 索引 + memory id | 人工补 |
| 现网验证 | 显式 verification 步骤 | verification_missing |

任一 agent（Cursor / OpenClaw / 其它）接入时：要么实现同等采集，要么声明 `capture_level=partial` 并接受完整度上限。

---

## 15. 生命周期状态机

```text
opened → capturing → organizing → needs_evidence ⇄ organizing
                              ↘ complete → sealed
任意态 → aborted（用户取消；仍须留 partial case）
```

- `sealed`：只读，修正只能追加 `amendments[]`，不改原事件。
- 每日脑同步推送的是 sealed/complete 优先；drafting 可推但标脏。

---

## 16. 与「单脑 / 任意 agent」的关系

- 任何 agent 只提交 L0/L1 到**唯一** `BRAIN_URL`；不得本地另建主库。
- GitHub `cursorrules` 仅备份已 sealed 的 db 快照，不参与实时整理。
- 整理器本身也是工具：调用须出现在下一场的 tool inventory（自指可省略一次）。

---

## 17. 最小合法示例（结构示意，非放宽字段）

一场「Remote 没拉大脑」讨论，完整度要能回答：
1. 用户原话多轮如何从「全局规则」收敛到「打开即用 / 单脑 / 整理要严密」；
2. goals：解释现象 / 定架构 /（未）落地；
3. 工具：brain client、读 mdc、查 hooks 日志、SSH 尝试等清单完整；
4. 错误：曾建议 VPS 再装空库 → misunderstanding/wrong_plan → 用户纠正 → correction；
5. 强调：大脑只能有一个；打开就能用；要整理会话与执行；
6. 跨会话：链到既有 decision「大脑只认一份库」「打开即用靠常开单脑」；
7. 未闭环：主库未迁、整理器未实现 → overall=partial，open_questions 列出。

达不到以上可追溯性，不得对该场写「已理解并落定」类 decision。

---

## 18. 实现顺序（规范约束，非进度承诺）

1. L0 对齐：hooks 为每次 tool 记 `tool_call_id` 入 session state。  
2. 整理器：transcript + session state → SessionCase JSON，跑 §12。  
3. 入库：episode=L1；通过门禁再写 L2。  
4. 跨案：recurring 扫描与升格。  
5. 任意 agent：同一 JSON schema 校验器。

未完成前：人工整理也必须按本字段填写；禁止退回「只存最后一句回复」。
