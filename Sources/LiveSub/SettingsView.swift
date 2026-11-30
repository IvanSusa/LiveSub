import AppKit
import LiveSubCore
import Observation
import SwiftUI

@MainActor
@Observable
final class SettingsViewState {
    var revealKey = false
    var isTestingConnection = false
    var testStatusMessage: String?
    var testSucceeded = false
    var ttsTestMessage: String?
    var myVoiceNameDraft: String = "我的音色"
}

struct SettingsView: View {
    @Bindable var coordinator: MeetingTranslatorCoordinator
    @Bindable var uiState: SettingsViewState

    var body: some View {
        TabView {
            apiAndTranslationTab
                .tabItem {
                    Label("模型与 API", systemImage: "globe")
                }

            audioAndCaptureTab
                .tabItem {
                    Label("音频捕获", systemImage: "waveform")
                }

            localTTSTab
                .tabItem {
                    Label("中→英 TTS", systemImage: "person.wave.2")
                }

            appearanceTab
                .tabItem {
                    Label("字幕外观", systemImage: "textformat.size")
                }
        }
        .frame(minWidth: 620, minHeight: 560)
        .onAppear {
            coordinator.refreshHardwareCatalogs()
        }
    }

    // MARK: - Tab 1: Model Engine & API

    private var apiAndTranslationTab: some View {
        Form {
            Section("实时同传引擎（支持随时切换 · 各平台密钥独立存于 Keychain）") {
                Picker("当前引擎", selection: $coordinator.config.provider) {
                    ForEach(TranslationProviderID.allCases) { provider in
                        Text(provider.menuBadgeLabel).tag(provider)
                    }
                }
                .onChange(of: coordinator.config.provider) { _, _ in
                    uiState.testStatusMessage = nil
                }

                Text(coordinator.config.provider.providerDescription)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            providerCredentialSection

            Section("双向目标语言") {
                Picker("对方说的语言 → 翻译为", selection: $coordinator.config.remoteTargetLanguage) {
                    ForEach(TranslationLanguage.allCases) { lang in
                        Text("\(lang.displayName) (\(lang.rawValue))").tag(lang)
                    }
                }

                Picker("我说的话（麦克风）→ 翻译为", selection: $coordinator.config.localTargetLanguage) {
                    ForEach(TranslationLanguage.allCases) { lang in
                        Text("\(lang.displayName) (\(lang.rawValue))").tag(lang)
                    }
                }

                Toggle("对方已说目标语言时回显译文 (echoTargetLanguage)", isOn: $coordinator.config.echoTargetLanguage)
                    .help("关闭时，若对方已经在说目标语言，模型只保留原话识别而不产生冗余回声，推荐关闭。")
            }

            Section("会议背景与专业术语表（可选）") {
                TextEditor(text: $coordinator.config.glossaryPrompt)
                    .font(.system(size: 12.5))
                    .frame(height: 82)
                    .overlay(
                        RoundedRectangle(cornerRadius: 6)
                            .stroke(Color.secondary.opacity(0.25), lineWidth: 1)
                    )
                Text("例：这是一场 AI 与云计算技术架构评审会，保留 Kubernetes、SDK、API Gateway 等英文术语不翻译，译文简洁口语化。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
    }

    @ViewBuilder
    private var providerCredentialSection: some View {
        Section("\(coordinator.config.provider.displayName) 配置") {
            switch coordinator.config.provider {
            case .gemini:
                secretFieldRow(
                    title: "Gemini API Key",
                    placeholder: "填入 Gemini API Key (AIzaSy...)",
                    text: $coordinator.apiKey
                )
                TextField("模型名称", text: $coordinator.config.geminiModel, prompt: Text(GeminiLiveProtocol.defaultModel))
                    .textFieldStyle(.roundedBorder)
                Text("默认：\(GeminiLiveProtocol.defaultModel)，也支持环境变量 GEMINI_API_KEY 自动读取。")
                    .font(.caption)
                    .foregroundStyle(.secondary)

            case .qwen:
                secretFieldRow(
                    title: "DashScope Key",
                    placeholder: "填入阿里云百炼 DashScope API Key (sk-...)",
                    text: $coordinator.qwenAPIKey
                )
                HStack(spacing: 8) {
                    TextField("模型名称", text: $coordinator.config.qwenModel, prompt: Text(QwenLiveTranslateProtocol.defaultModel))
                        .textFieldStyle(.roundedBorder)
                    Menu("预设") {
                        Button("qwen3.8-livetranslate-flash-realtime") {
                            coordinator.config.qwenModel = "qwen3.8-livetranslate-flash-realtime"
                        }
                        Button("qwen3.5-livetranslate-flash-realtime") {
                            coordinator.config.qwenModel = "qwen3.5-livetranslate-flash-realtime"
                        }
                        Button("qwen3-livetranslate-flash-realtime") {
                            coordinator.config.qwenModel = "qwen3-livetranslate-flash-realtime"
                        }
                    }
                    .fixedSize()
                }
                Picker("接入地域", selection: $coordinator.config.qwenRegion) {
                    Text("中国大陆（北京直连）").tag("cn-beijing")
                    Text("新加坡（国际节点）").tag("ap-southeast-1")
                }
                Picker("实时声音复刻", selection: $coordinator.config.qwenVoiceCloneMode) {
                    Text("实时克隆本人声音（单人会议推荐：once）").tag("once")
                    Text("每句动态克隆（多人会议推荐：always）").tag("always")
                    Text("关闭克隆，使用官方固定音色（never）").tag("never")
                }
                TextField("备用音色名", text: $coordinator.config.qwenVoice, prompt: Text("Cherry"))
                    .textFieldStyle(.roundedBorder)
                TextField("Workspace ID（可选）", text: $coordinator.config.qwenWorkspaceID, prompt: Text("留空走通用域名"))
                    .textFieldStyle(.roundedBorder)
                TextField("自定义 WSS（可选）", text: $coordinator.config.qwenCustomWSURL, prompt: Text("留空自动按地域拼接"))
                    .textFieldStyle(.roundedBorder)
                Text("支持环境变量 DASHSCOPE_API_KEY 自动读取；开会语音播报在「中→英 TTS」选「当前同传模型原生语音」即可直接用千问实时克隆发声。")
                    .font(.caption)
                    .foregroundStyle(.secondary)

            case .openai:
                secretFieldRow(
                    title: "OpenAI Key",
                    placeholder: "填入 OpenAI API Key (sk-...)",
                    text: $coordinator.openaiAPIKey
                )
                HStack(spacing: 8) {
                    TextField("模型名称", text: $coordinator.config.openaiModel, prompt: Text(OpenAIRealtimeProtocol.defaultModel))
                        .textFieldStyle(.roundedBorder)
                    Menu("预设") {
                        Button("gpt-realtime-translate") {
                            coordinator.config.openaiModel = "gpt-realtime-translate"
                        }
                        Button("gpt-realtime-2") {
                            coordinator.config.openaiModel = "gpt-realtime-2"
                        }
                        Button("gpt-4o-realtime-preview") {
                            coordinator.config.openaiModel = "gpt-4o-realtime-preview"
                        }
                    }
                    .fixedSize()
                }
                TextField("WebSocket 地址", text: $coordinator.config.openaiWSURL, prompt: Text(OpenAIRealtimeProtocol.defaultURL))
                    .textFieldStyle(.roundedBorder)
                TextField("内置音色", text: $coordinator.config.openaiVoice, prompt: Text("alloy / ash / coral / verse"))
                    .textFieldStyle(.roundedBorder)
                Text("支持官方或兼容中转 WSS 地址，也可通过环境变量 OPENAI_API_KEY 自动读取。")
                    .font(.caption)
                    .foregroundStyle(.secondary)

            case .doubao:
                TextField("App Key (App ID)", text: $coordinator.doubaoAppKey, prompt: Text("火山引擎控制台 App ID / App Key"))
                    .textFieldStyle(.roundedBorder)
                secretFieldRow(
                    title: "Access Key",
                    placeholder: "火山引擎 Access Token / Access Key",
                    text: $coordinator.doubaoAccessKey
                )
                TextField("Resource ID", text: $coordinator.config.doubaoResourceID, prompt: Text(DoubaoASTProtocol.defaultResourceID))
                    .textFieldStyle(.roundedBorder)
                TextField("WebSocket 地址", text: $coordinator.config.doubaoWSURL, prompt: Text(DoubaoASTProtocol.defaultURL))
                    .textFieldStyle(.roundedBorder)
                Picker("工作模式", selection: $coordinator.config.doubaoMode) {
                    Text("同声传译语音 + 双语字幕 (s2s)").tag("s2s")
                    Text("仅双语字幕 (s2t)").tag("s2t")
                }
                Text("需在火山引擎控制台开通「同声传译 2.0」服务；支持环境变量 DOUBAO_APP_KEY / DOUBAO_ACCESS_KEY 自动读取。")
                    .font(.caption)
                    .foregroundStyle(.secondary)

            case .customRealtime:
                TextField("WSS 地址", text: $coordinator.config.customWSURL, prompt: Text("wss://your-provider.example.com/v1/realtime"))
                    .textFieldStyle(.roundedBorder)
                secretFieldRow(
                    title: "API Key",
                    placeholder: "Bearer API Key",
                    text: $coordinator.customAPIKey
                )
                TextField("模型名称（可选）", text: $coordinator.config.customModel, prompt: Text("模型 ID"))
                    .textFieldStyle(.roundedBorder)
                TextField("音色 ID（可选）", text: $coordinator.config.customVoice, prompt: Text("alloy"))
                    .textFieldStyle(.roundedBorder)
                TextField("额外请求头 JSON（可选）", text: $coordinator.config.customExtraHeadersJSON, prompt: Text(#"{"xi-api-key":"你的Key"}"#))
                    .textFieldStyle(.roundedBorder)
                Text("兼容 OpenAI Realtime 协议的任意中转或第三方平台（如 ElevenLabs Realtime）。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            HStack(spacing: 10) {
                Button {
                    runConnectionTest()
                } label: {
                    if uiState.isTestingConnection {
                        HStack(spacing: 6) {
                            ProgressView()
                                .controlSize(.small)
                            Text("测试连接中…")
                        }
                    } else {
                        Label("测试当前模型连接", systemImage: "bolt.horizontal.circle")
                    }
                }
                .disabled(uiState.isTestingConnection || !coordinator.hasActiveProviderCredentials)

                if let status = uiState.testStatusMessage {
                    HStack(spacing: 5) {
                        Image(systemName: uiState.testSucceeded ? "checkmark.circle.fill" : "xmark.octagon.fill")
                            .foregroundStyle(uiState.testSucceeded ? .green : .red)
                        Text(status)
                            .font(.caption)
                            .foregroundStyle(uiState.testSucceeded ? .green : .red)
                            .textSelection(.enabled)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func secretFieldRow(title: String, placeholder: String, text: Binding<String>) -> some View {
        HStack(spacing: 8) {
            if uiState.revealKey {
                TextField(title, text: text, prompt: Text(placeholder))
                    .textFieldStyle(.roundedBorder)
            } else {
                SecureField(title, text: text, prompt: Text(placeholder))
                    .textFieldStyle(.roundedBorder)
            }

            Button {
                uiState.revealKey.toggle()
            } label: {
                Image(systemName: uiState.revealKey ? "eye.slash" : "eye")
            }
            .help(uiState.revealKey ? "隐藏密钥" : "显示密钥")
        }
    }

    // MARK: - Tab 2: Audio Capture

    private var audioAndCaptureTab: some View {
        Form {
            Section("双轨输入信号选择") {
                Toggle("开启「对方声音」捕获（系统 / 会议软件 / 指定输入设备）", isOn: $coordinator.config.remoteEnabled)

                if coordinator.config.remoteEnabled {
                    HStack {
                        Picker("对方输入信号", selection: captureSelectionBinding) {
                            Text("🔊 全部系统音频（自动排除 LiveSub）").tag("ALL")

                            if !coordinator.runningApps.isEmpty {
                                Divider()
                                Section("指定运行中的应用") {
                                    ForEach(coordinator.runningApps) { app in
                                        Text(app.isLikelyMeetingApp ? "★ \(app.name)" : app.name)
                                            .tag("APP:\(app.bundleID)")
                                    }
                                }
                            }

                            if !coordinator.inputDevices.isEmpty {
                                Divider()
                                Section("指定物理 / 虚拟输入设备") {
                                    ForEach(coordinator.inputDevices) { dev in
                                        Text(dev.isVirtual ? "🔌 \(dev.name)（虚拟输入）" : "🎙️ \(dev.name)")
                                            .tag("DEV:\(dev.id)")
                                    }
                                }
                            }
                        }

                        Button {
                            coordinator.refreshHardwareCatalogs()
                        } label: {
                            Image(systemName: "arrow.clockwise")
                        }
                        .help("刷新正在运行的应用和音频输入设备列表")
                    }
                }

                Toggle("开启「我的麦克风」捕获（双向字幕与中→英 TTS）", isOn: $coordinator.config.localEnabled)

                if coordinator.config.localEnabled {
                    HStack {
                        Picker("我的麦克风输入设备", selection: $coordinator.config.localInputDeviceUID) {
                            Text("跟随系统默认输入").tag("")
                            Divider()
                            ForEach(coordinator.inputDevices) { dev in
                                let badge = dev.isDefault ? " · 系统默认" : (dev.isVirtual ? " · 虚拟" : "")
                                Text("\(dev.isVirtual ? "🔌" : "🎙️") \(dev.name) (\(dev.channelCount)ch\(badge))")
                                    .tag(dev.id)
                            }
                        }

                        Button {
                            coordinator.refreshHardwareCatalogs()
                        } label: {
                            Image(systemName: "arrow.clockwise")
                        }
                        .help("刷新麦克风与输入设备列表")
                    }
                }

                Text("支持运行中直接切换输入源，无需重启会议；悬浮条上的「对方 ▾」「我 ▾」也可以一键快捷切源。建议开启双向模式时佩戴耳机避免串音。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Section("多人声识别（本地实时声纹聚类）") {
                Toggle("自动区分远端不同人声（对方 1 / 对方 2 / …）", isOn: $coordinator.config.enableRemoteDiarization)
                if coordinator.config.enableRemoteDiarization {
                    HStack {
                        Text("人声区分灵敏度")
                        Slider(value: $coordinator.config.speakerSensitivity, in: 0.74 ... 0.92, step: 0.02)
                        Text(String(format: "%.2f", coordinator.config.speakerSensitivity))
                            .monospacedDigit()
                            .frame(width: 44, alignment: .trailing)
                    }
                    HStack {
                        Text("本次会议已识别远端声纹：\(coordinator.detectedRemoteSpeakerCount) 位")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button("重置声纹库") {
                            coordinator.resetSpeakerProfiles()
                        }
                        .controlSize(.small)
                    }
                    Text("基于 Apple Silicon 本地声纹（MFCC + 基频 F0）零延迟区分 2~6 位不同音色发言人；可在「完整会议记录」窗口点击「对方 1」标签直接改名为真实姓名。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Section("智能静音门限（省流量 & 降噪）") {
                Toggle("启用静音门限（200ms 前置缓冲防吞首字）", isOn: $coordinator.config.silenceGateEnabled)
                if coordinator.config.silenceGateEnabled {
                    HStack {
                        Text("触发灵敏度")
                        Slider(value: $coordinator.config.silenceThresholdDB, in: -62 ... -30, step: 1)
                        Text("\(Int(coordinator.config.silenceThresholdDB)) dB")
                            .monospacedDigit()
                            .frame(width: 48, alignment: .trailing)
                    }
                }
            }

            Section("对方译文语音播报 & 权限") {
                Toggle("同步播放对方译文语音（默认关闭，仅显示字幕）", isOn: $coordinator.config.playTranslatedAudio)
                if coordinator.config.playTranslatedAudio {
                    HStack {
                        Text("对方播报音量")
                        Slider(value: $coordinator.config.translatedAudioVolume, in: 0.1 ... 1.0, step: 0.05)
                        Text("\(Int(coordinator.config.translatedAudioVolume * 100))%")
                            .monospacedDigit()
                            .frame(width: 44, alignment: .trailing)
                    }
                }

                HStack(spacing: 12) {
                    Button("打开「录屏与系统录音」设置") {
                        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") {
                            NSWorkspace.shared.open(url)
                        }
                    }
                    Button("打开「麦克风」权限设置") {
                        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone") {
                            NSWorkspace.shared.open(url)
                        }
                    }
                }
            }
        }
        .formStyle(.grouped)
    }

    // MARK: - Tab 3: Local Chinese -> English Real-Time TTS

    private var localTTSTab: some View {
        Form {
            Section("我的中文 → 实时英文语音输出 (TTS)") {
                Toggle("开启我方实时译文语音输出（悬浮条「TTS」可一键开关）", isOn: $coordinator.config.localTTSEnabled)

                Picker("TTS 语音引擎", selection: $coordinator.config.localTTSEngine) {
                    ForEach(LocalTTSEngineMode.allCases) { mode in
                        Text(mode.displayName).tag(mode)
                    }
                }

                engineHintView
            }

            Section("音色、语速与音量") {
                if coordinator.config.localTTSEngine == .macOSSystem {
                    Picker("系统英语音色", selection: $coordinator.config.localTTSVoiceID) {
                        ForEach(coordinator.systemEnglishVoices) { voice in
                            Text(voice.displayName).tag(voice.id)
                        }
                    }
                } else if coordinator.config.localTTSEngine == .localKokoro {
                    if let kokoro = coordinator.kokoroInstallation {
                        Picker("本机 Kokoro 音色 (\(kokoro.availableVoices.count) 个)", selection: $coordinator.config.localKokoroVoiceID) {
                            ForEach(kokoro.availableVoices) { voice in
                                Text(voice.displayName).tag(voice.id)
                            }
                        }
                    } else {
                        Text("未在本机检测到 Memo Kokoro 插件（~/Library/Application Support/Memo/plugins/memo-extension-kokoro）。")
                            .font(.caption)
                            .foregroundStyle(.orange)
                    }
                }

                if coordinator.config.localTTSEngine == .geminiMyVoice {
                    Text(coordinator.config.myVoiceID.isEmpty
                         ? "尚未生成「我的音色」，请在下方「我的音色」区域录制并生成。"
                         : "当前使用：\(coordinator.config.myVoiceName)（\(coordinator.config.myVoiceID)）")
                        .font(.caption)
                        .foregroundStyle(coordinator.config.myVoiceID.isEmpty ? .orange : .secondary)
                }

                if coordinator.config.localTTSEngine == .macOSSystem || coordinator.config.localTTSEngine == .localKokoro {
                    HStack {
                        Text("语速")
                        Slider(value: $coordinator.config.localTTSSpeechRate, in: 0.75 ... 1.40, step: 0.05)
                        Text(String(format: "%.2fx", coordinator.config.localTTSSpeechRate))
                            .monospacedDigit()
                            .frame(width: 48, alignment: .trailing)
                    }
                }

                HStack {
                    Text("输出音量")
                    Slider(value: $coordinator.config.localTTSVolume, in: 0.1 ... 1.0, step: 0.05)
                    Text("\(Int(coordinator.config.localTTSVolume * 100))%")
                        .monospacedDigit()
                        .frame(width: 44, alignment: .trailing)
                }

                HStack {
                    Button {
                        uiState.ttsTestMessage = coordinator.testLocalTTS()
                    } label: {
                        Label("试听英文语音输出", systemImage: "play.circle.fill")
                    }
                    if let msg = uiState.ttsTestMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Section("我的音色（Gemini 声音复刻）") {
                Text("录两段音频即可复刻你的声音：一段 10–30 秒的自然说话，一段授权声明。生成后，你的中文会用「你自己的声音」说成英文。需要付费层级（Tier 1+）的 Gemini API 项目；样本只保存在本机 ~/Library/Application Support/LiveSub/VoiceSamples。")
                    .font(.caption)
                    .foregroundStyle(.secondary)

                HStack {
                    Picker("录音麦克风", selection: $coordinator.config.localInputDeviceUID) {
                        Text("跟随系统默认输入").tag("")
                        Divider()
                        ForEach(coordinator.inputDevices) { dev in
                            let suffix = dev.isDefault ? " · 系统默认" : ""
                            Text("🎙️ \(dev.name)\(suffix)").tag(dev.id)
                        }
                    }
                    Button {
                        coordinator.refreshHardwareCatalogs()
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .buttonStyle(.bordered)
                    .help("刷新可用麦克风列表")
                }

                if !coordinator.config.localInputDeviceUID.isEmpty &&
                    !coordinator.inputDevices.contains(where: { $0.id == coordinator.config.localInputDeviceUID }) {
                    Label("之前选的麦克风当前离线，点「开始录制」时会自动改用系统默认麦克风。", systemImage: "info.circle.fill")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }

                if let msg = coordinator.voiceCloneMessage {
                    let isRec = coordinator.recordingSampleKind != nil
                    let tint: Color = isRec ? .red : (coordinator.voiceCloneSucceeded ? .green : .orange)
                    let textColor: Color = isRec ? .primary : tint
                    HStack(alignment: .top, spacing: 6) {
                        Image(systemName: isRec
                              ? "waveform.circle.fill"
                              : (coordinator.voiceCloneSucceeded ? "checkmark.circle.fill" : "exclamationmark.triangle.fill"))
                            .foregroundStyle(tint)
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(textColor)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(tint.opacity(0.10))
                    )
                }

                if !coordinator.config.myVoiceID.isEmpty {
                    HStack {
                        Label("已生成：\(coordinator.config.myVoiceName)", systemImage: "checkmark.seal.fill")
                            .foregroundStyle(.green)
                        Spacer()
                        Button("删除此音色", role: .destructive) {
                            coordinator.deleteMyVoice()
                        }
                        .buttonStyle(.bordered)
                        .disabled(coordinator.voiceCloneBusy)
                    }
                }

                VStack(alignment: .leading, spacing: 6) {
                    Text("① 参考音频（10–30 秒，安静环境，像平时说话一样自然）").font(.callout.weight(.semibold))
                    Text("中文朗读示例（约 22 秒）：大家好，很高兴今天能和各位一起交流。接下来我想简单介绍一下最近正在推进的项目，包括产品定位、核心功能，以及下一阶段的上线安排。整个演示大概需要十分钟，如果大家在过程中有任何想法或者疑问，随时可以打断我，我们边聊边确认细节。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                    sampleRecorderRow(.reference)
                }

                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text("② 授权声明（一气呵成清晰念出下面这句话，中间不要停顿）")
                            .font(.callout.weight(.semibold))
                        Spacer()
                        Picker("", selection: $coordinator.consentLanguage) {
                            ForEach(GeminiVoiceService.ConsentLanguage.allCases) { lang in
                                Text(lang.displayName).tag(lang)
                            }
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                        .frame(width: 195)
                    }
                    Text("“\(coordinator.consentLanguage.phrase)”")
                        .font(.system(size: 13, weight: .medium))
                        .textSelection(.enabled)
                    sampleRecorderRow(.consent)
                }

                HStack {
                    TextField("音色名称", text: $uiState.myVoiceNameDraft)
                        .textFieldStyle(.roundedBorder)
                        .frame(maxWidth: 180)
                    Button {
                        coordinator.createMyVoice(displayName: uiState.myVoiceNameDraft)
                    } label: {
                        if coordinator.voiceCloneBusy {
                            ProgressView().controlSize(.small)
                        } else {
                            Label("③ 生成我的音色", systemImage: "wand.and.stars")
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(!coordinator.canCreateMyVoice)
                }
            }

            Section("音频输出设备与防回声保护") {
                HStack {
                    Picker("英文语音输出到", selection: $coordinator.config.localTTSOutputDeviceUID) {
                        Text("跟随系统默认输出").tag("")
                        Divider()
                        ForEach(coordinator.outputDevices) { dev in
                            Text(dev.isVirtual ? "🔌 \(dev.name)（虚拟声卡）" : (dev.isDefault ? "★ \(dev.name)（当前默认）" : dev.name))
                                .tag(dev.id)
                        }
                    }
                    Button {
                        coordinator.refreshHardwareCatalogs()
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .help("刷新音频输出设备列表")
                }

                Picker("通话与防循环模式", selection: $coordinator.config.localTTSDuplexMode) {
                    ForEach(LocalTTSDuplexMode.allCases) { mode in
                        Text(mode.displayName).tag(mode)
                    }
                }

                Text("外放（音箱/显示器喇叭）时麦克风必然会听到播报声。「智能轮流」会在你说话时暂停播报、你停顿后再播，播报中你一开口就会立刻暂停，从而彻底杜绝回声循环。戴耳机时可选「纯全双工」。想让会议对面直接听到英文，可安装 BlackHole 2ch 并设为输出设备。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
    }

    @ViewBuilder
    private var engineHintView: some View {
        switch coordinator.config.localTTSEngine {
        case .geminiNative:
            Text("推荐用于实时会议：直接播放 Gemini Live Translate 实时生成的 24kHz 真人级英文流式语音，延迟仅 ~0.4 秒，且复用已有会话音频流，不额外产生任何 Token 费用。")
                .font(.caption)
                .foregroundStyle(.secondary)
        case .geminiMyVoice:
            Text("用你复刻的声音说英文：每句译文出来后由 gemini-3.8-flash-tts 合成，多句并行请求、按顺序播放。比原生语音多约 0.5–1.5 秒延迟，另按 TTS 计费。")
                .font(.caption)
                .foregroundStyle(.secondary)
        case .macOSSystem:
            Text("完全本地离线：收到英文译文分句后 ~50ms 立即由 macOS 语音引擎合成并路由到指定输出设备，稳定无等待。")
                .font(.caption)
                .foregroundStyle(.secondary)
        case .localKokoro:
            if let kokoro = coordinator.kokoroInstallation {
                Text("已检测到你电脑中的 Kokoro-82M（\(kokoro.availableVoices.count) 个英美神经音色）。注意：Memo 附带的 kokoro-cli 每次调用需重新加载 PyTorch 模型（约 15~25 秒），更适合高质量逐句回放；实时开会建议用前两项。")
                    .font(.caption)
                    .foregroundStyle(.orange)
            } else {
                Text("未检测到本机 Kokoro-82M，将自动回退到 macOS 系统语音。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    // MARK: - Tab 4: Appearance

    private var appearanceTab: some View {
        Form {
            Section("悬浮字幕条显示") {
                Picker("显示模式", selection: $coordinator.config.displayMode) {
                    ForEach(SubtitleDisplayMode.allCases) { mode in
                        Text(mode.displayName).tag(mode)
                    }
                }

                HStack {
                    Text("译文字号")
                    Slider(value: $coordinator.config.fontSize, in: 14 ... 28, step: 1)
                    Text("\(Int(coordinator.config.fontSize)) pt")
                        .monospacedDigit()
                        .frame(width: 48, alignment: .trailing)
                }

                HStack {
                    Text("背景不透明度")
                    Slider(value: $coordinator.config.hudOpacity, in: 0.45 ... 0.96, step: 0.02)
                    Text("\(Int(coordinator.config.hudOpacity * 100))%")
                        .monospacedDigit()
                        .frame(width: 48, alignment: .trailing)
                }

                Stepper(
                    "悬浮窗最多展示最近 \(coordinator.config.maxVisibleSegments) 条对话",
                    value: $coordinator.config.maxVisibleSegments,
                    in: 1 ... 5
                )
            }

            Section("实时效果预览") {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Text("对方 1")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(.cyan)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color.cyan.opacity(0.18))
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                        Text("我们把上线时间定在下周二，先灰度放量 10%。")
                            .font(.system(size: CGFloat(coordinator.config.fontSize), weight: .semibold))
                            .foregroundStyle(.white)
                            .lineLimit(nil)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if coordinator.config.displayMode != .translationOnly {
                        Text("Let's target next Tuesday for launch with a 10% gradual rollout.")
                            .font(.system(size: max(12, CGFloat(coordinator.config.fontSize) * 0.76)))
                            .foregroundStyle(.white.opacity(0.68))
                            .lineLimit(nil)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.leading, 48)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.black.opacity(coordinator.config.hudOpacity * 0.85))
                .clipShape(RoundedRectangle(cornerRadius: 12))
            }
        }
        .formStyle(.grouped)
    }

    @ViewBuilder
    private func sampleRecorderRow(_ kind: MeetingTranslatorCoordinator.VoiceSampleKind) -> some View {
        let isThis = coordinator.recordingSampleKind == kind
        let recordedSeconds = kind == .reference ? coordinator.referenceSampleSeconds : coordinator.consentSampleSeconds
        HStack(spacing: 10) {
            if isThis {
                Button {
                    coordinator.stopSampleRecording()
                } label: {
                    Label("停止录制", systemImage: "stop.circle.fill")
                }
                .buttonStyle(.borderedProminent)
                .tint(.red)

                ProgressView(value: Double(coordinator.recordingLevel), total: 1.0)
                    .frame(width: 96)
                Text(String(format: "● %.1f s", coordinator.recordingSeconds))
                    .monospacedDigit()
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(.red)
            } else {
                Button {
                    coordinator.startSampleRecording(kind)
                } label: {
                    Label(recordedSeconds > 0 ? "重录" : "开始录制", systemImage: "record.circle")
                }
                .buttonStyle(.borderedProminent)
                .disabled(coordinator.recordingSampleKind != nil)

                if recordedSeconds > 0 {
                    Text(String(format: "已录 %.1f 秒", recordedSeconds))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Button {
                        coordinator.playSample(kind)
                    } label: {
                        Label("试听", systemImage: "play.circle")
                    }
                    .buttonStyle(.bordered)
                    .help("回放检查")
                }
            }
        }
    }

    private var captureSelectionBinding: Binding<String> {
        Binding(
            get: {
                switch coordinator.config.captureTarget {
                case .allSystemAudio: return "ALL"
                case .specificApp(let bundleID, _): return "APP:\(bundleID)"
                case .audioInputDevice(let uid, _): return "DEV:\(uid)"
                }
            },
            set: { newValue in
                if newValue == "ALL" {
                    coordinator.config.captureTarget = .allSystemAudio
                } else if newValue.hasPrefix("APP:") {
                    let bundleID = String(newValue.dropFirst(4))
                    if let app = coordinator.runningApps.first(where: { $0.bundleID == bundleID }) {
                        coordinator.config.captureTarget = .specificApp(bundleID: app.bundleID, name: app.name)
                    }
                } else if newValue.hasPrefix("DEV:") {
                    let uid = String(newValue.dropFirst(4))
                    if let dev = coordinator.inputDevices.first(where: { $0.id == uid }) {
                        coordinator.config.captureTarget = .audioInputDevice(uid: dev.id, name: dev.name)
                    }
                }
            }
        )
    }

    private func runConnectionTest() {
        uiState.isTestingConnection = true
        uiState.testStatusMessage = nil
        Task {
            let result = await coordinator.testActiveProviderConnection()
            await MainActor.run {
                uiState.isTestingConnection = false
                switch result {
                case .success(let msg):
                    uiState.testSucceeded = true
                    uiState.testStatusMessage = msg
                case .failure(let error):
                    uiState.testSucceeded = false
                    uiState.testStatusMessage = error.localizedDescription
                }
            }
        }
    }
}
