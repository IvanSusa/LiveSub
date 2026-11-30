import AppKit
import LiveSubCore
import SwiftUI

final class FloatingHUDPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

/// Borderless, translucent HUD panel supporting:
/// - Toggleable Always-on-Top pinning (`hudAlwaysOnTop`: `.floating` vs normal window stacking `.normal`)
/// - Smooth dragging anywhere inside the body (with 10 pt border clearance for resizing)
/// - Effortless, high-sensitivity 8-way resizing (top, bottom, left, right + all 4 corners)
///   with `NSHostingView.sizingOptions = []` so SwiftUI content NEVER locks or inflates window height.
@MainActor
final class FloatingHUDWindowController {
    static let frameAutosaveName = "LiveSubFloatingHUDFrameV2"
    private static let legacyFrameAutosaveName = "LiveSubFloatingHUDFrameV1"

    private var panel: FloatingHUDPanel?
    private let coordinator: MeetingTranslatorCoordinator
    private let uiState = HUDViewState()
    private let openTranscript: () -> Void
    private let openSettings: () -> Void

    init(
        coordinator: MeetingTranslatorCoordinator,
        openTranscript: @escaping () -> Void,
        openSettings: @escaping () -> Void
    ) {
        self.coordinator = coordinator
        self.openTranscript = openTranscript
        self.openSettings = openSettings
    }

    var isVisible: Bool {
        panel?.isVisible ?? false
    }

    func show() {
        if let existing = panel {
            updateLockState()
            updatePinState()
            if coordinator.config.hudAlwaysOnTop {
                existing.orderFrontRegardless()
            } else {
                existing.makeKeyAndOrderFront(nil)
            }
            return
        }

        let initialRect = defaultHUDFrame()
        let hudPanel = FloatingHUDPanel(
            contentRect: initialRect,
            styleMask: [.borderless, .resizable, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        hudPanel.backgroundColor = .clear
        hudPanel.isOpaque = false
        hudPanel.hasShadow = true
        hudPanel.hidesOnDeactivate = false
        hudPanel.isMovable = !coordinator.config.hudLocked
        hudPanel.isMovableByWindowBackground = false // Handled explicitly with 10pt resize border clearance
        hudPanel.minSize = NSSize(width: 320, height: 120)
        hudPanel.maxSize = NSSize(width: 1800, height: 960)

        let rootView = SubtitleHUDView(
            coordinator: coordinator,
            uiState: uiState,
            onOpenTranscript: openTranscript,
            onOpenSettings: openSettings,
            onHideHUD: { [weak self] in self?.hide() },
            onLockToggled: { [weak self] in self?.updateLockState() },
            onPinToggled: { [weak self] in self?.updatePinState() }
        )

        let hostingView = NSHostingView(rootView: rootView)
        // CRITICAL: Clear sizingOptions so SwiftUI's intrinsic/min height NEVER creates AutoLayout
        // constraints that lock or blow up the NSPanel height when multiple subtitle rows appear.
        hostingView.sizingOptions = []
        hostingView.wantsLayer = true
        hostingView.layer?.backgroundColor = NSColor.clear.cgColor
        hudPanel.contentView = hostingView

        // Restore saved frame (migrating V1 width/position while repairing any old constraint-bloated height)
        if !hudPanel.setFrameUsingName(Self.frameAutosaveName) {
            if hudPanel.setFrameUsingName(Self.legacyFrameAutosaveName) {
                var migrated = hudPanel.frame
                if migrated.height > 540 {
                    migrated.size.height = 240
                }
                hudPanel.setFrame(clampFrameToScreen(migrated, for: hudPanel), display: false)
            } else {
                hudPanel.setFrame(initialRect, display: false)
            }
            hudPanel.saveFrame(usingName: Self.frameAutosaveName)
        } else {
            hudPanel.setFrame(clampFrameToScreen(hudPanel.frame, for: hudPanel), display: false)
        }
        hudPanel.setFrameAutosaveName(Self.frameAutosaveName)

        self.panel = hudPanel
        updateLockState()
        updatePinState()
        if coordinator.config.hudAlwaysOnTop {
            hudPanel.orderFrontRegardless()
        } else {
            hudPanel.makeKeyAndOrderFront(nil)
        }
    }

    func hide() {
        panel?.orderOut(nil)
    }

    func toggle() {
        if isVisible {
            hide()
        } else {
            show()
        }
    }

    func updateLockState() {
        let movable = !coordinator.config.hudLocked
        panel?.isMovable = movable
    }

    func updatePinState() {
        guard let panel else { return }
        if coordinator.config.hudAlwaysOnTop {
            panel.isFloatingPanel = true
            panel.level = .floating
            panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
            panel.orderFrontRegardless()
        } else {
            panel.isFloatingPanel = false
            panel.level = .normal
            panel.collectionBehavior = [.managed, .participatesInCycle]
        }
    }

    private func clampFrameToScreen(_ rect: NSRect, for window: NSWindow) -> NSRect {
        let visible = (window.screen ?? NSScreen.main)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        var out = rect
        out.size.width = max(window.minSize.width, min(window.maxSize.width, min(out.width, visible.width)))
        out.size.height = max(window.minSize.height, min(window.maxSize.height, min(out.height, visible.height)))
        out.origin.x = max(visible.minX, min(out.origin.x, visible.maxX - out.width))
        out.origin.y = max(visible.minY, min(out.origin.y, visible.maxY - out.height))
        return out
    }

    private func defaultHUDFrame() -> NSRect {
        let screenFrame = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let width: CGFloat = min(820, screenFrame.width - 80)
        let height: CGFloat = 215
        let x = screenFrame.midX - width / 2
        let y = screenFrame.minY + 48
        return NSRect(x: x, y: y, width: width, height: height)
    }
}
