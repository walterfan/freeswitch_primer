# Spec Delta

## Purpose

限定 FreeSWITCH 自动编码代理能动什么、不能动什么：隔离工作区、禁止外发操作、保护用户已有的分支和改动、密钥和运行时网络边界，使一次失败或越界的运行不会破坏用户环境或泄露数据。

## ADDED Requirements

### Requirement: Work happens in an isolated worktree
Each run SHALL create a new git worktree and a new local branch from a recorded base commit of the upstream checkout. The user's existing branches, working tree, and uncommitted changes MUST NOT be modified, stashed, reset, or checked out.

#### Scenario: User checkout has uncommitted changes
- **WHEN** the upstream checkout has a dirty working tree on branch `learn`
- **THEN** the run still uses a separate worktree and, after the run, `learn` and its uncommitted changes are unchanged

#### Scenario: Branch name collision
- **WHEN** the generated branch name already exists
- **THEN** the run picks a new unique name and never overwrites or force-moves the existing branch

### Requirement: No outward-facing actions
The workflow MUST NOT push branches, open pull requests or issues, post comments, or send data to services other than the coding model already used by the client. Fetching from the checkout's existing remotes is allowed only when the user requests a fresh base.

#### Scenario: Agent attempts to push
- **WHEN** a step would run `git push` or create a pull request
- **THEN** the workflow refuses the step and records it in the report

### Requirement: Discarding a run is always possible
The report SHALL include the exact commands to remove the run's worktree and branch, and removing them MUST leave the upstream checkout as it was before the run.

#### Scenario: User discards a run
- **WHEN** the user runs the discard commands from the report
- **THEN** the worktree directory and run branch are gone and the checkout's other branches and files are unchanged

### Requirement: Protected paths and content
The workflow MUST NOT add files under upstream `conf/vanilla`, edit a running instance's compiled `freeswitch.xml.fsxml`, modify build-system files unless the plan names them, or commit credentials, TLS keys, SIP/ESL passwords, or SignalWire tokens.

#### Scenario: Plan does not name build files
- **WHEN** an iteration edits `configure.ac` or a `Makefile.am` not listed in the plan
- **THEN** the diff hygiene gate fails and the change is not committed

### Requirement: Secrets and logs stay local and redacted
Evidence and reports SHALL store only redacted log excerpts; SIP passwords, ESL passwords, tokens, and full SIP message bodies MUST NOT appear. Evidence directories MUST be created with owner-only permissions and be excluded from version control.

#### Scenario: Gate log contains a password
- **WHEN** a gate's raw output includes a configured SIP or ESL password
- **THEN** the stored excerpt replaces it with a redaction marker

### Requirement: Runtime verification is confined to an isolated lab
The runtime gate SHALL operate only on a FreeSWITCH instance the user configured as a lab, reachable on loopback or an explicitly allowed private address, and MUST NOT change system services, firewall rules, or other instances.

#### Scenario: Configured instance is on a public address
- **WHEN** the lab target resolves to a non-loopback, non-allowed address
- **THEN** the runtime gate refuses to run and reports `not_run` with the reason
