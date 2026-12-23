# 举牌打卡机 dakaji-demo

比个剪刀手，倒数 3 秒自动拍照。MiniCPM-o 说说画面里看到了什么、写一句欢迎语，再用语音念出来；照片按天存好，屏幕上能翻看今天的打卡墙。手里可以举块牌子、拿个道具，模型会描述它，但不读上面的字。

> 为什么不读牌子上的字：默认的 MiniCPM-o-5.5 只能走实时会话，每张图只有 64 个视觉 token，看得清「有人、比剪刀手、拿着东西」，读不清纸上的字（2026-12-23 真机实测）。想读字可以换回 4.5（见「配置」里的 `MAP_MODEL`），同时把 `checkin.py` 的 `CARD_PROMPT` 改回读字的版本（见 git 历史）。

运行在 **松果CAM**（MaixCAM2）上，代码全部是 Python，板子上不需要额外装任何包。

<!-- 建议在这里放一张现场照片：![打卡机](docs/photo.jpg) -->

## 它是怎么工作的

```text
        剪刀手（连续 3 次）/ 功能键 / 「按键拍」
  live ───────────────────────────────▶ countdown ──3 秒──▶ thinking ──卡片到了──▶ result
  取景                                    倒数               拍照、问模型          出卡片、念出来
   ▲  │                                                                            │
   │  └── 打卡墙 ──▶ wall ── 继续打卡 ──┐                  念完且停留 6 秒 / 继续打卡
   └────────────────────────────────────┴────────────────────────────────────────┘
```

| 任务 | 交给谁 | 为什么 |
|---|---|---|
| 判断是不是剪刀手 | 板子上的手部关键点模型（固件自带） | 每秒要判断十几次，放云端太慢，也太费额度 |
| 描述画面、写欢迎语 | 云端 MiniCPM-o（看图，只输出 JSON） | 需要真正「看懂」和生成文字 |
| 念出来 | 云端 MiniCPM-o（只发文字，要语音） | 念的就是屏幕上那句，不用在板子上装语音模型 |

拍照后分两步问模型：先看图出一张 JSON 卡片，屏幕马上显示；再把卡片拼成一句话，只发文字让模型原样念出来。这样喇叭里说的一定就是屏幕上写的。

默认模型是 MiniCPM-o-5.5。5.5 只支持实时音视频会话，不支持一问一答，所以 `map_chat.py` 把问题放进会话的系统提示词，每秒送一段静音（看图时再带上照片），让模型主动开口。真机实测（2026-12-23）约 1.7 秒出卡片，念卡片约 1.1 秒开口。设 `MAP_MODEL=MiniCPM-o-4.5-Realtime` 可以换回 4.5 的一问一答（2026-12-08 实测约 1.3 秒出卡片，再过约 1 秒开口）。

没联网时，剪刀手、倒数、拍照、存档照样能用，只是没有画面描述、不出声，结果页会提示「模型没连上，照片已存」。

## 需要准备

- 一台松果CAM（MaixCAM2），已经刷好 MaixPy 固件、连上网。手部关键点模型 `/root/models/hand_landmarks.mud` 是固件自带的。
- 一台和板子在同一网络的电脑，能 `ssh root@<设备IP>`。
- 面壁智能开放平台的个人 API Key：在 [platform.modelbest.cn](https://platform.modelbest.cn) 注册登录后，在控制台「API Keys」里创建。板子扫码绑定 MAP 账号后得到的设备凭证只给预装应用和 O5 Harness 用，本应用不能用它，需要单独配置这个 Key。
- 可选：几块手举牌或小道具，拍出来更热闹（模型会描述，但不读字）。

## 快速开始

### 1. 把 Key 放到板子上

```bash
# 在哪运行：电脑
ssh root@<设备IP> "echo '你的 Key' > /root/.minicpm_key && chmod 600 /root/.minicpm_key"
```

Key 只存在板子上，代码和安装包里都不带。也可以用环境变量 `MAP_API_KEY` 传入。

### 2. 把代码传到板子上

```bash
# 在哪运行：电脑（在本仓库目录下）
ssh root@<设备IP> 'rm -rf /root/checkin_app && mkdir -p /root/checkin_app'
scp *.py app.yaml root@<设备IP>:/root/checkin_app/
```

改过代码后重新执行这两条就行。

也可以用 MaixVision 打开本仓库文件夹，后面直接点「运行项目」。

### 3. 先自检

```bash
# 在哪运行：电脑
ssh root@<设备IP> 'cd /root/checkin_app && python3 -u preflight.py'
```

它会依次检查 MaixPy 版本、内存、设备时间、Key 和模型连通、摄像头、喇叭、手势检测。到手势那一步，站到 1.5 米左右比剪刀手。最后打印一段汇总，全部 ✔ 再往下走；有 ✘ 时看它后面的提示。

想单独看模型看图准不准、多久开口，运行 `map_probe_duplex.py`（5.5 用；4.5 用 `map_probe.py`）：对准镜头，它会拍一张，分别测「念一句话」「看图出 JSON」「看图说话」，打印服务端的每种事件和耗时，语音存成 `/tmp/map_probe_duplex_*.wav` 并播放。

```bash
ssh -t root@<设备IP> 'cd /root/checkin_app && python3 -u map_probe_duplex.py'
```

### 4. 运行

```bash
# 在哪运行：电脑（-t 让你能用 Ctrl-C 停掉板子上的程序）
ssh -t root@<设备IP> 'cd /root/checkin_app && python3 -u main.py'
```

1. 屏幕进入取景页，左上角显示今日人数，下面一行绿色的「模型已就绪」。
2. 比个剪刀手：手上出现绿色角框，保持一下，进入倒数 3、2、1。
3. 拍照后显示「小松果正在看你」，一秒多后弹出结果卡片；再过一秒左右喇叭开始念。
4. 念完停留几秒自动回到取景，下一位接着打卡。点「打卡墙」看今天的照片。

完成一次打卡后，终端会依次打印 `[模型] 卡片 …`、`[主持人] 念卡片 …`、`[打卡] 第 1 位：…`，`/root/checkin/<今天日期>/` 下多了 `001.jpg`。

| 界面 | 操作 |
|---|---|
| 取景 | 比剪刀手 / 按功能键 / 点「按键拍」→ 倒数拍照；「−」「＋」调音量；「打卡墙」；「退出」 |
| 结果 | 点「继续打卡」或按功能键 → 立刻回到取景（正在念的话会停）；「−」「＋」调音量 |
| 打卡墙 | 最近 6 位的照片；「继续打卡」回到取景 |

## 装成桌面应用、开机自启

推荐用 MaixVision：打开本仓库文件夹，连接设备，点左下角 **安装应用**。也可以用命令行，只拷运行需要的 9 个 `.py` 和 `app.yaml`：

```bash
# 在哪运行：电脑（在本仓库目录下）
ssh root@<设备IP> 'rm -rf /maixapp/apps/sign_checkin && mkdir -p /maixapp/apps/sign_checkin'
scp app.yaml main.py ui.py hand.py gesture.py checkin.py \
    map_host.py map_chat.py wsclient.py audio_out.py \
    root@<设备IP>:/maixapp/apps/sign_checkin/
ssh root@<设备IP> 'python3 /maixapp/apps/gen_app_info.py'
```

开机自启：在设备上 **设置 → 开机启动** 选「举牌打卡机」，或者：

```bash
ssh root@<设备IP> 'echo sign_checkin > /maixapp/auto_start.txt'
```

桌面启动时看不到 `print`，异常退出的日志在 `/maixapp/tmp/last_run.log`。

## 打卡记录

```text
/root/checkin/20261208/
├── records.jsonl     每行一条：编号、时间、画面描述（text 字段）、欢迎语、念的那句话、照片路径
├── 001.jpg
├── 002.jpg
└── ...
```

按日期分文件夹，编号就是「今天第几位」。每存一张都会 `os.sync()`，现场直接拔电也不会丢。数据不放在应用目录里，重装应用不会丢。活动结束后一条命令全部拷走：

```bash
scp -r root@<设备IP>:/root/checkin ./checkin-photos
```

## 代码结构

```text
├── main.py         流程：主循环、状态切换、按钮
├── ui.py           界面：取景、倒数、等待、结果卡片、打卡墙（配色和布局都在这）
├── hand.py         找手：整张图找不到就放大中间再找一次
├── gesture.py      判断剪刀手（不依赖 maix，电脑上可测）
├── checkin.py      业务：提示词、解析卡片、念什么、存档（不依赖 maix，电脑上可测）
├── map_host.py     主持人：拍照后先看图出卡片，再念卡片；音量
├── map_chat.py     开放平台模型客户端：ask()、ping()；5.5 走实时会话，4.5 走一问一答
├── wsclient.py     WebSocket 客户端、语音解码、音量曲线（只用标准库）
├── audio_out.py    喇叭：aplay 连续流，没有 aplay 时退回 maix Player
├── preflight.py    上机前自检
├── map_probe_duplex.py  单独测 5.5 实时会话：念字、看图出 JSON、看图说话，打印事件和耗时
├── map_probe.py    单独测 4.5 一问一答：看图出 JSON、念字，打印耗时
└── app.yaml        打包成桌面应用用的信息
```

想换个玩法，主要改 `checkin.py`；想换个样子，只改 `ui.py`；换个手势只改 `gesture.py`。`main.py` 只管流程。

不依赖 maix 的几个文件可以在电脑上跑自测：

```bash
python3 checkin.py && python3 gesture.py && python3 wsclient.py
```

## 配置

| 环境变量 | 默认值 | 作用 |
|---|---|---|
| `CHECKIN_EVENT` | `松果CAM 开发者活动` | 活动名称，会写进给模型的提示词 |
| `CHECKIN_DIR` | `/root/checkin` | 照片和记录存在哪 |
| `CHECKIN_VOLUME` | 读 `/root/.checkin_volume`，没有就 40 | 音量 0–100；屏幕上调过的音量会存进 `/root/.checkin_volume` |
| `MAP_API_KEY` | 读 `/root/.minicpm_key` | 个人 API Key |
| `MAP_HOST` | `wss://api.modelbest.cn` | 模型服务地址 |
| `MAP_MODEL` | `MiniCPM-o-5.5` | 模型名。想用回 4.5 时设成 `MiniCPM-o-4.5-Realtime`（会自动改用一问一答） |
| `MAP_MODE` | 空（按模型自动选） | 设成 `chat` 强制一问一答，设成 `duplex` 强制实时会话 |
| `CHECKIN_SPK_BACKEND` | 空（优先 aplay） | 设成 `maix` 强制用 maix Player 播放 |
| `CHECKIN_INSECURE` | 空 | 设成 `1` 时不校验 HTTPS 证书，只在板子缺 CA 证书、本机调试时用 |

桌面应用方式启动时没有环境变量，需要改的话直接改对应文件里的默认值。

## 调参速查

| 想要 | 改哪里 |
|---|---|
| 剪刀手更容易触发（人站得远） | `gesture.py`：`EXTEND_RATIO` 调小到 1.05；`hand.py`：`ZOOM` 调小到 0.5（放大更多） |
| 不要误触发 | `gesture.py`：`EXTEND_RATIO` 调大到 1.15；`main.py`：`Stable(3)` 改成 `Stable(5)` |
| 一直举着手不连拍 | `main.py`：`no_v = gesture.Stable(6)` 调大 |
| 倒数长一点 | `main.py`：`COUNTDOWN_MS` |
| 结果页多停一会儿 | `main.py`：`RESULT_MIN_MS` |
| 换念的说法 | `checkin.py`：`speech_line()` |
| 换欢迎语风格 | `checkin.py`：`CARD_PROMPT` 里 `comment` 那一项的描述 |
| 念的语气 | `checkin.py`：`READ_PROMPT` |
| 换配色、布局 | `ui.py` 开头的颜色常量和各页面函数 |
| 默认音量 | `map_host.py`：`DEFAULT_VOLUME`，或环境变量 `CHECKIN_VOLUME` |
| 画面卡 | `main.py`：`DETECT_EVERY_MS` 调大到 100（手势检测做得少一点） |

## 现场部署建议

| 事项 | 建议 |
|---|---|
| 机位 | 固定在三脚架或桌面支架上，镜头和胸口差不多高。人站在 1–1.5 米外，画面里能看到人和手 |
| 对焦 | 镜头是手动对焦，对着 1.2 米左右的人拧到最清楚 |
| 光线 | 人要亮，别背对窗户。逆光时手容易认不出 |
| 网络 | 每次打卡上传一张约 60 KB 的照片、收几秒语音。会场 Wi-Fi 不稳就用手机热点 |
| 额度 | 每次打卡调用两次模型（看图、念字）。提前在开放平台看一眼余额 |
| 隐私 | 旁边贴提示：「本设备会拍照并保存，用于活动记录」。打卡机不做人脸识别，提示词也要求不评价长相、穿着，不猜身份、年龄和性别；活动后统一处理照片 |

## 常见问题

<details>
<summary>取景页提示「没找到 Key：/root/.minicpm_key」</summary>

回到「快速开始」第 1 步，SSH 登录后 `cat /root/.minicpm_key` 确认文件在板子上。
</details>

<details>
<summary>取景页一直是「模型连不上」</summary>

打卡机每 10 秒重试一次。看终端里 `[主持人] 连接检查失败` 后面的原因：401 是 Key 不对；`certificate verify failed` 是设备时间不对；`timed out` 是网络问题。
</details>

<details>
<summary>结果页总是「没看清画面」或描述得不对</summary>

看终端里 `[模型] 卡片` 那一行，是模型的原始回答。`scene` 是空的说明它没看清：人站近一点、补光、拧镜头对焦。可以用 `map_probe_duplex.py` 单独测。
</details>

<details>
<summary>比剪刀手没反应</summary>

手上没框：人太远或太暗，站近一点、补光。有框但不变绿：两指张开、另两指收紧，或按「调参速查」放宽判据。
</details>

<details>
<summary>程序报 camera 打不开</summary>

摄像头被别的程序占着。回到设备桌面，或者重启设备后再运行。
</details>

<details>
<summary>装到桌面后一点就闪退</summary>

SSH 登录后看 `/maixapp/tmp/last_run.log`。最常见的原因是漏拷了某个 `.py` 文件，比如报 `No module named 'wsclient'`。
</details>

## 参考

- [MiniCPM-o 4.5 Realtime API：一问一答模式](https://minicpmo45.modelbest.cn/docs/zh/realtime-api/chat/)
- [openbmb-realtime（官方 Python SDK，实时会话的帧格式参考它）](https://pypi.org/project/openbmb-realtime/)
- [MaixPy 应用开发和应用商店](https://wiki.sipeed.com/maixpy/doc/zh/basic/app.html)
- [MaixPy 应用开机自启](https://wiki.sipeed.com/maixpy/doc/zh/basic/auto_start.html)

## License

[MIT](LICENSE)
