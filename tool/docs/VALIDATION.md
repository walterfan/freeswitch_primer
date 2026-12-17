# 实际验证记录

本文区分已经实测的能力与仍需要实验环境的验收项，不把离线 adapter 测试替代真实 SIP/服务器结果。

## 构建环境

- 本机：macOS / arm64，CPython 3.11.15。
- PJPROJECT：2.17，commit `6852b24c0d07219a06130ae982320942241eee49`。
- 源码归档 SHA-256：`065fe06c06788d97c35f563796d59f00ce52fe9558a52d7b490a042a966facce`。
- 本次原生构建：SWIG 4.5.1、OpenSSL 3.6.3；本地 native wheel 构建、安装及 doctor 成功。
- doctor 确认 PCMU、PCMA、转接、保持、DTMF 和流统计接口可用，未连接任何外部 PBX。
- Python 应用 wheel / sdist 构建成功；wheel 包含 index.html、CSS、JavaScript 三份 Web 资源。

OpenSSL 4 下的初次原生构建失败，构建脚本已固定要求兼容的 OpenSSL 3；没有通过关闭 TLS 验证绕过。录音测试发现并修复了异步媒体图关闭后的 WAV 文件头完成时序；坏 IPC 测试发现并修复了管道 EOF 的错误映射。

## 自动测试

```bash
uv run --project tool --no-sync pytest tool/tests -q
```

结果：**54 passed, 2 skipped**，运行约 53 秒。跳过项为默认关闭的浏览器 opt-in 和外部 FreeSWITCH opt-in。FastAPI/Starlette 的 TestClient 有一项上游 httpx 弃用提示；测试通过，未屏蔽该提示，产品运行不导入 TestClient。

覆盖范围：

| 层次 | 已验证行为 |
| --- | --- |
| 输入/CLI | JSON 重复键/未知字段/大小/类型、密码 literal 拒绝、URI 注入、无 native/ABI 错误时 help/check 仍可用，doctor 安全失败 |
| 场景 | 当前通话的早到事件、预期 486、无 RX 不通过、缺失指标显式失败、失败后跳过、步骤超时和中断 |
| 本地原生 SIP | UDP+PCMU、TCP+PCMA，建立/挂断、两个 DTMF 模式、保持/恢复、合成 WAV 发送与实际接收录音、RMS、资源回收 |
| 容量/高级 SIP | 第二呼超容量回 486 且原呼叫保留；真实双对话咨询转发起与拒绝处理；盲转 REFER 被拒时不冒充完成 |
| 原生 TLS | 受信任且主机名匹配的证书 + digest challenge 注册成功；不受信任证书、主机名不符分别失败 |
| 多端点 | batch 监听/注册就绪屏障、被叫等待/接听、DTMF 接收断言、双端报告及清理 |
| 进程 | 原生 stdout/stderr 隔离、坏 IPC、EOF、卡死强制回收、受限命令队列、真实 SIGINT/SIGTERM 退出 130 并生成清理报告 |
| 数据/文件 | 合成敏感值不进入输出、报告字段白名单、目录/文件 0700/0600、独占写入、路径穿越和 symlink 拒绝、有效/静音/损坏 WAV |
| API | token、Host、Origin、URL token 拒绝、请求大小、速率限制、静态 CSP、提交/报告/停止接口及错误响应不回显输入 |

Ruff 检查、脚本 `bash -n`、根 `make help`、所有 JSON 示例离线 check、实验 XML 解析、gitignore 精确匹配和差异空白检查均通过。OpenSpec strict validation 通过。按仓库规则运行 `graphify update .`，仅做 AST 更新；工具提示原有 `tutorial/site/include/logging.h` 的解析限制，未为此修改无关 C++ 文件。

## Chrome 验证

独立执行 `tests/test_browser.py`：**1 passed**，覆盖登录、五种场景模板的真实 API check、主要页面 JavaScript 和 640px 响应式布局。另用本地 Chrome 与真实 PJSUA2 端点执行：

1. 使用合成环境值，创建两个 loopback 无注册端点。
2. 从浏览器发起 SIP 呼叫，观察双方实际 established。
3. 保持、恢复、发送 DTMF、挂断。
4. 停止两个端点，观察结束与清理状态。

已完成桌面和窄屏截图检查。临时浏览器测试服务均已停止；没有遗留一个使用合成测试 token 的服务。

## 尚未完成的验收

- **Linux 原生构建/回归**：脚本和说明已提供，本次没有 Linux 执行环境；不能宣称已验证。
- **真实 FreeSWITCH 联调**：本次没有提供目标、专用账号或拨号计划，未读取参考项目的真实配置，也未向外部 FreeSWITCH 发包。
- **服务器侧转接成功、桥接、会议混音**：对应代码、XML、JSON 场景和验收步骤已交付；仍需在用户授权的实例验证。原生 REFER 拒绝测试不能证明服务器成功转接；RMS 非零不能单独证明会议混音正确。

OpenSpec 的跨平台验证和真实 FreeSWITCH 验证任务因此保留未勾选。其余可在本机完成的实现与验证任务已完成，未归档变更。

## 交付核对

入口是严格 CLI/JSON 与鉴权后的本地 API；账号数据来自指定环境，token 本地私有保存；SIP digest/TLS 使用上游栈，RTP 明确限制在实验环境。权限限定到实验操作者和受限端点，无 shell/ESL 通用控制、自动上传或任意文件下载。日志采用固定字段，不接收原始异常或协议文本；录音显式开启，路径、格式、大小和权限受限。原生对象由 owner 线程管理并接受进程级超时回收。依赖和构建身份已记录，真实服务器与跨平台项目保持待验收状态。
