# Proposal

## Why

在上游 FreeSWITCH 源码（本机 `~/workspace/rtc/freeswitch`）上用 AI 编码代理改代码时，目前每次都要人工交代 PKB 阅读顺序、构建命令、单元测试入口和 SIP 验证方式，结果是否真的通过也只能靠代理自述。本仓库已经有 PKB（`man/`）、AI 阅读指南（`man/7.appendix/5.ai/01-ai-guide.md`）和 SIP Lab（`tool/`），可以把它们串成一个可重复的“任务 → 修改 → 构建 → 测试 → 运行时验证 → 本地分支”闭环，并让每一步都留下可检查的证据。

## What Changes

- 新增一个 Claude Code skill（并镜像到其他 AGENTS.md 客户端的 skill 目录），接收一个 FreeSWITCH 编码任务（自然语言描述，或 GitHub issue/本地任务文件），按 PKB 三轮阅读法收集上下文，给出范围和验收标准后再动手。
- 在上游 checkout 中为每个任务建立独立的 git worktree 和本地分支，在其中循环执行“修改 → 门禁”，直到全部门禁通过或预算（迭代次数、时间）耗尽。
- 新增确定性的门禁脚本，代理只能读取脚本结果来判断成败：diff 卫生（范围、空白、改动行的 clang-format、疑似密钥）、受影响目标的构建、相关单元测试（`tests/unit`、模块自带测试），以及可选的 SIP Lab 运行时验证（对隔离的已安装 FreeSWITCH 执行 `fs-sip-test` 场景）。
- 每次运行输出结构化证据（每个门禁的命令、退出码、耗时、日志摘要）和一份人类可审阅的总结；未执行的门禁明确标记为“未运行”，不得记为通过。
- 门禁通过后在本地分支上按上游 `docs/SubmittingPatches` 风格提交；**不 push、不开 PR、不修改上游 checkout 的原有分支和未提交改动**。
- 在 `AGENTS.md`、`CLAUDE.md` 和 PKB AI 指南中补充入口说明。

## Capabilities

### New Capabilities

- `fs-coding-task-workflow`: 任务接收、上下文收集、计划与验收标准、迭代循环与预算、停止条件和最终交付（本地分支 + 总结）。
- `fs-coding-verification-gates`: 确定性门禁的定义、选择规则、执行方式与证据格式，包括 diff 卫生、构建、单元测试和可选 SIP 运行时验证。
- `fs-coding-safety-boundaries`: 工作区隔离、禁止的操作（push/PR/改动用户分支）、禁止修改的路径和内容、密钥保护与运行时网络边界。

### Modified Capabilities

无。当前 OpenSpec 主规格为空。

## Impact

- 新增：本仓库 `agent/`（门禁脚本、证据 schema、测试），`.claude/skills/` 下的新 skill 及其在 `.agents/skills/`、`.cursor/skills/`、`.opencode/skills/` 的镜像；更新 `AGENTS.md`、`CLAUDE.md`、`man/7.appendix/5.ai/01-ai-guide.md` 和根 `Makefile`（入口目标）。
- 外部依赖：上游 FreeSWITCH checkout 必须已能 `./configure && make`（含 Sofia-SIP、libks、SpanDSP 等外部库）；运行时门禁需要已安装的隔离 FreeSWITCH 实例和 `tool/` 已构建的 PJSUA2。缺失时对应门禁报告“未运行”。
- 代理本身不带 LLM 运行时或 API key，编码模型由运行 skill 的客户端提供。
- 不修改上游 FreeSWITCH 的源码结构或构建系统；不向上游 `conf/vanilla` 添加文件。
- 首版不包含：自动 push/PR、多任务并发、CI 集成、跨平台（首批 macOS/Linux）、对 Windows 构建（`.sln`）的验证。
