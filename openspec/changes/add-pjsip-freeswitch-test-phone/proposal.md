# Proposal

## Why

当前仓库的实验和教程依赖手动操作 SIP Phone，缺少可重复执行、可输出明确判定的 FreeSWITCH 客户端回归工具。新增基于 PJSIP 的独立测试电话，将注册、呼叫和媒体检查串成自动化流程，同时避免将实验环境凭据或内部参考项目的数据带入仓库。

## What Changes

- 新增 Python CLI + PJSUA2 工具，提供环境诊断、配置检查、注册、主叫、被叫自动应答和场景执行入口。
- 首版覆盖注销、双方挂断、DTMF 收发、WAV 播放与显式启用的录音，以及有截止时间的状态、SIP 结果和媒体断言。
- 支持无声卡运行、PCMU/PCMA、UDP/TCP 和验证服务端证书的 TLS；明文信令和 RTP 仅用于显式配置的隔离实验环境。
- 通过严格校验的 JSON 场景执行测试，输出脱敏摘要、结构化 JSON 报告和稳定退出码；将信令成功、媒体包证据与音频有效性分别判定。
- 敏感连接参数及身份通过环境变量引用注入，密码只从环境变量读取，不提供明文密码参数；关闭原始 SIP/SDP、原生自由文本日志和抓包输出。
- 增加离线测试、真实 PJSUA2 本地测试及需显式启用的 FreeSWITCH 联调说明；示例仅含保留域名、loopback 与合成测试媒体。
- 参考两个项目的端点生命周期、动作规划、状态和脱敏思路，独立实现必要部分，不复制内部业务集成或原生二进制。

- 新增本地 Web Console、多端点控制、详细 JSONL 时间线与报告导出；支持保持/恢复、盲转、双通话咨询转以及 FreeSWITCH 桥接/会议测试场景。

## Capabilities

### New Capabilities

- `sip-phone-session`: SIP 传输、账号注册、主被叫、受限双通话、保持/转接及可靠清理。
- `sip-phone-media`: 无声卡音频、DTMF、WAV 播放/录音和可验证的媒体证据。
- `sip-test-scenarios`: 配置校验、限时场景执行、断言、报告及 CLI 退出码。
- `sip-test-data-protection`: 环境变量注入、输出最小化、文件边界与测试产物保护。

### Modified Capabilities

无。当前 OpenSpec 主规格为空。

## Impact

- 实现落在拟新增的 `tool/`，含独立 `pyproject.toml`、包、测试和示例；仅为使用入口和产物忽略规则调整根 README、Makefile 与 `.gitignore`。
- PJSUA2 是 PJPROJECT 的原生 Python 绑定，需要独立构建和版本记录；不作为普通纯 Python 包假定可直接安装，不复用参考项目的本地 `.so`/`.dylib`。
- 首批目标为 macOS 和 Linux、Python 3.11；其他 Python 小版本需有对应原生绑定验证。PJSIP 候选基线为官方 2.17 发布版，实施时固定源码校验值和依赖版本。
- FreeSWITCH 是外部被测系统，用户提供隔离实例、测试账号和目标拨号计划；测试电话不依赖 ESL、Redis、内部控制面或浏览器，也不自动修改服务器配置。
- 首版不包含 WebRTC、视频、并发压测、任意脚本执行、生产部署、NAT 穿透保证或语音质量评分。
- 本变更进入 apply：新增保持/恢复、盲转/咨询转、FreeSWITCH 桥接与会议场景、详细脱敏日志和本地 Web Console。
