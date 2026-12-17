# Spec Delta

## Purpose

定义 FreeSWITCH 自动编码流程使用的确定性门禁：哪些检查会运行、如何根据改动选择、如何判定通过，以及每次执行留下什么证据，使成败由可复现的命令结果而非代理自述决定。

## ADDED Requirements

### Requirement: Gates are deterministic commands
Each gate SHALL be a non-interactive command with a bounded timeout whose pass/fail is decided by exit status and documented output checks. Gates MUST NOT require an LLM to judge their result and MUST be runnable by a human with the same inputs.

#### Scenario: Human reruns a gate
- **WHEN** a user runs the gate entry point with the worktree path and gate name from a report
- **THEN** the same pass/fail outcome is reproduced without the agent

### Requirement: Diff hygiene gate
The diff hygiene gate SHALL fail when the change, relative to the run's base commit, touches files outside the planned scope without justification, adds trailing whitespace or mixed indentation, deviates from the upstream clang-format style on changed lines, adds files under `conf/vanilla`, or contains strings that match secret patterns.

#### Scenario: Unplanned file changed
- **WHEN** the diff modifies a file not listed in the plan's expected files
- **THEN** the gate fails and names the file

#### Scenario: Secret-like string added
- **WHEN** an added line matches a private-key header or a token pattern
- **THEN** the gate fails without echoing the matched value

### Requirement: Build gate
The build gate SHALL build the targets affected by the change (libfreeswitch for core files, the module directory for module files) in the worktree and fail on a non-zero build status. New compiler warnings in changed files MUST be reported.

#### Scenario: Module-only change
- **WHEN** only files under one `src/mod/<category>/mod_<name>/` change
- **THEN** the gate builds that module and does not rebuild unrelated modules

#### Scenario: Tree not configured
- **WHEN** the worktree has never been configured
- **THEN** the gate reports `not_run` with the missing prerequisite instead of failing the task as a code error

### Requirement: Unit test gate
The unit test gate SHALL run the upstream unit tests related to the change, selected from `tests/unit` and the touched module's own test directory, and SHALL also run any test added by the change. It MUST fail when any selected test fails and MUST report which tests were selected.

#### Scenario: New test added
- **WHEN** the change adds a test program under `tests/unit`
- **THEN** that test is built and run in the gate and its result appears in the evidence

#### Scenario: No related test exists
- **WHEN** no existing test covers the touched files and the change adds none
- **THEN** the gate reports `not_run` with reason "no related tests", and the report flags missing coverage

### Requirement: Optional SIP runtime gate
The SIP runtime gate SHALL, when an isolated installed FreeSWITCH and the SIP Lab are available, install the built change into that instance, restart it, confirm it is up, and run the SIP Lab scenarios selected for the task. It MUST report `not_run` when prerequisites are missing and MUST never target a non-loopback or production instance by default.

#### Scenario: Prerequisites present
- **WHEN** the lab instance answers `status` and the SIP Lab native binding is built
- **THEN** the gate runs the selected scenarios and passes only if each scenario run reports success

#### Scenario: Prerequisites missing
- **WHEN** the lab instance is not running or the SIP Lab native binding is absent
- **THEN** the gate result is `not_run` with the missing item named, never `pass`

### Requirement: Evidence is structured and complete
Every gate execution SHALL write a versioned JSON record with gate name, status (`pass`, `fail`, `not_run`, `error`), command, exit code, duration, base and head commits, and a bounded, redacted log excerpt, under a per-run evidence directory. A run summary MUST aggregate the latest record of each selected gate.

#### Scenario: Gate times out
- **WHEN** a gate exceeds its timeout
- **THEN** its process is terminated and the record shows status `error` with reason timeout and the elapsed duration
