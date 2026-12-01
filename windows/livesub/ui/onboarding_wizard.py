"""Step-by-step interactive Onboarding Wizard for LiveSub Windows.

Guides first-time users through:
1. Welcome & overview
2. Selecting a translation provider, recommended model (with live list fetch) & API key + connection test
3. Setting bidirectional languages & WASAPI audio devices
4. Configuring real-time TTS, optional Voice Cloning Studio, and virtual audio cable (VB-Cable) routing
5. Summary & launch

Users can exit/skip at any step, and relaunch anytime from Settings or the System Tray menu.
"""

from __future__ import annotations

import webbrowser
from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from livesub.core.coordinator import MeetingTranslatorCoordinator
from livesub.core.models import (
    SUPPORTED_LANGUAGES,
    DuplexMode,
    ProviderID,
    extract_clean_model_id,
    get_default_recommended_model,
    get_language,
)
from livesub.providers import ModelOption, ProviderRegistry, build_preset_options
from livesub.ui.voice_clone_dialog import VoiceCloneDialog


class OnboardingWizard(QDialog):
    _test_signal = Signal(bool, str)
    _models_signal = Signal(str, bool, str, object)
    _devices_signal = Signal()

    TOTAL_STEPS = 5

    def __init__(
        self,
        coordinator: MeetingTranslatorCoordinator,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.coordinator = coordinator
        self._syncing = False

        self.setWindowTitle("LiveSub 新手同传配置引导")
        self.resize(640, 560)
        self.setMinimumSize(580, 500)

        self._test_signal.connect(self._on_test_result)
        self._models_signal.connect(self._on_models_fetched)
        self._devices_signal.connect(self._populate_device_combos)

        self._build_ui()
        self._load_current_config()
        self._go_to_step(0)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(12)
        root.setContentsMargins(18, 16, 18, 16)

        # Header + progress bar
        hdr = QHBoxLayout()
        self.step_title_lbl = QLabel("欢迎使用 LiveSub 实时同传")
        self.step_title_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #0F172A;")
        self.step_badge_lbl = QLabel("步骤 1 / 5")
        self.step_badge_lbl.setStyleSheet(
            "background: #DBEAFE; color: #1D4ED8; font-weight: 600; padding: 3px 10px; border-radius: 10px; font-size: 11.5px;"
        )
        hdr.addWidget(self.step_title_lbl, stretch=1)
        hdr.addWidget(self.step_badge_lbl)
        root.addLayout(hdr)

        self.progress = QProgressBar()
        self.progress.setRange(1, self.TOTAL_STEPS)
        self.progress.setValue(1)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        root.addWidget(self.progress)

        # Pages stack
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_page_welcome())    # 0
        self.stack.addWidget(self._build_page_engine())     # 1
        self.stack.addWidget(self._build_page_audio())      # 2
        self.stack.addWidget(self._build_page_tts())        # 3
        self.stack.addWidget(self._build_page_finish())     # 4
        root.addWidget(self.stack, stretch=1)

        # Navigation bar (exit button is ALWAYS accessible!)
        nav = QHBoxLayout()
        self.skip_btn = QPushButton("跳过 / 退出引导")
        self.skip_btn.setToolTip("随时退出引导，稍后可在「设置 → 新手引导」或托盘菜单重新打开")
        self.skip_btn.clicked.connect(self._exit_wizard)
        nav.addWidget(self.skip_btn)

        nav.addStretch(1)

        self.prev_btn = QPushButton("← 上一步")
        self.prev_btn.clicked.connect(lambda: self._go_to_step(self.stack.currentIndex() - 1))
        nav.addWidget(self.prev_btn)

        self.next_btn = QPushButton("下一步 →")
        self.next_btn.setDefault(True)
        self.next_btn.setStyleSheet(
            "QPushButton { background-color: #2563EB; color: white; font-weight: 600; padding: 6px 16px; border-radius: 6px; }"
            "QPushButton:hover { background-color: #1D4ED8; }"
        )
        self.next_btn.clicked.connect(self._on_next_clicked)
        nav.addWidget(self.next_btn)

        self.start_now_btn = QPushButton("🚀 完成并立即开始同传")
        self.start_now_btn.setStyleSheet(
            "QPushButton { background-color: #16A34A; color: white; font-weight: 600; padding: 6px 16px; border-radius: 6px; }"
            "QPushButton:hover { background-color: #15803D; }"
        )
        self.start_now_btn.clicked.connect(self._finish_and_start)
        self.start_now_btn.setVisible(False)
        nav.addWidget(self.start_now_btn)

        root.addLayout(nav)

    # --- Page 0: Welcome ---

    def _build_page_welcome(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        intro = QLabel(
            "<h3>只需 1 分钟，完成实时会议双语同传配置</h3>"
            "<p style='color:#334155; line-height:1.6;'>"
            "LiveSub 适用于 <b>Zoom、Microsoft Teams、Google Meet、腾讯会议、飞书会议与浏览器视频会议</b>。"
            "接下来我们将一步步帮你配好以下 3 项核心设置：</p>"
            "<ol style='color:#1E293B; line-height:1.8;'>"
            "<li><b>选择同传引擎与模型</b>：国内直连推荐<b>阿里云百炼千问 Qwen3.8</b>或<b>火山豆包 2.0</b>；海外低延迟推荐<b>Google Gemini</b>或<b>OpenAI</b>。</li>"
            "<li><b>确认双向语言与音频输入</b>：Windows 原生 WASAPI 回采，<b>免装虚拟声卡</b>即可直接听懂对方声音。</li>"
            "<li><b>配置我方外语语音 (TTS)</b>：支持用你的<b>复刻音色</b>（支持 Gemini / 阿里云千问 / ElevenLabs）说英文，并可选通过 VB-Cable 送入会议。</li>"
            "</ol>"
            "<p style='color:#64748B; font-size:12px;'>"
            "💡 你可以随时点击左下角「跳过 / 退出引导」，以后随时在「⚙ 设置 → 🧭 新手引导」中再次打开。</p>"
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(intro)
        lay.addStretch(1)
        return page

    # --- Page 1: Translation Engine & API Key ---

    def _build_page_engine(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(10)

        box = QGroupBox("选择同传引擎并填入 API 密钥")
        form = QFormLayout(box)

        self.provider_combo = QComboBox()
        for meta in ProviderRegistry.all_metadata():
            tag = " · 国内直连推荐" if meta.china_direct_friendly and meta.provider_id != ProviderID.CUSTOM_REALTIME else ""
            self.provider_combo.addItem(f"{meta.display_name}{tag}", meta.provider_id.value)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form.addRow("同传引擎", self.provider_combo)

        self.engine_desc_lbl = QLabel("")
        self.engine_desc_lbl.setWordWrap(True)
        self.engine_desc_lbl.setStyleSheet("color: #64748B; font-size: 12px;")
        form.addRow("特点", self.engine_desc_lbl)

        # Primary Key
        self.key1_lbl = QLabel("API Key")
        self.key1_edit = QLineEdit()
        self.key1_edit.setEchoMode(QLineEdit.EchoMode.Password)
        eye1 = QPushButton("👁")
        eye1.setFixedWidth(30)
        eye1.setCheckable(True)
        eye1.toggled.connect(
            lambda c: self.key1_edit.setEchoMode(QLineEdit.EchoMode.Normal if c else QLineEdit.EchoMode.Password)
        )
        k1_row = QHBoxLayout()
        k1_row.setContentsMargins(0, 0, 0, 0)
        k1_row.addWidget(self.key1_edit, stretch=1)
        k1_row.addWidget(eye1)
        k1_wrap = QWidget()
        k1_wrap.setLayout(k1_row)
        form.addRow(self.key1_lbl, k1_wrap)

        # Optional secondary field (Doubao Access Key or Custom WSS URL)
        self.key2_lbl = QLabel("第二参数")
        self.key2_edit = QLineEdit()
        form.addRow(self.key2_lbl, self.key2_edit)

        # Model dropdown + fetch button
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.fetch_models_btn = QPushButton("🔄 读取模型列表")
        self.fetch_models_btn.clicked.connect(self._fetch_models)
        m_row = QHBoxLayout()
        m_row.setContentsMargins(0, 0, 0, 0)
        m_row.addWidget(self.model_combo, stretch=1)
        m_row.addWidget(self.fetch_models_btn)
        m_wrap = QWidget()
        m_wrap.setLayout(m_row)
        form.addRow("推荐模型", m_wrap)

        self.model_rec_lbl = QLabel("")
        self.model_rec_lbl.setWordWrap(True)
        self.model_rec_lbl.setStyleSheet("color: #0369A1; font-size: 11.5px;")
        form.addRow("", self.model_rec_lbl)

        # Connection test
        t_row = QHBoxLayout()
        self.test_btn = QPushButton("⚡ 测试当前引擎连接")
        self.test_btn.clicked.connect(self._test_connection)
        self.test_lbl = QLabel("")
        self.test_lbl.setWordWrap(True)
        t_row.addWidget(self.test_btn)
        t_row.addWidget(self.test_lbl, stretch=1)
        form.addRow("连接验证", t_row)

        lay.addWidget(box)
        lay.addStretch(1)
        return page

    # --- Page 2: Languages & Audio Devices ---

    def _build_page_audio(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(10)

        lang_box = QGroupBox("双向翻译语言方向")
        lform = QFormLayout(lang_box)
        self.rem_lang_combo = QComboBox()
        self.loc_lang_combo = QComboBox()
        for lang in SUPPORTED_LANGUAGES:
            self.rem_lang_combo.addItem(f"{lang.display_name} ({lang.code})", lang.code)
            self.loc_lang_combo.addItem(f"{lang.display_name} ({lang.code})", lang.code)
        lform.addRow("对方说的话 → 翻译成", self.rem_lang_combo)
        lform.addRow("我说的话 → 翻译成", self.loc_lang_combo)
        lay.addWidget(lang_box)

        dev_box = QGroupBox("Windows 音频捕获设备（WASAPI 免虚拟声卡）")
        dform = QFormLayout(dev_box)
        self.rem_dev_combo = QComboBox()
        self.loc_dev_combo = QComboBox()
        ref_btn = QPushButton("🔄 刷新设备")
        ref_btn.clicked.connect(self._refresh_devices)
        dform.addRow("对方声音来源", self.rem_dev_combo)
        loc_r = QHBoxLayout()
        loc_r.setContentsMargins(0, 0, 0, 0)
        loc_r.addWidget(self.loc_dev_combo, stretch=1)
        loc_r.addWidget(ref_btn)
        loc_w = QWidget()
        loc_w.setLayout(loc_r)
        dform.addRow("我的麦克风", loc_w)

        tip = QLabel("💡 推荐保持默认「WASAPI Loopback」即可直接抓取会议软件里对方声音；开会时佩戴耳机可获得最佳双向同传体验。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #64748B; font-size: 11.5px;")
        dform.addRow("", tip)
        lay.addWidget(dev_box)
        lay.addStretch(1)
        return page

    # --- Page 3: TTS, Voice Cloning & Virtual Cable ---

    def _build_page_tts(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(10)

        tts_box = QGroupBox("我方外语语音播报 (TTS) 与通话防回声模式")
        form = QFormLayout(tts_box)
        self.tts_chk = QCheckBox("开启实时外语语音播报（我说中文 → 实时播报英文）")
        form.addRow("", self.tts_chk)

        self.duplex_combo = QComboBox()
        for d in DuplexMode:
            self.duplex_combo.addItem(d.display_name, d.value)
        form.addRow("防回声模式", self.duplex_combo)

        self.out_dev_combo = QComboBox()
        form.addRow("语音输出设备", self.out_dev_combo)

        vc_btn = QPushButton("🧬 可选：打开声音复刻工作台（Gemini / 阿里云千问 / ElevenLabs）")
        vc_btn.clicked.connect(self._open_voice_clone)
        form.addRow("个人音色克隆", vc_btn)
        lay.addWidget(tts_box)

        vcab_box = QGroupBox("🔌 想让会议对面直接听到你的英文语音？（可选）")
        vlay = QVBoxLayout(vcab_box)
        self.vcab_lbl = QLabel("")
        self.vcab_lbl.setWordWrap(True)
        vlay.addWidget(self.vcab_lbl)
        vb_row = QHBoxLayout()
        self.vcab_use_btn = QPushButton("⚡ 一键设为虚拟声卡输出")
        self.vcab_use_btn.clicked.connect(self._use_virtual_cable)
        vb_dl_btn = QPushButton("📥 下载免费 VB-Cable")
        vb_dl_btn.clicked.connect(lambda: webbrowser.open("https://vb-audio.com/Cable/"))
        vb_row.addWidget(self.vcab_use_btn)
        vb_row.addWidget(vb_dl_btn)
        vb_row.addStretch(1)
        vlay.addLayout(vb_row)
        lay.addWidget(vcab_box)
        lay.addStretch(1)
        return page

    # --- Page 4: Finish ---

    def _build_page_finish(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        self.summary_lbl = QLabel("")
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.summary_lbl.setStyleSheet(
            "background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 8px; padding: 12px; font-size: 13px;"
        )
        lay.addWidget(self.summary_lbl)

        self.dont_show_chk = QCheckBox("下次启动不再自动弹出新手引导（随时可在「设置 → 新手引导」或右下角托盘菜单重新打开）")
        self.dont_show_chk.setChecked(True)
        lay.addWidget(self.dont_show_chk)
        lay.addStretch(1)
        return page

    # MARK: - State & Navigation

    def _go_to_step(self, idx: int) -> None:
        idx = max(0, min(self.TOTAL_STEPS - 1, idx))
        if idx == self.TOTAL_STEPS - 1:
            self._apply_to_config()
            self._update_summary()

        self.stack.setCurrentIndex(idx)
        self.progress.setValue(idx + 1)
        self.step_badge_lbl.setText(f"步骤 {idx + 1} / {self.TOTAL_STEPS}")
        titles = [
            "欢迎使用 LiveSub 实时同传",
            "第 1 步 · 选择同传引擎与模型",
            "第 2 步 · 设置双向语言与音频输入",
            "第 3 步 · 语音输出 (TTS) 与声音复刻",
            "第 4 步 · 一切就绪！",
        ]
        self.step_title_lbl.setText(titles[idx])
        self.prev_btn.setVisible(idx > 0)
        is_last = idx == self.TOTAL_STEPS - 1
        self.next_btn.setText("完成并打开悬浮窗" if is_last else ("开始配置 →" if idx == 0 else "下一步 →"))
        self.start_now_btn.setVisible(is_last)

    def _on_next_clicked(self) -> None:
        idx = self.stack.currentIndex()
        if idx < self.TOTAL_STEPS - 1:
            self._apply_to_config()
            self._go_to_step(idx + 1)
            return
        self._apply_to_config()
        if self.dont_show_chk.isChecked():
            self.coordinator.config.onboarding_completed = True
        self.coordinator.save_config(restart_if_needed=False)
        self.accept()

    def _finish_and_start(self) -> None:
        self._apply_to_config()
        if self.dont_show_chk.isChecked():
            self.coordinator.config.onboarding_completed = True
        self.coordinator.save_config(restart_if_needed=False)
        missing = self.coordinator.missing_credentials_message
        if missing:
            QMessageBox.warning(self, "尚未填写 API 密钥", f"{missing}\n\n请先返回第 1 步填写密钥，或稍后在「⚙ 设置」中配置。")
            self._go_to_step(1)
            return
        self.accept()
        if not self.coordinator.is_session_running:
            self.coordinator.start_session()

    def _exit_wizard(self) -> None:
        self.coordinator.config.onboarding_completed = True
        self.coordinator.save_config(restart_if_needed=False)
        self.reject()

    def closeEvent(self, event) -> None:
        self.coordinator.config.onboarding_completed = True
        self.coordinator.save_config(restart_if_needed=False)
        super().closeEvent(event)

    def _load_current_config(self) -> None:
        cfg = self.coordinator.config
        self._syncing = True
        try:
            pidx = self.provider_combo.findData(cfg.provider)
            self.provider_combo.setCurrentIndex(max(0, pidx))
            self._populate_engine_fields()

            self.rem_lang_combo.setCurrentIndex(max(0, self.rem_lang_combo.findData(cfg.remote_target_language)))
            self.loc_lang_combo.setCurrentIndex(max(0, self.loc_lang_combo.findData(cfg.local_target_language)))
            self.tts_chk.setChecked(cfg.local_tts_enabled)
            self.duplex_combo.setCurrentIndex(max(0, self.duplex_combo.findData(cfg.local_tts_duplex_mode)))
            self._populate_device_combos()
            self._refresh_devices()
        finally:
            self._syncing = False

    def _current_provider(self) -> str:
        return str(self.provider_combo.currentData() or ProviderID.GEMINI.value)

    def _on_provider_changed(self, _idx: int) -> None:
        if self._syncing:
            return
        self._populate_engine_fields()
        self.test_lbl.setText("")

    def _populate_engine_fields(self) -> None:
        cfg = self.coordinator.config
        pid = self._current_provider()
        meta = ProviderRegistry.get(pid).metadata
        self.engine_desc_lbl.setText(meta.description)

        if pid == ProviderID.GEMINI.value:
            self.key1_lbl.setText("Gemini API Key")
            self.key1_edit.setPlaceholderText("AIzaSy...")
            self.key1_edit.setText(cfg.gemini_api_key)
            self.key2_lbl.setVisible(False)
            self.key2_edit.setVisible(False)
            current_model = cfg.gemini_model
        elif pid == ProviderID.QWEN.value:
            self.key1_lbl.setText("DashScope API Key")
            self.key1_edit.setPlaceholderText("sk-...")
            self.key1_edit.setText(cfg.qwen_api_key)
            self.key2_lbl.setVisible(False)
            self.key2_edit.setVisible(False)
            current_model = cfg.qwen_model
        elif pid == ProviderID.OPENAI.value:
            self.key1_lbl.setText("OpenAI API Key")
            self.key1_edit.setPlaceholderText("sk-...")
            self.key1_edit.setText(cfg.openai_api_key)
            self.key2_lbl.setText("WSS 地址（可选中转）")
            self.key2_lbl.setVisible(True)
            self.key2_edit.setVisible(True)
            self.key2_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self.key2_edit.setText(cfg.openai_ws_url)
            current_model = cfg.openai_model
        elif pid == ProviderID.DOUBAO.value:
            self.key1_lbl.setText("Access Key (Token)")
            self.key1_edit.setPlaceholderText("火山引擎 Access Key")
            self.key1_edit.setText(cfg.doubao_access_key)
            self.key2_lbl.setText("App Key (App ID)")
            self.key2_lbl.setVisible(True)
            self.key2_edit.setVisible(True)
            self.key2_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self.key2_edit.setText(cfg.doubao_app_key)
            current_model = cfg.doubao_resource_id
        else:
            self.key1_lbl.setText("API Key")
            self.key1_edit.setPlaceholderText("Bearer API Key")
            self.key1_edit.setText(cfg.custom_api_key)
            self.key2_lbl.setText("WSS 地址")
            self.key2_lbl.setVisible(True)
            self.key2_edit.setVisible(True)
            self.key2_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self.key2_edit.setText(cfg.custom_ws_url)
            current_model = cfg.custom_model

        self._set_model_options(build_preset_options(pid), current_model)
        rec = get_default_recommended_model(pid)
        self.model_rec_lbl.setText(f"💡 推荐模型：{rec.model_id}（{rec.note}）" if rec else "")

    def _set_model_options(self, options: List[ModelOption], selected_id: str) -> None:
        clean = extract_clean_model_id(selected_id)
        self.model_combo.blockSignals(True)
        try:
            self.model_combo.clear()
            for opt in options:
                self.model_combo.addItem(opt.label, opt.model_id)
            if clean:
                idx = self.model_combo.findData(clean)
                if idx >= 0:
                    self.model_combo.setCurrentIndex(idx)
                else:
                    self.model_combo.setCurrentText(clean)
        finally:
            self.model_combo.blockSignals(False)

    def _read_selected_model(self) -> str:
        text = self.model_combo.currentText().strip()
        idx = self.model_combo.currentIndex()
        if idx >= 0 and self.model_combo.itemText(idx).strip() == text:
            data = self.model_combo.itemData(idx)
            if isinstance(data, str) and data.strip():
                return data.strip()
        return extract_clean_model_id(text)

    def _apply_to_config(self) -> None:
        cfg = self.coordinator.config
        pid = self._current_provider()
        cfg.provider = pid
        k1 = self.key1_edit.text().strip()
        k2 = self.key2_edit.text().strip()
        model = self._read_selected_model()

        if pid == ProviderID.GEMINI.value:
            cfg.gemini_api_key = k1
            if model:
                cfg.gemini_model = model
        elif pid == ProviderID.QWEN.value:
            cfg.qwen_api_key = k1
            if model:
                cfg.qwen_model = model
        elif pid == ProviderID.OPENAI.value:
            cfg.openai_api_key = k1
            if k2:
                cfg.openai_ws_url = k2
            if model:
                cfg.openai_model = model
        elif pid == ProviderID.DOUBAO.value:
            cfg.doubao_access_key = k1
            cfg.doubao_app_key = k2
            if model:
                cfg.doubao_resource_id = model
        else:
            cfg.custom_api_key = k1
            cfg.custom_ws_url = k2
            cfg.custom_model = model

        cfg.remote_target_language = str(self.rem_lang_combo.currentData() or "zh-Hans")
        cfg.local_target_language = str(self.loc_lang_combo.currentData() or "en")
        cfg.remote_device_id = str(self.rem_dev_combo.currentData() or "")
        cfg.local_input_device_id = str(self.loc_dev_combo.currentData() or "")
        cfg.local_tts_enabled = self.tts_chk.isChecked()
        cfg.local_tts_duplex_mode = str(self.duplex_combo.currentData() or DuplexMode.SMART_TURN_TAKING.value)
        cfg.local_tts_output_device_id = str(self.out_dev_combo.currentData() or "")

    def _refresh_devices(self) -> None:
        self.coordinator.refresh_hardware_catalogs_async(on_done=lambda: self._devices_signal.emit())

    def _populate_device_combos(self) -> None:
        cfg = self.coordinator.config

        self.rem_dev_combo.clear()
        self.rem_dev_combo.addItem("🔊 默认系统声音回采（WASAPI Loopback，免虚拟声卡）", "")
        for d in self.coordinator.loopback_devices:
            self.rem_dev_combo.addItem(f"🔊 {d.name}{' · 默认' if d.is_default else ''}", d.id)
        self.rem_dev_combo.setCurrentIndex(max(0, self.rem_dev_combo.findData(cfg.remote_device_id)))

        self.loc_dev_combo.clear()
        self.loc_dev_combo.addItem("🎙️ 跟随系统默认麦克风", "")
        for d in self.coordinator.input_devices:
            self.loc_dev_combo.addItem(f"🎙️ {d.name}{' · 默认' if d.is_default else ''}", d.id)
        self.loc_dev_combo.setCurrentIndex(max(0, self.loc_dev_combo.findData(cfg.local_input_device_id)))

        self.out_dev_combo.clear()
        self.out_dev_combo.addItem("🔈 跟随系统默认输出", "")
        for d in self.coordinator.output_devices:
            prefix = "🔌 " if d.is_virtual else ("★ " if d.is_default else "")
            self.out_dev_combo.addItem(f"{prefix}{d.name}", d.id)
        self.out_dev_combo.setCurrentIndex(max(0, self.out_dev_combo.findData(cfg.local_tts_output_device_id)))

        virtuals = self.coordinator.virtual_cable_outputs
        if virtuals:
            self.vcab_lbl.setStyleSheet("color: #15803D; font-weight: 600;")
            self.vcab_lbl.setText(f"✅ 已检测到虚拟声卡：{virtuals[0].name}，可一键设为会议英文输出。")
            self.vcab_use_btn.setEnabled(True)
        else:
            self.vcab_lbl.setStyleSheet("color: #64748B;")
            self.vcab_lbl.setText("未检测到 VB-Cable 虚拟声卡。若只需看双语字幕或本机播放可跳过此项；如需把英文送给会议对面，可下载免费 VB-Cable。")
            self.vcab_use_btn.setEnabled(False)

    def _use_virtual_cable(self) -> None:
        virtuals = self.coordinator.virtual_cable_outputs
        if not virtuals:
            return
        idx = self.out_dev_combo.findData(virtuals[0].id)
        if idx >= 0:
            self.out_dev_combo.setCurrentIndex(idx)
        self.tts_chk.setChecked(True)
        QMessageBox.information(
            self,
            "已选择虚拟声卡",
            f"已将输出设备设为「{virtuals[0].name}」。\n在 Zoom / Teams / 腾讯会议中将麦克风选为对应的 CABLE Output 即可！",
        )

    def _open_voice_clone(self) -> None:
        self._apply_to_config()
        self.coordinator.save_config(restart_if_needed=False)
        dlg = VoiceCloneDialog(self.coordinator, parent=self)
        dlg.exec()

    def _fetch_models(self) -> None:
        self._apply_to_config()
        pid = self._current_provider()
        self.fetch_models_btn.setEnabled(False)
        self.fetch_models_btn.setText("读取中…")
        self.coordinator.fetch_models_for_provider(
            pid,
            lambda ok, msg, opts: self._models_signal.emit(pid, ok, msg, opts),
        )

    def _on_models_fetched(self, pid: str, ok: bool, msg: str, opts: object) -> None:
        self.fetch_models_btn.setEnabled(True)
        self.fetch_models_btn.setText("🔄 读取模型列表")
        if pid == self._current_provider() and isinstance(opts, list) and opts:
            self._set_model_options(opts, self._read_selected_model())
        self.model_rec_lbl.setStyleSheet(f"color: {'#15803D' if ok else '#B45309'}; font-size: 11.5px;")
        self.model_rec_lbl.setText(("✅ " if ok else "⚠️ ") + msg)

    def _test_connection(self) -> None:
        self._apply_to_config()
        self.coordinator.save_config(restart_if_needed=False)
        self.test_btn.setEnabled(False)
        self.test_lbl.setStyleSheet("color: #64748B;")
        self.test_lbl.setText("正在握手测试…")
        self.coordinator.test_active_provider_connection(lambda ok, msg: self._test_signal.emit(ok, msg))

    def _on_test_result(self, ok: bool, msg: str) -> None:
        self.test_btn.setEnabled(True)
        self.test_lbl.setStyleSheet("color: #16A34A; font-weight: 600;" if ok else "color: #DC2626;")
        self.test_lbl.setText(("✅ " if ok else "❌ ") + msg)

    def _update_summary(self) -> None:
        cfg = self.coordinator.config
        rem_l = get_language(cfg.remote_target_language).display_name
        loc_l = get_language(cfg.local_target_language).display_name
        key_ok = "✅ 已配置" if cfg.has_credentials_for() else "⚠️ 尚未配置（稍后请在设置中补填）"
        self.summary_lbl.setText(
            f"<h4>🎉 配置汇总</h4>"
            f"<ul style='line-height:1.8;'>"
            f"<li><b>同传引擎</b>：{self.coordinator.active_provider_label}（密钥状态：{key_ok}）</li>"
            f"<li><b>翻译方向</b>：对方 → {rem_l} ｜ 我 → {loc_l}</li>"
            f"<li><b>外语语音播报 (TTS)</b>：{'已开启' if cfg.local_tts_enabled else '已关闭'}</li>"
            f"</ul>"
            f"<p style='color:#64748B; font-size:12px;'>"
            f"点击下方「完成并立即开始同传」即可立刻进入实时同传状态；悬浮窗可任意拖拽与 8 向自由缩放。</p>"
        )
