# Design

## Context

动机见 [proposal.md](proposal.md)。用户已确认 Python CLI + PJSUA2，以及注册、主叫、被叫自动应答、挂断、DTMF、WAV 播放/录音和结果断言的基础回归范围。

已观察到的项目约束：

- 本仓库实际是学习配套仓库，含 `man/`、`tutorial/`、`snippet/`、`doc/`；根 `pyproject.toml` 的 Python 依赖用于学习内容，不能据此假定具备 SIP 原生运行环境。
- `tutorial/site/web/sip_state.mjs` 已采用显式状态机；`tutorial/tests/browser-to-sip-acceptance.md` 要求区分信令和人工音频证据，并禁止在验收记录放入地址、号码、SDP 和完整标识。
- 规划调研时没有已发布的 OpenSpec 主规格或可查询的 graph；实施后已按仓库要求生成 AST 知识图谱。

参考实现仅作只读研究，以下路径相对各自参考项目根目录，不是新工具依赖：

| 参考项目 | 已查看的位置 | 可借鉴的行为 | 新工具的取舍 |
| --- | --- | --- | --- |
| webrtc-to-freeswitch | `backend/app/settings.py`、`redaction.py`、`tests/test_interop_harness.py` | 严格配置、环境变量注入、错误脱敏和未配置时不联调 | 复用思路，不引入 FastAPI、SIP bridge 或前端 |
| pyzct | `pyzct/pjsua/runtime.py`、`endpoint.py`、`planner.py`、`media.py`、`log_writer.py` 及相关测试 | Endpoint/Account/Call 生命周期、动作计划、无声卡、DTMF 与媒体资源释放 | 不复制业务模块、共享多账号线程模型、内部控制面、原生库或原始协议日志 |

PJSUA2 的调用是异步的，方法返回不等于会话建立。其 Python 线程和 GC 注意事项使单线程拥有原生对象成为合理选择，参见 [官方对象与线程说明](https://docs.pjsip.org/en/2.16/pjsua2/general_concept.html)；事件轮询和主线程回调配置见 [Endpoint API](https://docs.pjsip.org/en/latest/api/generated/pjsip/group/group__PJSUA2__UA.html)。实施及实测状态见 `tool/docs/VALIDATION.md`。

## Goals / Non-Goals

**Goals:**

- 使用隔离的原生运行进程，将 CLI 的输入检查、报告生成与 SIP/native 故障分开。
- 一个运行进程拥有一个 Endpoint、一个账号和最多两条活跃通话（咨询转）；双端测试通过两个独立调用运行。
- 流程以事件、断言和单调时钟截止时间推进，清理有独立预算，且能区分断言失败与环境不可用。
- 保持结构检查和离线测试不依赖原生 SIP 模块；新增依赖与笔记、教程环境分离。

**Non-Goals:**

- 不兼容 pyzct 的完整 flow 格式，不执行脚本/模板，不从参考仓库导入代码或读取真实配置。
- 不自动接管 FreeSWITCH 账号、dialplan、ESL 或部署，不把教程自定义分机和默认密码作为前置保证。
- 不作语音内容识别、客观语音质量评分或自动替代人工听感；首版 RTP 媒体只用于隔离实验，SRTP 和 NAT/ICE 后续另立范围。

## Decisions

### 1. 独立工具包与薄 CLI

拟新增 `tool/`：

```text
pyproject.toml / uv.lock       独立依赖与 fs-sip-test console entry
src/fs_sip_test/
  cli.py                      参数、子命令与父进程监督
  config.py / scenario.py     严格模型、env 引用、步骤合法性
  worker.py                   子进程入口及受限 JSON 消息
  runtime.py / session.py     PJSUA2 适配和单线程资源所有权
  media.py                    WAV 校验、播放/录音和媒体指标
  runner.py / assertions.py   事件账本、截止时间与断言
  report.py                   安全输出模型、原子报告写入
tests/                        离线、原生本地、FreeSWITCH opt-in 三层
examples/                     无敏感值的 JSON 场景与合成媒体生成说明
README.md                     构建、命令、联调与清理
```

使用标准库 `argparse` 和 JSON；严格配置模型采用 Pydantic，开发验证采用 pytest/Ruff。实施时锁定实际版本，避免为简单 CLI 引入额外命令框架。相较把依赖放在根项目，此布局避免笔记环境安装原生 SIP；相较直接调用交互式 pjsua，绑定回调更适合稳定断言。

所有下述命令均为拟新增接口：`fs-sip-test doctor`、`check <scenario.json>`、`register --profile <profile.json>`、`call --profile <profile.json> --target-env <ENV_NAME>`、`answer --profile <profile.json>`、`run <scenario.json> --output-dir <dir>`。快捷命令生成同一内部场景并使用同一 runner，不另建执行语义；挂断、DTMF 和媒体操作通过场景定义。

### 2. 原生进程隔离与单线程所有权

```mermaid
flowchart LR
  CLI[CLI / supervisor] --> Validate[结构校验与运行前检查]
  Validate --> Worker[独立 SIP worker]
  Worker --> EP[一个 PJSUA2 Endpoint]
  EP --> Account[一个 Account / 一个活跃 Call]
  Account --> FS[外部 FreeSWITCH]
  Worker --> Safe[白名单事件与最终结果]
  Safe --> CLI
  CLI --> Report[本地脱敏 JSON 报告]
```

父进程用 `multiprocessing` 的 spawn 模式创建 worker，SIP 模块仅在 worker 内延迟导入。worker 在导入原生模块前将原生 stdout/stderr 文件描述符定向至空设备，关闭 PJSIP 自由文本日志、文件日志和 `msgLogging`；受控错误与事件使用独立本地管道传输，避免原生启动输出绕过脱敏。管道用有大小上限的 JSON bytes（`send_bytes`/`recv_bytes`），不解析来自输入文件的 pickle；父进程再次验证允许的消息类型和字段。不发送原始异常、配置对象或协议内容。

worker 主线程创建 Endpoint、设置 `threadCnt=0`、`mainThreadOnly=true`，持续以短时间片调用 `libHandleEvents()`，在相同线程消费回调、调度步骤、操作原生对象。长媒体动作由 EOF/计时器推进，不阻塞轮询。媒体内部可保留库自身线程，但不从额外 Python 线程调用 PJSUA2。

相较参考项目的共享 Endpoint 和多线程控制，此结构用较少状态满足受限双通话需求。相较仅在 CLI 进程执行原生代码，独立进程能隔离 native 崩溃和卡死，并保证日志出口受控。

### 3. 配置、范围与默认值

配置采用 `schema_version: 1` 的 JSON。账号和连接只保存 `server_host_env`、`sip_domain_env`、`username_env`、`auth_username_env`、`password_env` 等显式引用；目标使用 `target_uri_env`。只支持明确的 env 引用，不做任意字符串替换。所有真实值在执行时解析；密码字段禁止 literal 和命令行取值，环境加载不依赖自动发现 `.env`。敏感模型禁止 repr/序列化输出。

profile 描述 transport、bind address/port、账号引用、codec、lab mode、可选 CA 路径及 TLS server name 引用；scenario 引用本地 profile，定义 uac/uas/register-only 角色和有限步骤。账号可选择 `register: false`，用于显式配置的直连本地测试；默认注册模式必须等注册成功才拨号。

| 项目 | 首版决策 |
| --- | --- |
| 平台 / Python | Linux 和 macOS；首个验证解释器为 Python 3.11，其他小版本按原生 ABI 逐项验证 |
| 传输 | UDP/TCP/TLS；默认 UDP 但必须显式 lab mode，不能靠默认值直接发包 |
| 绑定 | loopback，SIP 本地端口 0；远程实验需显式选择可达本地接口；RTP 端口范围显式可配置 |
| 加密 | TLS 必须验证证书链和主机名，允许显式实验 CA，不提供 insecure 开关；TLS 不代表 RTP 加密 |
| 音频 | null sound device、单路 audio、禁视频、PCMU 默认，可选 PCMA；禁用未选择 codec |
| 时限 | 默认注册/呼入/建立各 15/30/30 秒，整体 120 秒，清理额外 10 秒；每项严格正数且最大 600 秒 |
| 大小 | JSON 每文件不超过 256 KiB、最多 100 步、事件账本最多 4096 项、IPC 单消息最多 64 KiB；超限失败 |
| WAV | mono PCM signed 16-bit，8/16/48 kHz，每输入不超过 16 MiB，每次播放/录音不超过 60 秒，输出总预算 32 MiB |

JSON 拒绝重复键、未知字段、NaN/Infinity、错误类型、超限字符串、控制字符和无效范围；URI 在 Python 层做结构和 CR/LF/NUL 检查后交给栈解析，不自写 SIP 消息。`check` 仅验证结构、步骤和静态边界，允许 env 未设置；`run` 在网络前解析 env、检查媒体、依赖与原生 codec。相较 YAML 与模板语言，JSON 的输入面更小且方便复现。

### 4. 会话状态和步骤语义

账号状态：`idle → registering → registered → unregistering → stopped`，异常进入 `failed` 后清理。呼叫状态：`idle → calling/incoming → ringing/early → established → disconnecting → disconnected`，允许对端直接接通或直接拒接；媒体状态单独为 `inactive/active/failed`，不将 early media 当作已建立。

公开场景操作限定为 register、dial、wait_incoming、answer、wait_state、wait_media、send_dtmf、play_wav、start_recording、stop_recording、wait、hangup、unregister、assert。校验器按角色和抽象状态拒绝非法顺序；`answer` 只用于 UAS，允许有界延迟。遇第二条入呼回 486。挂断统一依据当前状态由栈发送 CANCEL、拒接响应或 BYE，不自行拼协议消息。

runner 保存当前通话的有界事件账本，以生成的 run/call ID 和步骤序号关联；事件早到也可被之后断言消费，结束后不把旧通话事件交给新步骤。所有等待用 `time.monotonic()`；步骤截止时间取自身限制与整体剩余时间较小者。预期 486 等失败响应通过 `assert final_status` 表达，正常错误未匹配预期则失败。注册 401/407 challenge 由栈处理，只有终态失败或截止超时才结束注册步骤。

### 5. 媒体连接与证据

`setNullDev()` 提供无声卡时钟。媒体 active 后连接 `AudioMediaPlayer → Call AudioMedia`；显式录音时连接 `Call AudioMedia → AudioMediaRecorder`。保持 SWIG player、recorder、account、call 和回调对象的强引用直到所属操作完成；EOF 回调只排队清理，不在正在执行的回调里销毁对象。WAV 播放禁循环，录音显式关闭后才校验文件头和时长。

连接方向、EOF 及 recorder 关闭依据 [官方音频媒体说明](https://docs.pjsip.org/en/latest/pjsua2/using/media_audio.html)。DTMF 支持 telephone-event（PJSIP 常称 RFC2833）和 SIP INFO 显式选择；去重接收回调避免把一次按键算两次，绝不自动换发送方式。发送返回只表示提交，接收端匹配才证明收到。

统计从调用生命周期内的 RTP 接收计数取差值，结束前缓存可用结果。断言分为 call established、media active、RX packets ≥ N、WAV duration 范围、PCM RMS ≥ 明确阈值；阈值在场景声明，RMS 归一化到满幅 0–1。静音 WAV、仅有文件头、仅有 200 OK 都不能满足有效音频检查。指标不受支持则返回 `metric_unavailable`，不以零或跳过冒充通过。

不持久化 DTMF 原值：runner 内比较后仅发送匹配布尔值和数量。媒体测试使用本地生成的正弦波等合成音；录音作为显式敏感产物，不嵌入报告，也不自动上传。

### 6. 输出与文件安全

错误采用枚举码（例如 `registration_rejected`、`call_timeout`、`media_missing`、`native_unavailable`、`cleanup_timeout`）与固定文本。报告字段限定为 schema 版本、生成的 run/call ID、受控步骤类型/序号、状态、耗时、SIP 数字状态、断言布尔/数字、媒体统计及清理结果。禁止附加任意字段、用户自定义名称、reason phrase、raw exception、完整 argv/env、URI、路径或 SIP Call-ID。报告可以由生成的文件名定位，不回显操作者的绝对输出路径。

父进程负责最终报告；即使 native 崩溃或清理超时也尽量生成报告。文件使用独占创建和原子完成策略：输出目录 0700、文件 0600，使用生成文件名，拒绝覆盖和 symlink；限制到明确的 media/artifact 根目录，防路径穿越并检查父目录和最终文件，避免只做字符串前缀判断。录音默认关闭，删除由操作者在已知产物目录进行；文档不提供接受任意路径的递归清理命令。

成功返回 0；协议/媒体/断言/执行超时/清理失败返回 1；配置错误或缺失 env 返回 2；缺绑定、ABI 错误或初始化失败返回 3；中断返回 130。中断优先保持 130，但报告仍保留清理失败。已进入运行后的 native 崩溃归运行失败 1；报告写入失败也不得返回 0。

### 7. 清理与父进程监督

正常、错误、超时和中断均进入同一幂等清理：停止新步骤 → 断开并关闭媒体 → 结束待接/已接呼叫并轮询终态 → 尝试 unregister → 在 owner 线程释放 Call、Account、回调资源 → `libDestroy()`。不得依赖 Python 退出时的任意 GC 顺序。

清理总预算独立于执行预算。父进程在预算到期先请求 worker 结束，再有界 terminate/kill 并回收；SIGINT/SIGTERM 走受控停止，第二次中断可强制结束。强制结束只保证本地进程和 socket 回收，报告须标记服务端注销/挂断未确认，不能称“清理成功”；注册残留可能持续到服务器过期。相较无限等待，这使 CI 能有稳定上界。

### 8. 原生依赖与验证层次

候选 PJPROJECT 固定 [官方 2.17 release](https://github.com/pjsip/pjproject/releases/tag/2.17)。实施时解析该 tag 的完整 commit 和源码 SHA-256，记录 Python ABI、编译器、平台架构、SWIG、TLS backend 与配置，检查对应版本安全公告后锁定；不使用浮动 latest 或无来源 wheel。官方要求原生构建和 SWIG，说明见 [Python binding 构建文档](https://docs.pjsip.org/en/latest/pjsua2/building.html)。发布原生包前记录上游及第三方许可证，参考 [上游许可说明](https://www.pjsip.org/licensing.htm)。

先交付可复制的安装说明和 `doctor`，不新增自动下载/提权安装器；doctor 除导入还验证版本、构建能力、需要的 API 与 codec，不打印本机路径或其他环境信息。只在显式诊断时报告受控版本字符串。依赖检查和 native 本地测试失败不能拿 fake adapter 通过替代。

| 层次 | 必要证据 | 未执行时的标记 |
| --- | --- | --- |
| 离线 pytest | 严格 schema、事件早到、超时、中断、清理异常、路径逃逸、合成敏感值泄漏与退出码；help/check 无 native 可用 | fail / not run |
| 原生本地测试 | 两个隔离 worker 经 loopback 直连，PCMU/PCMA、DTMF 两种方式、WAV/统计、连续创建销毁、超时强杀、TLS 可信与错误证书 | native unavailable / not run |
| FreeSWITCH 联调 | 操作者显式 enable 后，注册、A→B 自动应答、双方挂断、DTMF 接收、已配置 echo 路由播放录音、静音/无媒体负例、错误密码、拒接和不可达 | not configured / not run |

同一机器的双 worker 通过监听就绪事件再发起主叫，不依赖固定 sleep；两套账号和目标分机由操作者配置。echo 的常见示例分机不视为必然存在；若不具备 echo 路由，相关联调用例标记未配置，不能算通过。不自动创建 dialplan，不使用 ESL 注入业务状态。报告记录安全版本信息和覆盖项，不收集服务器配置或抓包。

## Risks / Trade-offs

- [Python ABI 和跨平台构建差异] → 使用同一解释器构建绑定，锁定源码/架构，分别记录 Linux/macOS 原生验证；未验证的平台不宣称支持。
- [原生 GC、回调和清理顺序导致崩溃] → 单 owner 线程、强引用、有序释放、独立 worker 和循环启停原生测试。
- [原生日志旁路泄漏] → 在 native 导入前隔离 fd，禁止 raw trace，仅允许受控 JSON IPC；对 stdout/stderr/报告做合成敏感值测试。
- [关闭自由文本日志降低诊断细节] → 以安全错误分类、阶段、数字 SIP 状态及媒体计数定位；首版不提供原始 trace 逃生开关。
- [原生方法卡死] → 父进程硬截止监督；强杀记录清理未确认，不能承诺服务器会话已立即删除。
- [TLS 信令但 RTP 未加密] → 明确实验模式是所有媒体测试的必要配置，禁止把它当作可用于公共网络的安全电话。
- [NAT、防火墙、dialplan 或音源导致单向媒体] → 显式 bind/RTP 参数、分开判断媒体证据，在隔离环境检查路由，不通过开放系统防火墙自动修复。
- [内网参考项目数据或授权边界混入仓库] → 只借鉴行为设计，独立实现；示例及测试使用合成数据，不复制内部服务、路径、配置、trace 或二进制。

## Migration Plan

本变更新增独立工具、Web Console、构建脚本与配套文档。实施顺序为独立包和离线检查、native 适配和媒体、本地原生测试，最后在操作者指定的隔离环境联调；README、Makefile 和忽略规则只添加工具入口。回退时移除新增工具与入口并删除本地生成产物，服务器配置无需回滚。

### Implementation review record

实施验收需留下简短记录：输入与信任边界、env 凭据来源、TLS 验证与实验 RTP 边界、账号/双通话限制、日志白名单、文件权限和录音清理、原生资源释放、锁定依赖及许可证，以及离线/native/FreeSWITCH 三层实测结果。本地验证证据与尚未完成的外部联调项见 `tool/docs/VALIDATION.md`。

## Confirmed scope extension

用户在 apply 阶段明确新增：目录为 `tool/`，uv 管理依赖，构建脚本与详细中文说明，类似参考项目的 Web Console，并覆盖保持/恢复、盲转、咨询转、桥接和会议。此授权取代原先单通话与无 GUI 范围。

Web Console 使用 FastAPI + 自托管静态 HTML/CSS/JavaScript，无外部 CDN。它控制后端原生电话，不是浏览器 WebRTC 媒体客户端。支持多端点，每端点最多两通话；咨询转先保持原呼叫，建立咨询呼叫，再 `xferReplaces`，以最终 REFER/NOTIFY 状态判定完成，不能凭命令已提交判定。被动接收 REFER 默认拒绝；Replaces 只接受已存在的对话关联。

桥接、会议测试通过普通 SIP 电话拨打操作者配置的 bridge/conference 分机；提供独立实验 XML，但不自动安装。会议成员验证通过多个端点以及合成音接收断言；仅接通不能证明混音正确。不引入通用 ESL 管理接口。

详细日志采用有序 JSONL 事件，包含阶段、动作、状态、耗时、SIP 数字状态、媒体计数、错误分类与清理结果。仍禁止原始 SIP/SDP、密码、地址、号码与 DTMF 值。界面通过轮询增量事件显示时间线；只使用 textContent，无动态 HTML。

Web 服务默认 loopback，HTTP 仅允许本机开发。所有 API 需随机本地 token（私有文件存储或环境注入），浏览器仅内存保留，禁止 URL token、localStorage 和 access log。验证 Host/Origin 防 DNS rebinding/跨站调用，限制请求大小、端点数、事件数、命令速率及 session 空闲时限；远程使用必须配置受信 TLS，不提供公网明文监听入口。
