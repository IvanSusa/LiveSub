"""Frameless, translucent, 8-way resizable floating bilingual subtitle HUD for Windows.

Visual design mirrors the macOS SwiftUI HUD (`SubtitleHUDView.swift`):
- Custom-painted dark translucent frosted card with darker top control strip & 1px glass border
  (fixes the Qt plain-QWidget missing-backdrop issue on Windows).
- Fixed-width pill buttons with painted geometric status dots (eliminates horizontal jitter
  when speaking indicators toggle during live translation).
- Deduplicated stylesheet & HTML updates so audio callbacks never cause flicker or layout shifts.
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from livesub.core.coordinator import MeetingTranslatorCoordinator
from livesub.core.models import (
    SUPPORTED_LANGUAGES,
    ProviderID,
    SpeakerTrack,
    SubtitleDisplayMode,
    SubtitleSegment,
    TrackConnectionState,
)


class _WrapFlowLayout(QLayout):
    """Pure PySide6 wrapping flow layout mirroring macOS `WrapFlowLayout`:
    keeps all HUD toolbar controls cleanly spaced on 1 row when wide, and wraps cleanly
    without ever overlapping or clipping when narrowed.
    """

    def __init__(self, parent: Optional[QWidget] = None, h_spacing: int = 5, v_spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            w = item.widget()
            if w is not None and not w.isVisibleTo(self.parentWidget()):
                continue
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        row_height = 0

        for item in self._items:
            w = item.widget()
            if w is not None and not w.isVisibleTo(self.parentWidget()):
                continue
            sz = item.sizeHint()
            next_x = x + sz.width() + self._h_spacing
            if next_x - self._h_spacing > eff.right() + 1 and row_height > 0:
                x = eff.x()
                y += row_height + self._v_spacing
                next_x = x + sz.width() + self._h_spacing
                row_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), sz))
            x = next_x
            row_height = max(row_height, sz.height())

        return (y + row_height - rect.y()) + m.bottom()


class _TrackPillButton(QPushButton):
    """Fixed-width track toggle pill with a custom-painted status dot (never shifts text width)."""

    def __init__(
        self,
        label: str,
        accent_hex: str,
        fixed_width: int,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(label, parent)
        self._accent = QColor(accent_hex)
        self._speaking = False
        self._live = False
        self.setCheckable(True)
        self.setFixedSize(fixed_width, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("trackPillBtn")

    def set_activity(self, enabled: bool, live: bool, speaking: bool) -> None:
        changed = (
            self.isChecked() != enabled
            or self._live != live
            or self._speaking != speaking
        )
        if self.isChecked() != enabled:
            self.setChecked(enabled)
        self._live = live
        self._speaking = speaking
        if changed:
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        cy = self.height() / 2.0
        cx = 12.0

        if not self.isChecked():
            dot_color = QColor(148, 163, 184, 115)
        elif self._speaking:
            # Soft outer speaking pulse ring + bright solid dot (fixed geometry -> zero width change!)
            halo = QColor(self._accent)
            halo.setAlpha(85)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QRectF(cx - 6.0, cy - 6.0, 12.0, 12.0))
            dot_color = QColor(self._accent)
            dot_color.setAlpha(255)
        elif self._live:
            dot_color = QColor(self._accent)
            dot_color.setAlpha(225)
        else:
            dot_color = QColor(self._accent)
            dot_color.setAlpha(155)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_color)
        painter.drawEllipse(QRectF(cx - 3.5, cy - 3.5, 7.0, 7.0))
        painter.end()


class _StartStopButton(QPushButton):
    """Fixed-width start/stop capsule with painted status dot (zero width jitter as timer ticks)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("开始同传", parent)
        self._running = False
        self._dot_color = QColor(255, 255, 255, 195)
        self.setFixedSize(96, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("startStopBtn")

    def update_state(self, running: bool, dot_color: QColor, text: str) -> None:
        need_style = self._running != running
        need_repaint = need_style or self._dot_color != dot_color
        self._running = running
        self._dot_color = dot_color
        if self.text() != text:
            self.setText(text)
        if need_style:
            if running:
                self.setStyleSheet(
                    "QPushButton#startStopBtn {"
                    "  background-color: rgba(220, 38, 38, 224);"
                    "  color: #FFFFFF; font-weight: 600; font-size: 12px;"
                    "  border: none; border-radius: 13px; padding: 0px 8px 0px 20px;"
                    "}"
                    "QPushButton#startStopBtn:hover { background-color: rgba(239, 68, 68, 238); }"
                )
            else:
                self.setStyleSheet(
                    "QPushButton#startStopBtn {"
                    "  background-color: rgba(37, 99, 235, 232);"
                    "  color: #FFFFFF; font-weight: 600; font-size: 12px;"
                    "  border: none; border-radius: 13px; padding: 0px 8px 0px 20px;"
                    "}"
                    "QPushButton#startStopBtn:hover { background-color: rgba(59, 130, 246, 242); }"
                )
        if need_repaint:
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._dot_color)
        cy = self.height() / 2.0
        painter.drawEllipse(QRectF(10.0, cy - 3.5, 7.0, 7.0))
        painter.end()


class _TTSPillButton(QPushButton):
    """Fixed-width TTS button with painted speaking indicator dot (never changes width)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("TTS", parent)
        self._speaking = False
        self.setCheckable(True)
        self.setFixedSize(52, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("ttsPillBtn")

    def set_tts_state(self, enabled: bool, speaking: bool) -> None:
        changed = self.isChecked() != enabled or self._speaking != speaking
        if self.isChecked() != enabled:
            self.setChecked(enabled)
        self._speaking = speaking
        if changed:
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cy = self.height() / 2.0
        cx = 11.0
        if self._speaking:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(9, 19, 24, 90))
            painter.drawEllipse(QRectF(cx - 5.5, cy - 5.5, 11.0, 11.0))
            painter.setBrush(QColor(9, 19, 24, 235))
            painter.drawEllipse(QRectF(cx - 3.0, cy - 3.0, 6.0, 6.0))
        elif self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(9, 19, 24, 185))
            painter.drawEllipse(QRectF(cx - 2.8, cy - 2.8, 5.6, 5.6))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(238, 242, 246, 110))
            painter.drawEllipse(QRectF(cx - 2.5, cy - 2.5, 5.0, 5.0))
        painter.end()


class FloatingHUDWindow(QWidget):
    """Always-on-top toggleable translucent subtitle HUD with smooth drag & 8-way resize."""

    EDGE_MARGIN = 6
    CORNER_MARGIN = 12
    CARD_INSET = 4

    def __init__(
        self,
        coordinator: MeetingTranslatorCoordinator,
        on_open_settings: Callable[[], None],
        on_open_transcript: Callable[[], None],
    ) -> None:
        super().__init__()
        self.coordinator = coordinator
        self._on_open_settings = on_open_settings
        self._on_open_transcript = on_open_transcript
        self._syncing_controls = False
        self._last_opacity_applied: Optional[float] = None
        self._last_rendered_html: str = ""
        self._start_btn_initialized = False

        # Drag / 8-way resize state
        self._drag_mode: Optional[str] = None
        self._drag_start_global = QPoint()
        self._drag_start_geom = QRect()

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setMouseTracking(True)
        self.setMinimumSize(420, 140)
        self.setMaximumSize(1920, 960)
        self.setWindowTitle("LiveSub 实时双语字幕")

        self._apply_window_flags(show_after=False)
        self._build_ui()
        self._restore_geometry()
        self.refresh_from_coordinator()

    def _apply_window_flags(self, show_after: bool = True) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window
        if self.coordinator.config.hud_always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        was_visible = self.isVisible()
        self.setWindowFlags(flags)
        # Re-assert top-level translucent attribute after setWindowFlags recreates native HWND on Windows
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        if show_after and was_visible:
            self.show()
            if self.coordinator.config.hud_always_on_top:
                self.raise_()

    def _restore_geometry(self) -> None:
        geom = self.coordinator.config.hud_geometry
        if isinstance(geom, list) and len(geom) == 4:
            x, y, w, h = [int(v) for v in geom]
            w = max(420, min(1920, w))
            h = max(140, min(960, h))
            self.setGeometry(x, y, w, h)
        else:
            screen = self.screen()
            if screen is not None:
                avail = screen.availableGeometry()
                w = min(920, avail.width() - 80)
                h = 225
                x = avail.x() + (avail.width() - w) // 2
                y = avail.y() + avail.height() - h - 48
                self.setGeometry(x, y, w, h)
            else:
                self.resize(900, 225)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(self.CARD_INSET, self.CARD_INSET, self.CARD_INSET, self.CARD_INSET)
        outer.setSpacing(0)

        self._card = QWidget(self)
        self._card.setObjectName("hudCard")
        self._card.setMouseTracking(True)
        outer.addWidget(self._card)

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # --- Top control bar (auto-wrapping flow layout -> zero overlap at any width!) ---
        self._header_widget = QWidget(self._card)
        self._header_widget.setObjectName("hudHeader")
        self._header_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._header_widget.setMouseTracking(True)

        bar = _WrapFlowLayout(self._header_widget, h_spacing=5, v_spacing=6)
        bar.setContentsMargins(10, 8, 10, 8)

        self.start_btn = _StartStopButton()
        self.start_btn.clicked.connect(self.coordinator.toggle_session)
        bar.addWidget(self.start_btn)

        # Quick provider switcher right on the HUD
        self.provider_combo = QComboBox()
        self.provider_combo.setFixedSize(82, 26)
        self.provider_combo.setToolTip("切换实时同传模型引擎（可在设置中配置各平台 API Key 与模型）")
        for pid in ProviderID:
            self.provider_combo.addItem(pid.short_label, pid.value)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        bar.addWidget(self.provider_combo)

        # Remote track pill (fixed width, painted dot -> zero layout jitter!)
        self.remote_toggle = _TrackPillButton("对方", "#38BDF8", fixed_width=58)
        self.remote_toggle.setToolTip("开关「对方声音」捕获（Windows WASAPI 系统回采）")
        self.remote_toggle.clicked.connect(self._on_remote_toggled)
        bar.addWidget(self.remote_toggle)

        self.remote_lang_combo = QComboBox()
        self.remote_lang_combo.setFixedSize(68, 26)
        for lang in SUPPORTED_LANGUAGES:
            self.remote_lang_combo.addItem(f"→{lang.short_label}", lang.code)
        self.remote_lang_combo.currentIndexChanged.connect(self._on_remote_lang_changed)
        bar.addWidget(self.remote_lang_combo)

        swap_btn = QPushButton("⇄")
        swap_btn.setFixedSize(24, 26)
        swap_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        swap_btn.setToolTip("互换对方与我的目标语言")
        swap_btn.clicked.connect(self.coordinator.swap_languages)
        bar.addWidget(swap_btn)

        # Local track pill (fixed width, painted dot -> zero layout jitter!)
        self.local_toggle = _TrackPillButton("我", "#5EEAD4", fixed_width=46)
        self.local_toggle.setToolTip("开关「我的麦克风」捕获与实时译文 TTS")
        self.local_toggle.clicked.connect(self._on_local_toggled)
        bar.addWidget(self.local_toggle)

        self.local_lang_combo = QComboBox()
        self.local_lang_combo.setFixedSize(64, 26)
        for lang in SUPPORTED_LANGUAGES:
            self.local_lang_combo.addItem(f"→{lang.short_label}", lang.code)
        self.local_lang_combo.currentIndexChanged.connect(self._on_local_lang_changed)
        bar.addWidget(self.local_lang_combo)

        # Quick action buttons (all fixed size so the control strip never shifts!)
        self.clear_btn = QPushButton("清屏")
        self.clear_btn.setFixedSize(40, 26)
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_btn.setToolTip("清空当前悬浮窗显示（完整会议记录仍保留）")
        self.clear_btn.clicked.connect(self.coordinator.clear_hud_screen)
        bar.addWidget(self.clear_btn)

        self.simul_btn = QPushButton("🎧同传")
        self.simul_btn.setCheckable(True)
        self.simul_btn.setFixedSize(58, 26)
        self.simul_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.simul_btn.setToolTip("持续同传模式（戴耳机推荐：不停说、实时连续翻译播报）")
        self.simul_btn.clicked.connect(lambda checked: self.coordinator.set_continuous_interpretation(checked))
        bar.addWidget(self.simul_btn)

        self.tts_btn = _TTSPillButton()
        self.tts_btn.setToolTip("开启/关闭我方实时外语语音输出 (TTS)")
        self.tts_btn.clicked.connect(self._on_tts_toggled)
        bar.addWidget(self.tts_btn)

        self.meeting_btn = QPushButton("入麦")
        self.meeting_btn.setCheckable(True)
        self.meeting_btn.setFixedSize(40, 26)
        self.meeting_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.meeting_btn.setToolTip("虚拟麦入麦：将你的实时外语语音经 VB-Cable 直接送入腾讯会议 / Zoom / Teams")
        self.meeting_btn.clicked.connect(self._on_meeting_mode_toggled)
        bar.addWidget(self.meeting_btn)

        self.passthrough_btn = QPushButton("原声")
        self.passthrough_btn.setCheckable(True)
        self.passthrough_btn.setFixedSize(40, 26)
        self.passthrough_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.passthrough_btn.setToolTip("原声直通（<50ms）：临时直接把你的中文原声送入会议虚拟麦，无需在会议软件里切麦克风")
        self.passthrough_btn.setVisible(False)
        self.passthrough_btn.clicked.connect(self._on_passthrough_toggled)
        bar.addWidget(self.passthrough_btn)

        self.remote_audio_btn = QPushButton("🔇")
        self.remote_audio_btn.setCheckable(True)
        self.remote_audio_btn.setFixedSize(26, 26)
        self.remote_audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.remote_audio_btn.setToolTip("对方仅字幕模式（点击可开启对方同传语音播报）")
        self.remote_audio_btn.clicked.connect(self._on_remote_audio_toggled)
        bar.addWidget(self.remote_audio_btn)

        self.pin_btn = QPushButton("📌")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setFixedSize(26, 26)
        self.pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_btn.setToolTip("置顶固定在所有窗口最前 / 取消恢复正常叠放")
        self.pin_btn.clicked.connect(self._on_pin_toggled)
        bar.addWidget(self.pin_btn)

        self.lock_btn = QPushButton("🔓")
        self.lock_btn.setCheckable(True)
        self.lock_btn.setFixedSize(26, 26)
        self.lock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lock_btn.setToolTip("锁定/解锁悬浮窗位置")
        self.lock_btn.clicked.connect(self._on_lock_toggled)
        bar.addWidget(self.lock_btn)

        hist_btn = QPushButton("记录")
        hist_btn.setFixedSize(40, 26)
        hist_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        hist_btn.setToolTip("查看完整双语会议记录与导出（Markdown / TXT / SRT）")
        hist_btn.clicked.connect(self._on_open_transcript)
        bar.addWidget(hist_btn)

        settings_btn = QPushButton("⚙")
        settings_btn.setFixedSize(26, 26)
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.setToolTip("设置（模型引擎、API Key、WASAPI 设备、TTS 与我的音色）")
        settings_btn.clicked.connect(self._on_open_settings)
        bar.addWidget(settings_btn)

        hide_btn = QPushButton("✕")
        hide_btn.setFixedSize(24, 26)
        hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        hide_btn.setToolTip("隐藏悬浮条（可从右下角系统托盘重新打开）")
        hide_btn.clicked.connect(self.hide)
        bar.addWidget(hide_btn)

        card_layout.addWidget(self._header_widget)

        # --- Warning / status banner (matching macOS amber translucent strip + Settings shortcut) ---
        self._banner_box = QWidget(self._card)
        self._banner_box.setObjectName("bannerBox")
        self._banner_box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._banner_box.setVisible(False)
        banner_lay = QHBoxLayout(self._banner_box)
        banner_lay.setContentsMargins(12, 6, 12, 6)
        banner_lay.setSpacing(8)

        self.banner_label = QLabel("")
        self.banner_label.setWordWrap(True)
        self.banner_label.setObjectName("bannerLabel")
        banner_lay.addWidget(self.banner_label, stretch=1)

        banner_set_btn = QPushButton("设置")
        banner_set_btn.setObjectName("bannerActionBtn")
        banner_set_btn.setFixedHeight(22)
        banner_set_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        banner_set_btn.clicked.connect(self._on_open_settings)
        banner_lay.addWidget(banner_set_btn)
        card_layout.addWidget(self._banner_box)

        # --- Scrollable, zero-min-height subtitle feed (never locks window height!) ---
        self.scroll_area = QScrollArea(self._card)
        self.scroll_area.setObjectName("hudScrollArea")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll_area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.scroll_area.setMouseTracking(True)

        self._sub_container = QWidget()
        self._sub_container.setObjectName("hudSubContainer")
        self._sub_layout = QVBoxLayout(self._sub_container)
        self._sub_layout.setContentsMargins(14, 10, 14, 12)
        self._sub_layout.setSpacing(8)
        self._sub_layout.addStretch(1)

        self.subtitle_label = QLabel("")
        self.subtitle_label.setObjectName("hudSubtitleLabel")
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setTextFormat(Qt.TextFormat.RichText)
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
        self.subtitle_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._sub_layout.addWidget(self.subtitle_label)

        # Clear-screen restore bar (visible only when screen was cleared while history exists)
        self._restore_bar = QWidget()
        self._restore_bar.setObjectName("hudRestoreBar")
        self._restore_bar.setVisible(False)
        rb_lay = QHBoxLayout(self._restore_bar)
        rb_lay.setContentsMargins(0, 4, 0, 0)
        rb_lay.setSpacing(8)
        rb_lay.addStretch(1)
        self._restore_btn = QPushButton("恢复显示此前记录")
        self._restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._restore_btn.clicked.connect(self.coordinator.restore_hud_screen)
        self._open_hist_inline_btn = QPushButton("打开完整记录")
        self._open_hist_inline_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._open_hist_inline_btn.clicked.connect(self._on_open_transcript)
        rb_lay.addWidget(self._restore_btn)
        rb_lay.addWidget(self._open_hist_inline_btn)
        rb_lay.addStretch(1)
        self._sub_layout.addWidget(self._restore_bar)

        self.scroll_area.setWidget(self._sub_container)
        card_layout.addWidget(self.scroll_area, stretch=1)

        # CRITICAL WINDOWS QT6 FIX:
        # QScrollArea.setWidget() forces `autoFillBackground(True)` on the child container,
        # which paints an opaque white Windows Light-theme rectangle over our dark HUD backdrop!
        # Clear autoFillBackground + set transparent palette on every inner container AFTER setWidget().
        self._clear_child_backgrounds()
        self._apply_stylesheet_if_needed()

    def _clear_child_backgrounds(self) -> None:
        transparent = QColor(0, 0, 0, 0)
        for widget in (
            self._card,
            self._header_widget,
            self.scroll_area,
            self.scroll_area.viewport(),
            self._sub_container,
            self.subtitle_label,
            self._restore_bar,
        ):
            widget.setAutoFillBackground(False)
            pal = widget.palette()
            pal.setColor(QPalette.ColorRole.Window, transparent)
            pal.setColor(QPalette.ColorRole.Base, transparent)
            pal.setColor(QPalette.ColorRole.AlternateBase, transparent)
            widget.setPalette(pal)
        # Belt-and-suspenders direct QSS on viewport & container to override Windows 11 native style
        self.scroll_area.viewport().setStyleSheet("background: transparent; background-color: transparent; border: none;")
        self._sub_container.setStyleSheet("background: transparent; background-color: transparent; border: none;")
        self.subtitle_label.setStyleSheet("background: transparent; background-color: transparent; border: none;")

    def _apply_stylesheet_if_needed(self) -> None:
        opacity = round(float(self.coordinator.config.hud_opacity), 2)
        if self._last_opacity_applied == opacity:
            return
        self._last_opacity_applied = opacity
        self.setStyleSheet(
            """
            QWidget#hudCard,
            QWidget#hudHeader,
            QScrollArea#hudScrollArea,
            QScrollArea#hudScrollArea > QWidget,
            QScrollArea#hudScrollArea > QWidget > QWidget,
            QWidget#hudSubContainer,
            QWidget#hudRestoreBar,
            QLabel#hudSubtitleLabel {
                background: transparent;
                background-color: transparent;
                border: none;
            }
            QPushButton {
                background-color: rgba(255, 255, 255, 22);
                color: #EEF2F6;
                border: none;
                border-radius: 6px;
                padding: 3px 6px;
                font-size: 11.5px;
                font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 38);
            }
            QPushButton:disabled {
                color: rgba(255, 255, 255, 85);
                background-color: rgba(255, 255, 255, 10);
            }
            QPushButton:checked {
                background-color: rgba(56, 189, 248, 228);
                color: #091318;
                font-weight: 600;
            }
            QPushButton#trackPillBtn {
                background-color: rgba(255, 255, 255, 14);
                color: rgba(255, 255, 255, 120);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 13px;
                padding: 0px 8px 0px 21px;
                font-size: 11.5px;
                font-weight: 600;
            }
            QPushButton#trackPillBtn:checked {
                background-color: rgba(255, 255, 255, 28);
                color: #FFFFFF;
                border: 1px solid rgba(255, 255, 255, 42);
            }
            QPushButton#trackPillBtn:hover {
                background-color: rgba(255, 255, 255, 40);
            }
            QPushButton#ttsPillBtn {
                background-color: rgba(255, 255, 255, 22);
                color: rgba(255, 255, 255, 195);
                border: none;
                border-radius: 6px;
                padding: 0px 6px 0px 18px;
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton#ttsPillBtn:checked {
                background-color: rgba(94, 234, 212, 232);
                color: #091318;
            }
            QComboBox {
                background-color: rgba(255, 255, 255, 24);
                color: #EEF2F6;
                border: 1px solid rgba(255, 255, 255, 32);
                border-radius: 6px;
                padding: 2px 6px;
                font-size: 11px;
                font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
            }
            QComboBox:hover {
                background-color: rgba(255, 255, 255, 36);
            }
            QComboBox::drop-down {
                border: none;
                width: 14px;
            }
            QComboBox QAbstractItemView {
                background-color: #161922;
                color: #EEF2F6;
                border: 1px solid rgba(255, 255, 255, 40);
                selection-background-color: #2563EB;
                outline: 0;
            }
            QWidget#bannerBox {
                background-color: rgba(245, 158, 11, 64);
                border-bottom: 1px solid rgba(255, 255, 255, 24);
            }
            QLabel#bannerLabel {
                color: #FEF3C7;
                font-size: 11.5px;
                font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
                background: transparent;
            }
            QPushButton#bannerActionBtn {
                background-color: rgba(255, 255, 255, 46);
                color: #FFFFFF;
                border-radius: 11px;
                padding: 2px 10px;
                font-size: 11px;
                font-weight: 600;
            }
            QScrollArea {
                background: transparent;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 6px;
                margin: 2px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 55);
                border-radius: 3px;
                min-height: 20px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            """
        )
        self.update()

    def refresh_from_coordinator(self) -> None:
        cfg = self.coordinator.config
        self._syncing_controls = True
        try:
            self._apply_stylesheet_if_needed()

            # Start/Stop capsule button (fixed width + painted dot)
            if self.coordinator.is_session_running:
                is_live = (
                    self.coordinator.remote_state == TrackConnectionState.LIVE
                    or self.coordinator.local_state == TrackConnectionState.LIVE
                )
                dot = QColor("#22C55E") if is_live else QColor("#FACC15")
                if not self._start_btn_initialized:
                    self._start_btn_initialized = True
                    self.start_btn._running = False  # force style apply
                self.start_btn.update_state(True, dot, f"停止 {self.coordinator.formatted_duration}")
            else:
                if not self._start_btn_initialized:
                    self._start_btn_initialized = True
                    self.start_btn._running = True  # force style apply
                self.start_btn.update_state(False, QColor(255, 255, 255, 200), "开始同传")

            pidx = self.provider_combo.findData(cfg.provider)
            if pidx >= 0 and self.provider_combo.currentIndex() != pidx:
                self.provider_combo.setCurrentIndex(pidx)

            ridx = self.remote_lang_combo.findData(cfg.remote_target_language)
            if ridx >= 0 and self.remote_lang_combo.currentIndex() != ridx:
                self.remote_lang_combo.setCurrentIndex(ridx)
            lidx = self.local_lang_combo.findData(cfg.local_target_language)
            if lidx >= 0 and self.local_lang_combo.currentIndex() != lidx:
                self.local_lang_combo.setCurrentIndex(lidx)

            # Fixed-width painted-dot track pills (zero width jitter!)
            self.remote_toggle.set_activity(
                enabled=cfg.remote_enabled,
                live=(self.coordinator.remote_state == TrackConnectionState.LIVE),
                speaking=self.coordinator.remote_speaking,
            )
            self.local_toggle.set_activity(
                enabled=cfg.local_enabled,
                live=(self.coordinator.local_state == TrackConnectionState.LIVE),
                speaking=self.coordinator.local_speaking,
            )

            self.clear_btn.setEnabled(bool(self.coordinator.hud_segments))
            if self.simul_btn.isChecked() != self.coordinator.is_continuous_interpretation:
                self.simul_btn.setChecked(self.coordinator.is_continuous_interpretation)
            self.tts_btn.set_tts_state(cfg.local_tts_enabled, self.coordinator.is_local_tts_speaking)
            if self.meeting_btn.isChecked() != cfg.meeting_mode_enabled:
                self.meeting_btn.setChecked(cfg.meeting_mode_enabled)
            self.passthrough_btn.setVisible(cfg.meeting_mode_enabled)
            if self.passthrough_btn.isChecked() != cfg.meeting_passthrough_enabled:
                self.passthrough_btn.setChecked(cfg.meeting_passthrough_enabled)

            if self.remote_audio_btn.isChecked() != cfg.play_remote_translated_audio:
                self.remote_audio_btn.setChecked(cfg.play_remote_translated_audio)
            self.remote_audio_btn.setText("🔊" if cfg.play_remote_translated_audio else "🔇")
            self.remote_audio_btn.setToolTip(
                "已开启对方译文播报（点击静音仅看字幕）"
                if cfg.play_remote_translated_audio
                else "对方仅字幕模式（点击可开启对方同传语音播报）"
            )

            if self.pin_btn.isChecked() != cfg.hud_always_on_top:
                self.pin_btn.setChecked(cfg.hud_always_on_top)
            self.pin_btn.setText("📌" if cfg.hud_always_on_top else "📍")
            if self.lock_btn.isChecked() != cfg.hud_locked:
                self.lock_btn.setChecked(cfg.hud_locked)
            self.lock_btn.setText("🔒" if cfg.hud_locked else "🔓")

            # Banner message
            banner = self._active_banner_message()
            self._banner_box.setVisible(bool(banner))
            if banner and self.banner_label.text() != banner:
                self.banner_label.setText(banner)

            # Subtitles HTML
            self._render_subtitles()
        finally:
            self._syncing_controls = False

    def _active_banner_message(self) -> Optional[str]:
        if self.coordinator.last_banner_error:
            return self.coordinator.last_banner_error
        if self.coordinator.is_continuous_interpretation and not self.coordinator.headphones_detected:
            return "同传模式需要戴耳机：当前输出像是外放，播报声会被麦克风收进去。戴上耳机后可忽略此提示。"
        if self.coordinator.missing_credentials_message:
            return self.coordinator.missing_credentials_message
        return None

    def _render_subtitles(self) -> None:
        segs = self.coordinator.hud_segments
        cfg = self.coordinator.config
        main_px = max(13, min(32, int(cfg.font_size)))
        sub_px = max(11, int(round(main_px * 0.76)))

        show_restore = self.coordinator.has_hidden_history_on_hud
        self._restore_bar.setVisible(show_restore)
        if show_restore:
            self._restore_btn.setText(f"恢复显示此前 {len(self.coordinator.all_segments)} 条")

        if not segs:
            if show_restore:
                hint = "屏幕已清空，等待新语音…"
                sub_hint = "完整会议记录仍保留，可点击下方按钮恢复显示或导出"
            else:
                hint = (
                    "正在聆听会议语音，说话后将即时显示双语字幕…"
                    if self.coordinator.is_session_running
                    else f"点击左上角「开始同传」启动实时双向翻译（当前引擎：{self.coordinator.active_provider_label}）"
                )
                sub_hint = "可拖任意边缘/四角自由缩放高宽 · 点「⚙」切换模型、读取列表、配置声音复刻或启动新手引导"
            html = (
                f"<div style='text-align:center; padding:14px 6px; font-family:\"Segoe UI\",\"Microsoft YaHei UI\",sans-serif;'>"
                f"<div style='color:rgba(255,255,255,0.88); font-size:14px; font-weight:500;'>{_esc(hint)}</div>"
                f"<div style='color:rgba(255,255,255,0.52); font-size:11.5px; margin-top:5px;'>{_esc(sub_hint)}</div>"
                f"</div>"
            )
            if html != self._last_rendered_html:
                self._last_rendered_html = html
                self.subtitle_label.setText(html)
            return

        mode = SubtitleDisplayMode(cfg.display_mode)
        blocks = [self._format_segment_html(seg, mode, main_px, sub_px) for seg in segs]
        html = "".join(blocks)
        if html != self._last_rendered_html:
            self._last_rendered_html = html
            self.subtitle_label.setText(html)
            sb = self.scroll_area.verticalScrollBar()
            sb.setValue(sb.maximum())

    @staticmethod
    def _format_segment_html(seg: SubtitleSegment, mode: SubtitleDisplayMode, main_px: int, sub_px: int) -> str:
        color = "#5EEAD4" if seg.speaker is SpeakerTrack.LOCAL else "#38BDF8"
        bg = "rgba(45,212,191,0.18)" if seg.speaker is SpeakerTrack.LOCAL else "rgba(56,189,248,0.18)"
        live_tag = "" if seg.is_final else " ·"
        badge = (
            f"<span style='background-color:{bg}; color:{color}; font-size:11px; font-weight:700; "
            f"padding:2px 7px; border-radius:5px;'>{_esc(seg.speaker_label)}{live_tag}</span>"
        )
        orig = _esc(seg.original_text)
        trans = _esc(seg.translated_text)

        if mode == SubtitleDisplayMode.TRANSLATION_ONLY:
            body = f"<div style='color:#FFFFFF; font-size:{main_px}px; font-weight:600; line-height:1.35;'>{trans or orig}</div>"
        elif mode == SubtitleDisplayMode.BILINGUAL_ORIGINAL_FIRST:
            parts = []
            if orig:
                parts.append(f"<div style='color:rgba(255,255,255,0.72); font-size:{sub_px}px; line-height:1.35;'>{orig}</div>")
            if trans:
                parts.append(f"<div style='color:#FFFFFF; font-size:{main_px}px; font-weight:600; line-height:1.35; margin-top:2px;'>{trans}</div>")
            body = "".join(parts)
        else:
            parts = []
            if trans:
                parts.append(f"<div style='color:#FFFFFF; font-size:{main_px}px; font-weight:600; line-height:1.35;'>{trans}</div>")
            else:
                parts.append(f"<div style='color:rgba(255,255,255,0.48); font-size:{sub_px}px;'>翻译中…</div>")
            if orig:
                parts.append(f"<div style='color:rgba(255,255,255,0.68); font-size:{sub_px}px; line-height:1.35; margin-top:2px;'>{orig}</div>")
            body = "".join(parts)

        return (
            f"<div style='margin-bottom:9px; font-family:\"Segoe UI\",\"Microsoft YaHei UI\",sans-serif;'>"
            f"<div style='margin-bottom:3px;'>{badge}</div>{body}</div>"
        )

    # MARK: - Control Slots

    def _on_provider_changed(self, _idx: int) -> None:
        if self._syncing_controls:
            return
        val = self.provider_combo.currentData()
        if val and val != self.coordinator.config.provider:
            self.coordinator.config.provider = str(val)
            self.coordinator.save_config(restart_if_needed=True)

    def _on_remote_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self.coordinator.config.remote_enabled = checked
        self.coordinator.save_config(restart_if_needed=True)

    def _on_local_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self.coordinator.config.local_enabled = checked
        self.coordinator.save_config(restart_if_needed=True)

    def _on_remote_lang_changed(self, _idx: int) -> None:
        if self._syncing_controls:
            return
        val = self.remote_lang_combo.currentData()
        if val:
            self.coordinator.config.remote_target_language = str(val)
            self.coordinator.save_config(restart_if_needed=True)

    def _on_local_lang_changed(self, _idx: int) -> None:
        if self._syncing_controls:
            return
        val = self.local_lang_combo.currentData()
        if val:
            self.coordinator.config.local_target_language = str(val)
            self.coordinator.save_config(restart_if_needed=True)

    def _on_tts_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self.coordinator.config.local_tts_enabled = checked
        self.coordinator.save_config(restart_if_needed=False)

    def _on_meeting_mode_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        ok, _msg = self.coordinator.set_meeting_mode(checked)
        if not ok:
            self.meeting_btn.setChecked(False)

    def _on_passthrough_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self.coordinator.set_meeting_passthrough(checked)

    def _on_remote_audio_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self.coordinator.config.play_remote_translated_audio = checked
        self.coordinator.save_config(restart_if_needed=False)

    def _on_pin_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self.coordinator.config.hud_always_on_top = checked
        self._apply_window_flags(show_after=True)
        self.coordinator.save_config()

    def _on_lock_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self.coordinator.config.hud_locked = checked
        self.coordinator.save_config()

    # MARK: - 8-Way Resize & Free Body Dragging

    def _hit_test_edge(self, pos: QPoint) -> Optional[str]:
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        cm = self.CORNER_MARGIN
        em = self.EDGE_MARGIN

        if x <= cm and y <= cm:
            return "tl"
        if x >= w - cm and y <= cm:
            return "tr"
        if x <= cm and y >= h - cm:
            return "bl"
        if x >= w - cm and y >= h - cm:
            return "br"
        if y <= em:
            return "t"
        if y >= h - em:
            return "b"
        if x <= em:
            return "l"
        if x >= w - em:
            return "r"
        return None

    def _update_cursor_for_edge(self, edge: Optional[str]) -> None:
        cursor_map = {
            "t": Qt.CursorShape.SizeVerCursor,
            "b": Qt.CursorShape.SizeVerCursor,
            "l": Qt.CursorShape.SizeHorCursor,
            "r": Qt.CursorShape.SizeHorCursor,
            "tl": Qt.CursorShape.SizeFDiagCursor,
            "br": Qt.CursorShape.SizeFDiagCursor,
            "tr": Qt.CursorShape.SizeBDiagCursor,
            "bl": Qt.CursorShape.SizeBDiagCursor,
        }
        self.setCursor(cursor_map.get(edge, Qt.CursorShape.ArrowCursor))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            local_pos = event.position().toPoint()
            edge = self._hit_test_edge(local_pos)
            self._drag_start_global = event.globalPosition().toPoint()
            self._drag_start_geom = self.geometry()
            if edge is not None:
                self._drag_mode = edge
                event.accept()
                return
            if not self.coordinator.config.hud_locked:
                self._drag_mode = "move"
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_mode is None:
            self._update_cursor_for_edge(self._hit_test_edge(event.position().toPoint()))
            super().mouseMoveEvent(event)
            return

        delta = event.globalPosition().toPoint() - self._drag_start_global
        g = QRect(self._drag_start_geom)
        min_w, min_h = self.minimumWidth(), self.minimumHeight()
        max_w, max_h = self.maximumWidth(), self.maximumHeight()

        if self._drag_mode == "move":
            self.move(g.topLeft() + delta)
            event.accept()
            return

        if "r" in self._drag_mode:
            g.setWidth(max(min_w, min(max_w, self._drag_start_geom.width() + delta.x())))
        if "l" in self._drag_mode:
            new_w = max(min_w, min(max_w, self._drag_start_geom.width() - delta.x()))
            g.setLeft(self._drag_start_geom.right() - new_w + 1)
        if "b" in self._drag_mode:
            g.setHeight(max(min_h, min(max_h, self._drag_start_geom.height() + delta.y())))
        if "t" in self._drag_mode:
            new_h = max(min_h, min(max_h, self._drag_start_geom.height() - delta.y()))
            g.setTop(self._drag_start_geom.bottom() - new_h + 1)

        self.setGeometry(g)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_mode is not None:
            self._drag_mode = None
            g = self.geometry()
            self.coordinator.config.hud_geometry = [g.x(), g.y(), g.width(), g.height()]
            self.coordinator.save_config()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        """Paints the macOS-inspired dark frosted rounded card backdrop, darker header strip,
        subtle 1px glass border, divider line, and bottom-right resize grip.
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        inset = float(self.CARD_INSET)
        card_rect = QRectF(
            inset,
            inset,
            max(10.0, self.width() - 2 * inset),
            max(10.0, self.height() - 2 * inset),
        )
        radius = 16.0
        card_path = QPainterPath()
        card_path.addRoundedRect(card_rect, radius, radius)

        opacity = max(0.45, min(0.96, float(self.coordinator.config.hud_opacity)))
        # Match macOS dark frosted HUD feel: deep obsidian slate with rich translucency
        body_alpha = int(round(opacity * 238))
        painter.fillPath(card_path, QColor(15, 18, 25, body_alpha))

        # Subtle darker top control strip (matching macOS Color.black.opacity(0.26) + divider)
        header_h = float(self._header_widget.height()) if hasattr(self, "_header_widget") else 44.0
        painter.save()
        painter.setClipPath(card_path)
        header_rect = QRectF(card_rect.left(), card_rect.top(), card_rect.width(), header_h)
        painter.fillRect(header_rect, QColor(0, 0, 0, min(92, int(body_alpha * 0.36))))

        # Crisp 1px divider below top control bar
        div_y = card_rect.top() + header_h
        painter.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
        painter.drawLine(int(card_rect.left()), int(div_y), int(card_rect.right()), int(div_y))
        painter.restore()

        # Subtle 1px outer frosted glass border (matching macOS Color.white.opacity(0.16))
        border_pen = QPen(QColor(255, 255, 255, 44), 1.0)
        painter.setPen(border_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(card_path)

        # Bottom-right diagonal corner resize grip
        grip_pen = QPen(QColor(255, 255, 255, 95), 1.5)
        painter.setPen(grip_pen)
        r_x, r_y = int(card_rect.right()), int(card_rect.bottom())
        painter.drawLine(r_x - 16, r_y - 6, r_x - 6, r_y - 16)
        painter.drawLine(r_x - 11, r_y - 6, r_x - 6, r_y - 11)
        painter.end()


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br/>")
    )
