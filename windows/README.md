# LiveSub for Windows

原生 Windows 10/11 实时双语会议翻译与同声传译桌面客户端，**支持多模型引擎自由切换与扩展**，无需虚拟声卡即可直接捕获系统/会议软件声音（Windows WASAPI Loopback）。

---

## 核心特性

1. **多同传模型自由切换（统一可插拔架构 `RealtimeTranslateProvider`）**
   - **Google Gemini Live Translate** (`gemini-3.5-live-translate-preview`) + **Gemini 我的音色复刻** (`gemini-3.8-flash-tts`)
   - **阿里云百炼 · 通义千问 LiveTranslate** (`qwen3.8-livetranslate-flash-realtime`) — **国内北京节点直连 + 免费会话内实时音色克隆 (`once`/`always`)**
   - **OpenAI Realtime API** (`gpt-realtime-translate` / `gpt-realtime-2`) — 支持官方或中转 WSS 地址
   - **火山引擎 · 豆包同声传译 2.0** (`volc.service_type.10053`) — 国内直连 + 跨语种同音色迁移
   - **自定义 OpenAI-Realtime 兼容接口** — 填写 WSS URL、Key、Model 与自定义 Headers，即可接入 ElevenLabs Realtime、代理网关或未来新模型

2. **免装虚拟声卡的双轨 WASAPI 音频引擎**
   - **对方声音**：通过 Windows **WASAPI Loopback** 直接抓系统扬声器/耳机中 Zoom、Teams、Google Meet、腾讯会议、飞书等全部音频
   - **我的麦克风**：支持任意蓝牙耳机 / USB 麦克风，离线自动回退系统默认输入
   - **我方外语实时语音输出 (TTS)**：支持当前模型原生流、Gemini 复刻音色（内置语言锁定 + 断句清理 + 幻觉时长拦截）、Windows 本地离线 SAPI5、自定义 OpenAI 兼容 `/v1/audio/speech`；可路由到耳机、音箱或 **VB-Cable** 直接送给会议对方

3. **桌面悬浮窗与会议记录**
   - 无边框半透明 HUD，支持**置顶/取消置顶**、锁定位置、任意拖动、**8 向自由调宽调高**
   - 防回声「智能轮流 + 随时插话」与戴耳机「🎧 持续同传」一键切换
   - 完整双语会议记录窗口，支持关键词搜索、发言人过滤、一键导出 `.md` / `.txt` / `.srt`

---

## Windows 快速上手

### 方式一：直接运行（推荐开发/自用）
1. 在 Windows 10/11 上安装 **Python 3.10–3.12**（勾选 `Add Python to PATH`）。
2. 将整个 `LiveSub-Windows` 文件夹复制到 Windows 电脑。
3. 双击运行 **`start_windows.bat`**（自动创建 `.venv`、安装依赖并启动悬浮窗，自动在右下角托盘驻留）。

### 方式二：打包成独立 `LiveSub.exe`
双击运行 **`build_exe.bat`**，生成 `dist\LiveSub\LiveSub.exe`，可直接拷到任意 Windows 电脑双击运行。

### 将你的实时英文语音直接送入 Zoom / Teams / 腾讯会议
1. 安装免费的 [VB-Cable Virtual Audio Device](https://vb-audio.com/Cable/)。
2. 在 LiveSub **设置 → TTS 与我的音色** 中，将「输出设备」选为 `CABLE Input (VB-Audio Virtual Cable)`。
3. 在会议软件中将麦克风选为 `CABLE Output (VB-Audio Virtual Cable)`，即可让你说中文时，会议对面直接听到你的英文语音。

---

## 如何扩展接入新的同传模型

在 `livesub/providers/` 下新建文件，继承 `RealtimeTranslateProvider`（定义在 `livesub/providers/base.py`），实现 `connect` / `send_audio_chunk` / `disconnect` / `test_connection`，并在 `livesub/providers/__init__.py` 调用 `ProviderRegistry.register(YourProvider)` 即可自动出现在 UI 模型列表中。
