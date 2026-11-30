"""Full bilingual meeting transcript history window with search, speaker filter, copy, and export."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from livesub.core.coordinator import MeetingTranslatorCoordinator
from livesub.core.models import SpeakerTrack


class TranscriptWindow(QMainWindow):
    def __init__(self, coordinator: MeetingTranslatorCoordinator) -> None:
        super().__init__()
        self.coordinator = coordinator
        self.setWindowTitle("会议双语记录 · LiveSub Windows")
        self.resize(760, 580)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setSpacing(8)

        # Toolbar
        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索原文或译文关键词…")
        self.search_edit.textChanged.connect(self.refresh_from_coordinator)
        top.addWidget(self.search_edit, stretch=1)

        self.filter_combo = QComboBox()
        self.filter_combo.addItem("全部发言", "all")
        self.filter_combo.addItem("仅对方", SpeakerTrack.REMOTE.value)
        self.filter_combo.addItem("仅我", SpeakerTrack.LOCAL.value)
        self.filter_combo.currentIndexChanged.connect(self.refresh_from_coordinator)
        top.addWidget(self.filter_combo)

        copy_btn = QPushButton("复制 Markdown")
        copy_btn.clicked.connect(self._copy_md)
        top.addWidget(copy_btn)

        export_btn = QPushButton("导出文件…")
        export_btn.clicked.connect(self._export_file)
        top.addWidget(export_btn)

        clear_btn = QPushButton("清空记录")
        clear_btn.clicked.connect(self._clear_all)
        top.addWidget(clear_btn)
        layout.addLayout(top)

        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(False)
        layout.addWidget(self.browser, stretch=1)

        self.footer_lbl = QLabel("共 0 条记录")
        self.footer_lbl.setStyleSheet("color: #64748B; font-size: 12px;")
        layout.addWidget(self.footer_lbl)

        self.refresh_from_coordinator()

    def refresh_from_coordinator(self) -> None:
        query = self.search_edit.text().strip().lower()
        filt = self.filter_combo.currentData()

        matched = []
        for seg in self.coordinator.all_segments:
            if filt != "all" and seg.speaker.value != filt:
                continue
            if query and query not in seg.original_text.lower() and query not in seg.translated_text.lower():
                continue
            matched.append(seg)

        self.footer_lbl.setText(f"共 {len(matched)} / {len(self.coordinator.all_segments)} 条双语记录")
        if not matched:
            self.browser.setHtml("<p style='color:#64748B; padding:16px;'>暂无匹配的会议字幕记录。</p>")
            return

        blocks = []
        for seg in matched:
            t = seg.timestamp.strftime("%H:%M:%S")
            color = "#0D9488" if seg.speaker is SpeakerTrack.LOCAL else "#0284C7"
            blocks.append(
                f"<div style='margin-bottom:12px; padding-bottom:8px; border-bottom:1px solid #E2E8F0;'>"
                f"<div style='font-size:12px; color:{color}; font-weight:700;'>[{t}] {seg.speaker_label}</div>"
                f"<div style='font-size:15px; font-weight:600; margin-top:3px;'>{_esc(seg.translated_text)}</div>"
                f"<div style='font-size:13px; color:#64748B; margin-top:2px;'>{_esc(seg.original_text)}</div>"
                f"</div>"
            )
        self.browser.setHtml("".join(blocks))

    def _copy_md(self) -> None:
        QApplication.clipboard().setText(self.coordinator.export_markdown())
        self.footer_lbl.setText("✅ 已复制完整 Markdown 双语记录到剪贴板。")

    def _export_file(self) -> None:
        path_str, selected_filter = QFileDialog.getSaveFileName(
            self,
            "导出会议双语记录",
            "LiveSub-Transcript.md",
            "Markdown (*.md);;Plain Text (*.txt);;SRT 字幕 (*.srt)",
        )
        if not path_str:
            return
        path = Path(path_str)
        if path.suffix.lower() == ".srt" or "SRT" in selected_filter:
            content = self.coordinator.export_srt()
        elif path.suffix.lower() == ".txt" or "Plain" in selected_filter:
            content = self.coordinator.export_plain_text()
        else:
            content = self.coordinator.export_markdown()
        path.write_text(content, encoding="utf-8")
        self.footer_lbl.setText(f"✅ 已导出到：{path}")

    def _clear_all(self) -> None:
        reply = QMessageBox.question(self, "清空会议记录", "确认清空所有双语会议历史记录吗？")
        if reply == QMessageBox.StandardButton.Yes:
            self.coordinator.clear_transcript()


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>")
