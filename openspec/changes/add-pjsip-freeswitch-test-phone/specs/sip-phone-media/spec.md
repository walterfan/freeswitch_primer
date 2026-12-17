# Spec Delta

## Purpose

为自动化 SIP 电话提供不依赖本机声卡的音频测试能力，使用合成媒体验证 DTMF、播放、接收与录音，并分别呈现信令与媒体证据，避免把通话接通误认为音频链路正常。

## ADDED Requirements

### Requirement: Headless audio and codec selection
The tool SHALL operate without a physical microphone or speaker and support explicit PCMU/PCMA codec selection. Requested unavailable codecs or incompatible negotiation MUST produce a clear failure rather than silently changing the test codec.

#### Scenario: Run on a server without audio devices
- **WHEN** the configured codec is available and a call obtains active audio media
- **THEN** playback and reception operate without opening a physical audio device

#### Scenario: Unsupported codec
- **WHEN** configuration requests an unavailable codec
- **THEN** the tool fails preflight before registration or calling

### Requirement: DTMF transmission and reception
The tool SHALL send validated DTMF sequences using explicitly selected RTP telephone-event or SIP INFO mode and SHALL support an ordered received-sequence assertion. Sending success MUST NOT imply that the remote peer received the sequence. Raw digits MUST NOT appear in persistent reports or logs.

#### Scenario: Validate receipt
- **WHEN** a receiving scenario expects a sequence and receives it in order within the deadline
- **THEN** its DTMF assertion passes and the report contains only the comparison result and event count

#### Scenario: Mismatch or missing event
- **WHEN** digits are missing, out of order or different at the assertion deadline
- **THEN** the assertion fails without printing expected or observed digits

### Requirement: Bounded WAV playback and opt-in recording
The tool SHALL play validated mono PCM 16-bit WAV test audio into active call media without looping by default. Recording MUST require explicit opt-in and produce received audio in a restricted output directory, subject to duration and size limits. Media files MUST be finalized before verification.

#### Scenario: Play synthetic audio
- **WHEN** a valid test WAV is selected after media becomes active
- **THEN** the tool sends its audio to the call and reports completion only after playback EOF or an explicitly requested bounded segment

#### Scenario: Recording disabled
- **WHEN** a scenario contains no explicit recording operation
- **THEN** no received-audio file is created

#### Scenario: Recording limit or malformed media
- **WHEN** an input file is malformed, exceeds limits, or a recording reaches its configured limit
- **THEN** the operation stops with a safe media error, closes resources and cannot claim successful completion

### Requirement: Media assertions use media evidence
The tool SHALL independently report call establishment, active audio media, received RTP packet counts and optional recorded-audio duration/non-silence assertions. A requested metric that is unavailable MUST fail explicitly; an audio-quality or human-listening claim MUST NOT be inferred from packet counts or WAV existence.

#### Scenario: Signaling succeeds but media is absent
- **WHEN** a call is established but the requested received-packet threshold is not reached
- **THEN** the signaling check can pass while the media assertion fails

#### Scenario: Silent received recording
- **WHEN** a finalized recording meets duration requirements but fails the configured RMS non-silence threshold
- **THEN** the non-silence assertion fails even if RTP packets were received
