# Spec Delta

## Purpose

确保测试电话从参数注入到日志、错误、报告和媒体文件的整个生命周期都限制敏感信息暴露，允许公开分享场景与脱敏结果，同时将真实环境身份、连接信息和录音留在操作者控制的实验环境。

## ADDED Requirements

### Requirement: Secrets are injected only at execution time
Passwords MUST be read from explicitly named environment variables only and MUST NOT be accepted as literal configuration values or CLI password arguments. Shareable scenarios SHALL reference environment variables for real server addresses, SIP identities, destinations and credentials. Missing references MUST fail before any network activity, without echoing values or dumping the environment.

#### Scenario: Credential reference resolves
- **WHEN** a runtime account references an existing password environment variable
- **THEN** execution uses the value in memory and no persisted effective configuration contains that value

#### Scenario: Literal password or missing variable
- **WHEN** a literal password field is provided or a required environment variable is missing
- **THEN** execution fails validation and reports only the safe field identifier or missing variable name

### Requirement: Outputs contain only allowlisted evidence
The tool MUST exclude passwords, digest authorization/challenges, raw SIP/SDP, private keys, addresses, telephone numbers, SIP identities, protocol Call-IDs, DTMF digits and audio content from console logs, JSON reports and error messages. Native free-text logs, packet capture and raw protocol trace MUST be disabled. Reports SHALL use generated run/call/step identifiers and numeric or enumerated evidence only.

#### Scenario: Remote error contains sensitive data
- **WHEN** the SIP stack, peer or filesystem returns a free-text error containing credentials, URI, SDP or private paths
- **THEN** outputs contain only a mapped safe error code and controlled message

#### Scenario: Sentinel leakage regression
- **WHEN** tests inject synthetic sensitive values through config, native logs and exceptions on success and failure paths
- **THEN** none of those values appears in stdout, stderr, logs or report artifacts

### Requirement: Media and report paths are confined
The tool SHALL confine playback input to a declared media root and outputs to a declared artifact root. It MUST reject traversal, symlink escapes, existing-file overwrite and unsafe filenames. On POSIX, generated directories MUST be owner-only and generated report/media files MUST be owner-readable/writable only.

#### Scenario: Symlink output escape
- **WHEN** an output location or its parent resolves through an untrusted symlink outside the declared root
- **THEN** validation rejects it and creates no output outside that root

### Requirement: Artifacts are local and recording retention is explicit
The tool MUST NOT upload telemetry, reports, traces or recordings. Recording SHALL be disabled by default, use synthetic audio in bundled examples, and be excluded from version control together with runtime profiles and generated outputs. Documentation MUST identify recording sensitivity and give operator-controlled deletion instructions.

#### Scenario: Default run completes
- **WHEN** a scenario runs without recording enabled
- **THEN** only the configured local safe report is persisted and no audio or protocol trace file is produced

### Requirement: Insecure transport is limited to explicit experiments
The tool MUST require explicit lab mode for UDP/TCP signaling and unencrypted RTP, MUST NOT offer a TLS certificate-verification bypass, and MUST NOT modify the FreeSWITCH server, open firewall ports or provision accounts as a side effect of execution.

#### Scenario: Plaintext without lab mode
- **WHEN** execution selects plaintext signaling or unencrypted RTP without lab mode
- **THEN** preflight rejects the configuration before opening network resources
