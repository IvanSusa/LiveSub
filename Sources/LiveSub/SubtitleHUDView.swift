import AppKit
import LiveSubCore
import Observation
import SwiftUI

@MainActor
@Observable
final class HUDViewState {
    var hoveredSegmentID: UUID?
}

/// Pure SwiftUI wrapping flow layout so the HUD toolbar adapts seamlessly from ultrawide bars
/// down to narrow 320 pt sidebars without clipping or overlapping controls.
struct WrapFlowLayout: Layout {
    var horizontalSpacing: CGFloat = 6
    var verticalSpacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        let rows = computeRows(maxWidth: maxWidth, subviews: subviews)
        let height = rows.reduce(CGFloat(0)) { partial, row in
            partial + row.height
        } + max(0, CGFloat(rows.count - 1)) * verticalSpacing
        let usedWidth = proposal.width ?? rows.map(\.width).max() ?? 0
        return CGSize(width: usedWidth, height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let rows = computeRows(maxWidth: bounds.width, subviews: subviews)
        var y = bounds.minY
        for row in rows {
            var x = bounds.minX
            for item in row.items {
                let yOffset = (row.height - item.size.height) / 2
                item.subview.place(
                    at: CGPoint(x: x, y: y + yOffset),
                    proposal: ProposedViewSize(item.size)
                )
                x += item.size.width + horizontalSpacing
            }
            y += row.height + verticalSpacing
        }
    }

    private struct PlacedItem {
        let subview: LayoutSubview
        let size: CGSize
    }

    private struct Row {
        var items: [PlacedItem] = []
        var width: CGFloat = 0
        var height: CGFloat = 0
    }

    private func computeRows(maxWidth: CGFloat, subviews: Subviews) -> [Row] {
        var rows: [Row] = []
        var current = Row()

        for subview in subviews {
            let measured = subview.sizeThatFits(.unspecified)
            let widthWithGap = current.items.isEmpty ? measured.width : (horizontalSpacing + measured.width)
            if !current.items.isEmpty && (current.width + widthWithGap > maxWidth) {
                rows.append(current)
                current = Row()
            }
            let addition = current.items.isEmpty ? measured.width : (horizontalSpacing + measured.width)
            current.items.append(PlacedItem(subview: subview, size: measured))
            current.width += addition
            current.height = max(current.height, measured.height)
        }
        if !current.items.isEmpty {
            rows.append(current)
        }
        return rows
    }
}

struct SubtitleHUDView: View {
    @Bindable var coordinator: MeetingTranslatorCoordinator
    @Bindable var uiState: HUDViewState
    let onOpenTranscript: () -> Void
    let onOpenSettings: () -> Void
    let onHideHUD: () -> Void
    let onLockToggled: () -> Void
    let onPinToggled: () -> Void

    var body: some View {
        ZStack {
            VStack(spacing: 0) {
                topControlBar
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        ZStack {
                            Color.black.opacity(0.26)
                            WindowDragArea(isLocked: coordinator.config.hudLocked)
                        }
                    )

                Divider()
                    .overlay(Color.white.opacity(0.10))

                if let errorBanner = activeBannerMessage {
                    bannerBar(message: errorBanner)
                }

                subtitleContentArea
            }
            .background(
                ZStack {
                    VisualEffectHUDView(
                        material: .hudWindow,
                        blendingMode: .behindWindow,
                        canMoveWindow: false
                    )
                    Color.black.opacity(max(0.25, coordinator.config.hudOpacity * 0.72))
                }
            )
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.16), lineWidth: 1)
            )
            .padding(2)
            // Full 8-way interactive resize zones flush with the outer panel bounds (edges first, corners on top)
            .overlay(alignment: .top) {
                WindowEdgeResizeHandle(edge: .top)
                    .frame(maxWidth: .infinity)
                    .frame(height: 10)
            }
            .overlay(alignment: .bottom) {
                WindowEdgeResizeHandle(edge: .bottom)
                    .frame(maxWidth: .infinity)
                    .frame(height: 10)
            }
            .overlay(alignment: .leading) {
                WindowEdgeResizeHandle(edge: .left)
                    .frame(width: 10)
                    .frame(maxHeight: .infinity)
            }
            .overlay(alignment: .trailing) {
                WindowEdgeResizeHandle(edge: .right)
                    .frame(width: 10)
                    .frame(maxHeight: .infinity)
            }
            .overlay(alignment: .topLeading) {
                WindowEdgeResizeHandle(edge: .topLeft)
                    .frame(width: 18, height: 18)
            }
            .overlay(alignment: .topTrailing) {
                WindowEdgeResizeHandle(edge: .topRight)
                    .frame(width: 18, height: 18)
            }
            .overlay(alignment: .bottomLeading) {
                WindowEdgeResizeHandle(edge: .bottomLeft)
                    .frame(width: 18, height: 18)
            }
            .overlay(alignment: .bottomTrailing) {
                WindowResizeCornerGrip()
                    .frame(width: 22, height: 22)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var activeBannerMessage: String? {
        if let err = coordinator.lastBannerError, !err.isEmpty {
            return err
        }
        if coordinator.isContinuousInterpretation && !coordinator.headphonesDetected {
            return "同传模式需要戴耳机：当前输出像是外放，播报声会被麦克风收进去。戴上耳机后可忽略此提示。"
        }
        if let missing = coordinator.missingCredentialsMessage {
            return missing
        }
        return nil
    }

    // MARK: - Responsive Wrapping Top Control Strip

    private var topControlBar: some View {
        WrapFlowLayout(horizontalSpacing: 6, verticalSpacing: 6) {
            // Group 1: Drag grip + Start/Stop + Model Engine Switcher
            HStack(spacing: 6) {
                ZStack {
                    WindowDragArea(isLocked: coordinator.config.hudLocked)
                    Image(systemName: "line.3.horizontal")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(.white.opacity(coordinator.config.hudLocked ? 0.22 : 0.65))
                        .allowsHitTesting(false)
                }
                .frame(width: 18, height: 22)
                .help(coordinator.config.hudLocked ? "位置已锁定，点击锁图标解锁拖动" : "按住拖动悬浮框（任意空白区域也可直接拖动）")

                startStopButton
                providerPickerPill
            }

            // Group 2: Dual tracks + language swap (each track includes quick input-source picker)
            HStack(spacing: 5) {
                trackControlPill(
                    track: .remote,
                    label: "对方",
                    color: .cyan,
                    enabled: $coordinator.config.remoteEnabled,
                    language: $coordinator.config.remoteTargetLanguage,
                    level: coordinator.remoteAudioLevel,
                    speaking: coordinator.remoteSpeaking,
                    state: coordinator.remoteState
                )

                Button {
                    coordinator.swapLanguages()
                } label: {
                    Image(systemName: "arrow.left.arrow.right")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.75))
                        .frame(width: 20, height: 20)
                        .background(Color.white.opacity(0.08))
                        .clipShape(Circle())
                }
                .buttonStyle(.plain)
                .help("互换对方与我的目标语言")

                trackControlPill(
                    track: .local,
                    label: "我",
                    color: .mint,
                    enabled: $coordinator.config.localEnabled,
                    language: $coordinator.config.localTargetLanguage,
                    level: coordinator.localAudioLevel,
                    speaking: coordinator.localSpeaking,
                    state: coordinator.localState
                )
            }

            // Group 3: Quick action icons (Clear, Local EN TTS, Remote Voice, Lock, Transcript, Settings, Hide)
            HStack(spacing: 4) {
                hudIconButton(
                    systemName: "eraser.fill",
                    tint: coordinator.hudSegments.isEmpty ? .white.opacity(0.32) : .white.opacity(0.88),
                    help: "清屏（清空当前悬浮窗字幕，完整会议记录仍保留）"
                ) {
                    coordinator.clearHUDScreen()
                }
                .disabled(coordinator.hudSegments.isEmpty)

                // Continuous simultaneous interpretation (talk non-stop, translation plays continuously)
                Button {
                    coordinator.setContinuousInterpretation(!coordinator.isContinuousInterpretation)
                } label: {
                    HStack(spacing: 3) {
                        Image(systemName: "headphones")
                            .font(.system(size: 11, weight: .semibold))
                        Text("同传")
                            .font(.system(size: 10, weight: .bold, design: .rounded))
                    }
                    .foregroundStyle(coordinator.isContinuousInterpretation ? .black : .white.opacity(0.72))
                    .padding(.horizontal, 7)
                    .frame(height: 24)
                    .background(
                        coordinator.isContinuousInterpretation
                            ? Color.cyan.opacity(0.92)
                            : Color.white.opacity(0.08)
                    )
                    .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                }
                .buttonStyle(.plain)
                .help(
                    coordinator.isContinuousInterpretation
                        ? "持续同传已开启：你可以不停地说，译文实时连续播放（请戴耳机）· 点击切回智能轮流"
                        : "开启持续同传：不停说、实时连续翻译（需要戴耳机，外放会产生回声）"
                )

                // Quick toggle for My Chinese -> English real-time TTS output
                Button {
                    coordinator.config.localTTSEnabled.toggle()
                } label: {
                    HStack(spacing: 3) {
                        Image(systemName: coordinator.isLocalTTSSpeaking ? "waveform" : "person.wave.2.fill")
                            .font(.system(size: 11, weight: .semibold))
                        Text("TTS")
                            .font(.system(size: 10, weight: .bold, design: .rounded))
                    }
                    .foregroundStyle(coordinator.config.localTTSEnabled ? .black : .white.opacity(0.72))
                    .padding(.horizontal, 7)
                    .frame(height: 24)
                    .background(
                        coordinator.config.localTTSEnabled
                            ? Color.mint.opacity(0.92)
                            : Color.white.opacity(0.08)
                    )
                    .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                }
                .buttonStyle(.plain)
                .help(
                    coordinator.config.localTTSEnabled
                        ? "已开启我的实时译文语音输出（\(coordinator.config.localTTSEngine.shortLabel)）· 点击关闭"
                        : "点击开启「我说中文 → 实时英文 TTS 语音输出」（当前引擎：\(coordinator.config.localTTSEngine.shortLabel)）"
                )

                hudIconButton(
                    systemName: coordinator.config.playTranslatedAudio ? "speaker.wave.2.fill" : "speaker.slash",
                    tint: coordinator.config.playTranslatedAudio ? .orange : .white.opacity(0.72),
                    help: coordinator.config.playTranslatedAudio ? "已开启对方译文播报（点击静音仅看字幕）" : "对方仅字幕模式（点击可开启对方同传语音播报）"
                ) {
                    coordinator.config.playTranslatedAudio.toggle()
                }

                hudIconButton(
                    systemName: coordinator.config.hudAlwaysOnTop ? "pin.fill" : "pin.slash",
                    tint: coordinator.config.hudAlwaysOnTop ? .cyan : .white.opacity(0.65),
                    help: coordinator.config.hudAlwaysOnTop ? "已固定置顶在最前（点击取消，恢复正常窗口叠放）" : "普通叠放模式（点击固定置顶在所有页面最前）"
                ) {
                    coordinator.config.hudAlwaysOnTop.toggle()
                    onPinToggled()
                }

                hudIconButton(
                    systemName: coordinator.config.hudLocked ? "lock.fill" : "lock.open",
                    tint: coordinator.config.hudLocked ? .yellow : .white.opacity(0.72),
                    help: coordinator.config.hudLocked ? "已锁定位置（点击解锁拖动）" : "点击锁定悬浮窗位置"
                ) {
                    coordinator.config.hudLocked.toggle()
                    onLockToggled()
                }

                hudIconButton(
                    systemName: "doc.text.magnifyingglass",
                    tint: .white.opacity(0.85),
                    help: "查看完整双语会议记录与导出 (\(coordinator.allSegments.count) 条)"
                ) {
                    onOpenTranscript()
                }

                hudIconButton(
                    systemName: "gearshape.fill",
                    tint: .white.opacity(0.85),
                    help: "设置（API Key、抓音、中→英 TTS 引擎与输出设备、字幕外观）"
                ) {
                    onOpenSettings()
                }

                hudIconButton(
                    systemName: "xmark",
                    tint: .white.opacity(0.65),
                    help: "隐藏悬浮条（可从顶部菜单栏重新打开）"
                ) {
                    onHideHUD()
                }
            }
        }
    }

    private var startStopButton: some View {
        Button {
            coordinator.toggleSession()
        } label: {
            HStack(spacing: 6) {
                Circle()
                    .fill(statusDotColor)
                    .frame(width: 7, height: 7)
                Text(coordinator.isSessionRunning ? "停止 \(coordinator.formattedDuration)" : "开始同传")
                    .font(.system(size: 12, weight: .semibold, design: .rounded))
                    .monospacedDigit()
            }
            .foregroundStyle(.white)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(
                coordinator.isSessionRunning
                    ? Color.red.opacity(0.78)
                    : Color.accentColor.opacity(0.90)
            )
            .clipShape(Capsule())
        }
        .buttonStyle(.plain)
    }

    private var statusDotColor: Color {
        if !coordinator.isSessionRunning { return .white.opacity(0.7) }
        if coordinator.remoteState == .live || coordinator.localState == .live { return .green }
        return .yellow
    }

    private var providerPickerPill: some View {
        Menu {
            Text("实时同传引擎（各平台密钥独立保存）")
            Divider()
            ForEach(TranslationProviderID.allCases) { provider in
                let isSelected = coordinator.config.provider == provider
                let configured = coordinator.hasCredentials(for: provider)
                Button {
                    coordinator.config.provider = provider
                } label: {
                    let suffix = configured ? "" : "（未配密钥）"
                    Text("\(isSelected ? "✓ " : "")\(provider.shortLabel)\(provider.chinaDirectFriendly && provider != .customRealtime ? " · 直连" : "")\(suffix)")
                }
            }
            Divider()
            Button {
                onOpenSettings()
            } label: {
                Label("配置引擎密钥与参数…", systemImage: "gearshape")
            }
        } label: {
            HStack(spacing: 4) {
                Circle()
                    .fill(coordinator.hasActiveProviderCredentials ? Color.mint.opacity(0.9) : Color.orange.opacity(0.9))
                    .frame(width: 6, height: 6)
                Text(coordinator.config.provider.shortLabel)
                    .font(.system(size: 11, weight: .semibold, design: .rounded))
                    .foregroundStyle(.white.opacity(0.92))
                Image(systemName: "chevron.down")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundStyle(.white.opacity(0.55))
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(Color.white.opacity(0.11))
            .overlay(
                Capsule()
                    .strokeBorder(Color.white.opacity(0.16), lineWidth: 0.8)
            )
            .clipShape(Capsule())
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("切换实时同传模型引擎（当前：\(coordinator.config.provider.displayName)）")
    }

    private func trackControlPill(
        track: SpeakerTrack,
        label: String,
        color: Color,
        enabled: Binding<Bool>,
        language: Binding<TranslationLanguage>,
        level: Float,
        speaking: Bool,
        state: TrackConnectionState
    ) -> some View {
        HStack(spacing: 4) {
            Button {
                enabled.wrappedValue.toggle()
            } label: {
                HStack(spacing: 4) {
                    Circle()
                        .fill(enabled.wrappedValue ? (state == .live ? color : color.opacity(0.6)) : Color.gray.opacity(0.45))
                        .frame(width: 6, height: 6)
                    Text(label)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(enabled.wrappedValue ? .white : .white.opacity(0.42))
                }
            }
            .buttonStyle(.plain)
            .help("点击开关「\(label)」音轨")

            // Quick input signal selector right on the floating HUD
            Menu {
                if track == .remote {
                    Text("当前输入：\(coordinator.config.captureTarget.displayName)")
                    Divider()
                    Button {
                        coordinator.config.captureTarget = .allSystemAudio
                    } label: {
                        HStack {
                            Text("🔊 全部系统音频（排除 LiveSub）")
                            if coordinator.config.captureTarget == .allSystemAudio {
                                Image(systemName: "checkmark")
                            }
                        }
                    }

                    if !coordinator.runningApps.isEmpty {
                        Section("指定应用") {
                            ForEach(coordinator.runningApps.prefix(12)) { app in
                                Button {
                                    coordinator.config.captureTarget = .specificApp(bundleID: app.bundleID, name: app.name)
                                } label: {
                                    HStack {
                                        Text(app.isLikelyMeetingApp ? "★ \(app.name)" : app.name)
                                        if case .specificApp(let bid, _) = coordinator.config.captureTarget, bid == app.bundleID {
                                            Image(systemName: "checkmark")
                                        }
                                    }
                                }
                            }
                        }
                    }

                    if !coordinator.inputDevices.isEmpty {
                        Section("音频输入设备") {
                            ForEach(coordinator.inputDevices) { dev in
                                Button {
                                    coordinator.config.captureTarget = .audioInputDevice(uid: dev.id, name: dev.name)
                                } label: {
                                    HStack {
                                        Text(dev.isVirtual ? "🔌 \(dev.name)" : "🎙️ \(dev.name)")
                                        if case .audioInputDevice(let uid, _) = coordinator.config.captureTarget, uid == dev.id {
                                            Image(systemName: "checkmark")
                                        }
                                    }
                                }
                            }
                        }
                    }

                    Divider()
                    Button("刷新设备与应用列表") {
                        coordinator.refreshHardwareCatalogs()
                    }
                } else {
                    Text("当前麦：\(coordinator.currentLocalInputName)")
                    Divider()
                    Button {
                        coordinator.config.localInputDeviceUID = ""
                    } label: {
                        HStack {
                            Text("跟随系统默认输入")
                            if coordinator.config.localInputDeviceUID.isEmpty {
                                Image(systemName: "checkmark")
                            }
                        }
                    }
                    Divider()
                    ForEach(coordinator.inputDevices) { dev in
                        Button {
                            coordinator.config.localInputDeviceUID = dev.id
                        } label: {
                            HStack {
                                let suffix = dev.isDefault ? " (默认)" : (dev.isVirtual ? " (虚拟)" : "")
                                Text("\(dev.isVirtual ? "🔌" : "🎙️") \(dev.name)\(suffix)")
                                if coordinator.config.localInputDeviceUID == dev.id {
                                    Image(systemName: "checkmark")
                                }
                            }
                        }
                    }
                    Divider()
                    Button("刷新输入设备列表") {
                        coordinator.refreshHardwareCatalogs()
                    }
                }
            } label: {
                Image(systemName: track == .remote ? "waveform.badge.magnifyingglass" : "mic.badge.plus")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(.white.opacity(enabled.wrappedValue ? 0.72 : 0.35))
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .help(
                track == .remote
                    ? "选择「对方」输入信号（当前：\(coordinator.config.captureTarget.displayName)）"
                    : "选择「我」的麦克风输入设备（当前：\(coordinator.currentLocalInputName)）"
            )

            MiniAudioMeter(level: enabled.wrappedValue ? level : 0, color: color, speaking: speaking)

            Text("→")
                .font(.system(size: 10))
                .foregroundStyle(.white.opacity(0.45))

            Menu {
                ForEach(TranslationLanguage.allCases) { lang in
                    Button {
                        language.wrappedValue = lang
                    } label: {
                        HStack {
                            Text(lang.displayName)
                            if language.wrappedValue == lang {
                                Image(systemName: "checkmark")
                            }
                        }
                    }
                }
            } label: {
                Text(language.wrappedValue.shortLabel)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(enabled.wrappedValue ? color : .white.opacity(0.4))
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(Color.white.opacity(enabled.wrappedValue ? 0.10 : 0.04))
        .clipShape(Capsule())
    }

    private func hudIconButton(
        systemName: String,
        tint: Color,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(tint)
                .frame(width: 24, height: 24)
                .background(Color.white.opacity(0.08))
                .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private func bannerBar(message: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 11))
                .foregroundStyle(.yellow)
            Text(message)
                .font(.system(size: 11.5))
                .foregroundStyle(.white.opacity(0.92))
                .lineLimit(nil)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 4)
            Button("设置") {
                onOpenSettings()
            }
            .font(.system(size: 11, weight: .semibold))
            .buttonStyle(.plain)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(Color.white.opacity(0.16))
            .clipShape(Capsule())
            .foregroundStyle(.white)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(Color.orange.opacity(0.24))
    }

    // MARK: - Responsive Auto-Wrapping Subtitle Area

    private var subtitleContentArea: some View {
        GeometryReader { geo in
            let isCompact = geo.size.width < 460
            ZStack(alignment: .bottomLeading) {
                WindowDragArea(isLocked: coordinator.config.hudLocked)

                if coordinator.hudSegments.isEmpty {
                    emptyPlaceholder
                        .frame(width: max(120, geo.size.width - 28))
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .padding(.horizontal, 14)
                } else {
                    // Use zero-intrinsic Color.clear + bottomLeading overlay so overflowing subtitles
                    // stay bottom-anchored without ever imposing a minimum height on the window.
                    Color.clear
                        .overlay(alignment: .bottomLeading) {
                            VStack(alignment: .leading, spacing: isCompact ? 8 : 10) {
                                ForEach(coordinator.hudSegments) { segment in
                                    subtitleRow(segment, isCompact: isCompact)
                                        .id(segment.id)
                                }
                            }
                            .padding(.horizontal, isCompact ? 10 : 14)
                            .padding(.vertical, 10)
                            .frame(width: geo.size.width, alignment: .bottomLeading)
                        }
                }
            }
            .frame(width: geo.size.width, height: geo.size.height, alignment: .bottomLeading)
            .clipped()
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var emptyPlaceholder: some View {
        VStack(spacing: 6) {
            if coordinator.hasHiddenHistoryOnHUD {
                Text("屏幕已清空，等待新语音…")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(.white.opacity(0.84))
                    .lineLimit(nil)
                    .fixedSize(horizontal: false, vertical: true)
                    .allowsHitTesting(false)
                WrapFlowLayout(horizontalSpacing: 8, verticalSpacing: 6) {
                    Button("恢复显示此前 \(coordinator.allSegments.count) 条") {
                        coordinator.restoreHUDScreen()
                    }
                    .font(.system(size: 11.5, weight: .medium))
                    .buttonStyle(.plain)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color.white.opacity(0.12))
                    .clipShape(Capsule())
                    .foregroundStyle(.white.opacity(0.88))

                    Button("打开完整记录") {
                        onOpenTranscript()
                    }
                    .font(.system(size: 11.5, weight: .medium))
                    .buttonStyle(.plain)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color.white.opacity(0.08))
                    .clipShape(Capsule())
                    .foregroundStyle(.white.opacity(0.75))
                }
            } else {
                Text(coordinator.isSessionRunning ? "正在聆听会议语音，说话后将即时显示双语字幕…" : "点击左上角「开始同传」启动实时双向翻译")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(.white.opacity(0.84))
                    .lineLimit(nil)
                    .fixedSize(horizontal: false, vertical: true)
                    .allowsHitTesting(false)
                Text("拖窄/拉宽窗口均自动回行排版 · 点「TTS」可实时将你的中文转为英文语音输出")
                    .font(.system(size: 11.5))
                    .foregroundStyle(.white.opacity(0.52))
                    .lineLimit(nil)
                    .fixedSize(horizontal: false, vertical: true)
                    .allowsHitTesting(false)
            }
        }
        .multilineTextAlignment(.center)
    }

    @ViewBuilder
    private func subtitleRow(_ segment: SubtitleSegment, isCompact: Bool) -> some View {
        let accent: Color = SpeakerPalette.color(for: segment)
        let mainFontSize = CGFloat(coordinator.config.fontSize)
        let subFontSize = max(12, mainFontSize * 0.76)

        Group {
            if isCompact {
                // Narrow window mode: stack speaker badge above full-width wrapping text
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        speakerBadge(segment: segment, accent: accent)
                        Spacer(minLength: 4)
                        copyButtonIfHovered(segment)
                    }
                    subtitleTextBlock(segment: segment, mainFontSize: mainFontSize, subFontSize: subFontSize)
                }
            } else {
                // Wide window mode: badge on left, auto-wrapping text on right
                HStack(alignment: .top, spacing: 10) {
                    speakerBadge(segment: segment, accent: accent)
                        .padding(.top, 2)
                    subtitleTextBlock(segment: segment, mainFontSize: mainFontSize, subFontSize: subFontSize)
                    copyButtonIfHovered(segment)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onHover { hovering in
            uiState.hoveredSegmentID = hovering ? segment.id : nil
        }
    }

    private func speakerBadge(segment: SubtitleSegment, accent: Color) -> some View {
        HStack(spacing: 4) {
            Text(segment.speakerLabel)
                .font(.system(size: 11, weight: .bold))
            if !segment.isFinal {
                Circle()
                    .fill(accent)
                    .frame(width: 5, height: 5)
            }
        }
        .foregroundStyle(accent)
        .padding(.horizontal, 7)
        .padding(.vertical, 3)
        .background(accent.opacity(0.16))
        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        .fixedSize()
        .allowsHitTesting(false)
    }

    private func subtitleTextBlock(segment: SubtitleSegment, mainFontSize: CGFloat, subFontSize: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            switch coordinator.config.displayMode {
            case .bilingualTranslationFirst:
                if !segment.translatedText.isEmpty {
                    Text(segment.translatedText)
                        .font(.system(size: mainFontSize, weight: .semibold))
                        .foregroundStyle(.white)
                        .lineLimit(nil)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    Text("翻译中…")
                        .font(.system(size: mainFontSize * 0.85, weight: .medium))
                        .foregroundStyle(.white.opacity(0.45))
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                if !segment.originalText.isEmpty {
                    Text(segment.originalText)
                        .font(.system(size: subFontSize, weight: .regular))
                        .foregroundStyle(.white.opacity(0.68))
                        .lineLimit(nil)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }

            case .bilingualOriginalFirst:
                if !segment.originalText.isEmpty {
                    Text(segment.originalText)
                        .font(.system(size: subFontSize, weight: .regular))
                        .foregroundStyle(.white.opacity(0.72))
                        .lineLimit(nil)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                if !segment.translatedText.isEmpty {
                    Text(segment.translatedText)
                        .font(.system(size: mainFontSize, weight: .semibold))
                        .foregroundStyle(.white)
                        .lineLimit(nil)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }

            case .translationOnly:
                let text = segment.translatedText.isEmpty ? segment.originalText : segment.translatedText
                Text(text)
                    .font(.system(size: mainFontSize, weight: .semibold))
                    .foregroundStyle(.white)
                    .lineLimit(nil)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .allowsHitTesting(false)
    }

    @ViewBuilder
    private func copyButtonIfHovered(_ segment: SubtitleSegment) -> some View {
        if uiState.hoveredSegmentID == segment.id {
            Button {
                let combined = [segment.translatedText, segment.originalText]
                    .filter { !$0.isEmpty }
                    .joined(separator: "\n")
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(combined, forType: .string)
            } label: {
                Image(systemName: "doc.on.doc")
                    .font(.system(size: 11))
                    .foregroundStyle(.white.opacity(0.75))
                    .padding(5)
                    .background(Color.white.opacity(0.12))
                    .clipShape(RoundedRectangle(cornerRadius: 6))
            }
            .buttonStyle(.plain)
            .help("复制这一条双语字幕")
        }
    }
}

struct MiniAudioMeter: View {
    let level: Float
    let color: Color
    let speaking: Bool

    var body: some View {
        HStack(spacing: 1.5) {
            ForEach(0..<4, id: \.self) { idx in
                let threshold = Float(idx) * 0.24 + 0.05
                let lit = level >= threshold
                RoundedRectangle(cornerRadius: 1)
                    .fill(lit ? (speaking ? color : color.opacity(0.55)) : Color.white.opacity(0.16))
                    .frame(width: 2.5, height: CGFloat(5 + idx * 2))
            }
        }
        .frame(height: 12)
    }
}

final class DraggableNSView: NSView {
    var isLocked = false

    override var mouseDownCanMoveWindow: Bool { false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        guard !isLocked, let win = window else {
            super.mouseDown(with: event)
            return
        }
        // Leave a 10 pt outer border free for edge/corner resizing
        let p = event.locationInWindow
        let b = win.frame.size
        let edgeMargin: CGFloat = 10
        if p.x <= edgeMargin || p.x >= b.width - edgeMargin || p.y <= edgeMargin || p.y >= b.height - edgeMargin {
            super.mouseDown(with: event)
            return
        }
        win.performDrag(with: event)
    }
}

enum ResizeEdgeKind {
    case top
    case bottom
    case left
    case right
    case topLeft
    case topRight
    case bottomLeft
    case bottomRight
}

final class ResizeHandleNSView: NSView {
    var edge: ResizeEdgeKind = .bottomRight
    private var initialMouseScreen: NSPoint = .zero
    private var initialWindowFrame: NSRect = .zero
    private var isHovering = false
    private var trackingAreaRef: NSTrackingArea?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let existing = trackingAreaRef {
            removeTrackingArea(existing)
        }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .cursorUpdate, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        trackingAreaRef = area
    }

    override func resetCursorRects() {
        addCursorRect(bounds, cursor: cursorForEdge())
    }

    override func cursorUpdate(with event: NSEvent) {
        cursorForEdge().set()
    }

    override func mouseEntered(with event: NSEvent) {
        isHovering = true
        cursorForEdge().set()
        needsDisplay = true
    }

    override func mouseExited(with event: NSEvent) {
        isHovering = false
        NSCursor.arrow.set()
        needsDisplay = true
    }

    override func mouseDown(with event: NSEvent) {
        guard let win = window else { return }
        initialMouseScreen = NSEvent.mouseLocation
        initialWindowFrame = win.frame
        cursorForEdge().set()
    }

    override func mouseDragged(with event: NSEvent) {
        guard let win = window else { return }
        let current = NSEvent.mouseLocation
        let dx = current.x - initialMouseScreen.x
        let dy = current.y - initialMouseScreen.y

        let minW = win.minSize.width > 0 ? win.minSize.width : 320
        let maxW = win.maxSize.width > 0 ? win.maxSize.width : 1800
        let minH = win.minSize.height > 0 ? win.minSize.height : 120
        let maxH = win.maxSize.height > 0 ? win.maxSize.height : 960

        var frame = initialWindowFrame
        switch edge {
        case .right:
            frame.size.width = max(minW, min(maxW, initialWindowFrame.width + dx))
        case .left:
            let newW = max(minW, min(maxW, initialWindowFrame.width - dx))
            frame.origin.x = initialWindowFrame.maxX - newW
            frame.size.width = newW
        case .top:
            frame.size.height = max(minH, min(maxH, initialWindowFrame.height + dy))
        case .bottom:
            let newH = max(minH, min(maxH, initialWindowFrame.height - dy))
            frame.origin.y = initialWindowFrame.maxY - newH
            frame.size.height = newH
        case .topLeft:
            let newW = max(minW, min(maxW, initialWindowFrame.width - dx))
            frame.origin.x = initialWindowFrame.maxX - newW
            frame.size.width = newW
            frame.size.height = max(minH, min(maxH, initialWindowFrame.height + dy))
        case .topRight:
            frame.size.width = max(minW, min(maxW, initialWindowFrame.width + dx))
            frame.size.height = max(minH, min(maxH, initialWindowFrame.height + dy))
        case .bottomLeft:
            let newW = max(minW, min(maxW, initialWindowFrame.width - dx))
            let newH = max(minH, min(maxH, initialWindowFrame.height - dy))
            frame.origin.x = initialWindowFrame.maxX - newW
            frame.size.width = newW
            frame.origin.y = initialWindowFrame.maxY - newH
            frame.size.height = newH
        case .bottomRight:
            let newW = max(minW, min(maxW, initialWindowFrame.width + dx))
            let newH = max(minH, min(maxH, initialWindowFrame.height - dy))
            frame.size.width = newW
            frame.origin.y = initialWindowFrame.maxY - newH
            frame.size.height = newH
        }
        win.setFrame(frame, display: true)
        cursorForEdge().set()
    }

    override func mouseUp(with event: NSEvent) {
        window?.saveFrame(usingName: FloatingHUDWindowController.frameAutosaveName)
    }

    override func draw(_ dirtyRect: NSRect) {
        if edge == .bottomRight {
            let color = NSColor.white.withAlphaComponent(isHovering ? 0.80 : 0.34)
            color.setStroke()
            let path = NSBezierPath()
            path.lineWidth = 1.5
            path.lineCapStyle = .round
            path.move(to: NSPoint(x: bounds.maxX - 13, y: bounds.minY + 4))
            path.line(to: NSPoint(x: bounds.maxX - 4, y: bounds.minY + 13))
            path.move(to: NSPoint(x: bounds.maxX - 8, y: bounds.minY + 4))
            path.line(to: NSPoint(x: bounds.maxX - 4, y: bounds.minY + 8))
            path.stroke()
            return
        }

        // Subtle centered grab pill when hovering top/bottom edges so height resizing is immediately discoverable
        if isHovering && (edge == .top || edge == .bottom) {
            let pillW: CGFloat = min(48, bounds.width * 0.25)
            let pillH: CGFloat = 3
            let rect = NSRect(
                x: bounds.midX - pillW / 2,
                y: edge == .top ? bounds.maxY - 5 : bounds.minY + 2,
                width: pillW,
                height: pillH
            )
            NSColor.white.withAlphaComponent(0.55).setFill()
            NSBezierPath(roundedRect: rect, xRadius: 1.5, yRadius: 1.5).fill()
        }
    }

    private func cursorForEdge() -> NSCursor {
        switch edge {
        case .left:
            return .frameResize(position: .left, directions: .all)
        case .right:
            return .frameResize(position: .right, directions: .all)
        case .top:
            return .frameResize(position: .top, directions: .all)
        case .bottom:
            return .frameResize(position: .bottom, directions: .all)
        case .topLeft:
            return .frameResize(position: .topLeft, directions: .all)
        case .topRight:
            return .frameResize(position: .topRight, directions: .all)
        case .bottomLeft:
            return .frameResize(position: .bottomLeft, directions: .all)
        case .bottomRight:
            return .frameResize(position: .bottomRight, directions: .all)
        }
    }
}

struct WindowEdgeResizeHandle: NSViewRepresentable {
    let edge: ResizeEdgeKind

    func makeNSView(context: Context) -> ResizeHandleNSView {
        let view = ResizeHandleNSView()
        view.edge = edge
        return view
    }

    func updateNSView(_ nsView: ResizeHandleNSView, context: Context) {
        nsView.edge = edge
    }
}

struct WindowResizeCornerGrip: NSViewRepresentable {
    func makeNSView(context: Context) -> ResizeHandleNSView {
        let view = ResizeHandleNSView()
        view.edge = .bottomRight
        return view
    }

    func updateNSView(_ nsView: ResizeHandleNSView, context: Context) {
        nsView.edge = .bottomRight
    }
}

struct WindowDragArea: NSViewRepresentable {
    let isLocked: Bool

    func makeNSView(context: Context) -> DraggableNSView {
        let view = DraggableNSView()
        view.isLocked = isLocked
        return view
    }

    func updateNSView(_ nsView: DraggableNSView, context: Context) {
        nsView.isLocked = isLocked
    }
}

final class DraggableVisualEffectView: NSVisualEffectView {
    var canMoveWindow = true
    override var mouseDownCanMoveWindow: Bool { canMoveWindow }
}

struct VisualEffectHUDView: NSViewRepresentable {
    let material: NSVisualEffectView.Material
    let blendingMode: NSVisualEffectView.BlendingMode
    let canMoveWindow: Bool

    func makeNSView(context: Context) -> DraggableVisualEffectView {
        let view = DraggableVisualEffectView()
        view.material = material
        view.blendingMode = blendingMode
        view.state = .active
        view.canMoveWindow = canMoveWindow
        return view
    }

    func updateNSView(_ nsView: DraggableVisualEffectView, context: Context) {
        nsView.material = material
        nsView.blendingMode = blendingMode
        nsView.canMoveWindow = canMoveWindow
    }
}
