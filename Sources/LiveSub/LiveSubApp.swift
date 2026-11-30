import AppKit
import LiveSubCore
import SwiftUI

@MainActor
final class AppStateController {
    static let shared = AppStateController()

    let coordinator = MeetingTranslatorCoordinator()
    private let transcriptUIState = TranscriptViewState()
    private let settingsUIState = SettingsViewState()
    private(set) var hudController: FloatingHUDWindowController?
    private var transcriptWindow: NSWindow?
    private var settingsWindow: NSWindow?

    private init() {}

    func ensureHUD() {
        if hudController == nil {
            hudController = FloatingHUDWindowController(
                coordinator: coordinator,
                openTranscript: { [weak self] in self?.showTranscriptWindow() },
                openSettings: { [weak self] in self?.showSettingsWindow() }
            )
        }
        hudController?.show()
    }

    func toggleHUD() {
        if hudController == nil {
            ensureHUD()
        } else {
            hudController?.toggle()
        }
    }

    func showTranscriptWindow() {
        NSApp.activate(ignoringOtherApps: true)
        if let existing = transcriptWindow {
            existing.makeKeyAndOrderFront(nil)
            return
        }

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 720, height: 560),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "会议双语记录 · LiveSub"
        window.isReleasedWhenClosed = false
        window.center()
        window.setFrameAutosaveName("LiveSubTranscriptWindowFrameV1")
        window.contentView = NSHostingView(rootView: TranscriptWindowView(coordinator: coordinator, uiState: transcriptUIState))
        transcriptWindow = window
        window.makeKeyAndOrderFront(nil)
    }

    func showSettingsWindow() {
        NSApp.activate(ignoringOtherApps: true)
        coordinator.refreshRunningApps()
        if let existing = settingsWindow {
            existing.makeKeyAndOrderFront(nil)
            return
        }

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 640, height: 680),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "LiveSub 设置"
        window.minSize = NSSize(width: 580, height: 500)
        window.isReleasedWhenClosed = false
        window.center()
        let hostingView = NSHostingView(rootView: SettingsView(coordinator: coordinator, uiState: settingsUIState))
        hostingView.sizingOptions = []
        window.contentView = hostingView
        settingsWindow = window
        window.makeKeyAndOrderFront(nil)
    }
}

@MainActor
final class LiveSubAppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        AppStateController.shared.ensureHUD()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        AppStateController.shared.ensureHUD()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationWillTerminate(_ notification: Notification) {
        AppStateController.shared.coordinator.stopSession()
    }
}

@main
struct LiveSubApp: App {
    @NSApplicationDelegateAdaptor(LiveSubAppDelegate.self) private var appDelegate

    var body: some Scene {
        MenuBarExtra {
            MenuBarContentView(appController: AppStateController.shared)
        } label: {
            let coord = AppStateController.shared.coordinator
            HStack(spacing: 4) {
                Image(systemName: coord.isSessionRunning ? "waveform.circle.fill" : "captions.bubble.fill")
                if coord.isSessionRunning {
                    Text(coord.formattedDuration)
                        .monospacedDigit()
                }
            }
        }
        .menuBarExtraStyle(.menu)
    }
}

private struct MenuBarContentView: View {
    let appController: AppStateController

    var body: some View {
        let coord = appController.coordinator

        Text("LiveSub · \(coord.overallStatusLabel)")
            .font(.headline)

        Divider()

        Button(coord.isSessionRunning ? "停止实时同传" : "开始实时同传") {
            appController.ensureHUD()
            coord.toggleSession()
        }
        .keyboardShortcut("t", modifiers: [.command, .shift])

        Button(appController.hudController?.isVisible == true ? "隐藏悬浮字幕条" : "显示悬浮字幕条") {
            appController.toggleHUD()
        }

        Button(coord.config.hudAlwaysOnTop ? "取消置顶固定（允许普通窗口叠放）" : "固定置顶在所有页面最前") {
            coord.config.hudAlwaysOnTop.toggle()
            appController.hudController?.updatePinState()
        }

        Button("清屏（仅清空悬浮字幕显示）") {
            coord.clearHUDScreen()
        }
        .disabled(coord.hudSegments.isEmpty)

        Button(coord.config.localTTSEnabled ? "关闭我方中→英 TTS 语音输出" : "开启我方中→英 TTS 语音输出") {
            coord.config.localTTSEnabled.toggle()
        }

        Divider()

        Button("打开完整会议记录 (\(coord.allSegments.count) 条)…") {
            appController.showTranscriptWindow()
        }

        Button("复制当前双语记录 (Markdown)") {
            coord.copyAllTranscript()
        }
        .disabled(coord.allSegments.isEmpty)

        Divider()

        Button("设置…") {
            appController.showSettingsWindow()
        }
        .keyboardShortcut(",", modifiers: .command)

        Button("退出 LiveSub") {
            coord.stopSession()
            NSApplication.shared.terminate(nil)
        }
        .keyboardShortcut("q", modifiers: .command)
    }
}
