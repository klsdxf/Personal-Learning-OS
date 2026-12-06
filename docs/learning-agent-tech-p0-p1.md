# 教学系统 P0–P1 技术开发文档

**设计基线 v0.1 · 2026-12-06 · 对应《教学系统产品需求文档（P0–P1）》**  
教学系统独立交付账户、目标、路线、教学、验收和复盘。第一条可运行链路以“用户确认路线，独立提交一个任务，中断后查看同一份验收报告”为验收终点。P0 完成连续学习闭环，P1 按能力开关增强证据质量和复习效果。附后的 v1 接口是供两个开发方对齐的设计提案。

## 1. 部署单元与责任

| 单元 | 责任和调用方向 |
|---|---|
| Web（React、TypeScript） | 首页恢复目标；画像页确认来源；路线页展示差异；工作台呈现当前任务和允许操作；报告页显示分项证据；档案及设置页支持更正、导出、删除。所有动作以服务端返回的 next_actions 启用，键盘可操作，移动端可续学。 |
| teaching-api（FastAPI、Pydantic） | 验证身份、输入、版本和幂等键，调用领域服务。读取当前状态或接受长任务后立即返回 run_id。与模型、存储和认证实现之间使用适配器。 |
| teaching-worker（LangGraph） | 按 run_id 领取待处理节点，恢复中断，调用模型并校验输出。计划、验收、投影等写入统一走领域服务。模型仅产生候选。 |
| PostgreSQL 与私有附件存储 | 分表保存教学事实、工作流检查点、可重建投影、异步任务与 Outbox；附件以归属明确的对象键引用。数据库迁移随教学版本交付。 |
| P1 扩展 | 索引 worker、隔离执行服务、复习调度器、指标投影器独立开关。停掉扩展后，P0 可继续使用已有记录。 |

建议目录按领域拆成 identity、goals、plans、learning、assessment、review、memory、integration；在每个领域内分隔 API、业务命令、持久化。graph 节点依赖这些命令，provider 实现集中在 adapters。开发环境以独立数据库、固定模型应答和合成课程启动 API、worker、Web；教学启动、健康检查及发布均无需搭子地址。

## 2. 数据库设计与事务边界

ID 由服务端生成，时间存 UTC。可变聚合携带整数 version；快照采用不可变 revision_id 加父版本。所有业务行含 user_id，跨表引用采用含 user_id 的复合外键；按 (user_id, goal_id, created_at, id) 索引分页。下表中的唯一性约束应由数据库实施，UI 限制无法防止并发写入。

| 表组 | 关键列、约束与更新方式 |
|---|---|
| user_settings、profile_revision、goal | profile 以 scope=global/goal 区分。逐字段保存 value、来源、确认状态；当前指针只指向已确认版本。goal 保存 objective、constraints、status、active_plan_id 和 version。 |
| plan_revision、stage、task_revision、task_edge | 每目标至多一个 active 版本；task_key 跨计划稳定，task_revision_id 固定本轮内容。计划持有目标、层级、rubric、时长、可选性、资源及依赖。生效事务锁 goal，核对 base_version，再替换指针及状态。 |
| lesson_revision、quality_report | 固定目标与知识点、教学材料、案例输入输出、依赖、来源、评审版本、理由、未验证项、测试引用。参考答案分表限制读取。失效案例可替换，历史会话仍指原版。 |
| run、checkpoint、session、message | thread_id 关联用户、目标、任务修订；run 保存 node、wait_id、version、lease_until。每目标至多一个进行中主任务；并发启动由唯一约束裁决，暂停任务保留恢复点，切换前显式暂停。 |
| rubric_revision、attempt、hint_event、evidence、result_revision | 尝试固定题目、规则、题目族、答案引用、提示及外援自述；同一 attempt 一次有效提交。评分修订保留原依据，申诉引用被申诉版本。 |
| mastery_projection、review、adjustment | 能力主键含用户、目标、概念及层级；每轮任务有一个逻辑复盘，修订追加。调整保存 base_plan、diff、受影响任务、授权、决策和反向变更。 |
| memory_item、source_link、suppression | 每作用域、kind、key 至多一条生效版本；source_link 可反查所有派生项。删除或更正设抑制标记，重建时检查。 |
| command_receipt、outbox、job | 对 (user_id, operation, idem_key) 唯一，记录请求摘要及结果引用；job 按到期时间、租约和重试状态建索引。外部模型调用期间不占数据库锁。 |

一次业务命令在短事务中检查归属和 expected_version、写事实、保存幂等回执、登记事件及下一步作业。若提交成功后 worker 崩溃，重放用 (run_id,wait_id,command_id) 找回结果，再推进检查点。流式文本是临时显示；校验完整响应、事务提交后才出现最终报告。删除及取消改变处理代次，迟到的模型结果在提交前被丢弃。

## 3. P0 的节点、输入与判定

| 需求 | 节点与业务处理 | 验收断言 |
|---|---|---|
| P0-01 画像与目标 | 生成草案，将自述、推断、未知、已有证据分栏。最小输入为目标、水平自述、初步标准。确认后写 profile_revision，新目标单独建作用域。 | 拒答可继续；草案不会覆盖原画像。 |
| P0-02 诊断 | 按目标查询同概念同层级的有效证据，优先复用；不足时生成 1–3 个前置诊断。跳过则将未知列为路线假设。 | 错答保留缺口，用户可重测或申诉。 |
| P0-03 路线 | 先建阶段及近期任务。检查所有任务关联目标、具备 rubric 和完成定义；拓扑检查依赖，显示改动和预计投入。确认事件才激活计划。 | 环依赖或缺标准拒绝发布；允许记录风险后跳过前置学习。 |
| P0-04 案例 | 设计 → 生成 → 独立审核。校验目标覆盖、难度、依赖、执行条件、输入输出、场景价值、时长和答案泄漏。规则、样例或客观测试记录各自覆盖面。 | 初次后最多修复两次；仍失败进入换题、重选或跳过。探索内容单独标未审核。 |
| P0-05 工作台 | teach 等待 ask / hint / reveal / switch_case / assess / pause / skip / end；临时问题留在会话，由用户选择是否提议纳入计划。验收前可跳过教学。 | 退出后恢复到原案例、消息位置和等待动作。 |
| P0-06 验收 | 出等价新题，冻结 rubric 与独立性要求，收集答案及证据，按下节计算。接受申诉，复试生成新 attempt。 | 同题揭晓答案后重开页面，仍保留 revealed。 |
| P0-07 复盘 | 包括跳过在内的任务收尾先落原始记录，再异步生成学生表现、教学质量、路线适配三段复盘。每项含证据、事实/推断标签、可选下一步。 | 未开始任务的示例或时长微调须有预授权且可撤销；目标、关键期限、必修、层级或依赖变化必须确认。拒绝保留原计划。 |
| P0-08 记忆 | 权威事务驱动提取、查来源、去重、失效和重建；保存投影水位。用户可更正和关闭类别。 | 记忆作业失败，已提交验收和恢复仍可读。 |
| P0-09 恢复 | 每一等待点签发 wait_id；resume 核对归属、计划修订、节点和版本，识别已消耗的等待点。提供按目标、时间、关键字查历史。 | 同一确认从两台设备提交仅生效一次，旧客户端取得最新状态。 |
| P0-10 账户隐私 | 登录、退出、会话撤销；模型凭据仅服务端持有。导出本人原始档案与有来源的记忆为 JSON/Markdown；目标和账户删除按作用域作业执行。 | 越权请求得不到对象信息，导出排除密钥、内部提示和他人资料。 |

**工作流分支。** load_context → profile_or_resume → diagnose → propose_plan → 等待确认。拒绝后可改草案或退出；接受后 select_task → generate_lesson → review_lesson → teach。收到 assess 可直接进入独立答题等待点；提交后进入 grading。失败可补学、换题或结束。结束或跳过后 commit_record → review_session → update_memory → propose_adjustment。重大调整在生效前再次中断；目标归档结束主图。复盘失败标 failed_retryable 并提供重试入口，原始提交仍可见。

**状态校验。** Goal 由 draft 经确认进入 active，可暂停和恢复、达标完成或主动结束并列出未达成项，归档停止调度。Plan 从 draft 到 pending_confirmation，只允许进入 active 或 rejected；旧 active 转 superseded。Task 从 pending 到 in_progress，可暂停、结束、跳过或取消；重开保留旧轮次。Attempt 依次为 created、awaiting_answer、submitted、grading、graded；无效尝试标 invalidated 并重算投影。Run 区分 running、waiting_user、paused、failed、completed、cancelled。恢复失败时基于最近有效检查点开启关联 run 并保留旧 run。

### 评分与能力投影

rubric_revision 固定 level、必达项、每项权重、评分锚点、阈值、允许证据类型与辅助上限；发布前验证权重合计为 1。模型输出每项的 score（0–100）、criterion_id、evidence_refs、missing 和 uncertainty。程序复查引用是否属于当前尝试，先判证据充分性，再判必达项和加权分。建议阈值为 80，由任务确认版本覆盖。无验收记 not_assessed；冲突、缺少关键证据或执行环境错误记 insufficient_evidence；可评分但未过门槛记 not_passed。

提示由澄清、方向、关键步骤、部分实现到完整答案递增，按是否含实质帮助记录。默认中性题意澄清无辅助，方向提示为 hinted，关键步骤与部分实现为 guided，完整答案为 revealed。同题族相同实题的泄漏记录随尝试继承；换用已校验不同题目的等价任务才重新判定独立性。L1 辨认、L2 自述原理、L3 独立应用、L4 陌生场景迁移分别验收，保存证据对应层级。辅助完成可达练习分数线，页面同时显示辅助类型；独立标准未满足不得更新 demonstrated。示例：漏掉必达分支即使总分 90 仍未通过；补看答案做对记辅助；新题独立通过才写 L3 demonstrated。P0 的本地运行截图标为自报，是否足以支持具体标准由 rubric 的证据策略决定。

### 上下文、删除与重算

构建器按节点选择规则、确认画像与目标、现行计划与 rubric、任务相关记忆、必要交互及证据。P0 以 SQL 的目标过滤、标签和时间排序召回；记录加载的 ID、版本、token 和裁剪原因。保留规则、当前问题和标准，先裁剪重复历史与低可信记忆。已确认画像优先于推断；冲突证据保留并请求确认。水位滞后时直读权威记录。

删除命令先在事务内封禁作用域并发控制事件，再由可重试作业清除附件、源记录、派生项、索引、检查点、导出文件与缓存。读取及新作业均查删除标记。目标删除仅波及其引用，跨目标共享来源需按归属逐项重算。备份恢复后先重放删除清单，再开放流量。清理记忆须保存用户选择，避免回放旧来源时重新生成。

## 4. 前后端 API 与异常处理

教学 Web 使用 /api/v1 前缀。所有写命令带 Idempotency-Key，可变对象带 expected_version。普通读取 200，创建 201，异步生成/删除 202 并返回状态资源。列表以 cursor 分页；流式进度 GET /runs/{id}/events 支持事件序号重连，失去流时以 GET /runs/{id} 取持久状态。

| 方法与路径（省略前缀） | 输入 → 持久结果 |
|---|---|
| POST /goals；GET、PATCH、DELETE /goals/{id} | 目标和约束 → 草案或新版本；删除返回作业 ID |
| POST /goals/{id}/profiles；POST /profiles/{id}/decision；POST /goals/{id}/diagnostics | 分作用域草案、确认或跳过 → 有效画像与诊断证据 |
| POST /goals/{id}/plans；POST /plans/{id}/decision | 输入 base_version、accept/reject、可选理由 → 计划版本和 diff |
| POST /tasks/{id}/runs；POST /runs/{id}/actions | 当前计划、wait_id、action、payload → run 状态、version、next_actions 或新 attempt_id |
| POST /attempts/{id}/submit；GET /attempts/{id}；POST /attempts/{id}/appeals | 答案引用、外援自述 → 评分中或分项结果；申诉返回复核单 |
| GET /tasks/{id}/reviews；POST /adjustments/{id}/decision | 查询复盘与版本差异；记录用户决策 |
| GET /goals/{id}/history；GET /memories；PATCH、DELETE /memories/{id} | 筛选、来源、更正原因 → 分页记录或修订版本 |
| POST /exports；GET /jobs/{id}；DELETE /account | 格式和范围 → 短期受权下载或清除进度 |

例如提交 {"wait_id":"w3","expected_version":5,"action":"assess","payload":{}}，创建尝试后返回 {"run_id":"r1","version":6,"state":"waiting_user","attempt_id":"a1","next_actions":["submit","hint","reveal","pause"]}。非法动作返回 422 INVALID_ACTION；版本过旧返回 409 及当前状态引用。模型超时保留输入和最后完成的节点，显示可取消或重试；停用目标时取消未提交候选。

## 5. P1 扩展的实施顺序和开关

| 需求与入口 | 实现和数据契约 | 降级及测试 |
|---|---|---|
| P1-05 executions | POST /executions 接收代码引用、语言、test_revision。队列派发到隔离执行端：临时目录、只读基础镜像、无凭据、默认无网，限制 CPU、内存、时间、输出；返回镜像摘要、测试版本、分类结果。公开可读提示与隐藏测试分离。 | 环境错误可重试；学习者代码错误保留反馈。超时强制回收，禁用时转成本地证据或证据不足。 |
| P1-02 documents | POST /documents 登记 Markdown、PDF、文本、代码或许可网页，异步解析 → 分块 → 记录文档版本、页码/章节、ACL → 索引；查询先按归属与版本过滤，再检索、可选重排，只引用返回的 chunk_id。 | 无证据显示不确定，来源冲突列版本。资料文本仅作数据；删除先封禁检索再清索引。 |
| P1-01 concepts | GET /goals/{id}/concepts、POST /concept-edges。概念按目标及领域去重，边标 required/recommended/related；新增 required 边前在目标锁内检查可达性。能力缺口关联可执行任务。 | 拒绝必须先修环；同名不同领域分别展示。修改关系保留原证据。 |
| P1-03 review-schedules | 每个概念及层级维护一个有效排程；规则间隔建议 1/3/7/14/30 天，成功推进一档、失败退一档，可改期或暂停。用 (schedule_id,due_revision) 去重 review.due。 | 仅延迟独立验证才写 retained；暂停/归档停止排程。冲突时展示两项优先级，由用户选择。 |
| P1-06 strategies | 以策略版本切换概念优先、案例优先、项目驱动、苏格拉底式或错题补救模板；写 selection_event，保留 task、rubric、尝试及进度。 | 可预览、拒绝或撤回；切换前后 rubric_id 必须一致。 |
| P1-04 analytics | GET /goals/{id}/analytics 按口径版本从事件重算。展示独立/辅助完成、复试、覆盖、保留率和估计时长，提供分子分母、样本量、证据下钻。 | 不同层级及评分版本分组；少样本时展示计数，跳过不计通过。 |

## 两个系统的集成契约 v1

教学端提供数据与动作解析接口，搭子端消费。开发阶段使用同一组固定样例；运行时双方只通过 HTTPS 通信，可使用同一 PostgreSQL 实例，但使用独立 schema、迁移和数据库角色。任何一方升级均不得要求另一方同步访问新表。

### 身份与数据授权

共享身份发行方的稳定用户标识 `sub`。教学侧维护按用户、目标、用途和授权代次记录的学习数据授权，是摘要读取的裁决方；搭子侧维护分渠道通知同意。用户在搭子设置中开启教学联动时跳转教学授权页，确认范围后返回。搭子后端保存可撤销的委托凭据，每次读取发送面向 teaching 的短时访问令牌。教学端同时校验签名、受众、期限、客户端、sub、当前授权及目标归属。客户端传入的 user_id 不参与身份判定。教学端提供用户会话下的授权页 /settings/integrations/companion，携带已登记回调和防伪 state；按授权码流程交换凭据，令牌分别申请 summary:read、intent:resolve 范围。撤销在教学端同步失效；搭子设置的断开操作先本地停用，再请求撤销并追踪结果。无教学授权仍可使用通用搭子对话。事件订阅使用仅限登记消费者的服务身份，服务端只投递其已授权范围内的普通事件；撤权和清除控制事件仍投递给曾接收相关数据的消费者。

### 摘要接口与示例夹具

`GET /integration/v1/goals/{goal_id}/summary` 返回当前已提交版本。以下 JSON 是双方测试共用的一条合成记录。ID 为不透明字符串，时间均为 RFC 3339 UTC，版本为单调递增整数，分钟为正整数。无下一任务时三个下一任务字段均为 null，从未学习时 last_learning_at 为 null，集合无值时返回空数组。

```json
{
  "goal_id": "g1", "goal_title": "独立编写条件路由",
  "goal_status": "active", "confirmed_constraints": ["每次约 20 分钟"],
  "next_task_id": "t2", "next_task_title": "处理两个分支", "estimated_minutes": 15,
  "mastery_summary": [{"concept_id":"c1","level":"L2","status":"demonstrated","evidence_id":"e1"}],
  "due_reviews": [],
  "recent_progress_evidence": [{"evidence_id":"e1","task_id":"t1","result":"passed","assistance":"independent","level":"L2","label":"解释节点状态"}],
  "last_learning_at":"2026-12-05T11:00:00Z", "updated_at":"2026-12-05T11:01:00Z",
  "summary_version":12, "plan_version":3, "activity":"idle"
}
```

goal_status 取 draft / active / paused / completed / archived；activity 取 idle / learning / assessing，活动由教学端活跃会话及有时限的心跳维护，无法确认时返回 unknown 并抑制非必要触达。due_reviews 元素为 {review_id, task_id, due_at}。多目标须按授权逐目标查询。confirmed_constraints 仅返回授权展示的约束。证据结果允许 passed / not_passed / insufficient_evidence / not_assessed，辅助等级 independent / hinted / guided / revealed，无作答时为 null。只返回展示所需的有界列表，禁止以列表长度计算全量历史统计。需要查看证据时携带 evidence_id 跳转教学端，由当前登录用户重新鉴权。发送涉及学习事实的消息前重新获取摘要；读取失败即抑制。P1 关闭时 due_reviews 为空。

### 事件流与消费确认

教学业务事务更新权威记录、递增版本并插入 Outbox。一种可独立部署的传输方案是持久订阅拉取：`GET /integration/v1/events?cursor={opaque}&limit=100`，响应 `{events:[],next_cursor}`。游标按消费者绑定，基于已提交的分发流水位生成；发布器不得按未提交事务的自增 ID 推进游标。P2 在本地事务中保存 inbox、消费游标和待处理任务；重拉同页依靠 UNIQUE(consumer_id,event_id) 去重。完成本地事务后调用 `POST /integration/v1/events/ack` 提交 {cursor}，服务端只向前确认，重复确认成功。落后超出保留期返回 410 RESYNC_REQUIRED；先停用旧缓存和待发项，重新核验全部本地授权及目标，拉取快照再从服务端对账起始水位重放，期间保持投递关闭。GET /integration/v1/events/watermark 使用同一消费者身份返回 {cursor}，首次订阅和重建均在读取快照之前取得水位，避免遗漏期间的更新。目标授权清单来自用户在教学授权页明确选择的目标，新增授权逐目标初始化。

```json
{"event_id":"ev12","event_type":"assessment.completed","schema_version":1,
 "user_id":"u1","goal_id":"g1","occurred_at":"2026-12-05T11:01:00Z",
 "aggregate_version":12,"payload_ref":"e1"}
```

| 事件 | 消费行为 |
|---|---|
| goal.confirmed、plan.confirmed | 刷新对应目标的价值卡与任务入口 |
| task.started、task.ended | 刷新活动状态；结束仅说明本轮收尾 |
| assessment.completed、review.committed | 重读证据与下一步，建立可审核候选 |
| review.due | 读取仍到期的复习，进入策略筛选 |
| goal.paused、goal.archived | 取消普通候选；仅暂停状态可保留显式恢复预约 |
| consent.revoked、data.deleted | 先封禁作用域，取消排队，同事务登记清理缓存、派生项和索引的作业，再确认消费；清理期间禁止读取 |

aggregate_version 对普通事件按 (user_id,goal_id) 的教学摘要版本比较；同版本可有多个事件，业务触发以 event_id 去重，相同事实以证据 ID 去重。用户级控制事件 goal_id=null，使用独立用户控制序列。控制事件携带额外 scope、grant_id；删除指定资料或证据时 payload_ref 标识被删除对象，按引用清除。普通事件也携带业务发生时有效的 grant_id（上例为业务信封，分发时附加）；分发前再次校验仍为同代授权。用户或目标删除留下最小删除标记，撤权针对具体授权代次；旧事件不能复活数据，新授权须重新建快照。payload_ref 是不透明引用，不允许作为任意 URL 抓取。

### 用户确认的教学动作

P2 本地创建意图，保存目标、动作、plan_version 和确认时间。确认后后端以委托身份调用 `POST /integration/v1/intents/resolve`，携带 Idempotency-Key；示例请求 `{"intent_id":"i1","action":"open_task","goal_id":"g1","target_id":"t2","plan_version":3}`，响应 `{"status":"ready","path":"/goals/g1/tasks/t2","plan_version":3}`。教学端从允许列表生成站内相对路径。open_task 指向任务，open_review 指向复习或复盘，request_plan_adjustment 指向路线调整页，resume_goal 指向恢复确认页。解析仅产生导航；进入页面后以用户会话重验权限及版本，通过教学端自己的命令提交改变。计划更新返回 409 STALE_PLAN 并展示最新入口，不自动替换目标执行。

### 错误、兼容与联调门槛

统一错误体 `{"code":"STALE_PLAN","retryable":false,"trace_id":"tr1"}`。401 刷新凭据一次；403 SCOPE_REVOKED 立即禁用对应授权派生数据；404 包含不存在或非本人资源；409 重新取状态供用户确认；410 处理已知删除或游标失效，按 code 区分；429/503 按 Retry-After 退避，过期工作直接终止。相同幂等键及请求体重放返回原结果，同键异体返回 409 IDEMPOTENCY_CONFLICT；重放前仍须检查当前身份与授权。

建议在首次联调前把本节字段固化为 OpenAPI 与事件 JSON Schema，并用同一组夹具跑提供方和消费方测试。v1 允许增加可选字段，消费者忽略未知字段，遇到未知枚举停止依赖该值的动作；破坏性变更新开 v2，与 v1 并行到旧消费者退役。联调至少覆盖上述正常样例、无下一任务、辅助通过、验收进行中、P1 关闭、重复与乱序、撤权后迟到、跨用户访问、旧计划跳转、游标过期和对方下线。

## 交付、回归与上线

| 里程碑 | 开发顺序与可验证的出口 |
|---|---|
| M0 契约 | 定稿状态转换、ID、rubric、权限和一门合成课程。同一夹具可断言独立通过、提示后完成和证据不足。 |
| M1 可运行闭环 | 先做账户、画像、确认计划与当前任务，再贯通答案提交、报告及重启恢复。用真实目标完成一次教学。 |
| M2 质量与连续学习 | 接入门禁、申诉、三层复盘、版本差异、记忆与删除。连续两个任务使用同一目标，第二轮能查第一轮的有效证据。 |
| M3 P0 发布 | 运行 T01–T10、T14，核心确定性断言全部通过，真实目标多轮试用并修复主要阻塞。教学侧仅需独立通过提供方契约测试。 |
| M4–M6 P1 发布 | 先接引用、沙箱与知识边，再接复习、策略和分析。逐模块启用并运行 T11–T13；远程执行须通过隔离评估。最后以真实身份链和稳定事件流复验 v1。 |

**测试设计。** Pytest 领域测试注入时钟、固定模型响应及失败响应；集成测试使用真实 PostgreSQL 与两个并发连接；端到端通过浏览器关闭、跨设备恢复和重新登录验证。样例集建议首批至少 30 项，保存输入、预期转移、人工知识标注和反例，模型、提示词或评分版本变化后重跑。

| PRD 用例 | 操作与检查点 |
|---|---|
| T01、T02、T06 | 拒答画像、拒绝新计划、并发确认、拒绝重大调整；检查 active 指针、历史版本和未验证字段。 |
| T03、T04、T05、T10 | 注入连续错误案例、同题看答案、未通过后跳过、无效评分引用；检查重试次数、辅助标签和能力投影。 |
| T07、T08 | 在提交成功而检查点未推进时终止 worker；重复提交并让记忆任务失败，检查单一有效结果和可恢复节点。 |
| T09、T14 | 两账户互换对象 ID、删目标后重建投影、撤权后请求摘要与旧证据；断言隔离、清理和最小字段。 |
| T11、T12、T13 | 资料含越权指令、沙箱超时或文件越界、隐藏测试版本更新、必须先修环、同复习重复提交；核对引用、隔离、版本与单条排程。 |

**运行与回滚。** 记录 trace_id、run_id、耗时、模型与提示版本、token、有限重试、队列最老任务年龄、投影落后量、恢复成功率和审核缺陷。日志避免记录答案正文与密钥。约定测试数据量、并发与机器配置后测普通查询 P95，建议目标 ≤1 秒（不含模型）。长作业提供进度、取消、token 预算与超时。迁移按先加字段、回填校验、切读、最后清理旧字段的顺序；应用回滚兼容上版 schema。升级前在副本演练恢复及删除清单回放；P1 故障按模块关开关，保留权威记录供重放。

**成效口径。** 每活跃学习者每周首次达到某任务原定层级的独立通过数按用户、目标、稳定任务和层级去重，复习单算。独立验收率以可评分独立尝试为分母；另报证据完整率、复习保留率、首次闭环率、案例缺陷和恢复率。按版本、样本量和观察窗口展示，允许下钻来源并纠正。

**上线前需定稿的参数。** 首发学科和注册方式、模型供应及预算、评分阈值和 P0 本地证据可信度、微调授权范围、备份与原始记录保留期限、P1 资料及沙箱供应方式。配置默认值随策略版本保存；既有尝试继续按冻结的 rubric 审计。
