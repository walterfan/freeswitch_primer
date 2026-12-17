# 打 7700 问网络安全课助教

拨 `7700` → 听提示 → 问一句中文 → 按 `#` → 听有讲义出处的回答。如果这节内容到了该测验的时候，助教会接着考一道题：答对就夸一句，答错先给提示再让你重试，两次都没答上才把答案揭晓，并请你用自己的话复述一遍。通话全程处理一个问题，问题录音最多 12 秒，测验作答最多 8 秒。查不到依据时会请你换个问法。

FreeSWITCH 为每通电话建立一个 outbound ESL 连接，负责录音与回放。Python 用 sherpa-onnx 转写和合成，根据 [示例讲义](lessons.json) 里的关键词选择一节，再把那一节交给本机 Ollama 上的 Qwen。每节讲义自带一道测验题（关键词判给分，不再调用模型），以及一张按三格 Leitner 排期表存的复习进度——答对就把这节的下次提问往后推，答错就拉回明天。

## 1. 准备依赖和模型

需要一套已有注册分机的 FreeSWITCH 测试实例，加载 `mod_event_socket`、`mod_dptools` 和提供 WAV 文件支持的 `mod_sndfile`。FreeSWITCH 和 Python 在同一台机器、同一个网络环境、同一个 Unix 服务账号下运行，才能用回环地址和仅账号可读写的音频目录。另需 Python 3.12、`uv`、`curl`、`tar` 和 Ollama。先在仓库根目录运行：

```sh
cd example
uv venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt

mkdir -p models
curl -fLSs https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-paraformer-bilingual-zh-en.tar.bz2 -o models/paraformer.tar.bz2
tar -xf models/paraformer.tar.bz2 -C models
curl -fLSs https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/matcha-icefall-zh-en.tar.bz2 -o models/matcha.tar.bz2
tar -xf models/matcha.tar.bz2 -C models
curl -fLSs https://github.com/k2-fsa/sherpa-onnx/releases/download/vocoder-models/vocos-16khz-univ.onnx -o models/vocos-16khz-univ.onnx
```

Paraformer 压缩包约 1 GB，Demo 使用里面的 `encoder.int8.onnx`、`decoder.int8.onnx`。合成使用 Matcha 的 `model-steps-3.onnx` 和 Vocos。模型和音色的许可见各自的模型页或随包文件。 [Paraformer](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/online-paraformer/paraformer-models.html) · [Matcha 和 Vocos](https://k2-fsa.github.io/sherpa/onnx/tts/all/Chinese-English/matcha-icefall-zh-en.html) · [sherpa-onnx 1.12.40](https://pypi.org/project/sherpa-onnx/1.12.40/)

启动本机 Ollama。它已在运行时，直接到终端 B。Demo 用 `qwen3:0.6b`，模型下载约半 GB。 [Ollama 安装](https://docs.ollama.com/) · [Qwen3 0.6B](https://ollama.com/library/qwen3:0.6b)

```sh
# 终端 A。保留运行
OLLAMA_HOST=127.0.0.1:11434 ollama serve

# 终端 B。下载模型，然后试一个简单问题，顺便加载模型
ollama pull qwen3:0.6b
ollama run qwen3:0.6b '请用一句话回答：准备好了吗？'
```

可以先用 13 秒以内的单声道 PCM16 WAV 验证模型，录音内容例如“什么是权限提升”。命令只跑转写、检索和 Qwen 问答这一段，不会触发测验环节。看到 `WAV created (sec101-2.1)` 说明这段语音得到了有出处的回答。

```sh
.venv/bin/python tutor.py --check-wav /path/to/question.wav
```

## 2. 接上 7700

1. 用 `fs_cli -x 'global_getvar conf_dir'` 查 FreeSWITCH 配置目录。把 [00_voice_tutor.xml](dialplan/00_voice_tutor.xml) 复制到已注册分机拨号时所在的内部上下文。默认 `default` 上下文通常读 `<conf_dir>/dialplan/default/*.xml`。确认 `7700` 未按其他用途配置，也没有更早匹配的拨号规则。执行 `fs_cli -x reloadxml`。
2. 用 FreeSWITCH 所在的 Unix 服务账号启动 Demo。部署在测试服务账号下时，确保它能访问项目、虚拟环境和模型目录。默认在 `/tmp` 建私有音频目录。如果服务用了 systemd `PrivateTmp` 或挂载隔离，用 `--work-dir /var/lib/freeswitch/voice-tutor` 指定两端都能看到的目录。先建好目录并让该账号可写，路径用不含空格的目录名。

   ```sh
   .venv/bin/python tutor.py
   ```

3. 看到 `ready on 127.0.0.1:9070 for extension 7700` 后，用已注册的 SIP 话机拨 `7700`。等中文欢迎语播完再说“什么是权限提升”，按井号。预期听到“根据讲义第二章第一节”以及纵向提权和横向提权的区别，紧接着会考一道“这算纵向提权还是横向提权”的小测验。答对会听到“答对了，而且是自己想出来的，记得更牢”；立刻用同一支话机再问一遍同一个问题，因为还没到复习的日子，这次只有讲解、不会再考。再打一次问“今天会下雨吗”，预期得到“这道题在这份讲义里没有找到依据”。

如果录音只能等待设定的秒数才结束，检查话机的 DTMF（电话按键）模式，优先使用 SIP 配置中已协商的 RFC 4733。听到提示后一直没有回答时，先看日志停在 `recording complete`、`reply ready` 还是 `playback complete`，再分别检查 WAV 目录权限、Ollama 是否在回环端口运行，以及 FreeSWITCH 能否打开音频。

在 Demo 目录运行 `python3 -m unittest -v` 可用模拟的 FreeSWITCH 和 Ollama 检查消息、查讲义、测验判分、复习排期和挂断清理。

隔离拨测使用 FreeSWITCH 1.11.3 和 Ollama 0.40.8。测试端通过 SIP 呼叫 `7700`，把中文问题作为 G.711 μ-law 音频发送，收到回答和测验题的 RTP 音频及挂机信令。测试端转写收到的音频，确认回复说出了讲义第二章第一节及纵向、横向提权的区别。

## 复习排期和知识边界

复习进度存在 `review_state.json` 里，键是“来电号码::讲义编号”，值是三格 Leitner 排期里的格位和下次该问的日期。拨号分机能拿到来电号码（`Caller-Caller-ID-Number`）时按它分学生；拿不到时统一记在 `unknown` 名下，多个学生会共用同一份进度，仅适合单人试用。这份状态和欢迎语音一起放在 Demo 进程的工作目录里，进程重启就清零——要跨进程保留，换成真正的状态库或数据库表，把路径当启动参数传进来即可。

测验判分靠关键词命中，不再过一遍模型：离线、确定、好测试，但对措辞的容错比讲义检索更窄，换一种说法就可能判错，正式使用前要按真实学生的措辞多试几遍关键词表。

仅将分机放进受信任的内部拨号上下文。ESL 只听回环地址，拨号配置使用单通道 outbound socket。Ollama 也只听回环地址。来自模型的文本只交给 TTS。日志默认只记处理阶段，通话 WAV 会在正常完成、挂断或出错退出该轮后删除。强制杀掉进程时，私有临时目录可能需要清理。Demo 同时最多接一通电话，FreeSWITCH 在 150 秒后兜底挂断（留出问答加一轮测验的时间）。 [FreeSWITCH Event Socket](https://developer.signalwire.com/freeswitch/integration/event-socket/) · [Ollama Chat API](https://docs.ollama.com/api/chat)
