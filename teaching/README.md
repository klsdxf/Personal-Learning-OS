# 教学系统 P0–P1

在工作区根目录运行以下命令。首发课程面向想独立实现条件路由的学习者，包含单阈值和区间判断两项任务。可选择 L1 辨认、L2 原理自述、L3 独立应用或 L4 场景迁移。L2 使用可核对的结构化原因句，格式外的回答标为证据不足。L4 要求从新的业务数量中推导用于判断的值。每次验收产生新的读数、冻结的评分标准和可追溯的分项证据。开发模式使用确定性课程提供器，无需模型密钥。

新建路线使用各层级的第 2 版评分规则。三个必达分项都要与标准答案一致，错项无法靠加权总分抵消。旧尝试保留原评分规则和申诉依据。工作台的「案例审核记录」显示练习题的检查结果、重新生成的原因和未验证项。

## 启动

使用 Docker Compose 同时启动 PostgreSQL 16、API、React 工作台和 LangGraph worker。在 PowerShell 会话中设置数据库密码，建议使用随机的字母数字串以便放入连接 URL。

```powershell
$env:POSTGRES_PASSWORD = [guid]::NewGuid().ToString("N")
docker compose -f compose.teaching.yaml up --build -d
```

再次启动已有数据卷时使用原密码。工作台位于 [localhost:8000](http://localhost:8000)，健康检查在 `/health`。在账户操作中选择「创建账户」，创建一个目标，确认画像与路线，然后开始任务。学习中可暂停、提问或进入独立验收。重新登录查看原报告，结束本轮后到「档案」查看复盘。导出和复盘需要 worker 在线。

本地开发可使用 Python 3.12、Node 22 和 SQLite。创建虚拟环境后，在仓库根目录执行以下命令。

```powershell
python -m pip install -r teaching/requirements.txt
npm.cmd ci --prefix web
npm.cmd run build --prefix web
python -m uvicorn teaching.api:app --host 127.0.0.1 --port 8000
```

在另一终端运行 `python -m teaching.worker`。SQLite 文件默认为 `.local/teaching.db`。API 与 worker 应使用同一个 `LEARNING_DB` 或 `DATABASE_URL`。使用 PostgreSQL 时为教学服务配置独立数据库或 schema。应用启动时事务性应用迁移。开发前端可运行 `npm.cmd run dev --prefix web`。

## 验收与证据

| 功能 | 入口和行为 |
| --- | --- |
| 画像、诊断和计划 | 可留空自述、跳过诊断、拒绝计划或接受前置风险。确认后才激活路线。调整生成新修订并可撤回。 |
| 教学与评分 | 等待点持有 run 版本及 wait_id。重复提交复用同一回执。报告记录三个分项、输入、答案、辅助等级与 rubric 修订。独立通过才计入掌握。 |
| 复盘、档案和隐私 | 先提交事实，再异步生成三段复盘、记忆及建议。可登记申诉、查询来源、更正或删除记忆。删除目标后立即封禁读取和执行，worker 清理分表，保留最小删除标记。 |
| P1 资料和概念 | 支持 PDF、Markdown、文本、代码和有授权的网页摘录。按目标检索并引用 chunk、页码和版本。必须先修关系拒绝成环。 |
| P1 复习、策略和分析 | 独立通过创建排程，间隔为 1、3、7、14、30 天。至少隔天开始的独立复验才能写保留结果。可预览五种策略、保留当前策略或撤回上次切换。每次决策记录模板版本，已有任务和验收进度可继续使用。统计按层级和规则修订分组。 |
| P1 隔离执行 | 专用 worker 运行固定测试版本的 Python 条件路由练习，返回分类和镜像摘要。API 与普通复盘 worker 无需访问 Docker。 |

所有时间以 UTC 保存。业务写请求携带 `Idempotency-Key`，目标内操作提交目标版本，run 操作提交 run 版本及等待点。过期命令返回 409。客户端应刷新状态后重新确认。档案导出通过 `POST /api/v1/exports` 创建作业，再读取 `GET /api/v1/jobs/{job_id}`。结果需持有原用户会话，十分钟后失效。

## 扩展开关

`TEACHING_FEATURES` 为逗号分隔的模块名称。默认启用 `documents,concepts,reviews,strategies,analytics`。设置为空字符串运行纯 P0。已有报告可继续读取。

启用 `executions` 时，在受信任的隔离执行主机上准备包含 Python 的 Linux 镜像、可访问同一数据库的教学代码和 Docker CLI。配置 `EXECUTION_IMAGE` 为本机已有镜像的完整 `仓库@sha256:摘要`，将相同的 `DATABASE_URL` 和包含 `executions` 的开关传给 API 与执行 worker，再运行 `python -m teaching.execution`。容器逐用例创建，无网、无卷挂载，以非特权 UID 运行，根文件系统只读，限制 CPU、内存、进程数、临时文件、输出和时间。工作台使用 `routing-2`。队列在提交时冻结用例及修订，环境错误重试沿用同一快照。升级前的 `routing-1` 排队记录按原有三个用例执行。操作系统或 Docker 环境故障记为可重试环境错误。

## 教学侧集成 v1

配置登记回调 `COMPANION_CALLBACK` 和三个独立的服务端密钥 `TEACHING_TOKEN_SECRET`、`COMPANION_CLIENT_SECRET`、`COMPANION_EVENT_SECRET`，每项至少 32 字节。部署到 HTTPS 后设置 `COOKIE_SECURE=1`。搭子客户端先跳转到教学端 `/settings/integrations/companion`，传入 client_id、redirect_uri、state 与 scope。学习者选择目标，在「设置」确认授权。回调消费方负责校验原始 state。

客户端以 client secret 作 Bearer 凭据，向 `POST /integration/v1/token` 提交 authorization_code 或 refresh_token。授权码一次有效，刷新时轮换刷新令牌，访问令牌有效期五分钟。学习摘要使用 summary:read，导航解析使用 intent:resolve。撤权立即阻止旧令牌读取。事件消费者使用单独的 event secret，先读 watermark，再拉取 events 并提交 ack。教学服务独立启动。

## 学习记忆

在「设置」中可分别关闭学生表现（事实）和路线适配（推断）的生成与使用。新目标默认使用两类，升级前的目标沿用学生表现类别。档案保留已有记录及来源；清除一条记忆会抑制该目标下同概念、同层级、同类别的重建。备份恢复时回放隐私清单也会恢复类别开关及逐项抑制选择。

## 运行指标

在教学服务环境中运行 `python -m teaching.operations`，可查看队列中各类作业的数量和最老作业年龄、尚未完成的复盘及记忆投影作业数，以及案例候选的生成数和拒绝数。首次闭环按学习者去重，分母为开始过教学轮次的人数，分子为已有常规任务验收结果并完成该轮复盘的人数。快照覆盖当前保留的数据；早期没有审核次数的案例不计入候选数。

API 返回 `X-Trace-Id`，错误体使用同一标识。Docker 教学 API 的结构化请求日志包含操作名、获权访问的 run 编号、HTTP 状态、耗时和时间，不记录请求正文或查询串。使用 `docker compose -f compose.teaching.yaml logs --since 24h --no-color api | python -m teaching.operations --recovery-log` 可统计最近一天已通过归属检查的检查点恢复请求和成功率。按 trace_id 去重并排除幂等重放。零请求时成功率为 null。内置确定性课程的模型用量为零，run 上下文保存供应方式、题面修订和用量。

## 回归

恢复备份前，在权威库运行 `python -m teaching.recovery export privacy-ledger.json`，将最新清单保存在备份之外的受保护位置。清单包含目标、账户、资料和记忆删除标记、记忆抑制选择和撤销的授权代次。复制数据库到离线恢复实例后，将 `DATABASE_URL` 或 `LEARNING_DB` 指向该实例，再执行 `python -m teaching.recovery replay privacy-ledger.json`。回放在一个事务内清除相关记录及旧导出，可重复执行。确认完成后再启动 API 和 worker。回退事件流水位时应更换教学签名密钥，让消费者使用新水位重新获取已授权快照。可用 `python -m unittest teaching.test_recovery -v` 重跑副本恢复演练。

```powershell
python -m pip install httpx
python -m unittest teaching.test_course_cases teaching.test_workflow -v
```

指定 `TEACHING_TEST_DATABASE_URL` 后，每个用例在临时 PostgreSQL schema 中运行。指定 `TEACHING_TEST_IMAGE` 后，增加真实 Docker 执行队列用例。浏览器验收先构建 web，安装 Playwright 和 Chromium 或本机 Edge，再设置 `TEACHING_BROWSER_TEST=1`、可选 `TEACHING_BROWSER_CHANNEL=msedge`，运行 `python -m unittest teaching.test_browser -v`。浏览器用例使用一次性数据库，检查桌面提交后通过移动尺寸的另一会话登录，读回同一报告。

固定评分样例覆盖四个层级、两类条件和四种作答情形，共 32 组。参考输出直接写入样例。浏览器用例还验证第二项任务可以打开先修任务的原始验收报告。工作台发现等待点与数据库检查点不一致时，可以从最近有效检查点创建关联会话。恢复后沿用原题和辅助记录，已评分的作答直接回到原报告。

资料解析在独立子进程运行，单次限时 25 秒。解析期间可取消或删除资料。worker 中断后，其他 worker 可在 60 秒租约到期后接手。通过工作台的「重试解析」可重新执行失败任务。

在教学工作台提问时勾选「引用此目标的资料」，即可展开最多三条匹配原文，核对各自的标题、版本、页码和字符位置。若资料给出的值有差异，可在同一个回答中对照。无匹配时工作台提示证据不足。展开引用时服务端重新检查登录用户、所属目标和资料版本。删除来源后原文和对应引用随之清除。

教学服务在 `/openapi.json` 提供摘要、事件和导航的类型定义。工作区包含 `companion` 时，安装 `httpx` 和 `cryptography`，设置 `TEACHING_HTTPS_TEST=1`，再运行 `python -m unittest teaching.test_https -v`。该用例启动两个独立 HTTPS 服务，使用临时证书验证授权、摘要、事件消费、重复投递和撤权。

当前验收覆盖固定课程和本地教学身份链。更换课程或接入外部模型时应重新审核案例及评分锚点。跨系统的生产身份、外部模型预算、生产备份保留周期以及公网多租户沙箱仍需按部署环境验收。

本地 PostgreSQL 读取基线使用一个测试账户、一个目标、12 次验收和 44 条历史事件。通过 ASGI 测试客户端预热 12 次，再以 4 并发对三个入口各读取 60 次。目标列表、目标详情、单次验收的 P95 分别为 34.9、63.1、55.6 毫秒。环境是 Docker Desktop，分配 20 个虚拟 CPU、约 11.6 GiB 内存。该测量含数据库访问，公网链路和多租户负载需另外测量。
