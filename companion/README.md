# 学习搭子 P2

独立的 FastAPI 服务、LangGraph 对话流程、SQLite 持久化和浏览器工作台。站内版可以在一台电脑上运行。演示模式使用技术文档里的 g1 合成摘要，数据库与默认运行模式分开。

## 本地体验

在仓库根目录使用 Python 3.12 运行：

```powershell
python -m pip install -r companion/requirements.txt
python -m companion --demo
```

打开 http://127.0.0.1:8012 ，输入首次启动生成的 `.local/access.key`。进入「角色与设置」可预览并确认角色、打开教学读取或按原因授权提醒。在「目标卡」输入 `g1` 查看合成证据并确认任务入口。在「消息与预约」设置站内预约，保持服务在线，到期后重新进入消息页查看。静默时段内的有效预约会推迟，过期项停止投递。对话中输入「请记住……」，再点击确认保存偏好；可在「记忆」里更正、导出或清除。

```powershell
python -m unittest discover -s companion/tests -v
```

在装有 Edge 的测试机上，可安装 `playwright` 后运行 `python -m companion.tests.browser_smoke`。脚本启动临时实例，使用移动屏宽检查对话、证据详情、意图确认、站内投递及重载恢复。教学端测试包存在时，回归套件还会通过两套 ASGI 应用验证授权、刷新令牌和撤权。

## 运行配置

默认命令 `python -m companion` 只监听回环地址，启动每 10 秒扫描一次的调度线程。独立 ASGI 部署时使用 `uvicorn companion.api:app`，另起 `python -m companion.worker`。单机 SQLite 串行提交投递和撤权，适合个人实例。确保数据库、访问密钥和备份仅服务账户可读，部署前设置独立备份保留周期。

| 环境变量 | 用途 |
| --- | --- |
| COMPANION_USERS | 账户 ID 到独立高熵 bearer 密钥的 JSON 对象。API 从密钥推导身份；部署在受保护的 HTTPS 入口后。 |
| COMPANION_DB | 数据库路径。默认为 .local/companion.db，演示默认 .local/demo.db。 |
| COMPANION_MODE | production 使用真实适配器，拒绝 --demo；demo 仅用于演示。 |
| TEACHING_ORIGIN、TEACHING_TOKENS、TEACHING_GRANTS | 教学 HTTPS 源站、按账户配置的教学端委托令牌、按账户和目标配置的有效 grant_id。由教学系统签发并校验身份、受众、范围及有效期，运维负责更新令牌。 |
| TEACHING_CONSUMER_TOKEN | 已登记的教学事件消费者身份。拉取 v1 事件、保存游标后确认；过期游标触发重新同步。 |
| COMPANION_CALLBACK、COMPANION_CLIENT_SECRET | 使用交互授权时，两端登记相同的 HTTPS 回调（路径 /callback）和客户端密钥。在目标卡输入目标 ID，选择「前往教学端授权」。服务端按账户绑定一次性 state，交换并刷新令牌。此方式可省略 TEACHING_TOKENS 和 TEACHING_GRANTS，搭子账户 ID 应与教学 sub 一致。 |
| COMPANION_MODEL_URL、COMPANION_MODEL_KEY、COMPANION_MODEL | 可选的兼容 chat completions 的 HTTPS 端点。配置后将普通用户本轮文字发送给该端点，从审核过的候选话术中选择回复；生成失败退回本地模板。 |
| SMTP_HOST、SMTP_PORT、SMTP_FROM、SMTP_USER、SMTP_PASSWORD、VERIFIED_EMAILS | 可选 SMTP over TLS（默认 465）。VERIFIED_EMAILS 是由管理员事先核实所有权的账户到邮箱的 JSON 映射。应用默认无通道授权；用户还须单独勾选邮件和原因。 |

教学端应提供文档中的 summary、intents/resolve、events、events/ack、events/watermark。真实教学环境须配置教学端有效的委托凭据与对应授权代次。断开搭子读取后会使本地意图和预约的旧代次失效；教学端的委托授权由用户在教学设置中撤销。SMTP 接受仅记录 accepted_by_provider，出站结果不明记 unknown，保留名额并停止重发。邮箱真机验收应使用已验证测试收件箱，分别检查接收、撤权和取消。站内版的回归结果不能替代这一步。

## 接口与验收

接口前缀为 `/api/v1/companion`。所有写请求需要 `Idempotency-Key`，修改已有对象需要其 `expected_version`。列表返回 items 和 next_cursor。会话消息按持久化顺序读取。原始消息先保存，可使用相同请求键继续中断的对话。只允许白名单内的教学导航，教学端保留评分、任务启动和计划变更权限。

测试覆盖账户隔离、请求重放、角色版本、记忆、困扰与休息、教学授权、旧计划、证据措辞、静默、夏令时、改期、并发扫描、超时保留、撤销、清除及事件重放。详见 [P2 技术文档](../docs/learning-agent-tech-p2.md)。
