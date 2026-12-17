# 依赖、构建与数据边界

Python 的精确解析结果位于 `tool/uv.lock`。应用依赖 FastAPI、Uvicorn、Pydantic、Rich；开发依赖 pytest、httpx、Ruff、Playwright；原生构建组包含 setuptools、wheel、SWIG。全部由 PyPI 经 uv 锁定并校验下载；无外部前端 CDN 或 npm 依赖。

PJPROJECT 2.17 的来源、commit 和 SHA-256 在 `native-source.json`。构建脚本只接受对应的官方源码归档，使用 OpenSSL 3、禁视频与硬件声卡；保留 PJSUA2、G.711、DTMF、音频文件、TLS 等测试能力。最终 wheel 按当前 CPython ABI/平台生成并安装到项目虚拟环境，未上传到包仓库。

PJSIP 2.17 release notes 列出多项安全修复，参见 [官方 release](https://github.com/pjsip/pjproject/releases/tag/2.17)。固定版本不代表永久无漏洞；升级需要重新核对安全公告、更新源码校验值和锁文件并执行原生回归。OpenSSL 版本记录于本地 build-record，不能静默切换到不兼容的 4.x。

上游 PJPROJECT 使用 GPL-2.0-or-later 或商业许可，并包含第三方组件。实际分发绑定或应用时，应随分发产物保留适用的许可证和 notices；参考 [官方许可说明](https://www.pjsip.org/licensing.htm) 及下载源码中的 COPYING/第三方声明。这里不重新许可上游代码，也不复制两个参考项目的内部源码、二进制或配置。

入口和信任边界：CLI/浏览器 → 严格模型 → 本地受控 JSON IPC → 原生进程 → 显式指定的 SIP 服务器。调用者是授权的实验操作者；SIP 消息、远端状态、环境、JSON 和文件都不直接成为日志或任意执行的输入。Web token 授权操作者控制实验端点，不开放任意 shell、ESL 或文件下载接口。

凭据只在已启动进程内读取指定环境变量，不写 effective config。TLS 验证由 PJSIP/OpenSSL 实现，无自制密码学和证书绕过；SIP digest 交给栈处理。RTP 未加密要求显式 lab_mode，不宣称具备生产安全电话功能。
