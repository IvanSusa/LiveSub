# LiveSub · 实时会议双语同传字幕与语音翻译（macOS & Windows）

适用于 **Zoom、Microsoft Teams、Google Meet、腾讯会议、飞书会议与浏览器视频会议** 的桌面实时双语同传悬浮条。**免装虚拟声卡**即可同时捕获对方会议音频与本机麦克风，支持双语悬浮字幕、实时外语语音播报（TTS）、个人音色复刻与一键会议纪要导出。

- 📖 **完整图文说明书**：[LiveSub使用说明书.pdf](./LiveSub使用说明书.pdf)
- 🪟 **下载 Windows 安装包（v1.2.1）**：前往 [GitHub Releases (v1.2.1)](https://github.com/IvanSusa/LiveSub/releases/tag/v1.2.1) 下载 `LiveSub-Setup-1.2.1-x64.exe`（标准安装版）或 `LiveSub-Portable-1.2.1-x64.exe`（单文件便携版，Windows 10/11 x64 免 Python 运行）
- 🍎 **下载 macOS 安装包（v1.1.0）**：前往 [GitHub Releases (v1.1.0)](https://github.com/IvanSusa/LiveSub/releases/tag/v1.1.0) 下载 `LiveSub-1.1.0-macOS-universal.dmg`（支持 Apple Silicon & Intel，macOS 15.0+）

---

## 平台与核心能力对照

| 能力项 | macOS 原生版（根目录 SwiftUI） | Windows 多模型版（[`windows/`](./windows/)） |
| :--- | :--- | :--- |
| **系统要求** | macOS 15.0+（Apple Silicon & Intel Universal） | Windows 10 / 11 x64（提供独立安装/便携 EXE，或 Python 3.10–3.12 源码运行） |
| **免虚拟声卡音频直采** | 原生 **CoreAudio Process Tap**（抓全系统或指定会议 App，自动排除 LiveSub 自身） | 原生 **WASAPI Loopback**（直接抓系统扬声器/耳机声音） |
| **同传模型引擎** | **5 大原生可插拔引擎一键切换**：Gemini Live Translate、阿里云百炼千问 Qwen3.8（国内直连+实时克隆）、OpenAI Realtime、火山引擎豆包 2.0（国内直连）、自定义 Realtime 兼容接口（各平台密钥独立存于 Keychain） | **一致**（5 大可插拔引擎 + 在线读取模型列表与推荐模型一键选用，密钥独立存于本地配置） |
| **我方实时语音播报 (TTS)** | 当前同传模型原生语音（含千问实时克隆）/ Gemini 我的音色复刻 / macOS 系统语音 / 本机 Kokoro | 当前同传模型原生语音（含千问实时克隆）/ 多服务商「声音复刻工作台」（千问 / Gemini / ElevenLabs / 自定义）/ Windows 离线 SAPI5；支持 **VB-Cable** 一键路由送入会议麦克风 |
| **防回声与持续同传** | 外放「智能轮流 + 随时插话」/ 戴耳机「持续同传」（含 60s 缓冲与自动追赶倍速） | 一致 |
| **会议记录与特色功能** | 本地声纹多人区分（对方 1/2/3 可改名）、检索筛选、导出 `.md` / `.txt` / `.srt` | 暗色磨砂 HUD（自适应换行顶栏）、5 步新手引导、完整双语记录检索导出 `.md` / `.txt` / `.srt`、开箱即用 `Setup.exe` / `Portable.exe` |

---

## 🍎 macOS 版安装与构建

### 方式一：直接安装 DMG（推荐）

1. 在 [Releases (v1.1.0)](https://github.com/IvanSusa/LiveSub/releases/tag/v1.1.0) 下载 `LiveSub-1.1.0-macOS-universal.dmg`。
2. 双击挂载后，将 **`LiveSub.app`** 拖入 **`Applications（应用程序）`** 文件夹。
3. **首次打开防拦截提示**：因当前安装包为自签名（未经过 Apple 付费开发者公证），首次启动若提示「无法验证开发者」或「已损坏，无法打开」，在终端执行以下命令即可放行：
   ```bash
   xattr -cr /Applications/LiveSub.app
   ```
   （也可在「系统设置 → 隐私与安全性」页面最底部点击「仍要打开」。）
4. 打开 LiveSub 后，点击悬浮条右上角齿轮 **设置 → 模型与 API**，任选同传引擎（国内直连推荐 **阿里云百炼千问 Qwen3.8** 或 **火山豆包 2.0**；海外网络可选 **Gemini** / **OpenAI** / **自定义 Realtime**），填入对应密钥并点击「测试当前模型连接」（所有密钥独立安全保存于 macOS Keychain，也可在悬浮条顶部下拉框随时一键切换引擎）。
5. 首次点击「开始同传」时，依次授予 **麦克风** 与 **录屏与系统录音**（仅用于采集会议音频，不录屏）权限。

### 方式二：从源码构建与封包

需要 macOS 15.0+ 与 Xcode / Swift 6.0+ 工具链：

```bash
# 运行单元测试
swift test

# 编译并安装到本机 /Applications/LiveSub.app
chmod +x scripts/build_app.sh
./scripts/build_app.sh release

# 封装可分发的 Universal DMG 安装包（输出至 dist/）
chmod +x scripts/package_dmg.sh
./scripts/package_dmg.sh universal
```

---

## 🪟 Windows 版安装与快速上手

完整说明见 [`windows/README.md`](./windows/README.md)。

### 方式一：直接下载 EXE 安装包 / 便携版（推荐，免装 Python）

1. 前往 [Releases (v1.2.1)](https://github.com/IvanSusa/LiveSub/releases/tag/v1.2.1) 下载：
   - **`LiveSub-Setup-1.2.1-x64.exe`**（标准安装程序，自动创建桌面与开始菜单快捷方式）
   - **`LiveSub-Portable-1.2.1-x64.exe`**（单文件免安装便携版，双击即用）
2. 首次打开会弹出 **5 步新手引导**，可快速选择同传引擎、填写密钥、测试音频并配置虚拟声卡（可选，仅在需要把英文语音送入对方会议麦克风时需安装免费 VB-Cable）。
3. 若 Windows SmartScreen 提示未知发布者，点击「更多信息 → 仍要运行」即可（可通过 Release 附带的 `SHA256SUMS.txt` 核对文件完整性）。

### 方式二：从源码运行或自行打包 EXE

1. 安装 **Python 3.10–3.12**（安装界面勾选 `Add Python to PATH`）。
2. 进入 `windows/` 目录：
   - **一键直接运行**：双击 `start_windows.bat`（自动创建 `.venv`、安装依赖并无黑框启动悬浮窗）。
   - **打包独立 EXE**：双击 `build_exe.bat`（装有 Inno Setup 6 时自动输出标准安装包，否则输出单文件便携 EXE）。

---

## 仓库目录结构

```text
LiveSub/
├── Package.swift              # macOS 原生版 SwiftPM 工程
├── Sources/
│   ├── LiveSub/               # macOS SwiftUI 悬浮窗、设置与记录界面
│   └── LiveSubCore/           # CoreAudio Process Tap、双轨同传、声纹区分与 TTS 核心
├── Tests/                     # macOS 核心单元测试
├── scripts/
│   ├── build_app.sh           # 本机编译并安装 LiveSub.app
│   └── package_dmg.sh         # 封装 Universal DMG 安装包与 SHA-256
├── windows/                   # Windows 10/11 多模型版（PySide6 + WASAPI Loopback）
├── LiveSub使用说明书.pdf       # 双端完整图文使用指南
└── LICENSE                    # MIT License
```

## 隐私与安全

- **本机优先设计**：所有 API Key 仅保存在本机（macOS 存于系统 Keychain，Windows 存于 `%APPDATA%\LiveSub\config.json`），不经过任何第三方中转。
- **按需流式传输**：会议音频仅在点击「开始同传」期间实时发送至你选择的模型官方服务端，点击「停止」立即断开所有连接。

## License

本项目基于 [MIT License](./LICENSE) 开源。
