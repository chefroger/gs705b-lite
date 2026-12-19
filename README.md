# GS705B Lite

智伴 1X（GS705B）的云端语音中转与 ARMv7 机器人客户端。机器人通过加密 WebSocket 连到自己的服务器。语音链路使用硅基流动识别、DeepSeek 对话和 Edge TTS 播报。新闻与资料查询会先播放等待提示，然后通过 DeepSeek 内置工具交叉校验来源。待机显示时钟与天气，背单词和语音唤醒可选启用。客户端支持签名 OTA 和启动失败回退。

## 适用范围

每套部署面向一台机器人。服务端使用一个配对令牌，所有连接共用对话历史、词汇进度和额度。允许两条语音连接是为了给重连留余量。两台机器人需要各自独立的对话和进度时，请分别部署并使用独立数据目录、配对令牌和端口。

## 准备服务器

准备 Linux、Docker Engine、Docker Compose v2、OpenSSL 和 Python 3。安全组放行配置的入站 TCP 端口（默认 `8765`）。语音与 OTA 共用该端口。服务器需要通过出站 HTTPS 访问语音、天气与搜索服务。

在服务器的项目根目录执行：

```bash
install -d -m 700 .local
install -m 600 config/deploy.env.example .local/deploy.env
install -m 600 config/relay.env.example .local/relay.env
```

编辑 `.local/deploy.env` 中的公网地址和端口，在 `.local/relay.env` 填写两个 API 密钥，并按需设置 `WEATHER_CITY`。填写后启动：

```bash
sudo ./scripts/setup-server.sh
sudo docker compose -f server/compose.cloud.yml ps
sudo docker compose -f server/compose.cloud.yml logs --tail=80 relay
```

脚本会生成 TLS 证书、配对令牌和 `server/runtime/robot.json`。重复执行会沿用已有证书和令牌。脚本会显示证书到期日，并在证书即将到期时停止部署。续期可沿用 TLS 私钥，保留机器人信任的公钥指纹。变更公网地址或 TLS 私钥后，重新生成配对配置并更新机器人。服务器的会话、词汇进度和额度数据库位于 `server/runtime/data/`。

## 配对并安装机器人

1. 在本机克隆本仓库，创建权限为 `700` 的 `.local/`。通过已验证的 SSH 将服务器生成的 `server/runtime/robot.json` 保存为本机 `.local/robot.json`，并设为 `600`。
2. 安装 Go 1.21+ 和 ADB。运行 `./client/build-cloud.sh 1` 构建 Linux ARMv7 客户端。首次构建会在本机生成 `.local/signing.seed`。
3. 用 USB 连接机器人，确认 `adb devices` 显示设备，然后运行 `./client/install-cloud.command`。脚本会备份当前设备文件。重启机器人后，点屏幕开始对话。

如果机器人此前用同一个 OTA 公钥装过客户端，构建和发布时使用大于该设备现有版本的整数。保管本机签名私钥，后续升级依赖它。机器人通过配置中的证书公钥指纹核验服务器身份。

## 当地时钟和天气

说“把位置改成上海”或“把城市设为伦敦”，让机器人记住所选城市。遇到同名城市，可以说“把位置改成波特兰，俄勒冈州”。常见城市支持中文名，也可使用英文名。然后说“现在几点”“今天天气怎么样”或“播报当地时间和天气”。待机时钟也会切换到所选城市的时区，夏令时按该时区处理。

城市保存在服务器 `server/runtime/data/location.json`，重启后沿用。首次设置前使用 `WEATHER_CITY` 和 `WEATHER_TIMEZONE` 的初始配置。语音设置只保存城市和对应时区，不按公网 IP 变更位置。天气数据共享 30 分钟缓存。地名与时区通过 [Open-Meteo Geocoding](https://open-meteo.com/en/docs/geocoding-api) 查询，地点数据来自 [GeoNames](https://www.geonames.org/)，天气来自 [wttr.in](https://github.com/chubin/wttr.in)。

## 语音唤醒

在服务端配置 `GS705B_WAKE_ENABLED=1` 并更新客户端。待机时连贯地说“你好，智伴”或“你好，小智”，听到提示音后再提问。唤醒后约 15 秒没有开始说话，机器人会回到待机。点待机屏右下角的 `WAKE ON` 可关闭，设置会在重启后保留。还可以点屏幕开始对话。

待机时设备在本地检测疑似语音，将最长 2 秒的片段发给硅基流动核对唤醒词。唤醒识别单独限额，默认每天 80 次、每月 1,200 次，分别由 `GS705B_WAKE_DAY` 和 `GS705B_WAKE_MONTH` 控制。按每段 2 秒计算，月上限为 40 分钟候选音频，约 77 MB 原始音频上行，另计协议开销。达到额度后仍可点屏幕对话。

## 表情

智伴用眼形、视线、眨眼和机身起伏表现情绪。点待机屏左下角的 `DEMO` 可依次观看全部 17 种表情和状态，点任意位置退出。连接中也可点底部按钮播放，演示由机器人本地渲染。

对话时表情会随唤醒、聆听、思考和播报切换，并根据已经收到的对话文本作出反应。也可以说“做一个开心的表情”“展示一下惊讶的表情”或“给我看坚定的表情”。表情动画本身没有单独的云端请求。

## 计时器和提醒

联网后可以说：

- “倒计时五分钟，煮面”，可同时设多个计时器。
- “五分钟后提醒我关火”或“明天早上七点半提醒我起床”。具体时刻按所选城市的时区计算。
- “还有几个提醒”可查询待响数量和最近一项。说“取消提醒关火”或“取消煮面计时器”按名称取消。“取消所有计时器”只取消计时器。

计时与定时提醒共可保存 20 项，最长七天。设置和管理依旧使用云端语音识别。确认后，截止时间和提醒文字保存在机器人本机。只要设备保持开机，到点断网也会亮屏、显示内容并响铃。点屏幕关闭当前一项，或等待约 20 秒。重启后会读取已有提醒，已过时的项目在设备时间恢复后补响。提醒时刻在设置时确定，之后换城市不会改变已设置的截止时刻。

## 今日简报、便签和小游戏

说“早上好”或“今日简报”，可以听到当地日期、时间、天气、今天待响的定时提醒数量和到期的错词。简报复用天气缓存，查新闻仍由单独的语音指令触发。

说“记一下，明天带钥匙”保存便签。“我记了什么”会读出最近三条的摘要，还可以说“读第一条便签”或“删除第一条便签”。每条最多 80 字，共可存 30 条。便签保存在服务端的 `runtime/data/voice_notes.json`。便签使用已有语音识别和播报链路处理，便签内容不会发送给对话模型。

点待机或离线界面顶部的 `PLAY`，可玩猜拳、掷骰子和快速算术。小游戏由设备本机运行，`BACK` 返回菜单。提醒仍能在游戏中到点响铃。

## OTA 发布

在本机的 `.local/deploy.env` 填写 `GS705B_SSH_TARGET` 和 `GS705B_REMOTE_DIR`。远端目录应是包含 `compose.cloud.yml` 的服务器组件目录，SSH 用户须能写入其 `runtime/releases/`。运行：

```bash
./client/publish-ota.sh 2
```

发布脚本先上传并校验二进制，再切换签名清单。机器人开机后及每小时检查更新，下载后在下次重启时应用。若新版启动时未完成音频初始化，启动脚本会恢复上一版。

## 背单词与成本

按需将有授权的 `vocab_db.json` 放入服务器的 `server/runtime/vocab/`，语音资源放在该目录的 `liuxiaoyan_web/docs/speech/`，然后在 `.local/relay.env` 设置 `GS705B_CLOUD_VOCAB=1` 并重新运行部署脚本。词库 JSON 需要 `books`（`id`、`name`、`count`）和按词库 ID 索引的 `packs`。每个词条至少包含 `w`（词语）与 `m`（释义），可选 `p`（音标）和 `s`（本地 OGG 文件名去掉扩展名）。默认词库 ID 为 `gk`，每个词库至少四项。启用后按圆圈键开始，按左三角键退出。

错题在次日进入到期队列。每次到期复习答对后，间隔依次为 1、3、7 天，再答对一次后移出错词本。答错会从次日重新复习。说“复习昨天背错的单词”进入到期队列，也可在背单词画面切换到完整错词本进行额外练习。旧错词本中的条目会纳入初始到期队列。

默认额度为每天 60 轮、每月 900 轮语音。OTA 为每天 32 MiB、每月 256 MiB。背单词为每天 20 MiB、每月 576 MiB。额度通过 `.local/relay.env` 调整，修改后重新运行部署脚本。额度限制应用开销，云主机时长与网络账单请在云控制台核对。

## 配置与隐私

仓库里的 `config/` 只提供参数模板。实际地址、密钥、配对文件、签名私钥和设备备份在本地 `.local/`，服务器运行文件在 `server/runtime/`。Git 忽略这两个目录。备份上述目录时限制访问权限。公开仓库中的客户端必须由使用者构建和配对。

## 依赖与验证

Python 依赖固定为已验证的版本，Docker 基础镜像固定摘要。Debian 系统包从签名源安装，便于在重建时接收系统更新。

```bash
(cd client && go test ws.go cloud.go ws_test.go && go test ./internal/release)
python3 -m venv .venv
.venv/bin/python -m pip install -r server/requirements.txt
PYTHONPATH=server .venv/bin/python -m unittest discover -s server/tests
```

源码按 [MIT 许可证](LICENSE) 发布。自备词库和录音按各自许可证使用。
