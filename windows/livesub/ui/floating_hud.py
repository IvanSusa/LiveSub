"""Frameless, translucent, 8-way resizable floating bilingual subtitle HUD for Windows."""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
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


class FloatingHUDWindow(QWidget):
    """Always-on-top toggleable translucent subtitle HUD with smooth drag & 8-way resize."""

    EDGE_MARGIN = 10
    CORNER_MARGIN = 18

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

        # Drag / 8-way resize state
        self._drag_mode: Optional[str] = None
        self._drag_start_global = QPoint()
        self._drag_start_geom = QRect()

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setMinimumSize(360, 130)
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
        if show_after and was_visible:
            self.show()
            if self.coordinator.config.hud_always_on_top:
                self.raise_()

    def _restore_geometry(self) -> None:
        geom = self.coordinator.config.hud_geometry
        if isinstance(geom, list) and len(geom) == 4:
            x, y, w, h = [int(v) for v in geom]
            w = max(360, min(1920, w))
            h = max(130, min(960, h))
            self.setGeometry(x, y, w, h)
        else:
            screen = self.screen()
            if screen is not None:
                avail = screen.availableGeometry()
                w = min(880, avail.width() - 80)
                h = 220
                x = avail.x() + (avail.width() - w) // 2
                y = avail.y() + avail.height() - h - 48
                self.setGeometry(x, y, w, h)
            else:
                self.resize(860, 220)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(0)

        self._card = QWidget(self)
        self._card.setObjectName("hudCard")
        self._card.setMouseTracking(True)
        outer.addWidget(self._card)

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(10, 8, 10, 10)
        card_layout.setSpacing(6)

        # --- Top control bar ---
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)

        self.start_btn = QPushButton("● 开始同传")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self.coordinator.toggle_session)
        bar.addWidget(self.start_btn)

        # Quick provider switcher right on the HUD!
        self.provider_combo = QComboBox()
        self.provider_combo.setToolTip("切换实时同传模型引擎（可在设置中配置各平台 API Key）")
        for pid in ProviderID:
            self.provider_combo.addItem(pid.short_label, pid.value)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        bar.addWidget(self.provider_combo)

        # Remote track pill
        self.remote_toggle = QPushButton("对方")
        self.remote_toggle.setCheckable(True)
        self.remote_toggle.setToolTip("开关「对方声音」捕获（Windows WASAPI 系统回采）")
        self.remote_toggle.clicked.connect(self._on_remote_toggled)
        bar.addWidget(self.remote_toggle)

        self.remote_lang_combo = QComboBox()
        for lang in SUPPORTED_LANGUAGES:
            self.remote_lang_combo.addItem(f"→{lang.short_label}", lang.code)
        self.remote_lang_combo.currentIndexChanged.connect(self._on_remote_lang_changed)
        bar.addWidget(self.remote_lang_combo)

        swap_btn = QPushButton("⇄")
        swap_btn.setFixedWidth(26)
        swap_btn.setToolTip("互换对方与我的目标语言")
        swap_btn.clicked.connect(self.coordinator.swap_languages)
        bar.addWidget(swap_btn)

        # Local track pill
        self.local_toggle = QPushButton("我")
        self.local_toggle.setCheckable(True)
        self.local_toggle.setToolTip("开关「我的麦克风」捕获与实时译文 TTS")
        self.local_toggle.clicked.connect(self._on_local_toggled)
        bar.addWidget(self.local_toggle)

        self.local_lang_combo = QComboBox()
        for lang in SUPPORTED_LANGUAGES:
            self.local_lang_combo.addItem(f"→{lang.short_label}", lang.code)
        self.local_lang_combo.currentIndexChanged.connect(self._on_local_lang_changed)
        bar.addWidget(self.local_lang_combo)

        bar.addStretch(1)

        # Quick action buttons
        self.clear_btn = QPushButton("清屏")
        self.clear_btn.setToolTip("清空当前悬浮窗显示（完整会议记录仍保留）")
        self.clear_btn.clicked.connect(self.coordinator.clear_hud_screen)
        bar.addWidget(self.clear_btn)

        self.simul_btn = QPushButton("🎧同传")
        self.simul_btn.setCheckable(True)
        self.simul_btn.setToolTip("持续同传模式（戴耳机推荐：不停说、实时连续翻译播报）")
        self.simul_btn.clicked.connect(lambda checked: self.coordinator.set_continuous_interpretation(checked))
        bar.addWidget(self.simul_btn)

        self.tts_btn = QPushButton("TTS")
        self.tts_btn.setCheckable(True)
        self.tts_btn.setToolTip("开启/关闭我方实时外语语音输出")
        self.tts_btn.clicked.connect(self._on_tts_toggled)
        bar.addWidget(self.tts_btn)

        self.pin_btn = QPushButton("📌")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setFixedWidth(30)
        self.pin_btn.setToolTip("置顶固定在所有窗口最前 / 取消恢复正常叠放")
        self.pin_btn.clicked.connect(self._on_pin_toggled)
        bar.addWidget(self.pin_btn)

        self.lock_btn = QPushButton("🔓")
        self.lock_btn.setCheckable(True)
        self.lock_btn.setFixedWidth(30)
        self.lock_btn.setToolTip("锁定/解锁悬浮窗位置")
        self.lock_btn.clicked.connect(self._on_lock_toggled)
        bar.addWidget(self.lock_btn)

        hist_btn = QPushButton("记录")
        hist_btn.setToolTip("查看完整双语会议记录与导出（Markdown / TXT / SRT）")
        hist_btn.clicked.connect(self._on_open_transcript)
        bar.addWidget(hist_btn)

        settings_btn = QPushButton("⚙")
        settings_btn.setFixedWidth(30)
        settings_btn.setToolTip("设置（模型引擎、API Key、WASAPI 设备、TTS 与我的音色）")
        settings_btn.clicked.connect(self._on_open_settings)
        bar.addWidget(settings_btn)

        hide_btn = QPushButton("✕")
        hide_btn.setFixedWidth(28)
        hide_btn.setToolTip("隐藏悬浮条（可从右下角系统托盘重新打开）")
        hide_btn.clicked.connect(self.hide)
        bar.addWidget(hide_btn)

        card_layout.addLayout(bar)

        # --- Warning / status banner ---
        self.banner_label = QLabel("")
        self.banner_label.setWordWrap(True)
        self.banner_label.setObjectName("bannerLabel")
        self.banner_label.setVisible(False)
        card_layout.addWidget(self.banner_label)

        # --- Scrollable, zero-min-height subtitle feed (never locks window height!) ---
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll_area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.scroll_area.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.scroll_area.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.scroll_area.setMouseTracking(True)

        self._sub_container = QWidget()
        self._sub_container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._sub_layout = QVBoxLayout(self._sub_container)
        self._sub_layout.setContentsMargins(4, 4, 4, 4)
        self._sub_layout.setSpacing(8)
        self._sub_layout.addStretch(1)

        self.subtitle_label = QLabel("")
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setTextFormat(Qt.TextFormat.RichText)
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
        self.subtitle_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._sub_layout.addWidget(self.subtitle_label)

        self.scroll_area.setWidget(self._sub_container)
        card_layout.addWidget(self.scroll_area, stretch=1)

        self._apply_stylesheet()

    def _apply_stylesheet(self) -> None:
        alpha = int(max(0.35, min(0.96, self.coordinator.config.hud_opacity)) * 235)
        self.setStyleSheet(
            f"""
            QWidget#hudCard {{
                background-color: rgba(18, 20, 26, {alpha});
                border: 1px solid rgba(255, 255, 255, 42);
                border-radius: 14px;
            }}
            QPushButton {{
                background-color: rgba(255, 255, 255, 22);
                color: #EEF2F6;
                border: none;
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 12px;
                font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 38);
            }}
            QPushButton:checked {{
                background-color: rgba(45, 212, 191, 215);
                color: #091318;
                font-weight: 600;
            }}
            QComboBox {{
                background-color: rgba(255, 255, 255, 22);
                color: #EEF2F6;
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 6px;
                padding: 3px 6px;
                font-size: 11px;
                font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
            }}
            QComboBox QAbstractItemView {{
                background-color: #1A1D24;
                color: #EEF2F6;
                selection-background-color: #2563EB;
            }}
            QLabel#bannerLabel {{
                background-color: rgba(245, 158, 11, 56);
                color: #FEF3C7;
                border-radius: 6px;
                padding: 5px 8px;
                font-size: 11.5px;
            }}
            QScrollArea {{
                background: transparent;
            }}
            """
        )

    def refresh_from_coordinator(self) -> None:
        cfg = self.coordinator.config
        self._syncing_controls = True
        try:
            self._apply_stylesheet()

            # Start/Stop button styling
            if self.coordinator.is_session_running:
                dot = "🟢" if (
                    self.coordinator.remote_state == TrackConnectionState.LIVE
                    or self.coordinator.local_state == TrackConnectionState.LIVE
                ) else "🟡"
                self.start_btn.setText(f"{dot} 停止 {self.coordinator.formatted_duration}")
                self.start_btn.setStyleSheet(
                    "background-color: rgba(220, 38, 38, 220); color: white; font-weight: 600; border-radius: 11px; padding: 4px 10px;"
                )
            else:
                self.start_btn.setText("▶ 开始同传")
                self.start_btn.setStyleSheet(
                    "background-color: rgba(37, 99, 235, 230); color: white; font-weight: 600; border-radius: 11px; padding: 4px 10px;"
                )

            pidx = self.provider_combo.findData(cfg.provider)
            if pidx >= 0:
                self.provider_combo.setCurrentIndex(pidx)

            ridx = self.remote_lang_combo.findData(cfg.remote_target_language)
            if ridx >= 0:
                self.remote_lang_combo.setCurrentIndex(ridx)
            lidx = self.local_lang_combo.findData(cfg.local_target_language)
            if lidx >= 0:
                self.local_lang_combo.setCurrentIndex(lidx)

            self.remote_toggle.setChecked(cfg.remote_enabled)
            r_dot = "●" if self.coordinator.remote_speaking else "○"
            self.remote_toggle.setText(f"{r_dot} 对方")

            self.local_toggle.setChecked(cfg.local_enabled)
            l_dot = "●" if self.coordinator.local_speaking else "○"
            self.local_toggle.setText(f"{l_dot} 我")

            self.simul_btn.setChecked(self.coordinator.is_continuous_interpretation)
            self.tts_btn.setChecked(cfg.local_tts_enabled)
            self.tts_btn.setText("🔊TTS" if self.coordinator.is_local_tts_speaking else "TTS")

            self.pin_btn.setChecked(cfg.hud_always_on_top)
            self.pin_btn.setText("📌" if cfg.hud_always_on_top else "📍")
            self.lock_btn.setChecked(cfg.hud_locked)
            self.lock_btn.setText("🔒" if cfg.hud_locked else "🔓")

            # Banner message
            banner = self._active_banner_message()
            self.banner_label.setVisible(bool(banner))
            self.banner_label.setText(banner or "")

            # Subtitles HTML
            self._render_subtitles()
        finally:
            self._syncing_controls = False

    def _active_banner_message(self) -> Optional[str]:
        if self.coordinator.last_banner_error:
            return self.coordinator.last_banner_error
        if self.coordinator.is_continuous_interpretation and not self.coordinator.headphones_detected:
            return "提示：持续同传模式请佩戴耳机，外放声音会被麦克风再次收录。戴上耳机后可忽略此提示。"
        return None

    def _render_subtitles(self) -> None:
        segs = self.coordinator.hud_segments
        cfg = self.coordinator.config
        main_px = max(13, min(32, int(cfg.font_size)))
        sub_px = max(11, int(round(main_px * 0.76)))

        if not segs:
            hint = (
                "正在聆听会议语音，说话后将即时显示双语字幕…"
                if self.coordinator.is_session_running
                else f"点击左上角「▶ 开始同传」启动实时双向翻译（当前引擎：{self.coordinator.active_provider_label}）"
            )
            sub_hint = "可拖任意边缘/四角自由缩放高宽 · 点「⚙」随时切换 Gemini / 千问 / OpenAI / 豆包 / 自定义模型"
            html = (
                f"<div style='text-align:center; padding:12px 6px;'>"
                f"<div style='color:rgba(255,255,255,0.85); font-size:14px; font-weight:500;'>{_esc(hint)}</div>"
                f"<div style='color:rgba(255,255,255,0.48); font-size:11.5px; margin-top:4px;'>{_esc(sub_hint)}</div>"
                f"</div>"
            )
            self.subtitle_label.setText(html)
            return

        mode = SubtitleDisplayMode(cfg.display_mode)
        blocks = []
        for seg in segs:
            blocks.append(self._format_segment_html(seg, mode, main_px, sub_px))
        self.subtitle_label.setText("".join(blocks))
        sb = self.scroll_area.verticalScrollBar()
        sb.setValue(sb.maximum())

    @staticmethod
    def _format_segment_html(seg: SubtitleSegment, mode: SubtitleDisplayMode, main_px: int, sub_px: int) -> str:
        color = "#5EEAD4" if seg.speaker is SpeakerTrack.LOCAL else "#38BDF8"
        bg = "rgba(45,212,191,0.18)" if seg.speaker is SpeakerTrack.LOCAL else "rgba(56,189,248,0.18)"
        live_dot = "" if seg.is_final else " ●"
        badge = (
            f"<span style='background:{bg}; color:{color}; font-size:11px; font-weight:700; "
            f"padding:2px 6px; border-radius:4px;'>{_esc(seg.speaker_label)}{live_dot}</span>"
        )
        orig = _esc(seg.original_text)
        trans = _esc(seg.translated_text)

        if mode == SubtitleDisplayMode.TRANSLATION_ONLY:
            body = f"<span style='color:#FFFFFF; font-size:{main_px}px; font-weight:600;'>{trans or orig}</span>"
        elif mode == SubtitleDisplayMode.BILINGUAL_ORIGINAL_FIRST:
            parts = []
            if orig:
                parts.append(f"<div style='color:rgba(255,255,255,0.72); font-size:{sub_px}px;'>{orig}</div>")
            if trans:
                parts.append(f"<div style='color:#FFFFFF; font-size:{main_px}px; font-weight:600;'>{trans}</div>")
            body = "".join(parts)
        else:
            parts = []
            if trans:
                parts.append(f"<div style='color:#FFFFFF; font-size:{main_px}px; font-weight:600;'>{trans}</div>")
            else:
                parts.append(f"<div style='color:rgba(255,255,255,0.45); font-size:{sub_px}px;'>翻译中…</div>")
            if orig:
                parts.append(f"<div style='color:rgba(255,255,255,0.68); font-size:{sub_px}px; margin-top:2px;'>{orig}</div>")
            body = "".join(parts)

        return (
            f"<div style='margin-bottom:8px; font-family:\"Segoe UI\",\"Microsoft YaHei UI\",sans-serif;'>"
            f"<div style='margin-bottom:2px;'>{badge}</div>{body}</div>"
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
        # Draw subtle diagonal corner resize grip at bottom-right
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(255, 255, 255, 90))
        pen.setWidthF(1.5)
        painter.setPen(pen)
        w, h = self.width(), self.height()
        painter.drawLine(w - 18, h - 9, w - 9, h - 18)
        painter.drawLine(w - 13, h - 9, w - 9, h - 13)
        painter.end()


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br/>")
    )
