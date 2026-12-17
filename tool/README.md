# FreeSWITCH SIP Lab

使用 **PJSIP / PJSUA2 + Python** 的测试电话，包含 CLI、JSON 场景执行器和本地 Web Console。全部 Python 依赖由 **uv** 管理，原生绑定从固定的官方源码构建。

支持注册/注销、主被叫、DTMF、WAV 播放与接收录音、保持/恢复、盲转 REFER、咨询转 REFER/Replaces，以及通过 FreeSWITCH 路由测试桥接、会议。所有步骤、等待和进程清理都有时间上限。

浏览器用于控制后端 PJSIP 电话。它不是浏览器 WebRTC 客户端，不读取浏览器麦克风，也不在浏览器扬声器播放通话；测试媒体使用后端 WAV 和 RTP。信令接通、RTP 收到、录音有声是独立证据。

## 1. 安装与构建

在本仓库的 `tool/` 执行：

```bash
cd tool
./scripts/bootstrap.sh
./scripts/build-pjsip.sh
uv run --frozen fs-sip-test doctor
```

`bootstrap.sh` 创建 Python 3.11 虚拟环境，使用 `uv.lock` 安装依赖及 SWIG，生成权限为 0600 的 `.local/console.token`。**不会打印令牌。** 需要先安装 uv，参见 [官方安装文档](https://docs.astral.sh/uv/getting-started/installation/)。

原生构建前置条件：

| 平台 | 前置条件 |
| --- | --- |
| macOS | Xcode Command Line Tools、`pkg-config`、OpenSSL **3**；Homebrew 可安装 `pkgconf openssl@3` |
| Linux | C/C++ 编译器、make、pkg-config、OpenSSL **3** 开发文件、对应 Python 开发头文件；Debian/Ubuntu 通常为 `build-essential pkg-config libssl-dev python3-dev` |

构建脚本会校验源码 SHA-256、在 `.native/` 编译并生成 wheel，只安装到本项目 `.venv`，不执行 sudo 或写系统 Python。`native-source.json` 记录版本、commit 和校验值，`.native/build-record.json` 保存本机构建信息。SWIG 来自 uv 锁文件，不需另装系统 SWIG。

PJSIP 2.17 与 OpenSSL 4 的 API 不兼容。macOS 自动优先选择 `/opt/homebrew/opt/openssl@3`；其他安装路径可明确指定：

```bash
FS_OPENSSL_PREFIX=/path/to/openssl3 FS_BUILD_JOBS=4 ./scripts/build-pjsip.sh
```

不要将另一台机器或参考仓库的 `.so`/`.dylib` 复制进来。Python 小版本或 CPU 架构改变后必须重建。`uv sync` 会清理未锁定的本地原生 wheel；若手工运行过它，再执行构建脚本。普通 `uv run --frozen` 保留已安装的原生绑定。

仅构建可分发的 Python 应用 wheel：`./scripts/build.sh`。应用 wheel 包含静态 Web 资源，不包含 PJSIP 原生库；目标机仍需原生构建。依赖与许可信息见 [DEPENDENCIES.md](docs/DEPENDENCIES.md)。

## 2. 配置实验账号

工具不会读取参考项目的配置或账号，不自动探测网络、部署 FreeSWITCH、修改防火墙、开账号或安装拨号计划。

以下均是**变量名示例**。将真实值设置在启动工具的环境里；不要把真实密码写进命令行或共享 JSON。可以在本地编辑权限 0600 的 `.local/lab.env`：

```bash
mkdir -p .local
chmod 700 .local
touch .local/lab.env
chmod 600 .local/lab.env
# 用编辑器填写下列变量；不要把文件加入版本控制。
```

需要的变量：

| 变量 | 含义 |
| --- | --- |
| `FS_SIP_HOST` | FreeSWITCH SIP profile 的主机名/IP，不含 scheme、端口或路径 |
| `FS_SIP_USER`、`FS_SIP_PASSWORD` | 账号 A 和密码 |
| `FS_SIP_USER_B`、`FS_SIP_PASSWORD_B` | 双端测试账号 B 和密码 |
| `FS_SIP_DOMAIN` | 可选的 SIP 域；使用时在 profile 中设 `sip_domain_env` |
| `FS_SIP_TARGET` | 完整目标 URI，例如仅作说明的 `sip:alice@pbx.example.invalid:5060` |
| `FS_SIP_TRANSFER_TARGET` | 转接/咨询目标 URI |
| `FS_SIP_BRIDGE_TARGET` | 已配置桥接分机的 URI |
| `FS_SIP_CONFERENCE_TARGET` | 已配置会议分机的 URI |

`.env` 文件使用普通 dotenv 格式：`变量名=值`。通过 uv **显式**加载：

```bash
uv run --frozen --env-file .local/lab.env fs-sip-test serve
```

Web Console 填的是变量名；服务端解析真实值，浏览器不会取回账号或密码。修改 `.env` 后重新启动服务，已有子进程不会读取启动后变更的环境。设置目标 URI 时拒绝显示名、密码、URI headers、控制字符和超范围端口。

`examples/profile.json` 是安全可分享的 profile。常用设置：

- `lab_mode: true`：确认在隔离实验中运行；当前 RTP 未加密，TLS 只保护信令。
- `transport`：`udp`、`tcp` 或 `tls`；TLS 验证证书链和主机名，`ca_file` 可指定实验 CA，无跳过验证开关。
- `bind_address`：默认 `127.0.0.1`。访问远程 FreeSWITCH 时需显式选择其可达的本地网卡 IP，确保信令和 RTP 回程可达；工具不自动配置 NAT。
- `bind_port: 0`：自动分配本地 SIP 端口，适合多端点。`rtp_port: 0` 由栈分配；也可显式指定起始端口。
- `register: false`、`password_env: null`：用于无注册的直接 SIP 本地测试；不会伪造注册成功。
- `max_calls: 1`：超出容量回 486；咨询转需设为 2。
- `auto_answer`、`answer_delay`：适合被叫端点；手动接听模式默认关闭自动接听。
- `lifetime`：交互端点最长生存时间，默认 600 秒，最大 3600 秒，到期会清理。

## 3. Web Console

```bash
./scripts/start-console.sh
# 若使用 dotenv，运行上一节的 uv --env-file 命令。
```

浏览器打开 **http://127.0.0.1:7010**。在本地查看 `.local/console.token` 并粘贴到登录框；不要发给别人或截图包含令牌的输入。也可通过环境变量 `FS_CONSOLE_TOKEN` 注入至少 32 字符的随机令牌。令牌仅在页面内存保留，刷新需要重新登录，不通过 URL 或 localStorage 保存。

工作台提供：

1. **连接配置**：选择传输、端口、绑定接口、codec、账号变量、通话容量与自动接听；勾选实验环境，再创建端点。
2. **左侧端点列表**：最多 8 个同时运行的端点，选择端点后操作；断开端点会挂断通话并尝试注销。
3. **呼叫控制**：主/咨询线路选择、拨号、接听、挂断、DTMF 数字盘、保持/恢复。
4. **高级测试**：盲转、完成咨询转、拨打桥接/会议路由、合成音播放、显式录音/停止。
5. **自动化场景**：基础、保持、盲转、咨询转、会议模板；编辑 JSON、离线检查或运行；可在后台同时运行多个场景端点。
6. **事件时间线**：增量日志、类型过滤、清空浏览器视图、JSON 报告导出。清空视图不会删除磁盘证据。

“动作已提交”不是操作成功；请看状态变化、最终 transfer 结果或场景断言。UI 的录音按钮只生成后端私有文件，不会把音频内容发送给浏览器。当前不提供录音下载或任意文件读取 API。

服务仅绑定 loopback，验证 token、Host 和 Origin，禁止跨站访问；不记录 HTTP access log。单进程运行，不使用 `--workers` 或公开 IP 监听。需要远程查看时，先在远端运行，再通过 SSH 本地端口转发访问，不要直接暴露给公网。

更换端口：`./scripts/start-console.sh --port 7011`。关闭服务（Ctrl+C）会停止它管理的全部端点。

## 4. CLI 与回归测试

```bash
# 不需要 native 或账号，纯结构校验
uv run --frozen fs-sip-test check examples/call.json

# 创建 2 秒、8 kHz mono PCM16 合成音，不覆盖已有文件
uv run --frozen fs-sip-test tone
uv run --frozen fs-sip-test tone --silence

# 下面的执行命令需要已配置实验环境；dotenv 可通过 --env-file 显式加载
uv run --frozen --env-file .local/lab.env fs-sip-test register --profile examples/profile.json
uv run --frozen --env-file .local/lab.env fs-sip-test call --profile examples/profile.json --duration 5
uv run --frozen --env-file .local/lab.env fs-sip-test answer --profile examples/profile.json --duration 15
uv run --frozen --env-file .local/lab.env fs-sip-test run examples/hold-resume.json

# 启动两个独立账号场景，不能用同一个账号覆盖彼此的注册绑定
uv run --frozen --env-file .local/lab.env fs-sip-test batch \
  examples/conference-receive.json examples/conference-send.json
```

执行时，终端逐行显示运行 ID、相对时间、动作/状态/错误分类；每个运行产生自己的 `.local/runs/<run-id>/events.jsonl`、`report.json` 及显式录音文件。`--output-dir` 与 `--media-dir` 可以更改产物/媒体根目录。

示例：

| JSON | 验证目标 |
| --- | --- |
| `register.json` / `call.json` / `answer.json` | 注册、呼出、呼入接听及清理 |
| `dtmf-send.json` | 发送 RTP telephone-event；改 `dtmf_mode` 为 `info` 可测 SIP INFO |
| `hold-resume.json` | 等待 hold 媒体状态，再恢复 active |
| `blind-transfer.json` / `attended-transfer.json` | 等待最终 REFER/NOTIFY 结果 |
| `echo-media.json` | 对 echo 目标播放/录音，断言 RX、录音时长及 RMS |
| `bridge-send.json` / `bridge-receive.json` | 双端经过 FreeSWITCH 桥接并验证接收音频 |
| `conference-send.json` / `conference-receive.json` | 双端加入同一会议，合成音发送与接收 RMS |

桥接、会议和转接的具体验收方法见 [ADVANCED.md](docs/ADVANCED.md)。示例中的固定时长仅是可编辑测试动作；注册、建立、媒体与转接使用事件等待，不用固定 sleep 作为完成证据。

## 5. 场景格式

所有模型禁止未知字段，JSON 禁止重复键和非有限数字。`schema_version` 当前为 1；最多 100 步、JSON 最大 256 KiB，单步最大 600 秒、整体最大 600 秒，清理另外有约 10 秒预算。详细字段以 [models.py](src/fs_sip_test/models.py) 与示例为准。

```json
{
  "schema_version": 1,
  "profile": {
    "server_host_env": "FS_SIP_HOST",
    "username_env": "FS_SIP_USER",
    "password_env": "FS_SIP_PASSWORD",
    "transport": "udp",
    "lab_mode": true
  },
  "timeout": 120.0,
  "steps": [
    {"op": "register"},
    {"op": "dial", "target_env": "FS_SIP_TARGET"},
    {"op": "wait_state", "state": "established"},
    {"op": "wait_media"},
    {"op": "assert", "metric": "rx_packets", "minimum": 20.0},
    {"op": "hangup"},
    {"op": "unregister"}
  ]
}
```

操作：`register`、`unregister`、`dial`、`answer`、`reject`、`hangup`、`hold`、`resume`、`transfer`、`attended_transfer`、`dtmf`、`play`、`record_start`、`record_stop`、`wait`、`wait_state`、`wait_media`、`assert`。

每步可设 `slot: "primary" | "consult"` 和 `timeout`。`wait.duration` 是等待时间；播放默认完整播放到 EOF，由 `timeout` 限制总等待。媒体操作前必须先有当前线路的呼叫和 `wait_media`。支持的断言：

| metric | 比较方式 |
| --- | --- |
| `state` / `registration` | `expected` 为状态字符串 |
| `sip_status` / `transfer_status` | `expected` 为数字状态，如 486；transfer 只在 final Notify 后有结果 |
| `rx_packets` | `minimum` 为收到的累计 RTP 包数下限 |
| `dtmf` | `digits` 或 `digits_env` 指定接收序列，要求顺序精确匹配；只输出比较结果，不输出数字 |
| `record_duration` | 已关闭录音的秒数下限 |
| `record_rms` | 已关闭录音的归一化 PCM RMS 下限，0–1；合成音示例用 0.01 |

负向用例可以在 dial 后直接断言 `sip_status: 486`，不用等待 established。REGISTER 401/407 challenge 由栈处理，不作为单独认证失败。期望之外的超时/拒绝、媒体缺失及清理失败都会使运行失败。

若对端先挂断，等待断开可通过，但随后要求活跃媒体的步骤不会被冒充完成。事件早于 wait 到达也可匹配当前通话的状态历史；新通话不会继承旧通话状态。

## 6. 日志、报告与退出码

详细格式和排障见 [LOGGING.md](docs/LOGGING.md)。日志使用字段白名单，包括序号、相对时间、阶段、动作、生成的线路/运行标识、数字 SIP 状态、媒体计数、断言及清理结果。

不记录密码、token、认证头/nonce、原始 SIP/SDP、真实地址/号码/身份、协议 Call-ID、DTMF 原值或异常自由文本。原生进程 stdout/stderr 在导入前隔离，未提供 raw trace/抓包开关。录音显式开启，文件权限 0600、运行目录 0700；WAV 限 mono PCM16、8/16/48 kHz、每次最多 60 秒与 16 MiB、总输出 32 MiB。

| 退出码 | 含义 |
| --- | --- |
| 0 | 所有请求的断言及清理通过 |
| 1 | SIP/媒体/断言/执行超时、native 运行中异常、清理未确认或报告落盘失败 |
| 2 | 配置错误、缺少必需 env、文件权限/路径问题 |
| 3 | native 未安装、ABI 或初始化问题 |
| 130 | 用户中断；仍尝试输出报告与清理 |

worker 被强制结束时只保证本地资源回收，不能宣称服务器已完成注销；服务器的注册绑定可能保留到过期。

## 7. 验证与开发

```bash
./scripts/test.sh -m 'not native'
# 真实 PJSUA2 loopback：UDP/TCP、PCMU/PCMA、DTMF、音频、保持、REFER 拒绝及 TLS
./scripts/test.sh -m native
```

Chrome 测试需要已启动的本地控制台，访问令牌放进测试进程环境，不要通过 CLI 参数传递：

```bash
# 设置 FS_BROWSER_TEST_TOKEN 为本地控制台令牌后执行
FS_BROWSER_TEST_URL=http://127.0.0.1:7010 \
FS_BROWSER_EXECUTABLE='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' \
uv run --frozen pytest tests/test_browser.py
```

Linux 可用 Playwright 安装的 Chromium（`uv run playwright install chromium`），不设置 executable。默认测试不连接外部 FreeSWITCH；外部联调需要你提供已授权的隔离实例，参见高级功能说明。

实现结构：`models.py` 严格契约、`process.py` 进程/IPC/监督、`native.py` SIP 适配、`runner.py` 场景、`storage.py` 文件与音频、`web.py` API、`static/` 界面。CLI、API 和场景共享同一个适配器，Web 无外部 CDN/Node 构建依赖。

实际验证记录见 [VALIDATION.md](docs/VALIDATION.md)。当前本机 macOS arm64 已构建并测试；Linux 尚未实测，不能用离线测试结果替代原生平台验证。
