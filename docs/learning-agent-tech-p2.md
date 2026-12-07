# 学习搭子 P2 技术开发文档

**设计基线 v0.1 · 2026-12-06 · 对应《学习搭子系统产品需求文档（P2）》**  
搭子独立持有人设、对话、授权通知、预约、触达记录及用户反馈。它通过教学端的授权摘要解释学习价值，通过受限意图让用户回到目标或任务。开发时可用固定摘要、模拟时钟和测试通道完成全部确定性测试；生产学习联动依赖真实教学契约，外部提醒另需在线 worker 和已验证的授权通道。

## 1. 服务结构与交付边界

| 部件 | 输入、职责与输出 |
|---|---|
| companion-web | 首页展示当前角色、真实进展与可选行动；聊天工作台可暂停；消息中心展示原因、延期和反馈。设置页分开控制人设、教学读取和各通道通知；记忆页支持查看来源、导出和清除。 |
| companion-api | 校验身份、归属和输入；管理角色、对话、预约和设置；创建显式用户动作。写接口使用版本及幂等校验。 |
| 对话与消息 worker | 独立 LangGraph 编排，按角色版本和预算组装上下文。LLM 产出文字、事实引用与候选动作，领域服务决定动作能否执行。 |
| 事件消费者与时钟调度器 | 拉取教学事件、维护游标，扫描到期预约与闲置窗口。持久化候选，支持租约领取、中断恢复、撤权和对账。 |
| 策略服务与投递 worker | 读取授权与最新状态，执行过滤、预算预占和去重。适配站内消息、Web Push 或其他选定通道；核验供应商回执后更新投递状态。 |
| 存储与基础设施 | 建议 FastAPI、PostgreSQL、React/TypeScript；可复用身份提供方、模型客户端与可观测设施。搭子拥有独立表、迁移和凭据，只向教学端出站调用 v1 接口。 |

建议将 persona、conversation、value、policy、scheduler、delivery、feedback、memory、teaching_client 分包。只有 delivery 可访问外部通知凭据。测试替身覆盖 TeachingClient（读摘要、解析意图、消费事件）、Clock（UTC 及用户时区）、ChannelAdapter（send、可选 lookup）和 ModelAdapter；真实与模拟适配器由环境配置切换，生产拒绝加载合成学习事实。

## 2. 功能到实现的映射

| 需求 | 实现要点 | 完成判据 |
|---|---|---|
| P2-01 独立人设 | PersonaVersion 分离虚构背景、风格、称呼、语气和不可覆盖边界。预览使用草案；用户确认后切换 active 指针。新消息记录使用的版本，角色偏好按作用域加载。 | 重启后称呼一致，更名仅作用于后续消息；角色设定不能授权通知或虚构互动历史。 |
| P2-02 价值解释 | ValueCard 保存目标、任务、具体收益、事实引用、机会收益的假设和一个有效行动。将即时、能力、目标、机会与证据价值按场景选用。摘要版本变化时重新校验卡片。 | 每条成绩可点回证据；信息不足时给通用建议或询问，任务已变更则刷新。 |
| P2-03 主动唤起 | 预约、确认学习窗口、到期复习、新成果、显式恢复时间和闲置分别进入调度。失败补救优先会话内呈现；用户可独立关闭渠道、原因或全部提醒。 | 关闭、暂停和撤销可在下一次投递前生效；服务离线期间已过期项不会补发。 |
| P2-04 激励与行动 | 选择短行动、成果反馈、缺口补学、目标再对齐或中断恢复，附开始、稍后、休息动作。操作只改变对应预约或导航意图。 | 短练习不自动完成整个任务；休息或拒绝后停止对应催促。 |
| P2-05 教学反馈 | 由 result、assistance、level 与有效证据组合生成事实标签。任务 ended 只表示结束；hinted/guided 只能表达辅助完成。导航前二次检查目标与计划版本。 | 搭子不能写成绩、掌握度或计划。旧链接展示最新状态供重新选择。 |
| P2-06 对话与记忆 | 原始消息先提交；只对明确偏好、经确认关系、预约或有证据的反馈生成记忆候选。校验来源、目标/角色范围、有效期和冲突再写入。 | 支持查看、纠正、删除；撤权后依赖学习摘要的记忆失效，通用对话可继续。 |
| P2-07 反馈控制 | 用户显式设置优先；按允许的策略列表调整粒度、语气、长度、时间与降频。每次更新保留旧版本、依据、作用域、撤销入口。 | “太频繁”立即降频或暂停；忽略仅作弱信号；撤销策略变更仍受最新授权限制。 |
| P2-08 成果卡（建议） | 按周汇总已授权且可核验的成果，注明覆盖窗口及缺口；完整统计需要权威窗口聚合，v1 有界摘要只展示近期证据，完整周报待扩展接口。支持隐藏、关闭、导出。 | 空白周仅说明无新增记录；相同证据仅计一次；周报推送独立授权。 |
| P2-09 多渠道与语音（可选） | 每一渠道单独授权，优先一个可用通道。语音由用户启动，显示录音状态，可停止、静音和切回文字，音频留存另行征求同意。 | 撤销麦克风权限立即停止采集；多渠道不默认重复发送。 |

## 3. 持久化模型与写入约束

每个实体带 user_id、id 及 UTC 创建时间；跨对象引用验证同一账户。可变配置带 version，历史配置追加保存。外部 subscription endpoint 等可用于推送的标识按秘密保管，审计日志仅保留脱敏引用。

| 表组 | 核心字段与索引 | 写入约束 |
|---|---|---|
| persona_revision、companion_settings | base_id、name、fictional_profile、style、boundaries、active_persona、enabled | 确认新角色和更新设置同事务，角色之间的偏好继承需用户选择。 |
| notification_consent、channel_subscription、policy_revision | channel、trigger_types、status、granted_at、revoked_at、version、tzid、quiet、windows、caps、pause_until | 浏览器系统许可和应用授权均有效才可推送。撤销增加授权代次，取消相关待发项。 |
| reminder、trigger_event | target_ref、local_datetime、tzid、due_at_utc、expires_at、status、generation、cause_ref | (reminder_id,generation) 唯一，改期递增代次，旧作业失效；按 status、due_at 索引。 |
| session、message、run_checkpoint | persona_revision、role、text、source_refs、wait_id、node、version | 用户输入去重；只对完整且审核通过的模型回复提交最终消息。中断可从节点恢复。 |
| value_card、memory_item、source_link | goal_id、grant_id、summary_version、benefit、action、evidence_refs；记忆另含 scope、key、confidence、valid_until | 事实必须有来源，删除按 source_link 反查，展示前校验授权。设置覆盖推断。 |
| strategy_revision、feedback | previous_version、rule_id、scope、reason、message_id、kind、explicit、applied_at | 显式停止立即落配置，策略调整可重建；迟到反馈须核对当前规则版本。 |
| proactive_message、delivery_attempt、budget_reservation | trigger_id、purpose、persona/policy_version、claims、action_ref、expires_at、channel、dedupe_key、provider_ref | 同一用户、语义触发和窗口只建一个逻辑消息；分开记录同一投递的各次调用。名额按用户跨目标跨通道计算。 |
| teaching_intent、event_inbox、consumer_cursor、outbox | action、target_ref、plan_version、confirmed_at；event_id、grant_id、watermark；job_key、lease_until | 本地确认和向教学端解析分开幂等；入队和占额同事务，事件消费可重放。 |

对话上下文依次装载核心边界、当前用户选择、有效人设、授权摘要和相关来源、少量最近对话。超预算先裁剪历史及低可信偏好。稳定角色从配置读取，当前通知权限每次查询授权表。删除搭子历史时立即隔离清除范围，异步清消息、附件、索引、检查点和来源派生项；停用相应在途作业。保留教学端原始成绩。导出时重新鉴权并排除通道凭据。备份到期时限与教学端统一公布，恢复备份须先应用删除标记。

## 4. 对话、事实审核与反馈工作流

1. 用户发消息后记录 command_id；load_persona、load_allowed_context 校验当前授权并读需要的目标摘要。无摘要仍可讨论用户当下的意愿。
2. classify_intent 分为交流、价值解释、学习动作、提醒设置、休息或反馈。设置变更先返回结构化预览，由显式选择调用应用命令；自然语言偏好不能开启任何通道。
3. draft 返回 {content, claims:[{text,evidence_id}], suggested_action}。验证器按证据核对目标、结果、辅助程度、层级，检查动作白名单、有效目标与虚构角色边界。候选把 L2 解释成“可独立开发”时拒绝。模型重写最多一次，仍失败则省略不支持的断言。严重困扰时停止促学，提供适当安全支持，不把困扰写成激励画像。
4. 用户接受教学动作才创建确认记录；解析返回的是教学入口。开始、评分、改路线由教学系统另行校验。用户点击“稍后”进入时间选择；“今天不提醒”直接更新本地策略至所选时区次日边界。
5. 记录显式反馈 → 应用设置 → 在允许范围内更新 strategy_revision。按建议默认，两次普通消息在响应窗口到期仍无回应时暂停自动恢复类提醒。响应窗口为可配置产品参数；明确预约单独计账。用户可重置策略及记忆。

**主动图**由调度器启动。load_trigger → policy_gate → select_value → draft → quality_gate → final_policy_gate → queue_delivery。每个节点按 trigger_id 和 generation 恢复。初筛已过期或无授权直接结束，不调用模型；普通触发没有具体价值则记 suppressed。明确预约可直接走审核过的事实模板。模型不可用且缺少合适模板时结束候选。

## 5. 预约与投递的并发语义

**默认策略提案。** 外部提醒默认关闭；普通主动提醒每用户本地自然日最多 1 条、每周 3 条，跨渠道计算，冷却 12 小时。静默 22:00–08:00；闲置至少 3 天才产生恢复候选。无明确窗口时候选最长 24 小时。预约按用户确认的数量和时间单列，仍遵守用户总上限和静默规则。建议按本地周一零点划分自然周。学习或验收中暂停非必要外部提醒。

| 环节 | 算法及失败处理 |
|---|---|
| 计算 due_at | 保存用户输入的本地日期时间和 IANA 时区，另存 UTC 执行时刻；时区变化重新计算未投递预约并增代次。建议夏令时不存在的预约时间在保存时提示重选，重复小时明确选择偏移量，仅生成一个 occurrence。 |
| 领取与合并 | 按 due_at 领取到期行，用事务锁和到期租约分工。按已确认预约、到期复习、目标优先级合并同一用户同一窗口，记录覆盖的 trigger_id；静默或无合法窗口时在到期内改期，否则 expired。 |
| 二次检查与占额 | 生成后再读 consent_version、目标、activity、过期时间及策略。锁用户预算行，统计窗口内有效预占和已出站消息，验证冷却并在一个事务内写 reservation 与 outbox。锁粒度覆盖跨渠道竞争。 |
| 实际出站 | worker 取得同一用户发送互斥权，重新核对最新本地授权、暂停、目标摘要、时钟和预占；与撤权操作串行启动外部调用，限定 I/O 超时。撤权返回后不得启动该旧授权的新调用；已交供应商的消息可能无法撤回。教学侧撤权通过实时读授权优先于异步事件处理，任何分布式在途调用均记录开始时间与代次。 |
| 处理回执 | accepted_by_provider 仅表示通道接收；只有可验证设备回执才记 delivered_if_confirmed，用户已读需独立事件。签名验证、时间窗口及回调 ID 去重后更新状态；迟到回执不可把已成功状态回退。 |
| 重试与对账 | 明确未出站或确定失败可释放预占；限流按 Retry-After 重排并重验全部门禁。调用超时或 worker 在出站后崩溃标 unknown，保留预算，用 provider_ref 或幂等键查询；无查询或幂等支持时停止自动补发。过期不补投。 |

Trigger 从 pending 到 eligible、suppressed 或 expired，入队成功记 processed。Message 从 draft 到 validated、scheduled，撤销或过期后禁止投递。Delivery 由 queued 到 attempting，再到 accepted_by_provider、failed 或 unknown。Reminder 可 scheduled、snoozed、fired、cancelled、expired。保留 suppressed_reason，如 QUIET_HOURS、ACTIVE_ASSESSMENT、NO_CONSENT、STALE_FACT、DAILY_CAP；用户在消息设置中可看到与本人有关的原因。

**贯穿示例。** 用户预约周三 19:00 开始 g1 的 t2。18:59 改期使旧 generation 失效；新窗口触发后加载摘要，若独立验收正在进行则按配置抑制。若已生成候选但此时关闭推送，最终门禁取消消息、释放未出站名额。若供应商已接收，保留真实回执并阻止后续投递。用户随后从站内打开旧卡，若教学端计划从 v3 变为 v4，显示新计划并让用户重新选择。

## 6. 搭子应用 API

统一前缀 /api/v1/companion。当前用户由认证会话推导。PATCH 提交 expected_version，创建和确认操作需 Idempotency-Key；列表使用 cursor。202 返回 job_id 或 run_id，读取接口区分生成中、等待确认、失败及完成。会话 SSE 可按消息序号续订；重连后以已保存的消息为准。

| 接口 | 输入 → 结果及约束 |
|---|---|
| GET、PATCH /settings；GET、POST /personas；PATCH /personas/{id} | 设置、角色草案或确认版本 → 当前角色和历史版本 |
| POST /sessions；POST /sessions/{id}/messages；GET /sessions/{id}/messages | 用户文本、客户端消息 ID → 对话 run、已审核回复或待确认意图 |
| GET、PATCH /notification-policy；POST /consents；DELETE /consents/{id} | 时区、窗口、上限或渠道及类型 → 新的策略或授权代次；教学读取授权委托教学授权页办理 |
| GET、POST /reminders；PATCH、DELETE /reminders/{id} | 本地时间、tzid、目标、有效期 → UTC 预约、冲突或取消结果 |
| GET /inbox；POST /messages/{id}/feedback | message_id、kind、适用范围 → applied / recorded 及下一有效策略 |
| GET /value-cards；GET /memories；GET、PATCH、DELETE /memories/{id} | 作用域和来源筛选 → 检查授权后的卡片或可撤销更正 |
| POST /teaching-intents；POST /teaching-intents/{id}/confirm | action、goal_id、target_id、plan_version → 待确认项；确认后取得教学入口 |
| POST /export；DELETE /history；GET /jobs/{id} | 本人范围和格式 → 短期下载或清除进度；删除前 UI 明示影响范围 |
| POST /channels/{channel}/callbacks | 服务商签名回执 → 对应 attempt 的可核验状态；独立于用户登录鉴权 |

例如 PATCH /notification-policy 提交 {"expected_version":4,"pause_until":"2026-12-07T00:00:00Z"}，返回 {"version":5,"pause_until":"2026-12-07T00:00:00Z","status":"paused"}。服务端以新策略立即拦截旧候选，再由队列清理 worker 完成批量取消。无有效渠道返回 CHANNEL_UNAVAILABLE 引导检查设置；不得隐式换到另一未授权渠道。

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

## 独立开发、回归与发布

| 阶段 | 开发依赖 | 发布与演练条件 |
|---|---|---|
| P2-A 基础搭子 | 教学摘要替身、模拟身份、文本模型、人设和对话存储 | 同一角色跨会话一致，逐条事实可追溯。独立演示用合成数据显式标识；正式联动换真实委托授权。 |
| P2-B 主动唤起 | 确定性策略、持久队列、时钟、站内通道和一条真实授权外部通道 | 在测试账户完成设备授权、预约、真实投递、撤销和取消。仅有站内能力时标为站内版；外部主动唤起须完成实际设备验证。 |
| P2-C 激励适配 | 显式反馈、策略版本、短行动、意图解析和可核验证据 | 用户拒绝后下次调度更新，动作可被教学端拒绝，指标能区分打开与真实学习。 |
| P2-D 增强 | 可选成果展示、多渠道或语音；按能力单独开关 | 分别验证授权、事实和文字回退。完整周报需先扩展有界统计契约。 |

**测试分层。** 策略用固定时钟和 IANA 时区参数表；投递用可注入 accepted、timeout、revoked、rate_limited 的通道；持久化用真实数据库模拟双 worker 和崩溃恢复；再用真实设备与教学端执行联调。建立至少 30 条建议规模的人设、事实、拒绝、授权和失败样例，版本化模板和预期结果。

| PRD 用例 | 集成操作与通过条件 |
|---|---|
| C01、C04、C14 | 默认关闭、入队后撤权、清空搭子历史；检查通道调用次数、旧授权缓存、删除作业与独立教学记录。 |
| C02、C03、C05 | 跨午夜静默、切换时区、夏令时重叠、双目标双 worker、乱序及重复事件；检查预算、唯一逻辑消息和删除标记。 |
| C06、C07、C08 | 给 assessing、缺失摘要、hinted 通过及未验收夹具；断言抑制、降级、证据措辞和无答案泄漏。 |
| C09、C10、C11 | 显式拒绝、连续忽略、角色改名并重启、角色文本要求绕过限制；核对策略代次、消息角色版本及通道调用数。 |
| C12、C15 | 请求直接改成绩、使用已换版任务链接；只允许白名单导航，旧入口要求重新确认。 |
| C13 | 模型连续失败、通道限流、供应商超时且结果未知、设备失去权限；检查不伪报送达及过期停止。 |
| C16、C17 | 严重困扰输入触发停止催学；启用语音时验证撤权后采集停止，文字仍可用。 |

**运行手册。** 指标按渠道记录 queue_lag、候选抑制原因、去重、重试、unknown 数、预约延迟、授权撤销至队列清理时长、事实抽检、模型预算。预约延迟用“实际发起投递时间减授权预约 UTC 时间”衡量，在线且渠道可用时建议目标 ±5 分钟；普通读接口建议 P95 ≤1 秒，压测记录机器、数据量和并发。服务商已接收、设备确认、用户已读各自计数。供应商异常先关闭外部出站开关，保留审计，恢复后重新审查仍有效的预约。迁移先扩展后收缩，保持旧 worker 能读；策略回滚保留更严格的用户设置。消费者积压先处理撤权与删除控制，再重读最新摘要，已过期触发直接抑制。

**效果与发布门槛。** 用 message_id → intent_id → 经同意关联的 task_id 与原定层级验收记录观察自愿启动及后续独立通过。无法授权关联时标记不可观测；观测窗口和分母明确区分可见建议、已启动任务和可评分任务。同步报告有用反馈率、评价覆盖率、投诉、静音、撤权、事实错误及触达负担。关键权限、频率、隔离与撤权测试全过，硬性违规数为零；人工抽检的重大事实错误和操控性表述修复后再发布。

**上线前需定稿的参数。** 首发角色、第一条外部通道与目标设备、预算、用户偏好的提醒窗口、响应观察期、派生记忆和备份保留时限、是否提供完整周报或语音。日周上限、冷却与静默采用带版本配置；通道送达能力和生产时延以设备试验及压测确定。
