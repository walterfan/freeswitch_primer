# Tasks

## 1. 包骨架

- [x] 1.1 新建 `agent/`：标准库 Python 3.11 包、`agent/bin/fs-agent` 入口（子命令 `start`、`gate`、`summary`、`commit`、`discard` 先给出 help 与参数校验）、`agent/tests/` unittest 目录；验证 `python3 agent/bin/fs-agent --help` 列出全部子命令，`python3 -m unittest discover -s agent/tests` 可运行且无第三方依赖。
- [x] 1.2 在根 `Makefile` 增加 `agent-test` 目标并加入 `make help`；验证 `make agent-test` 执行 1.1 的测试。

## 2. 运行生命周期与隔离

- [x] 2.1 实现 `fs-agent start`：校验 checkout（git 仓库、存在 `src/switch.c`）、记录 base 提交、按 `agent/<yyyymmdd>-<slug>[-n]` 生成唯一分支、在默认 `~/workspace/rtc/freeswitch-agent/<run-id>` 创建 worktree、写 `run.json` 与预算默认值；用临时 git 仓库测试覆盖路径错误、非 FreeSWITCH 树、分支重名递增、主工作区有未提交改动时其分支与文件不变。
- [x] 2.2 在 worktree 内建立 `.fs-agent/`（0700）并写入 `.git/info/exclude`，设置 `push.default=nothing` 与不存在的 `remote.pushDefault`；测试验证目录权限、`git status` 不显示 `.fs-agent/`，`git push` 在 worktree 中失败。
- [x] 2.3 实现从主 checkout `config.log` 提取 configure 参数并把 `--prefix`、`--with-modinstdir` 改写到实验前缀（默认 `$HOME/fs-agent`）；用本机 `config.log` 样例的单元测试验证改写结果不含 `$HOME/fs` 前缀且保留其余参数。
- [x] 2.4 实现 `fs-agent start --reuse <worktree>`（校验干净后在同一 base 上建新分支）与 `fs-agent discard`（移除 worktree 与运行分支，打印等效 git 命令）；测试验证 discard 后主 checkout 的分支列表与文件与运行前一致，脏 worktree 拒绝复用。
- [x] 2.5 编写 `agent/README.md` 的“运行与清理”一节；按文档在临时仓库执行 start → discard 验证命令可复现。

## 3. 证据、脱敏与预算

- [x] 3.1 定义 schema 1 证据记录与 `summary.json` 聚合（每个门禁取最新记录）；单元测试覆盖 `pass`/`fail`/`not_run`/`error` 及缺失门禁时 summary 判定为未完成。
- [x] 3.2 实现门禁进程执行器：超时终止、退出码、耗时、日志尾部截断（200 行 × 500 字符）；测试用 sleep/大量输出的假命令验证超时记为 `error`、截断生效。
- [x] 3.3 实现脱敏（已知密码/令牌环境变量值、PEM 私钥块、`Authorization:` 头、SIP 消息体）；用合成敏感值测试证据与报告中不出现原值。
- [x] 3.4 实现迭代计数、`max_iterations`、`max_minutes`、`max_repeat_failures` 与失败签名；测试验证超限时 `fs-agent gate` 返回退出码 4 且记录原因。

## 4. 静态与构建、单元测试门禁

- [x] 4.1 实现 `diff-hygiene` 门禁：计划范围比对、`git diff --check`、`git clang-format --diff <base>` 仅查改动行、`conf/vanilla/` 新增、未列入计划的 `configure.ac`/`Makefile.am`、密钥模式（失败时不回显匹配值）；用临时仓库逐项构造正负例测试。
- [x] 4.2 实现路径→门禁选择（design D5 表）；单元测试覆盖 core 文件、头文件、单模块、`tests/unit` 新增测试、仅文档改动五类输入。
- [x] 4.3 实现 `build` 门禁（`make libfreeswitch.la` / `make -C <moddir>` / `make -C tests/unit <name>`），未 configure 时先按 2.3 参数 bootstrap+configure，失败则 `not_run` 并给出原命令；在真实 worktree 上对 mod_sofia 单文件改动验证只构建该模块。
- [x] 4.4 对照上游 `tests/unit/Makefile.am`、`tests/unit/test.sh` 和 `src/mod/endpoints/mod_sofia/test/` 的 Makefile 确认单个测试与模块测试的调用方式，实现 `unit` 门禁（同名测试、前缀匹配、模块 `test/`、新增测试）；在真实 worktree 上运行一个现有 `tests/unit` 测试并记录 pass 证据，无相关测试时记 `not_run` 并提示覆盖缺失。
- [x] 4.5 实现 `fs-agent gate auto` 串联选择结果；在 `agent/README.md` 记录各门禁的复跑命令，并按文档复跑一次 4.3/4.4 的门禁得到相同结果。

## 5. SIP 运行时门禁

- [x] 5.1 实现前置检查：实验前缀 `fs_cli -x status` 以 `UP` 开头、`fs-sip-test doctor` 退出 0、目标地址为 loopback 或 `run.json` 允许的私有地址、5060/8021 端口占用者属于实验前缀；单元测试用假命令覆盖每个缺失项得到 `not_run` 与具体原因、公网地址被拒。
- [x] 5.2 实现 `make install`（仅实验前缀）→ 按实验前缀 pid 文件重启 → 等待 `status` → 逐个执行计划中的 `fs-sip-test run` 场景（默认 register/call/echo-media），任一非 0 即 `fail`；在具备实验实例时实测一次并记录证据，不具备时在 VALIDATION 记录为未运行。
- [x] 5.3 在 `agent/README.md` 写明实验实例准备（独立前缀、`tool/examples/freeswitch/sip-lab.xml`、`tool/.local/lab.env`）与端口冲突处理；核对文档中不含真实凭据。

## 6. 提交与报告

- [x] 6.1 实现 `fs-agent commit`：仅当 `summary.json` 全部选定门禁为 `pass` 时提交，信息遵循上游 `docs/SubmittingPatches` 格式；测试验证有 `fail`/`not_run`(选定门禁)/缺失时拒绝提交且不改动索引。
- [x] 6.2 实现 `fs-agent summary` 生成 `report.md`：任务、计划、改动文件、各门禁结果与证据路径、未运行门禁及原因、审阅与丢弃命令；用固定证据样例做快照测试。

## 7. Skill 与文档入口

- [x] 7.1 编写 `.claude/skills/fs-auto-code/SKILL.md`：任务接收与澄清、上游 AGENTS.md + PKB 三轮阅读并记录来源、计划与验收标准先展示、循环只依据 `fs-agent gate` 结果、退出码 4 必须停止、禁止 push/PR、结束时输出报告；用 `skill-quality` 或人工清单核对每条 spec 要求在 skill 中都有对应步骤。
- [x] 7.2 将 skill 镜像到 `.agents/skills/`、`.cursor/skills/`、`.opencode/skills/`；用 `diff -r` 验证四份内容一致。
- [x] 7.3 更新 `AGENTS.md`、`CLAUDE.md`（目录表、命令、`agent/` 规则）和 `man/7.appendix/5.ai/01-ai-guide.md`（自动编码入口）；运行 `make -C man pkb-check-links` 通过。

## 8. 端到端验证

- [x] 8.1 在 `~/workspace/rtc/freeswitch` 上用一个小任务（例如为某个 `switch_*` 工具函数补一个 `tests/unit` 用例）完整跑一次 skill：记录计划、迭代证据、本地提交与报告；验证主 checkout 的 `learn` 分支与未提交文件、`$HOME/fs` 安装均未变化，且没有任何 push。
- [x] 8.2 故意制造一次无法通过的门禁，验证预算/卡死停止、不提交、报告标注未完成；随后用报告中的丢弃命令清理并确认 checkout 恢复原状。
- [x] 8.3 运行 `openspec validate add-freeswitch-auto-coding-agent --strict`、`make agent-test` 与 `graphify update .`，在 `agent/README.md` 的验证记录中写明已运行与未运行（如 SIP 运行时门禁）的项目。
