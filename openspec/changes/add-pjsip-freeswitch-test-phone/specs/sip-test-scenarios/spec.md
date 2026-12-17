# Spec Delta

## Purpose

以可校验的场景描述 SIP 电话回归测试，将操作、等待、断言与报告组织为有明确截止时间的流程，并提供适用于命令行、CI 和人工诊断的一致结果及失败语义。

## ADDED Requirements

### Requirement: CLI preflight is safe and actionable
The tool SHALL provide doctor, check, register, call, answer and run commands with help. Help and structural scenario checking MUST work without the native SIP module installed. Doctor MUST diagnose native-module or ABI problems without network activity or credential disclosure.

#### Scenario: Missing native module
- **WHEN** the native SIP binding is absent
- **THEN** help and structural check remain available, doctor reports an actionable dependency failure, and call execution exits with the environment-error code

### Requirement: Strict declarative scenario input
The tool SHALL accept versioned JSON scenarios with one account, one call role, finite ordered steps and bounded assertions. Unknown fields, unknown operations, invalid URI/control characters, invalid ranges, invalid operation ordering and excessive input size MUST be rejected before network activity. Arbitrary code, shell execution and generic templating MUST NOT be supported.

#### Scenario: Invalid operation ordering
- **WHEN** a scenario requests playback before call/media readiness or contains an unknown operation
- **THEN** structural check identifies the field or step and execution creates no account or transport

#### Scenario: Valid scenario is checked offline
- **WHEN** a schema-version-1 scenario contains supported operations and unresolved environment references
- **THEN** check validates structure without reading secret values or contacting a SIP server

### Requirement: Event-driven steps have deadlines
The tool SHALL execute steps against observed events with a monotonic per-step and overall deadline. It MUST retain events needed for later steps in the same call, fail on unexpected call termination, and stop dependent steps after failure while still cleaning up.

#### Scenario: Event precedes its wait step
- **WHEN** an expected event for the current call arrives immediately before its assertion step begins
- **THEN** the step can match retained evidence without waiting for a duplicate event

#### Scenario: Scenario deadline expires
- **WHEN** an overall deadline expires while an operation is pending
- **THEN** the runner stops the operation, records timeout, skips dependent steps and enters bounded cleanup

### Requirement: Assertions determine outcome
The tool SHALL support assertions for registration outcome, call states/final SIP status, ordered received DTMF, media readiness, received-packet thresholds and optional recording duration/non-silence. Expected negative SIP outcomes MUST be expressible. Operation submission alone MUST NOT satisfy a completion assertion.

#### Scenario: Expected rejection
- **WHEN** a scenario expects final SIP 486 and observes it within the deadline
- **THEN** that assertion passes without requiring an established call

### Requirement: Stable result and exit contract
The tool SHALL emit a versioned JSON report and concise console summary with per-step pass/fail/skipped status, safe error codes, elapsed durations, assertion results and cleanup status. Exit codes MUST be 0 for success, 1 for assertion/SIP/media/timeout/cleanup failure, 2 for invalid input or unresolved required environment references, 3 for dependency/runtime initialization failure and 130 for user interruption. Missing prerequisites MUST NOT be reported as passed tests.

#### Scenario: Runtime failure after partial success
- **WHEN** registration succeeds but a media assertion times out
- **THEN** the report preserves registration success, records media timeout and cleanup outcome, and the process returns 1

#### Scenario: User interruption
- **WHEN** a run is interrupted
- **THEN** a best-effort report marks unfinished steps skipped and records interruption and cleanup status, and the process returns 130

### Requirement: Authenticated local web console
The tool SHALL provide a local Web Console for endpoint lifecycle, live call controls, advanced call actions, scenario execution and detailed safe event logs. APIs MUST require a token, enforce same-origin/allowed-host checks and body/resource limits, and MUST NOT persist browser credentials.

#### Scenario: Unauthorized request
- **WHEN** an API request lacks valid authentication or has an untrusted origin
- **THEN** it is rejected before SIP activity and without sensitive response data

#### Scenario: Observe a call
- **WHEN** an authenticated operator starts a phone and places a call
- **THEN** the console shows ordered state and action events and provides hangup, DTMF, hold, transfer and media controls
