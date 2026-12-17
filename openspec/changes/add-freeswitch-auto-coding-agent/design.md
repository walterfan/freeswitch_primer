# Design

## Context

动机见 proposal.md。影响设计的现状：

- 上游 checkout 在 `~/workspace/rtc/freeswitch`，当前分支 `learn` 有未提交文件，已用 `./configure --prefix=$HOME/fs --disable-fhs --with-modinstdir=$HOME/fs/mod ...`（Homebrew include/lib 路径）配置并完整构建。`$HOME/fs` 同时是本仓库 `snippet/`、`tutorial/module/` 默认链接的安装目录。
- 上游自带 `AGENTS.md`、`.clang-format`、`tests/unit/`（`switch_test.h` 框架，`make print_tests` 列出测试，`tests/unit/test.sh <name>` 运行单个测试）和 mod_sofia 的 `test/` 目录。
- 本机有 `clang-format`、`git-clang-format`，无 `ccache`。
- 本仓库已有：PKB AI 阅读指南（三轮阅读法）、SIP Lab（`tool/`，`fs-sip-test run` 输出 JSON 报告和稳定退出码，含 `tool/examples/freeswitch/sip-lab.xml` 实验拨号计划）、多客户端 skill 镜像目录（`.claude/`、`.agents/`、`.cursor/`、`.opencode/`）。
- 编码模型由运行 skill 的客户端提供，本仓库不引入 LLM SDK。

## Goals / Non-Goals

**Goals:**

- 代理负责“读、计划、改”，确定性脚本负责“判”；同一门禁命令人类可直接复跑。
- 失败或中止的运行对用户的 checkout 和 `$HOME/fs` 安装零影响。
- 第一次可用即覆盖 core 与单模块改动的“构建 + 单元测试”闭环；SIP 运行时门禁在环境具备时加入。

**Non-Goals:**

- 不做通用的多仓库编码代理；只服务 FreeSWITCH 上游树。
- 不实现自有 agent loop/调度器；迭代由客户端中的 skill 指令驱动，脚本只提供状态与判定。
- 不优化全量构建速度（不引入分布式构建或预编译缓存服务）。

## Decisions

### D1. Skill + 确定性 CLI，而非独立代理程序

skill（`.claude/skills/fs-auto-code/SKILL.md`）描述流程：接收任务 → 读上下文 → 计划 → 循环（改 → `fs-gate run`）→ 提交 → 报告。所有判定和副作用较大的操作（建 worktree、跑门禁、提交、丢弃）放进 `agent/` 下的 CLI。

- 备选：Claude Agent SDK 程序。被否：需要 API key 和自有运行时，与用户选择的“由客户端提供模型”冲突，也让其他 AGENTS.md 客户端无法复用。
- 备选：纯 skill 文本、无脚本。被否：成败只能靠代理自述，违背“由证据判定”。

### D2. CLI 用 Python 3.11 标准库实现，测试用 unittest

`agent/` 是一个无第三方依赖的 Python 包，入口 `agent/bin/fs-agent`（子命令 `start`、`gate`、`summary`、`commit`、`discard`）。测试用 `python3 -m unittest`，与 `tutorial/` 的内容契约测试一致。

- 备选：放进 `tool/` 的 uv 项目。被否：`tool/` 是 SIP Lab，AGENTS.md 要求其自包含；门禁不需要 FastAPI/PJSUA2。
- 备选：纯 bash。被否：JSON 证据、超时、脱敏和路径映射在 bash 里难以测试。

### D3. 每次运行一个 git worktree，独立安装前缀

`fs-agent start` 从用户指定的 base（默认上游 checkout 的 `HEAD` 提交，不是工作区）执行 `git worktree add -b agent/<yyyymmdd>-<slug>[-n] <root>/<run-id> <base>`，worktree 根目录默认 `~/workspace/rtc/freeswitch-agent/`，与 checkout 同级但不在其内部。分支名冲突时递增后缀，从不 `-B`/`--force`。

worktree 首次构建时复用主 checkout `config.log` 中记录的 configure 参数，但把 `--prefix` 与 `--with-modinstdir` 改为专用实验前缀（默认 `$HOME/fs-agent`），以免 `make install` 覆盖 `$HOME/fs`。

实现中确认的细节：

- `config.log` 中的 `CONFIGURE_CFLAGS`/`CONFIGURE_CXXFLAGS`/`CONFIGURE_LDFLAGS` 是 configure **派生**出来传给子 configure 的值（因 `config.status --recheck` 出现在调用行），重放无效，因此丢弃；编译参数来自环境变量。
- `configure.ac` 在 macOS 上会**追加** `-I/opt/homebrew/include`、`-L/opt/homebrew/lib`，而 Homebrew 的 `include/openssl` 可能指向 OpenSSL 4，导致 `DTLSv1_method` 检查失败。检测到 `/opt/homebrew/opt/openssl@3` 时，在运行环境中把它放到 `CPPFLAGS`/`LDFLAGS` 最前并设置 `PKG_CONFIG_PATH`（记录在 `run.json` 的 `configure.env`）。
- 永不在主 checkout 中运行 `make`（包括 `make print_tests`）：autotools 产物比 `Makefile.am` 旧时任何 `make` 都会重跑 configure。测试列表从 `Makefile.am` 解析。

- 备选：直接在主 checkout 新建分支。被否：主 checkout 有未提交文件，切分支会触碰用户状态。
- 备选：共享主 checkout 的构建产物（VPATH/符号链接）。被否：autotools 生成的 libtool 文件含绝对路径，共享易产生错链；可靠性优先于速度。

### D4. 运行目录与证据

每次运行的状态在 `<worktree>/.fs-agent/`（目录内 `.gitignore` 为 `*`，权限 0700）：`run.json`（任务、base、分支、计划文件列表、预算）、`evidence/<iter>/<gate>.json`、`summary.json`、`report.md`。证据 schema 版本化（`schema: 1`），字段与 spec 一致；日志摘录限制为最后 200 行、每行 500 字符，经脱敏后写入。

脱敏规则：已知环境变量（`FS_SIP_PASSWORD*`、ESL 密码、`*_TOKEN`）的值、PEM 私钥块、`Authorization:` 头、SIP 消息体替换为 `[REDACTED]`。

### D5. 门禁选择由改动路径决定

`fs-agent gate auto` 根据 `git diff --name-only <base>...HEAD` 和工作区改动选择门禁：

| 改动路径 | 构建目标 | 单元测试 |
| --- | --- | --- |
| `src/*.c`、`src/include/**` | `make libfreeswitch.la` | 与源文件同名的 `tests/unit/<name>`；若无则 `print_tests` 中名称前缀匹配的测试 |
| `src/mod/<cat>/mod_<x>/**` | `make -C src/mod/<cat>/mod_<x>` | 该模块 `test/` 下的测试程序（如有） |
| `tests/unit/*.c` 新增/修改 | `make -C tests/unit <name>` | 该测试本身 |
| 其他（文档、脚本） | 不构建 | 不运行，记为 `not_run` 并说明 |

`diff-hygiene` 永远运行：计划范围比对、`git diff --check`、`git clang-format --diff <base>` 只检查改动行、`conf/vanilla/` 新增文件、`configure.ac`/`Makefile.am` 未在计划中、密钥模式。

### D6. SIP 运行时门禁通过 SIP Lab 的 CLI

门禁条件全部满足才运行：`$HOME/fs-agent/bin/fs_cli -x status` 返回以 `UP` 开头的行；`tool/` 原生绑定可用（`fs-sip-test doctor` 退出 0）；实验目标地址是 loopback 或用户在 `run.json` 中显式允许的私有地址。运行时 `make install`（仅装到实验前缀）→ 仅针对该前缀的 pid 文件重启实例 → 等待 `status` → `uv run --project tool --frozen --env-file tool/.local/lab.env fs-sip-test run <scenario>`，每个场景退出码 0 才算通过。场景由计划选定，默认 `tool/examples/register.json`、`call.json`、`echo-media.json`。

- 备选：在门禁内用 sipp。被否：上游 sipp 测试依赖额外安装；SIP Lab 已在本仓库验证过并有脱敏报告。

### D7. 循环预算与卡死检测在 CLI 中记录、由 skill 遵守

`run.json` 记录 `max_iterations`（默认 6）、`max_minutes`（默认 90，不含首次全量构建）、`max_repeat_failures`（默认 2）。`fs-agent gate` 每次执行把迭代号和失败签名（门禁名 + 归一化的首个错误行哈希）写入证据，超限时返回专用退出码 4，skill 必须停止。

### D8. 提交与禁止操作

`fs-agent commit` 只在 `summary.json` 中所有选定门禁为 `pass` 时提交，提交信息格式遵循上游 `docs/SubmittingPatches`（`[mod_x] summary` 首行，正文写动机与验证）。CLI 不提供 push 子命令；skill 指令明确禁止 `git push`、`gh pr`；额外防护只写一条分支级配置 `branch.<agent 分支>.pushRemote=fs-agent-no-push`，裸 `git push` 因此失败，删除分支时 git 自动移除该配置。不启用 `extensions.worktreeConfig`、不改共享的 `info/exclude`：二者都会修改用户 checkout 的共享配置。运行状态目录 `.fs-agent/` 内放一个内容为 `*` 的 `.gitignore` 实现自忽略。`commit` 还比对工作区指纹（相对 base 的 diff 加未跟踪文件内容），门禁通过后若代码又被修改则拒绝提交。

## Risks / Trade-offs

- [上游 `.gitignore` 不覆盖全部构建产物，fork 甚至跟踪了生成文件（如 mod_amr 的 libtool 包装脚本 `test/test_amr`），构建会让它们看起来像越界改动、使指纹变化并被提交] → 每次构建前后对“相对 base 有差异的路径”做内容快照，构建期间新出现或被改写的路径记为构建产物（`.fs-agent/build-products.txt`），从改动列表、diff 卫生、指纹和提交中排除；`commit` 只 `git add` 已验证的改动路径。代价：若代理恰好修改了构建产物路径，该改动会被忽略。
- [fork 的 `.gitignore` 忽略了仍含被跟踪源文件的目录（实测：用户 fork 第 1 行 `tests/unit/`），普通 `git add` 拒绝这些路径] → `commit` 对已跟踪路径用 `git add -u`，只对新文件用 `git add`。代价：在被忽略目录下**新建**的文件不会出现在改动列表中，需要用户调整 `.gitignore` 或手工添加。
- [首次全量构建因系统库升级在无关模块失败（实测：Homebrew FFmpeg 头文件使 mod_av 在 `-Werror` 下失败）] → 若 libfreeswitch 已生成且错误行不涉及改动文件，记为环境问题写入 `.fs-agent/initial-build.json` 并继续定向构建，build 证据的 `details.initial_full_build` 中可见；核心未生成或错误涉及改动文件时仍记 `fail`。

- [首次 worktree 构建需完整 bootstrap + configure + make，可能数十分钟] → 预算不计首次构建；`fs-agent start --reuse <worktree>` 允许在同一 base 上复用一个已构建的空闲 worktree（新分支），复用前校验工作区干净。
- [复制的 configure 参数在新路径下失效（如 Homebrew 路径变化）] → configure 失败时构建门禁报 `not_run` 并给出原命令，不把环境问题当代码错误。
- [按文件名匹配单元测试会漏掉间接相关的测试] → 报告中列出所选测试与“未覆盖”提示；用户可在计划中追加测试名。
- [实验实例与 `$HOME/fs` 实例同时运行时端口冲突（5060/8021）] → 运行时门禁先检测端口占用者是否属于实验前缀，否则 `not_run`；不杀非实验前缀的进程。
- [脱敏基于模式，可能遗漏] → 证据只保留有限行数；`.fs-agent/` 不入库；报告提醒共享前人工复查。
- [代理忽略 skill 中的停止指令] → 退出码 4 与 `commit` 拒绝构成硬约束；即便代理继续修改，也无法在门禁未过时提交。

## Migration Plan

纯新增，无迁移。回滚：删除 `agent/`、新 skill 及其镜像、文档入口和 Makefile 目标；已有运行可用各自报告中的丢弃命令清理 worktree 与分支。

## Open Questions

- mod_sofia `test/` 等模块测试的标准调用方式（`make check` 还是直接执行测试程序）在实现时对照上游 Makefile 确认，不影响门禁接口。
- 默认 SIP 场景集是否要为特定模块（如 mod_conference）扩展映射，可在首版后按使用情况补充。
