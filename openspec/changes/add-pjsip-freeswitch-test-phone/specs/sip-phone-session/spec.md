# Spec Delta

## Purpose

为 FreeSWITCH 隔离实验提供可自动运行的 SIP 电话会话能力，覆盖传输、账号注册、主被叫以及退出清理，使测试能够依据真实协议事件判断结果，而非依赖人工操作或固定等待。

## ADDED Requirements

### Requirement: Explicit transport configuration
The tool SHALL support UDP, TCP and certificate-verified TLS to an explicitly configured SIP server. It MUST bind to loopback by default, require lab mode for plaintext signaling or unencrypted media, and fail without transport fallback when the selected transport cannot be used.

#### Scenario: Invalid TLS certificate
- **WHEN** TLS is selected and the server certificate is untrusted or does not match the configured server name
- **THEN** the connection fails with a safe transport error and no UDP/TCP retry

#### Scenario: Explicit isolated lab
- **WHEN** a UDP test has a valid explicit target and lab mode enabled
- **THEN** the tool uses that transport and the configured bind address

### Requirement: Registration outcome follows server events
In registration-enabled mode, the tool SHALL register and unregister one configured account per invocation, handle digest challenges through the SIP stack, and distinguish success, terminal rejection and deadline expiry. A challenge MUST NOT itself be reported as terminal authentication failure. Explicit direct-call mode SHALL skip registration without inventing registration success.

#### Scenario: Successful digest registration
- **WHEN** the registrar challenges a REGISTER and then accepts the authenticated request
- **THEN** the account becomes registered only after the successful final response

#### Scenario: Registration rejected or unavailable
- **WHEN** registration is rejected with a terminal response or its deadline expires
- **THEN** the scenario records the corresponding rejection or timeout and stops dependent call steps

#### Scenario: Explicit direct-call mode
- **WHEN** registration is disabled for a configured local direct-call test
- **THEN** no REGISTER is sent and the report marks registration not requested rather than successful

### Requirement: Bounded audio calls per endpoint
The tool SHALL originate an audio call or wait for an incoming call with bounded automatic answer delay. It MUST distinguish incoming, ringing, established and disconnected states, and MUST reject incoming calls with busy once the configured capacity of one or two active calls is reached.

#### Scenario: Outbound call completes
- **WHEN** a registered caller dials the configured destination and receives final acceptance
- **THEN** the tool records established state, permits media actions when media is active, and can end the call

#### Scenario: Incoming call and busy handling
- **WHEN** an answer scenario receives its first call and then a second call while the first is active and capacity is one
- **THEN** it answers the first within its configured policy and rejects the second with 486 without replacing the first

#### Scenario: No incoming call
- **WHEN** the incoming-call deadline expires without a matching call
- **THEN** the test fails with timeout rather than waiting indefinitely

### Requirement: Call termination and cleanup are bounded
The tool SHALL handle local hangup, remote hangup and cancellation before answer. Every exit path MUST stop media, terminate pending or established calls, attempt unregister, release native resources, and report cleanup failure separately within a finite cleanup deadline.

#### Scenario: Remote hangup
- **WHEN** the peer ends an established call
- **THEN** the tool records disconnected state and ends operations requiring a live call without falsely marking them complete

#### Scenario: Interrupt during ringing
- **WHEN** the operator interrupts an unanswered outgoing call
- **THEN** the tool cancels the pending call, attempts unregister, releases resources and exits with the interruption code

#### Scenario: Cleanup fails
- **WHEN** cleanup exceeds its deadline or cannot release a required resource
- **THEN** the report contains a cleanup failure and the invocation cannot return overall success

### Requirement: Hold and transfer
The tool SHALL support hold/resume, blind REFER and attended REFER with Replaces using two confirmed calls. Transfer completion MUST follow the final transfer notification, and a rejected or timed-out transfer MUST fail explicitly. Incoming unsolicited REFER MUST be rejected by default.

#### Scenario: Attended transfer
- **WHEN** the original call is held and a consultation call is established
- **THEN** the operator can submit attended transfer and observe the final transfer result without premature local hangup

### Requirement: FreeSWITCH bridge and conference tests
The tool SHALL provide multi-endpoint scenarios that dial configured FreeSWITCH bridge and conference routes and assert peer media reception. It MUST NOT claim that call establishment alone proves bridging or conference mixing.

#### Scenario: Conference media
- **WHEN** multiple endpoints join a configured conference and one sends synthetic audio
- **THEN** receiving endpoint media assertions determine success independently from call establishment
