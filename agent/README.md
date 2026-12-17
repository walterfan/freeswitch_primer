# fs-agent：FreeSWITCH 自动编码代理的确定性工具

`fs-agent` 是 `fs-auto-code` skill 背后的命令行工具。代理负责阅读、计划和修改代码；**是否完成只由本工具的门禁结果决定**。每个门禁都是可由人直接复跑的命令，结果写成带版本号的 JSON 证据。

- 只服务上游 FreeSWITCH 源码树（本机默认 `~/workspace/rtc/freeswitch`）。
- 每次运行使用独立的 git worktree 和本地分支 `agent/<日期>-<slug>`，**不修改你的 checkout、不 push、不开 PR**。
- 只依赖 Python 3.11+ 标准库、git，以及构建 FreeSWITCH 本身所需的工具链。

规格与设计：[`openspec/changes/add-freeswitch-auto-coding-agent/`](../openspec/changes/add-freeswitch-auto-coding-agent/)。

## 1. 运行与清理

```bash
# 在仓库根目录
FS=agent/bin/fs-agent

# 1) 为任务创建隔离 worktree（从 checkout 的 HEAD 提交分出，不读取工作区改动）
$FS start --checkout ~/workspace/rtc/freeswitch --task "为 switch_utils 的 xxx 补单元测试"
#   也可以 --task-file task.md 或 --issue owner/repo#123
#   输出 JSON：worktree、branch、base、lab_prefix 和丢弃命令

WT=~/workspace/rtc/freeswitch-agent/<run-id>

# 2) 记录计划：预期改动文件、验收标准、可选的额外测试与 SIP 场景
$FS plan --worktree "$WT" --files src/switch_utils.c tests/unit/switch_utils.c \
  --summary "..." --acceptance "新增用例覆盖空字符串输入"

# 3) 修改代码后执行一轮门禁（重复直到全部通过或预算用完）
$FS gate auto --worktree "$WT"

# 4) 全部通过后提交到本地分支，并生成报告
$FS commit --worktree "$WT" --subject "[core] Handle empty input in switch_xxx" --body "..."
$FS summary --worktree "$WT"

# 放弃本次运行：删除 worktree 和 agent/ 分支，checkout 其余内容不变
$FS discard --worktree "$WT"
```

要点：

- worktree 默认放在 `~/workspace/rtc/freeswitch-agent/`（`--worktree-root` 可改），不能位于 checkout 内部。分支名冲突时追加 `-2`、`-3`，从不覆盖已有分支。
- 运行状态在 `<worktree>/.fs-agent/`（权限 0700，目录内 `.gitignore` 为 `*`，不进版本控制，也不修改共享的 `info/exclude`）。
- 推送防护：只给运行分支写一条 `branch.<agent 分支>.pushRemote=fs-agent-no-push`，裸 `git push` 会失败；删除分支时 git 一并删掉这条配置。真正的约束是 skill 规则和本工具不提供任何 push 能力。
- `--reuse <worktree>`：在一个干净、已构建过的旧 worktree 上从同一 base 开新分支，避免重新全量构建；旧运行的证据移到 `.fs-agent/previous/`，不能用来满足新运行。
- `discard` 只接受由 fs-agent 创建、登记在 checkout `git worktree list` 中、分支以 `agent/` 开头的运行；报告里也打印等效的 git 命令。

### 安装前缀与 configure

worktree 第一次构建时复用 checkout `config.log` 里的 configure 参数，但把 `--prefix`、`--with-modinstdir` 改到实验前缀（默认 `$HOME/fs-agent`），确保 `make install` 不会覆盖 checkout 使用的 `$HOME/fs`。若实验前缀与 checkout 的前缀相同，`start` 直接拒绝。

`config.log` 里的 `CONFIGURE_CFLAGS`/`CONFIGURE_CXXFLAGS`/`CONFIGURE_LDFLAGS` 是 configure 派生出来传给子 configure 的值，重放无效，因此丢弃；编译参数来自环境。macOS 上若存在 Homebrew `openssl@3`，fs-agent 在门禁的运行环境里把它放到 `CPPFLAGS`/`LDFLAGS` 最前面并设置 `PKG_CONFIG_PATH`（记录在 `run.json` 的 `configure.env`）：`configure.ac` 会追加 `-I/opt/homebrew/include`，而那里的 `openssl` 可能指向 OpenSSL 4，FreeSWITCH 的 configure 会因 `DTLSv1_method` 检查失败。用 `--openssl-prefix <dir>` 指定其他路径，`--openssl-prefix none` 关闭。

> **不要在你的 checkout 里运行 `make`（包括 `make print_tests`）来“只看看”。** 当 autotools 产物比 `Makefile.am`/`configure.ac` 旧时，任何 `make` 都会重新生成并重跑 configure。fs-agent 从 `Makefile.am` 解析测试列表，只在 worktree 中构建。

### 终端界面（TUI）

```bash
agent/bin/fs-agent tui                      # 默认浏览 ~/workspace/rtc/freeswitch-agent/ 下的运行
agent/bin/fs-agent tui --worktree-root DIR
```

左栏是运行列表（`committed`/`pass`/`fail`/`stale`/`stopped`/`new`），右栏是所选运行的任务、分支、迭代与预算、门禁表（含跳过的门禁）以及后台任务输出。每 5 秒从证据文件刷新一次；对所选运行会比较当前工作区指纹，门禁通过后又改过代码时显示为 `stale`。

| 键 | 动作 |
| --- | --- |
| `j`/`k`、方向键，`Tab` | 移动；在运行列表与门禁表之间切换 |
| `Enter`（门禁表） | 查看该门禁的证据：命令、退出码、details、脱敏日志片段 |
| `v` / `r` / `o` | 相对 base 的 diff / 生成并查看 `report.md` / 本次会话最近任务的完整输出 |
| `g`，`H` `B` `U` `S` | 后台执行 `gate auto`；单独复跑 diff-hygiene / build / unit / sip-runtime |
| `c` | 提交：依次输入主题、正文并确认；门禁未全部通过时直接拒绝（`fs-agent commit` 也会再检查一次） |
| `D` | 丢弃运行：必须输入完整的运行 id 才执行 |
| `x` | 取消运行中的任务（向 fs-agent 发 SIGINT，它会终止正在执行的 make 等子进程，退出码 130） |
| `R`、`?`、`q` | 立即刷新、帮助、关闭视图/退出（有任务在跑时先确认） |

TUI 只是 CLI 的外壳：每个动作都执行 `fs-agent <命令> --worktree <运行>`，状态全部读自证据文件，同一时间只跑一个任务，没有 push 功能。输出中的控制字符会被替换，避免终端转义注入。需要交互式终端（非 TTY 时退出码 2）。

### Web 界面

```bash
make agent-web                              # 等价于 agent/bin/fs-agent web --port 7011
agent/bin/fs-agent web --worktree-root DIR --port 7011
```

启动后在终端打印一次 `http://127.0.0.1:7011/#token=…`，用浏览器打开这个地址。功能与 TUI 相同：左侧运行列表，右侧运行信息、门禁表（每行可看证据、单独复跑）、Run gates（`gate auto`）、Diff、Report、Commit…（输入主题和正文；门禁未全部通过时按钮不可用，CLI 也会再拒绝一次）、Discard…（必须输入运行 id）、取消当前任务，以及实时任务输出。页面每 2–4 秒轮询，数据未变化时不重绘。

安全边界（单个本机用户）：

- 只绑定 loopback（`127.0.0.1`/`::1`/`localhost`），其他 `--host` 直接拒绝。
- 每次启动随机生成令牌，只出现在 URL 片段里（不发给服务器、不写日志）；页面把它存到当前标签页的 `sessionStorage` 并从地址栏移除，之后每个 `/api` 请求带 `X-FS-Agent-Token` 头。进程退出即失效；令牌错误时页面停止轮询并提示重新打开打印的地址。
- 校验 `Host`（防 DNS rebinding）和 `Origin`；POST 只接受 JSON（防 CSRF）；请求体上限 16 KiB。
- 运行只按 id 在 `--worktree-root` 下查找，客户端不能传路径；门禁名在白名单内；API 不返回证据文件路径，证据内容在写入时已脱敏。
- CSP 不允许内联脚本，页面只用 `textContent` 写 DOM；`X-Frame-Options: DENY`、`no-store`。
- 与 TUI 一样，同一时间只跑一个任务，没有 push 功能。

## 2. 门禁

`fs-agent gate auto` 执行一轮（迭代计数 +1）：按改动路径选择门禁，依次运行，把每个门禁的结果写到 `<worktree>/.fs-agent/evidence/<iteration>/<gate>.json`。build 未通过时，unit 与 sip-runtime 记为 `not_run`。

| 门禁 | 何时必需 | 判定 |
| --- | --- | --- |
| `diff-hygiene` | 总是 | 改动都在计划内（目录条目以 `/` 结尾；`configure.ac`、`Makefile.am`、`*.rulesam`、`modules.conf.in` 必须逐个写明）；新增行无行尾空白、缩进中无“空格后跟 tab”；改动行符合 `.clang-format`（`git clang-format --diff <base>`，新文件 `clang-format --dry-run -Werror`；未安装时跳过并在 details 注明）；未在 `conf/vanilla/` 新增文件；无私钥头、GitHub/Slack/AWS/Anthropic/SignalWire 令牌模式（只报文件:行号，不回显内容） |
| `build` | 改动映射到构建目标 | 未 configure 时先 `./bootstrap.sh -j` 和 `./configure <run.json 中的参数>`；首次全量 `make -j`；之后只构建受影响目标：core → `make libfreeswitch.la`，模块 → `make -C src/mod/<cat>/mod_<x>`，`tests/unit/<x>.c` → `make -C tests/unit <x>`。报告改动文件中的新编译警告 |
| `unit` | 找到相关测试 | 与源文件同名的 `tests/unit/<name>`，否则取下划线前缀（至少两段）匹配的测试；模块取其 `Makefile.am` 中的 `TESTS`；加上 `plan --tests`。逐个 `make` 后执行，任一失败即 fail |
| `sip-runtime` | `plan --runtime` | 见第 3 节 |

状态：`pass`、`fail`、`not_run`（未执行，绝不算通过）、`error`（超时等）。configure/bootstrap 失败或 worktree 前缀不是实验前缀记为 `not_run`（环境问题，`details.rerun` 给出原命令）。首次全量构建失败时：若 libfreeswitch 已生成且错误不涉及改动文件（例如系统库升级导致某个无关模块编译失败），记录在 `details.initial_full_build` 并继续定向构建；否则记为 `fail`。

**构建产物**：构建期间新出现或被改写的路径（上游 `.gitignore` 未覆盖的产物，或 fork 里被跟踪的生成文件）记入 `.fs-agent/build-products.txt`，不算改动、不进入指纹、不会被提交。

单独复跑某个门禁（不消耗迭代次数，结果写入当前迭代）：

```bash
agent/bin/fs-agent gate diff-hygiene --worktree "$WT"
agent/bin/fs-agent gate build        --worktree "$WT"
agent/bin/fs-agent gate unit         --worktree "$WT"
agent/bin/fs-agent gate sip-runtime  --worktree "$WT"
```

也可以完全不经过 fs-agent，按证据中的 `command` 在 worktree 里手工复跑；环境变量见 `run.json` 的 `configure.env`。

### 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 所有必需门禁通过 |
| 1 | 有门禁 `fail`/`error` |
| 2 | 参数错误或被拒绝（路径不对、前缀冲突、提交条件不满足等） |
| 3 | 没有失败，但有必需门禁 `not_run` |
| 4 | **停止**：迭代/时间预算耗尽，或同一失败连续出现超过 `max_repeat_failures` 次 |

预算默认 `max_iterations=6`、`max_minutes=90`、`max_repeat_failures=2`，可在 `start` 或 `plan` 时用同名参数调整。计时从第一轮结束后开始（不含首次全量构建）。失败签名是“门禁名 + 第一条错误行（去掉数字和地址）”的哈希。

### 证据与提交

- 每条证据：`schema`、`gate`、`status`、`reason`、`command`、`exit_code`、`duration`、`base`、`head`、`fingerprint`、`iteration`、`log_excerpt`（脱敏后最后 200 行、每行最多 500 字符）、`details`。
- 脱敏：名称含 PASSWORD/SECRET/TOKEN/KEY/PAT 的环境变量值、PEM 私钥块、`Authorization` 类头、`password=` 类键值、整段 SIP 消息。
- `commit` 只在最近一次选择的所有必需门禁都为 `pass`、且证据的 `fingerprint` 与当前工作区（相对 base 的 diff + 未跟踪文件内容）一致时提交；门禁通过后再改代码会被拒绝。提交主题必须是上游风格 `[component] Summary`，正文末尾自动追加门禁结果。

## 3. SIP 运行时门禁与实验实例

只有 `plan --runtime` 时才是必需门禁。前置条件全部满足才执行，否则 `not_run` 并写明缺什么：

1. 实验实例在运行：`$HOME/fs-agent/bin/fs_cli -x status` 以 `UP` 开头。
2. 5060/UDP、8021/TCP 若被占用，占用进程必须是 `$HOME/fs-agent/bin/freeswitch`；不会停止或修改其他实例（例如 `$HOME/fs`）。
3. SIP Lab 原生绑定可用：`uv run --project tool --frozen fs-sip-test doctor` 退出 0（先 `make sip-tools && make sip-native`）。
4. `FS_SIP_HOST`（环境变量或 `tool/.local/lab.env`）解析到 loopback，或解析到 `plan --allow-host` 显式列出的**私有** IP；公网地址无法加入白名单。

执行步骤：确认 worktree 的 `prefix` 是实验前缀 → `make install`（只装到实验前缀）→ `freeswitch -stop` → `freeswitch -nc -nonat` → 等待 `status` 为 UP → 逐个 `fs-sip-test run <scenario>`（默认 `tool/examples/register.json`、`call.json`、`echo-media.json`，可用 `plan --scenarios` 指定），全部退出 0 才算通过。

准备实验实例（只需一次）：

1. 用任一 fs-agent worktree 的构建 `make install`，或用 `--prefix=$HOME/fs-agent` 单独构建一份；不要让它与 `$HOME/fs` 的实例同时监听相同端口。
2. 在实验实例的拨号计划中加入 [`tool/examples/freeswitch/sip-lab.xml`](../tool/examples/freeswitch/sip-lab.xml)（8900 echo、8901 bridge、8902 conference），并创建测试分机。这是实验实例的配置，不是上游 `conf/vanilla` 的改动。
3. 按 [`tool/README.md`](../tool/README.md) 第 2 节在 `tool/.local/lab.env`（权限 0600，不入库）中填写 `FS_SIP_HOST`、`FS_SIP_USER`、`FS_SIP_PASSWORD`、`FS_SIP_TARGET` 等变量。fs-agent 只读取 `FS_SIP_HOST` 做地址检查，其余值由 `fs-sip-test` 自己读取，不会写入证据。

## 4. 验证记录（2026-12-04）

对象：`~/workspace/rtc/freeswitch`（用户 fork，`learn` 分支，base `4432b8a67d`），macOS + Homebrew。

已运行：

| 项目 | 结果 |
| --- | --- |
| `make agent-test`（单元测试，临时 git 仓库 + 假命令） | 93 个测试通过；`ruff check` 无告警（后续加入 TUI 后为 109 个，含 pty 冒烟测试） |
| `openspec validate add-freeswitch-auto-coding-agent --strict` | 通过 |
| 端到端运行 1：为 `switch_strip_commas`/`switch_strip_nonnumerics` 补 `tests/unit/switch_utils.c` 用例 | 首轮全部必需门禁通过：diff-hygiene pass；build pass（bootstrap + configure + 全量构建约 207 s，mod_av 因 Homebrew FFmpeg 失败被记为 `initial_full_build` 环境问题）；unit pass（`PASSED (14/14)`）。提交到本地分支 `agent/20261204-add-unit-tests-for-switch-strip-commas-a`，只含 `tests/unit/switch_utils.c`，无 upstream |
| 构建范围 | 在同一 worktree 给 `mod_sofia.c` 加一行注释：build 只执行 `make -C src/mod/endpoints/mod_sofia` 与 `make -C tests/unit switch_utils`；还原后复跑 |
| 单门禁复跑（第 2 节命令） | `gate build`/`unit`/`diff-hygiene` 复跑结果与 `gate auto` 一致，`summary` 仍为 complete |
| 端到端运行 2：`start --reuse` 后加入必然失败的断言 | 第 1、2 轮退出码 1，第 3 轮同一失败重复 3 次后退出码 4（stuck）；`commit` 被拒绝（退出码 2）；报告为 `NOT COMPLETED — stopped: stuck`；`discard` 删除 worktree 与该运行分支 |
| checkout 未被修改 | 两次运行前后比较 checkout 的 `refs/heads`/`refs/tags`/`refs/remotes`（只多了运行 1 的 `agent/` 分支）、`git status --porcelain`、本地 config（除 `branch.agent/*` 的 pushRemote）均一致；仍在 `learn`；`$HOME/fs` 无新改动；没有 push |

实测中发现并修复：configure 参数中的 OpenSSL 标志无效（改为环境变量固定 openssl@3）；fork 跟踪的生成文件 `test/test_amr`、`test/test_603plus`（改为构建产物排除）；fork 忽略 `tests/unit/` 导致 `git add` 失败（改为 `add -u`）。

未运行：

- **SIP 运行时门禁的真实执行**：本机没有实验实例（`$HOME/fs-agent` 下只有 configure 创建的空目录，没有安装），所以未执行 `make install`/重启/`fs-sip-test`。这条路径只由假命令单元测试（`SipGateRunTest`、`SipPrereqTest`）覆盖。
- clang-format 只在已安装时检查；本次运行已安装。
