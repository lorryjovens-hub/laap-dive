# SenseVoice 本地转写（可选引擎）

> 2026-12-22 · issue #3 · laap-dive

## 一句话

本地语音的耳朵原先是单点：`:8762`（voice_audio_server，faster-whisper）。现在多了一种耳朵 —— **SenseVoice Small int8 在 dive 进程内直接跑**（sherpa-onnx），不依赖任何别的服务；模型不在就退回 `:8762`，绝不假装。

## 怎么选

设置 `voice.asr_engine`（右键设置页 →「转写引擎」，或 `_state/dive-settings.json`，或环境变量 `LAAP_DIVE_ASR_ENGINE` 覆盖）：

| 值 | 行为 |
| --- | --- |
| `auto`（默认） | 模型就绪 → SenseVoice；模型不在 → `:8762` faster-whisper。SenseVoice 没出字（静音/失败）→ 退 `:8762` 再试一次 |
| `sensevoice` | 只用 SenseVoice。模型不在 → **转写为空、不悄悄回落**，日志/`asr_wav_verbose()` 的 `error` 写明原因 |
| `server` | 只用 `:8762`（老的 faster-whisper） |

`laap_dive_localvoice.asr_wav(wav)` 签名不变（返回文字，空串=没听清）；要诊断用 `asr_wav_verbose(wav) → {text, engine, error}`。
`info()` / 设置公开视图多了 `asr_engine` 与 `sensevoice: {ready, dir, reason}`（面板设置页的转写引擎那段读它）。

## 模型与下载

模型来自 `csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`（SenseVoice Small，中英日韩粤，int8）：

| 文件 | 大小 | sha256 |
| --- | --- | --- |
| `model.int8.onnx` | 239,233,841 字节（≈228 MB） | `c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51` |
| `tokens.txt` | 315,894 字节 | `f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc` |

一条命令：

```bash
python scripts/setup_sensevoice.py          # 下到 D:\LAAP\models\sense-voice 并逐字节校验
python scripts/setup_sensevoice.py --check  # 只检查（模型 + sherpa_onnx）
```

- 源按顺序尝试 `hf-mirror.com` → `huggingface.co`；下载走不带代理的 opener（环境里有死代理）。
- 先落 `.part`，大小 + sha256 都对才 `os.replace`；不符当没下过，重下。
- 依赖：`pip install sherpa-onnx`（1.12.29 实测可用，numpy 自带）。本机系统 Python 已有。
- 换目录：设 `LAAP_DIVE_SENSEVOICE_DIR`（写了就只认它，指错就报错，不悄悄找别的）。没写时依次找：`<LAAP_ROOT>/models/sense-voice` → `D:\LAAP\models\sense-voice` → `~/.laap/models/sense-voice`，取第一个真有模型文件的（因为打包版启动器会把 `LAAP_ROOT` 指到 `dist\laap-dive`，只认它包版就看不到本机模型）。

## 实测（本机，真模型）

用 `:8762` 的 TTS 造一段话「你好，我是阿里斯，欢迎来到拉普实验室。」→ 重采样 16k WAV →
同一条 wav 分别喂两种耳朵（`_scratch/verify_sensevoice_e2e.py`）：

| 引擎 | 文字 | 耗时 |
| --- | --- | --- |
| SenseVoice（首次，含加载模型） | 你好，我是阿里斯，欢迎来到拉普实验室。 | 2.16 s |
| SenseVoice（第二次） | 同上 | **0.07 s** |
| server（faster-whisper :8762） | 你好,我是阿里斯,欢迎来到拉普实验室。 | 5.69 s |

单测 `tests/test_sensevoice_asr.py` 18/18（不加载真模型，验路由/回落/解码/设置优先级）。设置页「转写引擎」三段 + 就绪提示已验收（`_scratch/verify_settings_asr_ui.py`，截图 `_scratch/settings_asr_engine.png`）。

**打包版也已装上**：`D:\LAAP\dist\laap-dive\python` 本来没 sherpa_onnx（也没 pip），用系统 pip 下 cp311 轮子 `sherpa-onnx` + `sherpa-onnx-core` 1.12.29 解压进它的 site-packages；重启包版后 `/config` 的 `voice.local.sensevoice_ready` 从 false 变 true（第一次重启后仍为 false —— 就是这个候选路径 bug 露的怯）。

## 边界（诚实）

- 模型加载在**每个进程内各一份**（网关一个、控制口如果调用也一样）；内存约 300MB，首次调用多 ~2s。
- 一次只做一个 decode（`SV_LOCK`），不是流式。
- 语言参数用 `auto`（SenseVoice 自检语言）；`language` 形参只传给 faster-whisper 那条路。
- 打包版 `dist/laap-dive` 的 Python 要自己 `pip install sherpa-onnx` + 放模型（`LAAP_DIVE_SENSEVOICE_DIR` 指过去）才能用；没装就走 `:8762`。

## 变更文件

- 改：`app/laap_dive_localvoice.py`（引擎路由 + `_asr_sensevoice` + `_wav_to_float` + `info()`）
- 改：`app/laap_dive_settings.py`（`voice.asr_engine` 默认 `auto` + 公开视图）
- 改：`web/src/SkydiveChat.tsx`（设置页「转写引擎」三段 + SenseVoice 就绪提示）
- 改：`scripts/dev_check.py`（单测改为自动发现 `tests/*.py`，新增用例不用改这里）
- 新：`scripts/setup_sensevoice.py`、`tests/test_sensevoice_asr.py`、`_scratch/verify_sensevoice_e2e.py`
