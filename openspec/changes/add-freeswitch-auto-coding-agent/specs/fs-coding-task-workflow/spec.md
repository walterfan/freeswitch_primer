# Spec Delta

## Purpose

把一个 FreeSWITCH 编码任务从接收、上下文收集、计划、迭代修改到本地分支交付组织成固定流程，使 AI 编码代理在上游源码上的工作可重复、有边界、可审阅。

## ADDED Requirements

### Requirement: Task intake is explicit
The workflow SHALL accept one coding task per run as a natural-language description, a local task file, or a GitHub issue reference, plus the path of the upstream FreeSWITCH checkout. It MUST refuse to start when the checkout path does not exist, is not a git repository, or does not look like a FreeSWITCH tree.

#### Scenario: Checkout path is wrong
- **WHEN** the given checkout lacks `src/switch.c` or is not a git repository
- **THEN** the run stops before any edit, explains which check failed, and creates no worktree or branch

#### Scenario: Task is too vague to scope
- **WHEN** the task gives no target behavior, component, or reproducible symptom
- **THEN** the workflow asks the user for the missing detail instead of guessing a scope

### Requirement: Context is gathered before editing
Before the first edit, the workflow SHALL read the upstream checkout's own agent instructions, the PKB pages that the AI reading guide prescribes for the touched area, and the source files involved, and SHALL record which sources it used. It MUST NOT edit code before this step completes.

#### Scenario: Module change
- **WHEN** the task touches `src/mod/endpoints/mod_sofia/`
- **THEN** the recorded context includes the upstream agent instructions, the PKB SIP workflow and tech-stack pages, and the mod_sofia files read

### Requirement: Plan and acceptance criteria precede changes
The workflow SHALL produce a short plan stating the files expected to change, assumptions, acceptance criteria, and the gates that will verify them, and SHALL show it to the user before editing. Gates that cannot run in the current environment MUST be named as such in the plan.

#### Scenario: Runtime gate unavailable
- **WHEN** no installed isolated FreeSWITCH is detected
- **THEN** the plan lists the SIP runtime gate as not available and the acceptance criteria do not depend on it silently

### Requirement: Iteration loop is budgeted
The workflow SHALL repeat edit-then-gates until all selected gates pass or a budget is exhausted. The budget MUST cap iterations and wall-clock time, with defaults that the user can lower or raise per run. Each iteration MUST record the gate results it observed.

#### Scenario: Budget exhausted
- **WHEN** the iteration cap is reached with a gate still failing
- **THEN** the loop stops, leaves the worktree with the last attempt uncommitted, and the report marks the task as not completed with the failing gate's evidence

#### Scenario: Same failure repeats
- **WHEN** the same gate fails with the same error signature in consecutive iterations beyond the configured repeat limit
- **THEN** the loop stops early and reports that it is stuck rather than continuing to spend budget

### Requirement: Success is decided by gate evidence only
The workflow SHALL declare a task complete only when every selected gate reports pass in the latest evidence. The agent's own statement that code works MUST NOT substitute for gate evidence.

#### Scenario: Agent claims success without evidence
- **WHEN** the latest evidence lacks a result for a selected gate
- **THEN** the task is reported as not completed and the missing gate is named

### Requirement: Delivery is a local commit plus a report
On success, the workflow SHALL commit the change on the run's local branch with a message following the upstream patch conventions, and SHALL produce a human-readable report with the task, plan, files changed, gate results, gates not run, and how to review or discard the branch.

#### Scenario: Successful run
- **WHEN** all selected gates pass
- **THEN** exactly one local branch holds the commit(s), the report lists each gate as pass with its evidence path, and nothing is pushed
