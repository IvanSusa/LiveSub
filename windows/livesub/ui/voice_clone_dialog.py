"""Dedicated multi-provider Voice Cloning Studio dialog.

Supports choosing the voice cloning provider (Google Gemini, Alibaba Cloud DashScope / Qwen,
ElevenLabs Instant Voice Cloning, or Custom OpenAI-compatible TTS), recording or importing
canonical 24kHz WAV samples, fetching existing cloud voices, and binding them to LiveSub TTS.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from livesub.core.coordinator import MeetingTranslatorCoordinator
from livesub.core.models import LocalTTSEngineMode, VoiceCloneProviderID
from livesub.providers import (
    ClonedVoiceInfo,
    GeminiVoiceService,
    QwenVoiceCloneService,
)


class VoiceCloneDialog(QDialog):
    _cloud_list_signal = Signal(bool, str, object)

    def __init__(self, coordinator: MeetingTranslatorCoordinator, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.coordinator = coordinator
        self._syncing = False
        self._cloud_voices: List[ClonedVoiceInfo] = []

        self.setWindowTitle("声音复刻工作台 · 选择克隆服务商")
        self.resize(650, 660)
        self.setMinimumSize(580, 560)

        self._cloud_list_signal.connect(self._on_cloud_voices_loaded)
        self._build_ui()
        self.load_from_coordinator()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        # --- Provider Selector ---
        prov_box = QGroupBox("① 选择声音克隆服务商")
        prov_form = QFormLayout(prov_box)

        self.provider_combo = QComboBox()
        for vp in VoiceCloneProviderID:
            self.provider_combo.addItem(vp.display_name, vp.value)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        prov_form.addRow("克隆服务商", self.provider_combo)

        self.provider_hint_lbl = QLabel("")
        self.provider_hint_lbl.setWordWrap(True)
        self.provider_hint_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        prov_form.addRow("说明", self.provider_hint_lbl)
        root.addWidget(prov_box)

        # --- Provider-specific credentials & model ---
        self.cred_box = QGroupBox("② 服务商密钥与参数")
        self.cred_form = QFormLayout(self.cred_box)

        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("填入对应服务商 API Key")
        eye_btn = QPushButton("👁")
        eye_btn.setFixedWidth(32)
        eye_btn.setCheckable(True)
        eye_btn.toggled.connect(
            lambda checked: self.api_key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key_edit, stretch=1)
        key_row.addWidget(eye_btn)
        self.api_key_row_widget = QWidget()
        self.api_key_row_widget.setLayout(key_row)
        key_row.setContentsMargins(0, 0, 0, 0)
        self.cred_form.addRow("API Key", self.api_key_row_widget)

        self.qwen_model_combo = QComboBox()
        self.qwen_model_combo.setEditable(True)
        for mid, desc in QwenVoiceCloneService.RECOMMENDED_MODELS:
            self.qwen_model_combo.addItem(f"{mid}  [{desc}]", mid)
        self.qwen_model_lbl = QLabel("千问复刻模型")
        self.cred_form.addRow(self.qwen_model_lbl, self.qwen_model_combo)

        self.qwen_region_combo = QComboBox()
        self.qwen_region_combo.addItem("中国大陆（北京直连）", "cn-beijing")
        self.qwen_region_combo.addItem("新加坡（国际节点）", "ap-southeast-1")
        self.qwen_region_lbl = QLabel("接入地域")
        self.cred_form.addRow(self.qwen_region_lbl, self.qwen_region_combo)

        self.custom_url_edit = QLineEdit()
        self.custom_url_edit.setPlaceholderText("https://api.openai.com/v1/audio/speech")
        self.custom_url_lbl = QLabel("自定义 TTS URL")
        self.cred_form.addRow(self.custom_url_lbl, self.custom_url_edit)

        self.custom_model_edit = QLineEdit()
        self.custom_model_edit.setPlaceholderText("gpt-4o-mini-tts / sonic-3")
        self.custom_model_lbl = QLabel("自定义 Model")
        self.cred_form.addRow(self.custom_model_lbl, self.custom_model_edit)

        self.manual_voice_edit = QLineEdit()
        self.manual_voice_edit.setPlaceholderText("可选：直接粘贴已有的 Voice ID（如 voice_...）")
        bind_btn = QPushButton("直接绑定此 ID")
        bind_btn.clicked.connect(self._bind_manual_voice_id)
        bind_row = QHBoxLayout()
        bind_row.setContentsMargins(0, 0, 0, 0)
        bind_row.addWidget(self.manual_voice_edit, stretch=1)
        bind_row.addWidget(bind_btn)
        bind_wrap = QWidget()
        bind_wrap.setLayout(bind_row)
        self.cred_form.addRow("已有 Voice ID", bind_wrap)

        # Cloud voice list picker (reuse voices already created in AI Studio / DashScope / ElevenLabs!)
        cloud_row = QHBoxLayout()
        cloud_row.setContentsMargins(0, 0, 0, 0)
        self.cloud_combo = QComboBox()
        self.cloud_combo.addItem("点击右侧按钮读取云端已有音色…", "")
        self.fetch_cloud_btn = QPushButton("☁️ 读取云端音色")
        self.fetch_cloud_btn.clicked.connect(self._fetch_cloud_voices)
        self.use_cloud_btn = QPushButton("选用")
        self.use_cloud_btn.setEnabled(False)
        self.use_cloud_btn.clicked.connect(self._use_selected_cloud_voice)
        cloud_row.addWidget(self.cloud_combo, stretch=1)
        cloud_row.addWidget(self.fetch_cloud_btn)
        cloud_row.addWidget(self.use_cloud_btn)
        self.cloud_wrap = QWidget()
        self.cloud_wrap.setLayout(cloud_row)
        self.cloud_lbl = QLabel("云端已有音色")
        self.cred_form.addRow(self.cloud_lbl, self.cloud_wrap)

        root.addWidget(self.cred_box)

        # --- Active status banner ---
        self.active_row = QWidget()
        ar = QHBoxLayout(self.active_row)
        ar.setContentsMargins(4, 2, 4, 2)
        self.active_lbl = QLabel("")
        self.active_lbl.setStyleSheet("color: #15803D; font-weight: 600;")
        self.test_voice_btn = QPushButton("▶ 试听当前复刻音色")
        self.test_voice_btn.clicked.connect(self._test_voice)
        self.del_voice_btn = QPushButton("删除此音色")
        self.del_voice_btn.clicked.connect(self._delete_voice)
        ar.addWidget(self.active_lbl, stretch=1)
        ar.addWidget(self.test_voice_btn)
        ar.addWidget(self.del_voice_btn)
        root.addWidget(self.active_row)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setVisible(False)
        root.addWidget(self.status_lbl)

        # --- Audio Sample Recording / Importing ---
        self.sample_box = QGroupBox("③ 录制或导入声音样本（24kHz 单声道抗混叠自动降噪处理）")
        slay = QVBoxLayout(self.sample_box)
        slay.setSpacing(8)

        # Reference clip
        self.ref_title_lbl = QLabel("参考音频（建议 12–25 秒，安静环境自然朗读，单人清晰人声）")
        self.ref_title_lbl.setStyleSheet("font-weight: 600;")
        slay.addWidget(self.ref_title_lbl)

        ref_script = QLabel(
            "朗读示例（约 20 秒）：大家好，很高兴今天能和各位一起交流。接下来我想简单介绍一下最近正在推进的项目，"
            "包括产品定位、核心功能，以及下一阶段的上线安排。整个演示大概需要十分钟，随时可以打断我讨论。"
        )
        ref_script.setWordWrap(True)
        ref_script.setStyleSheet("color: #64748B; font-size: 11.5px;")
        slay.addWidget(ref_script)

        ref_row = QHBoxLayout()
        self.rec_ref_btn = QPushButton("● 开始录制")
        self.rec_ref_btn.clicked.connect(lambda: self._toggle_record("reference"))
        self.import_ref_btn = QPushButton("📂 导入 WAV")
        self.import_ref_btn.clicked.connect(lambda: self._import_wav("reference"))
        self.ref_level_bar = QProgressBar()
        self.ref_level_bar.setRange(0, 100)
        self.ref_level_bar.setFixedWidth(96)
        self.ref_level_bar.setTextVisible(False)
        self.ref_level_bar.setVisible(False)
        self.ref_info_lbl = QLabel("")
        self.play_ref_btn = QPushButton("▶ 试听")
        self.play_ref_btn.clicked.connect(lambda: self.coordinator.play_sample("reference"))
        ref_row.addWidget(self.rec_ref_btn)
        ref_row.addWidget(self.import_ref_btn)
        ref_row.addWidget(self.ref_level_bar)
        ref_row.addWidget(self.ref_info_lbl)
        ref_row.addWidget(self.play_ref_btn)
        ref_row.addStretch(1)
        slay.addLayout(ref_row)

        # Consent clip (Gemini only!)
        self.consent_container = QWidget()
        clay = QVBoxLayout(self.consent_container)
        clay.setContentsMargins(0, 6, 0, 0)
        clay.setSpacing(6)

        con_hdr = QHBoxLayout()
        con_t = QLabel("授权声明（仅 Gemini 需要 · 请同一麦克风清晰完整念出下面这句）")
        con_t.setStyleSheet("font-weight: 600;")
        con_hdr.addWidget(con_t)
        con_hdr.addStretch(1)
        self.consent_lang_combo = QComboBox()
        self.consent_lang_combo.addItem("English (en-US · 推荐，核验通过率最高)", "en-US")
        self.consent_lang_combo.addItem("中文 (zh-CN)", "zh-CN")
        self.consent_lang_combo.currentIndexChanged.connect(self._on_consent_lang_changed)
        con_hdr.addWidget(self.consent_lang_combo)
        clay.addLayout(con_hdr)

        self.consent_phrase_lbl = QLabel("")
        self.consent_phrase_lbl.setWordWrap(True)
        self.consent_phrase_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.consent_phrase_lbl.setStyleSheet("font-weight: 600; font-size: 13px; color: #0F172A; padding: 4px 6px; background: #F1F5F9; border-radius: 6px;")
        clay.addWidget(self.consent_phrase_lbl)

        con_row = QHBoxLayout()
        self.rec_con_btn = QPushButton("● 开始录制")
        self.rec_con_btn.clicked.connect(lambda: self._toggle_record("consent"))
        self.import_con_btn = QPushButton("📂 导入 WAV")
        self.import_con_btn.clicked.connect(lambda: self._import_wav("consent"))
        self.con_level_bar = QProgressBar()
        self.con_level_bar.setRange(0, 100)
        self.con_level_bar.setFixedWidth(96)
        self.con_level_bar.setTextVisible(False)
        self.con_level_bar.setVisible(False)
        self.con_info_lbl = QLabel("")
        self.play_con_btn = QPushButton("▶ 试听")
        self.play_con_btn.clicked.connect(lambda: self.coordinator.play_sample("consent"))
        con_row.addWidget(self.rec_con_btn)
        con_row.addWidget(self.import_con_btn)
        con_row.addWidget(self.con_level_bar)
        con_row.addWidget(self.con_info_lbl)
        con_row.addWidget(self.play_con_btn)
        con_row.addStretch(1)
        clay.addLayout(con_row)
        slay.addWidget(self.consent_container)

        # Generate button row
        gen_row = QHBoxLayout()
        self.voice_name_edit = QLineEdit("我的音色")
        self.voice_name_edit.setFixedWidth(180)
        self.gen_btn = QPushButton("✨ 生成并启用复刻音色")
        self.gen_btn.setDefault(True)
        self.gen_btn.clicked.connect(self._create_voice)
        gen_row.addWidget(QLabel("音色名称："))
        gen_row.addWidget(self.voice_name_edit)
        gen_row.addWidget(self.gen_btn)
        gen_row.addStretch(1)
        slay.addLayout(gen_row)
        root.addWidget(self.sample_box)

        # Footer
        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = QPushButton("完成并返回")
        close_btn.clicked.connect(self._save_and_close)
        foot.addWidget(close_btn)
        root.addLayout(foot)

    def _current_provider(self) -> str:
        return str(self.provider_combo.currentData() or VoiceCloneProviderID.GEMINI.value)

    def load_from_coordinator(self) -> None:
        cfg = self.coordinator.config
        self._syncing = True
        try:
            idx = self.provider_combo.findData(cfg.voice_clone_provider)
            self.provider_combo.setCurrentIndex(max(0, idx))
            cl_idx = self.consent_lang_combo.findData(cfg.consent_language)
            self.consent_lang_combo.setCurrentIndex(max(0, cl_idx))
            self._apply_provider_layout()
            self.refresh_live_status()
        finally:
            self._syncing = False

    def _apply_provider_layout(self) -> None:
        cfg = self.coordinator.config
        vp = self._current_provider()
        is_gemini = vp == VoiceCloneProviderID.GEMINI.value
        is_qwen = vp == VoiceCloneProviderID.QWEN.value
        is_eleven = vp == VoiceCloneProviderID.ELEVENLABS.value
        is_custom = vp == VoiceCloneProviderID.CUSTOM.value

        hints = {
            VoiceCloneProviderID.GEMINI.value: (
                "需 Gemini 付费层级（Tier 1+）API Key，录两段音频（参考+授权声明）。"
                "若频繁遇 400 核验报错，建议改念英文授权声明，或直接切到「阿里云千问声音复刻」（免授权声明）。"
            ),
            VoiceCloneProviderID.QWEN.value: (
                "国内直连！只需 1 段 10–25 秒清晰人声（无需授权声明），直接通过 Base64 上传至阿里云百炼创建专属复刻音色，"
                "支持 qwen3-tts-vc-realtime 低延迟实时合成（使用你的 DashScope API Key）。"
            ),
            VoiceCloneProviderID.ELEVENLABS.value: (
                "只需 1 段 10–30 秒清晰人声即可生成高拟真多语种克隆音色（需 ElevenLabs API Key，支持 24kHz PCM 极速合成）。"
            ),
            VoiceCloneProviderID.CUSTOM.value: (
                "填入兼容 OpenAI `/v1/audio/speech` 的 TTS 地址、API Key、模型名与已克隆好的 Voice ID。"
            ),
        }
        self.provider_hint_lbl.setText(hints.get(vp, ""))

        if is_gemini:
            self.api_key_edit.setText(cfg.gemini_api_key)
            self.api_key_edit.setPlaceholderText("Gemini API Key (AIzaSy...)")
            self.manual_voice_edit.setText(cfg.my_voice_id)
            self.voice_name_edit.setText(cfg.my_voice_name or "我的音色")
        elif is_qwen:
            self.api_key_edit.setText(cfg.qwen_api_key)
            self.api_key_edit.setPlaceholderText("阿里云百炼 DashScope API Key (sk-...)")
            midx = self.qwen_model_combo.findData(cfg.qwen_cloned_voice_model)
            if midx >= 0:
                self.qwen_model_combo.setCurrentIndex(midx)
            else:
                self.qwen_model_combo.setCurrentText(cfg.qwen_cloned_voice_model)
            self.qwen_region_combo.setCurrentIndex(max(0, self.qwen_region_combo.findData(cfg.qwen_region)))
            self.manual_voice_edit.setText(cfg.qwen_cloned_voice_id)
            self.voice_name_edit.setText(cfg.qwen_cloned_voice_name or "我的千问音色")
        elif is_eleven:
            self.api_key_edit.setText(cfg.elevenlabs_api_key)
            self.api_key_edit.setPlaceholderText("ElevenLabs API Key (sk_...)")
            self.manual_voice_edit.setText(cfg.elevenlabs_voice_id)
            self.voice_name_edit.setText(cfg.elevenlabs_voice_name or "我的 ElevenLabs 音色")
        else:
            self.api_key_edit.setText(cfg.custom_tts_api_key)
            self.api_key_edit.setPlaceholderText("Custom TTS Bearer API Key")
            self.custom_url_edit.setText(cfg.custom_tts_url)
            self.custom_model_edit.setText(cfg.custom_tts_model)
            self.manual_voice_edit.setText(cfg.custom_tts_voice)

        self.qwen_model_lbl.setVisible(is_qwen)
        self.qwen_model_combo.setVisible(is_qwen)
        self.qwen_region_lbl.setVisible(is_qwen)
        self.qwen_region_combo.setVisible(is_qwen)

        self.custom_url_lbl.setVisible(is_custom)
        self.custom_url_edit.setVisible(is_custom)
        self.custom_model_lbl.setVisible(is_custom)
        self.custom_model_edit.setVisible(is_custom)

        self.cloud_lbl.setVisible(not is_custom)
        self.cloud_wrap.setVisible(not is_custom)
        self.sample_box.setVisible(not is_custom)
        self.consent_container.setVisible(is_gemini)

        code = str(self.consent_lang_combo.currentData() or cfg.consent_language or "en-US")
        self.consent_phrase_lbl.setText(f"“{GeminiVoiceService.consent_phrase(code)}”")

    def _sync_fields_to_config(self) -> None:
        from livesub.core.models import extract_clean_model_id

        cfg = self.coordinator.config
        vp = self._current_provider()
        cfg.voice_clone_provider = vp
        key_val = self.api_key_edit.text().strip()
        if vp == VoiceCloneProviderID.GEMINI.value:
            cfg.gemini_api_key = key_val
            cfg.consent_language = str(self.consent_lang_combo.currentData() or "en-US")
        elif vp == VoiceCloneProviderID.QWEN.value:
            cfg.qwen_api_key = key_val
            raw_m = self.qwen_model_combo.currentData() or self.qwen_model_combo.currentText()
            cfg.qwen_cloned_voice_model = extract_clean_model_id(str(raw_m)) or QwenVoiceCloneService.DEFAULT_TARGET_MODEL
            cfg.qwen_region = str(self.qwen_region_combo.currentData() or "cn-beijing")
        elif vp == VoiceCloneProviderID.ELEVENLABS.value:
            cfg.elevenlabs_api_key = key_val
        else:
            cfg.custom_tts_api_key = key_val
            cfg.custom_tts_url = self.custom_url_edit.text().strip()
            cfg.custom_tts_model = self.custom_model_edit.text().strip()
            cfg.custom_tts_voice = self.manual_voice_edit.text().strip()
        self.coordinator.save_config(restart_if_needed=False)

    def refresh_live_status(self) -> None:
        cfg = self.coordinator.config
        vp, vid, vname = cfg.active_cloned_voice_summary()
        has_voice = bool(vid)
        self.active_row.setVisible(has_voice)
        if has_voice:
            plabel = VoiceCloneProviderID(vp).short_label if vp in VoiceCloneProviderID._value2member_map_ else vp
            self.active_lbl.setText(f"✅ 当前激活 [{plabel}]：{vname}（{vid}）")
            self.del_voice_btn.setVisible(vp != VoiceCloneProviderID.CUSTOM.value)
            self.del_voice_btn.setEnabled(not self.coordinator.voice_clone_busy)

        msg = self.coordinator.voice_clone_message
        self.status_lbl.setVisible(bool(msg))
        if msg:
            if self.coordinator.recording_sample_kind:
                bg, fg = "#FEF2F2", "#DC2626"
            elif self.coordinator.voice_clone_succeeded:
                bg, fg = "#F0FDF4", "#15803D"
            else:
                bg, fg = "#FFFBEB", "#B45309"
            self.status_lbl.setStyleSheet(
                f"background: {bg}; color: {fg}; border: 1px solid {fg}; border-radius: 6px; padding: 7px 9px; font-size: 12px;"
            )
            self.status_lbl.setText(msg)

        rec_kind = self.coordinator.recording_sample_kind
        is_ref = rec_kind == "reference"
        self.rec_ref_btn.setText(
            "■ 停止录制" if is_ref else ("重录" if self.coordinator.reference_sample_seconds > 0 else "● 开始录制")
        )
        self.rec_ref_btn.setEnabled(rec_kind is None or is_ref)
        self.import_ref_btn.setEnabled(rec_kind is None)
        self.ref_level_bar.setVisible(is_ref)
        self.ref_level_bar.setValue(int(self.coordinator.recording_level * 100))
        self.ref_info_lbl.setText(
            f"● {self.coordinator.recording_seconds:.1f} s"
            if is_ref
            else (f"已就绪 {self.coordinator.reference_sample_seconds:.1f} 秒" if self.coordinator.reference_sample_seconds > 0 else "未录制")
        )
        self.play_ref_btn.setVisible(not is_ref and self.coordinator.reference_sample_seconds > 0)

        is_con = rec_kind == "consent"
        self.rec_con_btn.setText(
            "■ 停止录制" if is_con else ("重录" if self.coordinator.consent_sample_seconds > 0 else "● 开始录制")
        )
        self.rec_con_btn.setEnabled(rec_kind is None or is_con)
        self.import_con_btn.setEnabled(rec_kind is None)
        self.con_level_bar.setVisible(is_con)
        self.con_level_bar.setValue(int(self.coordinator.recording_level * 100))
        self.con_info_lbl.setText(
            f"● {self.coordinator.recording_seconds:.1f} s"
            if is_con
            else (f"已就绪 {self.coordinator.consent_sample_seconds:.1f} 秒" if self.coordinator.consent_sample_seconds > 0 else "未录制")
        )
        self.play_con_btn.setVisible(not is_con and self.coordinator.consent_sample_seconds > 0)

        self.gen_btn.setEnabled(self.coordinator.can_create_my_voice)
        self.gen_btn.setText("上传克隆中…" if self.coordinator.voice_clone_busy else "✨ 生成并启用复刻音色")

    def _on_provider_changed(self, _idx: int) -> None:
        if self._syncing:
            return
        self.coordinator.config.voice_clone_provider = self._current_provider()
        self._apply_provider_layout()
        self.coordinator.save_config(restart_if_needed=False)
        self.refresh_live_status()

    def _on_consent_lang_changed(self, _idx: int) -> None:
        if self._syncing:
            return
        code = str(self.consent_lang_combo.currentData() or "en-US")
        self.coordinator.config.consent_language = code
        self.consent_phrase_lbl.setText(f"“{GeminiVoiceService.consent_phrase(code)}”")
        self.coordinator.save_config(restart_if_needed=False)

    def _toggle_record(self, kind: str) -> None:
        self._sync_fields_to_config()
        if self.coordinator.recording_sample_kind == kind:
            self.coordinator.stop_sample_recording()
        else:
            self.coordinator.start_sample_recording(kind)

    def _import_wav(self, kind: str) -> None:
        self._sync_fields_to_config()
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "选择 WAV 音频样本",
            "",
            "WAV 音频 (*.wav);;所有文件 (*.*)",
        )
        if not path_str:
            return
        ok, msg = self.coordinator.import_sample_wav(kind, Path(path_str))
        if not ok:
            QMessageBox.warning(self, "导入失败", msg)

    def _create_voice(self) -> None:
        self._sync_fields_to_config()
        self.coordinator.create_my_voice(
            display_name=self.voice_name_edit.text(),
            provider_override=self._current_provider(),
        )

    def _delete_voice(self) -> None:
        self._sync_fields_to_config()
        reply = QMessageBox.question(self, "删除复刻音色", "确定要从云端及本地删除当前复刻音色吗？")
        if reply == QMessageBox.StandardButton.Yes:
            self.coordinator.delete_my_voice(provider_override=self._current_provider())

    def _test_voice(self) -> None:
        self._sync_fields_to_config()
        self.coordinator.config.local_tts_engine = LocalTTSEngineMode.GEMINI_MY_VOICE.value
        msg = self.coordinator.test_local_tts()
        self.coordinator.voice_clone_succeeded = True
        self.coordinator.voice_clone_message = msg
        self.refresh_live_status()

    def _bind_manual_voice_id(self) -> None:
        self._sync_fields_to_config()
        vid = self.manual_voice_edit.text().strip()
        if not vid:
            QMessageBox.warning(self, "提示", "请先输入有效的 Voice ID。")
            return
        vp = self._current_provider()
        info = ClonedVoiceInfo(
            provider=vp,
            voice_id=vid,
            display_name=self.voice_name_edit.text().strip() or vid,
            model=(
                self.coordinator.config.qwen_cloned_voice_model
                if vp == VoiceCloneProviderID.QWEN.value
                else GeminiVoiceService.TTS_MODEL
            ),
        )
        self.coordinator.apply_cloned_voice(info)
        QMessageBox.information(self, "绑定成功", f"已将音色「{info.display_name}」({info.voice_id}) 设为当前 TTS 复刻音色。")

    def _fetch_cloud_voices(self) -> None:
        self._sync_fields_to_config()
        self.fetch_cloud_btn.setEnabled(False)
        self.fetch_cloud_btn.setText("读取中…")
        self.coordinator.fetch_cloud_cloned_voices(
            self._current_provider(),
            lambda ok, msg, voices: self._cloud_list_signal.emit(ok, msg, voices),
        )

    def _on_cloud_voices_loaded(self, ok: bool, msg: str, voices: object) -> None:
        self.fetch_cloud_btn.setEnabled(True)
        self.fetch_cloud_btn.setText("☁️ 读取云端音色")
        self.coordinator.voice_clone_succeeded = ok
        self.coordinator.voice_clone_message = msg
        self._cloud_voices = list(voices) if isinstance(voices, list) else []
        self.cloud_combo.clear()
        if not self._cloud_voices:
            self.cloud_combo.addItem("云端暂无已保存的复刻音色", "")
            self.use_cloud_btn.setEnabled(False)
        else:
            for v in self._cloud_voices:
                extra = f" · {v.extra_note}" if v.extra_note else ""
                self.cloud_combo.addItem(f"{v.display_name} ({v.voice_id}){extra}", v.voice_id)
            self.use_cloud_btn.setEnabled(True)
        self.refresh_live_status()

    def _use_selected_cloud_voice(self) -> None:
        vid = str(self.cloud_combo.currentData() or "")
        matched = next((v for v in self._cloud_voices if v.voice_id == vid), None)
        if matched is None:
            return
        self.coordinator.apply_cloned_voice(matched)
        self.manual_voice_edit.setText(matched.voice_id)
        self.voice_name_edit.setText(matched.display_name)
        QMessageBox.information(self, "已选用音色", f"已启用云端音色「{matched.display_name}」（{matched.voice_id}）。")

    def _save_and_close(self) -> None:
        self._sync_fields_to_config()
        self.accept()
