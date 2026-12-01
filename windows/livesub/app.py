"""Main PySide6 desktop application entrypoint & Windows System Tray controller."""

from __future__ import annotations

import sys

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from livesub.core.coordinator import MeetingTranslatorCoordinator
from livesub.ui.floating_hud import FloatingHUDWindow
from livesub.ui.onboarding_wizard import OnboardingWizard
from livesub.ui.settings_dialog import SettingsDialog
from livesub.ui.transcript_window import TranscriptWindow


class UiSignalBridge(QObject):
    """Safely marshals background coordinator notifications onto the Qt main GUI thread."""

    state_changed = Signal()


def _make_tray_icon(active: bool = False) -> QIcon:
    pix = QPixmap(32, 32)
    pix.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#10B981" if active else "#2563EB"))
    painter.setPen(QColor(255, 255, 255, 220))
    painter.drawRoundedRect(2, 2, 28, 28, 8, 8)
    painter.setPen(QColor("#FFFFFF"))
    painter.drawText(pix.rect(), 0x0084, "LS")  # AlignCenter
    painter.end()
    return QIcon(pix)


def run_app() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("LiveSub")
    app.setQuitOnLastWindowClosed(False)

    bridge = UiSignalBridge()
    coordinator = MeetingTranslatorCoordinator(on_ui_changed=bridge.state_changed.emit)

    settings_dialog: SettingsDialog | None = None
    transcript_window: TranscriptWindow | None = None
    onboarding_wizard: OnboardingWizard | None = None

    def open_onboarding() -> None:
        nonlocal onboarding_wizard
        if onboarding_wizard is not None and onboarding_wizard.isVisible():
            onboarding_wizard.raise_()
            onboarding_wizard.activateWindow()
            return
        onboarding_wizard = OnboardingWizard(coordinator)
        onboarding_wizard.exec()
        if settings_dialog is not None and settings_dialog.isVisible():
            settings_dialog.load_from_coordinator()

    def open_settings() -> None:
        nonlocal settings_dialog
        if settings_dialog is None:
            settings_dialog = SettingsDialog(coordinator, on_open_onboarding=open_onboarding)
        # Render immediately with cached devices (<10ms), then refresh WASAPI hardware asynchronously
        settings_dialog.load_from_coordinator()
        settings_dialog.show()
        settings_dialog.raise_()
        settings_dialog.activateWindow()
        settings_dialog.refresh_devices_async()

    def open_transcript() -> None:
        nonlocal transcript_window
        if transcript_window is None:
            transcript_window = TranscriptWindow(coordinator)
        transcript_window.refresh_from_coordinator()
        transcript_window.show()
        transcript_window.raise_()
        transcript_window.activateWindow()

    hud = FloatingHUDWindow(
        coordinator=coordinator,
        on_open_settings=open_settings,
        on_open_transcript=open_transcript,
    )
    hud.show()

    # Windows System Tray
    tray = QSystemTrayIcon(_make_tray_icon(False), app)
    tray.setToolTip("LiveSub 实时会议双语同传")

    menu = QMenu()
    act_toggle_session = QAction("▶ 开始实时同传", menu)
    act_toggle_session.triggered.connect(coordinator.toggle_session)
    menu.addAction(act_toggle_session)

    act_toggle_hud = QAction("显示/隐藏悬浮字幕条", menu)
    act_toggle_hud.triggered.connect(lambda: hud.hide() if hud.isVisible() else (hud.show(), hud.raise_()))
    menu.addAction(act_toggle_hud)

    act_transcript = QAction("打开完整双语记录…", menu)
    act_transcript.triggered.connect(open_transcript)
    menu.addAction(act_transcript)

    act_settings = QAction("设置（模型 / API / 音频 / 音色）…", menu)
    act_settings.triggered.connect(open_settings)
    menu.addAction(act_settings)

    act_onboarding = QAction("🧭 新手同传配置引导…", menu)
    act_onboarding.triggered.connect(open_onboarding)
    menu.addAction(act_onboarding)

    menu.addSeparator()
    act_quit = QAction("退出 LiveSub", menu)

    def _quit() -> None:
        coordinator.shutdown()
        tray.hide()
        app.quit()

    act_quit.triggered.connect(_quit)
    menu.addAction(act_quit)
    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: (hud.show(), hud.raise_())
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick
        else None
    )
    tray.show()

    def _refresh_all() -> None:
        hud.refresh_from_coordinator()
        if settings_dialog is not None and settings_dialog.isVisible():
            settings_dialog.refresh_from_coordinator()
        if transcript_window is not None and transcript_window.isVisible():
            transcript_window.refresh_from_coordinator()
        act_toggle_session.setText("■ 停止实时同传" if coordinator.is_session_running else "▶ 开始实时同传")
        tray.setIcon(_make_tray_icon(coordinator.is_session_running))
        tray.setToolTip(f"LiveSub · {coordinator.overall_status_label}")

    bridge.state_changed.connect(_refresh_all)
    app.aboutToQuit.connect(coordinator.shutdown)

    # First-run onboarding wizard (only auto-opens when user has not completed it and has no API keys yet)
    if not coordinator.config.onboarding_completed and not coordinator.config.has_any_provider_credentials():
        QTimer.singleShot(250, open_onboarding)

    return app.exec()
