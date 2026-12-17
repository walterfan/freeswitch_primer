# 详细日志与排障

每个运行的 `.local/runs/<run-id>/` 独立保存：

- `events.jsonl`：每行一个严格校验的事件，实时 flush；可用于时间线和故障阶段定位。
- `report.json`：完成后的完整脱敏事件与退出/清理状态，使用私有目录下的独占文件和原子完成策略写入。
- `audio-<random>.wav`：仅在显式 record_start 后创建的接收音频，不包含在报告下载中。

示例事件（仅含合成标识和数字）：

```json
{"seq":12,"time_ms":1532,"type":"call","slot":"primary","state":"established","sip_status":200}
{"seq":13,"time_ms":2040,"type":"media","slot":"primary","value":48.0}
{"seq":14,"time_ms":2150,"type":"step","op":"assert","step":4,"passed":true}
```

`seq` 是本次运行内递增序号，`time_ms` 是相对单调时间。`type` 包括 runtime、registration、call、media、dtmf、transfer、action、step、cleanup、error、playback、recording。`value` 在 media 统计事件中为 RX RTP 包数，在 dtmf 事件中为已收到事件数量；均不包含原始内容。交互模式每约 2 秒记录活跃通话的 RX 统计。

step 的 `passed: true/false` 是通过/失败；缺失 passed 表示前序失败后跳过。action 表示发起动作；transfer 的 passed 仅在最终通知时有值。HTTP 返回 `submitted: true` 不是 SIP 或媒体成功。

## 从症状定位

| 错误/症状 | 检查方式 |
| --- | --- |
| native_unavailable | 用同一 uv/Python 环境运行 doctor；重新构建绑定，不要复制别的 ABI 的库 |
| native_error，启动阶段 | 检查本机 bind 接口、端口占用、TLS 后端与 `.native/build-record.json`；无原生异常自由文本 |
| missing_env | 确认 uv 的 `--env-file` 位置、变量名和启动服务的环境；修改后重新启动服务 |
| registration_rejected | 检查账号权限、SIP 域、认证 ID；401/407 challenge 本身不代表最终失败 |
| timeout | 根据最后一条 action/state 判断卡在注册、呼叫、媒体或 transfer；检查对端与实验路由 |
| invalid_state | 确认当前端点和主/咨询线路；先建立通话/等待媒体，再操作 DTMF 或 WAV |
| 有 200，但无 RX | 信令成功不等于 RTP 可达；检查 bind 地址、返回路由、codec、NAT 和防火墙 |
| 有 RX，但 RMS 为 0 | 对端可能发送静音；检查合成音播放、会议静音或桥接方向 |
| media_error | WAV 必须 mono PCM16 且 8/16/48 kHz，不超过 60 秒/16 MiB；录音必须关闭后读取 |
| transfer 拒绝或超时 | 看最终数字 SIP 状态，检查服务器 REFER 策略、目标路由和咨询对话是否建立 |
| cleanup_failed | 本地强制回收不代表服务端已注销，检查实验实例，必要时等待绑定过期 |

日志有意不保存原始协议、地址和自由文本 reason；不要为了排障把账号、密码、nonce 或 SDP 补到事件中。如需服务器侧排查，由有权限的操作者在隔离实例上查看本地受控日志，分享前另行脱敏。

## 保存与删除

没有遥测、自动上传、外部日志服务或自动归档。令牌、私有 profile、录音、运行产物和原生构建目录均已设置 gitignore。默认录音关闭；开启前应仅使用合成音和专用测试账号。

报告与录音保留在操作者指定的本地目录，不自动过期删除。验收完成后，先停止相关端点，再在文件管理器中删除对应的运行目录；令牌轮换可在服务停止后删除 `.local/console.token` 并重新启动。不要把 `.local/` 或录音文件加入提交/截图。
