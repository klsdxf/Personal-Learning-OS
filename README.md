# Personal Learning OS

研习室负责创建目标、安排课程和记录验收结果。学习搭子与研习室共用登录账户，可以在学员授权后展示当前目标的进度、验收证据和下一项任务。

## 启动整合版

安装 Python 3.12 和 Docker Compose，在仓库根目录运行以下命令。

```sh
python -m learning_os
```

打开 [研习室](http://127.0.0.1:8000/)，登录或创建账户。选择学习目标后，点击页首的「学习搭子」。首次进入某个目标时，点击「前往教学端授权」，核对目标后确认。目标卡显示最新的学习记录。有下一项任务时，可以点击「选择这个任务」再确认返回研习室，由学员开始任务。

在研习室的目标下打开「设置」→「查看有效授权」→「撤销授权」，即可停止搭子读取该目标。站内提醒的原因、时段和频率由学员在搭子的「角色与设置」中单独设置。

### 升级已有教学实例

沿用原 Compose 项目名和原数据库密码。以下为当前本地试用实例的启动方式，其端口由原环境文件决定。

```sh
python -m learning_os --project plos-teaching-pilot --env-file .local/teaching-pilot.env
```

启动器首次运行会把服务凭据写入 `.local/integrated.env`。保留这个文件以便重启。教学数据继续使用项目的 PostgreSQL 卷，搭子会话、偏好、授权和事件游标存入同项目的 `companion_data` 卷。原先独立演示实例的本地身份和演示记录保存在原数据库中。备份整合版时应同时保存两份数据卷和私有环境文件。

## 开发与验证

两个模块通过 v1 摘要、任务导航和事件接口交换数据。整合版在同一应用内调用这些接口，独立部署仍可通过 HTTPS 对接。技术说明见[教学系统](teaching/README.md)和[学习搭子](companion/README.md)。

浏览器联调测试使用临时数据库，覆盖登录、逐目标授权、返回任务、验收证据、事件重放、撤权与注销。在仓库根目录用 PowerShell 执行以下命令。

```powershell
python -m pip install -r teaching/requirements.txt -r companion/requirements.txt playwright
npm.cmd ci --prefix web
npm.cmd run build --prefix web
python -m playwright install chromium
$env:TEACHING_BROWSER_TEST = "1"
python -m unittest learning_os.test_integration -v
```
