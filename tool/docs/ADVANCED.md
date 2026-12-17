# 高级呼叫、桥接与会议验收

## 实验前提

FreeSWITCH 需要启用 `mod_sofia`、`mod_dptools`，会议还需要 `mod_conference`，并有两个以上使用不同凭据的测试账号。所有地址、密码和目标 URI 由本地环境提供。

`examples/freeswitch/sip-lab.xml` 是可选的独立实验 dialplan，**工具不会自动安装**。将它放入你隔离实验实例的相应 dialplan context（vanilla 实例通常是 `conf/dialplan/default/`），人工审查后运行 `fs_cli -x reloadxml`。不要编辑运行中的 `freeswitch.xml.fsxml`；不要将这份示例部署到生产或匿名公网 context。

示例只定义：

| 分机 | 行为 |
| --- | --- |
| 8900 | answer + echo，适合验证往返媒体 |
| 8901 | bridge 到 `user/1001@${domain_name}`；账号 1001 必须已注册，可按实验账号调整 |
| 8902 | 加入 `fs-sip-lab@default` 会议 |

这些是本示例定义的分机，不假定你的服务器已有它们。导入前检查冲突及 context 授权。`$${...}` 是预处理变量，`${domain_name}` 是运行时 channel variable，不要混用。

## 盲转：A → FreeSWITCH → B，再转 C

1. 准备 B 和 C 两个接听端点；它们可以用本工具创建，也可以用独立软电话。
2. A 的 profile 使用测试账号，`FS_SIP_TARGET` 指向 B，`FS_SIP_TRANSFER_TARGET` 指向 C。
3. A 拨 B，等待 established 和媒体 active。在 Web “转接”点击“盲转”，或运行 `blind-transfer.json`。
4. 等待最终 `transfer` 事件。202 Accepted 仅表示 REFER 被接受处理；最终 NOTIFY 2xx 才代表请求完成。非 2xx 或超时必须视为失败。
5. 观察 C 接通，确认 B↔C 的媒体与音频有效；仅 A 收到成功通知不足以证明媒体正确。

FreeSWITCH 必须允许该账号的 REFER 目标、具有目标分机的可达路由。工具不绕过服务器转接限制；本工具作为普通接收电话时默认拒绝未请求的 REFER，避免被动发起其他呼叫。

## 咨询转：保持 B，先咨询 C，再连接 B↔C

1. A 的 `max_calls` 设为 2。A→B 建立后，在主线路点击“保持”，确认媒体 held。
2. 切换“咨询线路”，目标变量设置为 `FS_SIP_TRANSFER_TARGET`，拨 C 并等待 established。
3. 切回主线路，点击“完成咨询转”；工具调用 `xferReplaces`，引用已经建立的咨询对话。
4. 等最终 transfer 结果，再验证 B↔C 媒体。不要把咨询呼叫还在振铃当作已完成咨询。

自动化用 `attended-transfer.json`。该场景等待保持、咨询通话和媒体就绪；如果主线路未保持、咨询未接通或转接遭拒，步骤失败。结束时所有剩余通话进入统一清理。

## 桥接：两端同时验证

把账号 B 注册为示例 XML 目标（默认 1001），并将 `FS_SIP_BRIDGE_TARGET` 指向 8901。

```bash
uv run --frozen --env-file .local/lab.env fs-sip-test batch \
  examples/bridge-receive.json examples/bridge-send.json
```

`batch` 先创建全部端点并等待监听就绪及所需注册完成，再释放场景执行屏障，避免主叫先拨号、被叫还未注册的竞态。就绪等待默认 15 秒；失败会清理已经启动的端点，不自动重拨真实目标。

发送端发送合成音，接收端显式录音并断言 RMS。若只要求 SIP 接通，可能漏掉桥接后的单向媒体；要同时验证反方向，交换 A/B 的发送、接收角色再运行一次。

## 会议：多端点与混音证据

将 `FS_SIP_CONFERENCE_TARGET` 指向 8902，在两个端点或两套 JSON 中使用不同账号：

```bash
uv run --frozen --env-file .local/lab.env fs-sip-test batch \
  examples/conference-receive.json examples/conference-send.json
```

发送端进入会议后等待 5 秒并发送 2 秒合成音，接收端录制 10 秒、检查包数和非静音。时长是显式测试动作，可按环境调整。此用例依赖两端在录制窗口内都已入会；对严格回归可先在 Web 确认两端 established，再手动开始录音/播放。

注意：会议欢迎音、MoH 或提示音也会产生非零 RMS。因此该断言证明收到有声媒体，**不能单独证明其他成员的声音已经正确混音**。真正混音验收需使用已关闭提示音/等待音的实验会议 profile，独立录音比对预期合成音，或增加人工双向检查；当前没有音频指纹/语音质量算法。测试报告不得把这些未验证项写成通过。

会议 DTMF 静音、解静音、退出等键位由 FreeSWITCH conference profile 的 caller-controls 决定；不要假定某键在所有环境都相同。可通过拨号盘或 `dtmf` 步骤发送配置好的键，再通过其他端点媒体验证效果。

## 真实 FreeSWITCH opt-in

外部联调入口：

```bash
FS_TEST_INTEGRATION=1 uv run --frozen --env-file .local/lab.env \
  pytest tests/test_freeswitch.py -v
```

未设置开关时用例显示 skipped；缺少实验参数时显示 not configured，不算通过。这个入口会按明确目标发起真实 SIP 呼叫，不自动改服务器。先检查 profile 与 `FS_SIP_TARGET`（echo 测试应指向已配置的 echo 路由）。转接成功、桥接与会议完整验收仍按上面的多端点步骤执行并保存脱敏报告。

## 官方协议/服务器依据

- [PJSUA2 Call：REFER、Replaces、hold/reinvite](https://docs.pjsip.org/en/latest/api/generated/pjsip/group/group__PJSUA2__CALL.html)
- [FreeSWITCH dialplan applications：bridge、deflect 等](https://developer.signalwire.com/freeswitch/dialplan/dptools/)
- [FreeSWITCH Conferencing](https://developer.signalwire.com/freeswitch/applications/conferencing/)
