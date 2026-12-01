# LiveSub for Windows

原生 Windows 10/11 实时双语会议翻译与同声传译桌面客户端，**支持多模型引擎自由切换、在线读取模型列表与推荐模型、多服务商个人音色克隆、分步新手引导，以及免虚拟声卡直采系统/会议声音（Windows WASAPI Loopback）**。

---

## 核心特性

1. **5 大实时同传引擎 + 在线读取模型列表 + 推荐模型一键选用**
   - **Google Gemini Live Translate**（推荐 `gemini-3.5-live-translate-preview`）
   - **阿里云百炼 · 通义千问 LiveTranslate**（推荐 `qwen3.8-livetranslate-flash-realtime`）— **国内北京节点直连 + 免费会话内实时音色克隆 (`once`/`always`)**
   - **OpenAI Realtime API**（推荐 `gpt-realtime-translate` / `gpt-realtime-2`）— 支持官方或中转 WSS 地址
   - **火山引擎 · 豆包同声传译 2.0**（推荐 `volc.service_type.10053`）— 国内直连 + 跨语种同音色迁移
   - **自定义 OpenAI-Realtime 兼容接口** — 支持填写 WSS 地址、Key、Model 与自定义 Headers，点击「🔄 读取模型列表」自动拉取可用模型

2. **多服务商「声音复刻工作台」**
   - 在 **设置 → TTS 与我的音色** 点击 **「🧬 声音复刻（选择克隆服务商…）」** 可自由切换：
     - **阿里云百炼 · 通义千问声音复刻 (`qwen3-tts-vc-realtime`)** — 国内直连、**免授权声明**、仅需 1 段 10–25 秒清晰人声
     - **Google Gemini 声音复刻 (`gemini-3.8-flash-tts`)** — 内置 24kHz 连续抗混叠降噪、防超 30s 截断、自动规避 400 参数冲突、支持导入 WAV 与读取云端已有音色
     - **ElevenLabs Instant Voice Cloning** — 单段清晰人声极速克隆
     - **自定义 OpenAI 兼容克隆音色**

3. **免装虚拟声卡的双轨 WASAPI 音频引擎**
   - **对方声音**：通过 Windows **WASAPI Loopback** 直接抓系统扬声器/耳机中 Zoom、Teams、Google Meet、腾讯会议、飞书等全部音频（**无需安装任何虚拟声卡**）
   - **我的麦克风**：支持蓝牙耳机 / USB 麦克风，离线自动回退系统默认输入
   - **将我方英文语音送入会议对方**：内置虚拟声卡检测与一键路由助手（Windows 端使用免费 **VB-Cable**，对应 macOS 端的 BlackHole 2ch）

4. **macOS 风格暗色磨砂悬浮窗 & 新手引导**
   - 自绘暗色半透明磨砂圆角底色（可调透明度）、固定宽度几何状态圆点（翻译时不抖动）、置顶/锁定/8 向缩放
   - 首次打开自动弹出 **5 步式新手引导**（支持随时退出，也可在「设置 → 🧭 新手引导」或托盘菜单随时重新开启）
   - 完整双语会议记录窗口，支持关键词搜索、发言人过滤、一键导出 `.md` / `.txt` / `.srt`

---

## Windows 安装与构建方式

### 方式一：直接安装单文件 `LiveSub-Setup.exe`（推荐给普通用户）
- 在 [GitHub Releases (v1.2.1)](https://github.com/IvanSusa/LiveSub/releases/tag/v1.2.1) 或 GitHub Actions（`Build LiveSub Windows EXE Installer`）下载 **`LiveSub-Setup-1.2.1-x64.exe`**，双击按向导安装即可（自动创建桌面与开始菜单快捷方式，无需 Python 环境）。
- 也可直接运行单文件便携版 **`LiveSub-Portable-1.2.1-x64.exe`**。

### 方式二：在 Windows 电脑一键打包 `.exe` 安装程序
1. 安装 **Python 3.10–3.12**（勾选 `Add Python to PATH`）；如需生成带向导的 `Setup.exe`，建议同时安装免费 [Inno Setup 6](https://jrsoftware.org/isinfo.php)。
2. 进入 `windows/` 目录，双击 **`build_exe.bat`**：
   - 已安装 Inno Setup 6：自动输出 **`dist\LiveSub-Setup-1.2.1-x64.exe`**（标准单文件安装包）与 `dist\LiveSub\LiveSub.exe`
   - 未安装 Inno Setup 6：自动输出 **`dist\LiveSub-Portable-1.2.1-x64.exe`**（单文件便携 EXE）

### 方式三：源码一键直接运行（开发/自用）
双击运行 **`start_windows.bat`**（自动创建 `.venv`、安装依赖并无黑框启动悬浮窗）。

---

## 关于虚拟声卡（BlackHole 2ch vs VB-Cable）
- **BlackHole 2ch 仅支持 macOS**（CoreAudio HAL 驱动），无法在 Windows 运行。
- 在 Windows 上，**听取对方声音并显示双语字幕完全无需虚拟声卡**（WASAPI Loopback 原生直采）。
- 仅当你需要把 **LiveSub 合成的英文语音作为麦克风送给 Zoom / Teams / 腾讯会议对面** 时，才需安装免费 [VB-Cable](https://vb-audio.com/Cable/)：
  1. 在 LiveSub **设置 → TTS 与我的音色** 中点击「⚡ 一键设为会议虚拟输出」（设为 `CABLE Input`）。
  2. 在会议软件中将「麦克风」选为 `CABLE Output (VB-Audio Virtual Cable)` 即可。
