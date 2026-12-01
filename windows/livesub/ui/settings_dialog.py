"""Multi-tab Settings window with pluggable provider selector, live model fetching & recommendations,
WASAPI audio devices, virtual audio cable setup helper, multi-provider Voice Cloning Studio button,
live subtitle preview, Save & Apply confirmation popup, and Onboarding Wizard relaunch button.
"""

from __future__ import annotations

import json
import webbrowser
from typing import Callable, Dict, List, Optional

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
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from livesub.core.coordinator import MeetingTranslatorCoordinator
from livesub.core.models import (
    SUPPORTED_LANGUAGES,
    DuplexMode,
    LocalTTSEngineMode,
    ProviderID,
    SubtitleDisplayMode,
    VoiceCloneProviderID,
    extract_clean_model_id,
    get_default_recommended_model,
    get_language,
)
from livesub.providers import ModelOption, ProviderRegistry, build_preset_options
from livesub.ui.voice_clone_dialog import VoiceCloneDialog


class SettingsDialog(QDialog):
    _test_result_signal = Signal(bool, str)
    _models_fetched_signal = Signal(str, bool, str, object)
    _loopback_result_signal = Signal(bool, float, str)
    _devices_refreshed_signal = Signal()

    def __init__(
        self,
        coordinator: MeetingTranslatorCoordinator,
        on_open_onboarding: Optional[Callable[[], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.coordinator = coordinator
        self._on_open_onboarding = on_open_onboarding
        self._syncing = False
        self._voice_clone_dialog: Optional[VoiceCloneDialog] = None
        self._model_combos: Dict[str, QComboBox] = {}
        self._model_fetch_btns: Dict[str, QPushButton] = {}
        self._model_status_lbls: Dict[str, QLabel] = {}

        self.setWindowTitle("LiveSub Windows 设置")
        self.resize(760, 710)
        self.setMinimumSize(650, 560)

        self._test_result_signal.connect(self._on_test_result)
        self._models_fetched_signal.connect(self._on_models_fetched)
        self._loopback_result_signal.connect(self._on_loopback_test_result)
        self._devices_refreshed_signal.connect(self._on_devices_refreshed)

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)

        self.tabs.addTab(self._wrap_scroll(self._build_provider_tab()), "模型与 API")
        self.tabs.addTab(self._wrap_scroll(self._build_audio_tab()), "音频捕获 (WASAPI)")
        self.tabs.addTab(self._wrap_scroll(self._build_tts_tab()), "TTS 与我的音色")
        self.tabs.addTab(self._wrap_scroll(self._build_appearance_tab()), "字幕外观")
        self.tabs.addTab(self._wrap_scroll(self._build_extensibility_tab()), "多模型说明")

        bottom = QHBoxLayout()
        if self._on_open_onboarding is not None:
            wizard_btn = QPushButton("🧭 新手引导")
            wizard_btn.setToolTip("随时重新打开分步新手引导，快速配置同传引擎、麦克风与会议语音输出")
            wizard_btn.clicked.connect(self._launch_onboarding)
            bottom.addWidget(wizard_btn)
        bottom.addStretch(1)
        save_btn = QPushButton("保存并应用")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._save_all_fields)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(save_btn)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self.load_from_coordinator()

    @staticmethod
    def _wrap_scroll(inner: QWidget) -> QScrollArea:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QScrollArea.Shape.NoFrame)
        sc.setWidget(inner)
        return sc

    # MARK: - Tab 1: Pluggable Provider, Model List & Recommendations

    def _build_provider_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(12)

        # Provider selector card
        sel_box = QGroupBox("选择实时同传引擎（支持随时切换，各平台密钥独立保存）")
        sel_form = QFormLayout(sel_box)

        self.provider_combo = QComboBox()
        for meta in ProviderRegistry.all_metadata():
            tag = " · 国内直连" if meta.china_direct_friendly and meta.provider_id != ProviderID.CUSTOM_REALTIME else ""
            clone = " · 自带实时克隆" if meta.supports_native_voice_clone and meta.provider_id != ProviderID.CUSTOM_REALTIME else ""
            self.provider_combo.addItem(f"{meta.display_name}{tag}{clone}", meta.provider_id.value)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_index_changed)
        sel_form.addRow("当前引擎", self.provider_combo)

        self.provider_desc_label = QLabel("")
        self.provider_desc_label.setWordWrap(True)
        self.provider_desc_label.setStyleSheet("color: #64748B; font-size: 12px;")
        sel_form.addRow("引擎说明", self.provider_desc_label)
        layout.addWidget(sel_box)

        # Per-provider stacked settings forms
        self.provider_stack = QStackedWidget()
        self.provider_stack.addWidget(self._build_gemini_form())       # 0
        self.provider_stack.addWidget(self._build_qwen_form())         # 1
        self.provider_stack.addWidget(self._build_openai_form())       # 2
        self.provider_stack.addWidget(self._build_doubao_form())       # 3
        self.provider_stack.addWidget(self._build_custom_rt_form())    # 4
        layout.addWidget(self.provider_stack)

        # Connection test bar
        test_row = QHBoxLayout()
        self.test_conn_btn = QPushButton("⚡ 测试当前模型连接")
        self.test_conn_btn.clicked.connect(self._run_connection_test)
        self.test_conn_status = QLabel("")
        self.test_conn_status.setWordWrap(True)
        test_row.addWidget(self.test_conn_btn)
        test_row.addWidget(self.test_conn_status, stretch=1)
        layout.addLayout(test_row)

        # Languages & Glossary
        lang_box = QGroupBox("双向目标语言与术语表")
        lang_form = QFormLayout(lang_box)
        self.remote_lang_combo = QComboBox()
        self.local_lang_combo = QComboBox()
        for lang in SUPPORTED_LANGUAGES:
            self.remote_lang_combo.addItem(f"{lang.display_name} ({lang.code})", lang.code)
            self.local_lang_combo.addItem(f"{lang.display_name} ({lang.code})", lang.code)
        lang_form.addRow("对方说的语言 → 翻译为", self.remote_lang_combo)
        lang_form.addRow("我说的语言 → 翻译为", self.local_lang_combo)

        self.echo_target_chk = QCheckBox("对方已说目标语言时回显译文 (echoTargetLanguage，建议关闭)")
        lang_form.addRow("", self.echo_target_chk)

        self.glossary_edit = QTextEdit()
        self.glossary_edit.setPlaceholderText(
            "可选：填写会议背景或专有名词保留规则，例如：保留 Kubernetes、Lynk & Co、SDK 等不翻译，译文简洁口语化。"
        )
        self.glossary_edit.setMaximumHeight(78)
        lang_form.addRow("术语与上下文", self.glossary_edit)
        layout.addWidget(lang_box)
        layout.addStretch(1)
        return page

    def _build_model_picker_block(self, provider_id: str, form: QFormLayout, row_label: str = "模型名称") -> QComboBox:
        """Creates an editable model dropdown pre-populated with recommended presets,
        a live '🔄 读取模型列表' fetch button, and a curated recommendation tip bar.
        """
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._populate_model_combo(combo, build_preset_options(provider_id))

        fetch_btn = QPushButton("🔄 读取模型列表")
        fetch_btn.setToolTip("调用当前服务商 API 获取可用模型列表，并将推荐模型置顶")
        fetch_btn.clicked.connect(lambda: self._fetch_models(provider_id))

        use_rec_btn = QPushButton("★ 选用推荐")
        use_rec_btn.setToolTip("一键切换到该服务商下推荐的最佳同传模型")
        use_rec_btn.clicked.connect(lambda: self._select_recommended_model(provider_id))

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(combo, stretch=1)
        row.addWidget(fetch_btn)
        row.addWidget(use_rec_btn)
        wrap = QWidget()
        wrap.setLayout(row)
        form.addRow(row_label, wrap)

        rec = get_default_recommended_model(provider_id)
        rec_text = (
            f"💡 推荐模型：{rec.model_id}（{rec.note}）"
            if rec is not None
            else "可从下拉框选择或直接输入模型 ID。"
        )
        status_lbl = QLabel(rec_text)
        status_lbl.setWordWrap(True)
        status_lbl.setStyleSheet("color: #0369A1; font-size: 11.5px;")
        form.addRow("", status_lbl)

        self._model_combos[provider_id] = combo
        self._model_fetch_btns[provider_id] = fetch_btn
        self._model_status_lbls[provider_id] = status_lbl
        return combo

    @staticmethod
    def _populate_model_combo(combo: QComboBox, options: List[ModelOption], keep_current: Optional[str] = None) -> None:
        current = extract_clean_model_id(keep_current if keep_current is not None else combo.currentText())
        combo.blockSignals(True)
        try:
            combo.clear()
            for opt in options:
                combo.addItem(opt.label, opt.model_id)
            if current:
                idx = combo.findData(current)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                else:
                    combo.setCurrentText(current)
        finally:
            combo.blockSignals(False)

    @staticmethod
    def _read_model_combo(combo: QComboBox, fallback: str) -> str:
        text = combo.currentText().strip()
        idx = combo.currentIndex()
        if idx >= 0 and combo.itemText(idx).strip() == text:
            data = combo.itemData(idx)
            if isinstance(data, str) and data.strip():
                return data.strip()
        cleaned = extract_clean_model_id(text)
        return cleaned or fallback

    def _build_gemini_form(self) -> QWidget:
        box = QGroupBox("Google Gemini Live Translate 配置")
        form = QFormLayout(box)
        self.gemini_key_edit, key_wrap = self._secret_edit_row("填入 Gemini API Key (AIzaSy...)")
        form.addRow("Gemini API Key", key_wrap)
        self.gemini_model_combo = self._build_model_picker_block(ProviderID.GEMINI.value, form, "模型名称")
        return box

    def _build_qwen_form(self) -> QWidget:
        box = QGroupBox("阿里云百炼 · 通义千问 LiveTranslate 配置（国内直连 + 免费实时音色克隆）")
        form = QFormLayout(box)
        self.qwen_key_edit, key_wrap = self._secret_edit_row("填入 DashScope API Key (sk-...)")
        form.addRow("DashScope API Key", key_wrap)
        self.qwen_model_combo = self._build_model_picker_block(ProviderID.QWEN.value, form, "模型名称")

        self.qwen_region_combo = QComboBox()
        self.qwen_region_combo.addItem("中国大陆（北京直连）", "cn-beijing")
        self.qwen_region_combo.addItem("新加坡（国际节点）", "ap-southeast-1")
        self.qwen_workspace_edit = QLineEdit()
        self.qwen_workspace_edit.setPlaceholderText("可选：若使用百炼工作空间专属域名请填 WorkspaceId，留空走通用域名")
        self.qwen_custom_url_edit = QLineEdit()
        self.qwen_custom_url_edit.setPlaceholderText("可选：覆盖完整 WSS 地址")
        self.qwen_clone_combo = QComboBox()
        self.qwen_clone_combo.addItem("实时克隆本人声音（单人会议推荐：once）", "once")
        self.qwen_clone_combo.addItem("每句动态克隆（多人会议推荐：always）", "always")
        self.qwen_clone_combo.addItem("关闭克隆，使用固定官方音色（never）", "never")
        self.qwen_voice_edit = QLineEdit()
        self.qwen_voice_edit.setPlaceholderText("Cherry")
        form.addRow("接入地域", self.qwen_region_combo)
        form.addRow("Workspace ID（可选）", self.qwen_workspace_edit)
        form.addRow("自定义 WSS（可选）", self.qwen_custom_url_edit)
        form.addRow("实时声音复刻", self.qwen_clone_combo)
        form.addRow("备用音色名", self.qwen_voice_edit)
        return box

    def _build_openai_form(self) -> QWidget:
        box = QGroupBox("OpenAI Realtime API 配置")
        form = QFormLayout(box)
        self.openai_key_edit, key_wrap = self._secret_edit_row("填入 OpenAI API Key (sk-...)")
        form.addRow("OpenAI API Key", key_wrap)
        self.openai_model_combo = self._build_model_picker_block(ProviderID.OPENAI.value, form, "模型名称")
        self.openai_url_edit = QLineEdit()
        self.openai_url_edit.setPlaceholderText("wss://api.openai.com/v1/realtime")
        self.openai_voice_edit = QLineEdit()
        self.openai_voice_edit.setPlaceholderText("alloy / ash / coral / verse")
        form.addRow("WebSocket 地址", self.openai_url_edit)
        form.addRow("内置音色", self.openai_voice_edit)
        return box

    def _build_doubao_form(self) -> QWidget:
        box = QGroupBox("火山引擎 · 豆包同声传译 2.0（Seed LiveInterpret 2.0）配置")
        form = QFormLayout(box)
        self.doubao_app_edit = QLineEdit()
        self.doubao_app_edit.setPlaceholderText("火山引擎控制台 App ID / App Key")
        self.doubao_access_edit, access_wrap = self._secret_edit_row("火山引擎 Access Token / Access Key")
        form.addRow("App Key (App ID)", self.doubao_app_edit)
        form.addRow("Access Key", access_wrap)
        self.doubao_res_combo = self._build_model_picker_block(ProviderID.DOUBAO.value, form, "Resource ID / 模型")
        self.doubao_url_edit = QLineEdit()
        self.doubao_url_edit.setPlaceholderText("wss://openspeech.bytedance.com/api/v4/ast/v2/translate")
        self.doubao_mode_combo = QComboBox()
        self.doubao_mode_combo.addItem("同声传译语音 + 双语字幕 (s2s)", "s2s")
        self.doubao_mode_combo.addItem("仅双语字幕 (s2t)", "s2t")
        form.addRow("WebSocket 地址", self.doubao_url_edit)
        form.addRow("工作模式", self.doubao_mode_combo)
        return box

    def _build_custom_rt_form(self) -> QWidget:
        box = QGroupBox("自定义 OpenAI-Realtime 兼容接口（ElevenLabs Realtime / 中转网关 / 新模型）")
        form = QFormLayout(box)
        self.custom_ws_edit = QLineEdit()
        self.custom_ws_edit.setPlaceholderText("wss://your-provider.example.com/v1/realtime")
        self.custom_key_edit, key_wrap = self._secret_edit_row("Bearer API Key")
        form.addRow("WSS 地址", self.custom_ws_edit)
        form.addRow("API Key", key_wrap)
        self.custom_model_combo = self._build_model_picker_block(ProviderID.CUSTOM_REALTIME.value, form, "模型名")
        self.custom_voice_edit = QLineEdit()
        self.custom_voice_edit.setPlaceholderText("音色 ID（可选）")
        self.custom_headers_edit = QLineEdit()
        self.custom_headers_edit.setPlaceholderText('可选额外请求头 JSON，如 {"xi-api-key":"..."}')
        form.addRow("音色 ID", self.custom_voice_edit)
        form.addRow("额外 Headers JSON", self.custom_headers_edit)
        return box

    # MARK: - Tab 2: Windows WASAPI Audio Capture

    def _build_audio_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(12)

        dev_box = QGroupBox("Windows WASAPI 双轨音频捕获（免装虚拟声卡直接抓系统/会议声音）")
        form = QFormLayout(dev_box)

        self.remote_enabled_chk = QCheckBox("开启「对方声音」捕获（Zoom / Teams / 腾讯会议 / 浏览器）")
        form.addRow("", self.remote_enabled_chk)

        rem_row = QHBoxLayout()
        self.remote_dev_combo = QComboBox()
        refresh_btn1 = QPushButton("刷新")
        refresh_btn1.clicked.connect(self._refresh_devices)
        rem_row.addWidget(self.remote_dev_combo, stretch=1)
        rem_row.addWidget(refresh_btn1)
        form.addRow("对方输入信号", rem_row)

        self.local_enabled_chk = QCheckBox("开启「我的麦克风」捕获（双向字幕与实时外语 TTS）")
        form.addRow("", self.local_enabled_chk)

        loc_row = QHBoxLayout()
        self.local_dev_combo = QComboBox()
        refresh_btn2 = QPushButton("刷新")
        refresh_btn2.clicked.connect(self._refresh_devices)
        loc_row.addWidget(self.local_dev_combo, stretch=1)
        loc_row.addWidget(refresh_btn2)
        form.addRow("我的麦克风", loc_row)
        layout.addWidget(dev_box)

        gate_box = QGroupBox("智能静音门限 & 对方译文语音播报")
        gform = QFormLayout(gate_box)
        self.silence_gate_chk = QCheckBox("启用静音门限（200ms 前置缓冲防吞首字，省流量降噪）")
        gform.addRow("", self.silence_gate_chk)

        db_row = QHBoxLayout()
        self.silence_db_slider = QSlider(Qt.Orientation.Horizontal)
        self.silence_db_slider.setRange(-62, -30)
        self.silence_db_val = QLabel("-48 dB")
        self.silence_db_slider.valueChanged.connect(lambda v: self.silence_db_val.setText(f"{v} dB"))
        db_row.addWidget(self.silence_db_slider)
        db_row.addWidget(self.silence_db_val)
        gform.addRow("触发门限", db_row)

        self.play_remote_chk = QCheckBox("同步播报对方译文语音（默认关闭，仅显示字幕）")
        gform.addRow("", self.play_remote_chk)

        rvol_row = QHBoxLayout()
        self.remote_vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.remote_vol_slider.setRange(10, 100)
        self.remote_vol_val = QLabel("65%")
        self.remote_vol_slider.valueChanged.connect(lambda v: self.remote_vol_val.setText(f"{v}%"))
        rvol_row.addWidget(self.remote_vol_slider)
        rvol_row.addWidget(self.remote_vol_val)
        gform.addRow("对方播报音量", rvol_row)
        layout.addWidget(gate_box)
        layout.addStretch(1)
        return page

    # MARK: - Tab 3: Local TTS, Virtual Cable Helper & Multi-Provider Voice Cloning Button

    def _build_tts_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(12)

        tts_box = QGroupBox("我方实时外语语音输出 (TTS)")
        form = QFormLayout(tts_box)

        self.local_tts_chk = QCheckBox("开启我方实时译文语音输出")
        form.addRow("", self.local_tts_chk)

        self.tts_engine_combo = QComboBox()
        for m in LocalTTSEngineMode:
            self.tts_engine_combo.addItem(m.display_name, m.value)
        form.addRow("TTS 语音引擎", self.tts_engine_combo)

        out_row = QHBoxLayout()
        self.tts_out_combo = QComboBox()
        refresh_out = QPushButton("刷新")
        refresh_out.clicked.connect(self._refresh_devices)
        out_row.addWidget(self.tts_out_combo, stretch=1)
        out_row.addWidget(refresh_out)
        form.addRow("输出设备（可接 VB-Cable）", out_row)

        self.duplex_combo = QComboBox()
        for d in DuplexMode:
            self.duplex_combo.addItem(d.display_name, d.value)
        form.addRow("通话与防循环模式", self.duplex_combo)

        vol_row = QHBoxLayout()
        self.tts_vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.tts_vol_slider.setRange(10, 100)
        self.tts_vol_val = QLabel("90%")
        self.tts_vol_slider.valueChanged.connect(lambda v: self.tts_vol_val.setText(f"{v}%"))
        vol_row.addWidget(self.tts_vol_slider)
        vol_row.addWidget(self.tts_vol_val)
        form.addRow("输出音量", vol_row)

        test_row = QHBoxLayout()
        self.tts_test_btn = QPushButton("▶ 试听英文语音输出")
        self.tts_test_btn.clicked.connect(self._run_tts_test)
        self.tts_test_lbl = QLabel("")
        self.tts_test_lbl.setWordWrap(True)
        test_row.addWidget(self.tts_test_btn)
        test_row.addWidget(self.tts_test_lbl, stretch=1)
        form.addRow("", test_row)
        layout.addWidget(tts_box)

        # Multi-provider Voice Cloning Card with dedicated provider-choice button!
        mv_box = QGroupBox("我的复刻音色（支持 Gemini / 阿里云千问 / ElevenLabs / 自定义）")
        mv_lay = QVBoxLayout(mv_box)
        mv_lay.setSpacing(8)

        self.vc_summary_lbl = QLabel("")
        self.vc_summary_lbl.setWordWrap(True)
        self.vc_summary_lbl.setStyleSheet("font-size: 12.5px;")
        mv_lay.addWidget(self.vc_summary_lbl)

        vc_btn_row = QHBoxLayout()
        self.open_vc_btn = QPushButton("🧬 声音复刻（选择克隆服务商：Gemini / 阿里云千问 / ElevenLabs…）")
        self.open_vc_btn.setStyleSheet(
            "QPushButton { background-color: #2563EB; color: white; font-weight: 600; padding: 7px 14px; border-radius: 6px; }"
            "QPushButton:hover { background-color: #1D4ED8; }"
        )
        self.open_vc_btn.clicked.connect(self._open_voice_clone_studio)
        vc_btn_row.addWidget(self.open_vc_btn)
        vc_btn_row.addStretch(1)
        mv_lay.addLayout(vc_btn_row)

        mv_tip = QLabel(
            "💡 提示：如使用「阿里云百炼千问声音复刻」，国内直连且只需 1 段 10–25 秒清晰人声（无需念授权声明），"
            "可彻底规避 Gemini 授权核验 400 报错；若同传引擎已选千问 Qwen3.8，也可直接使用其会话内免费实时克隆。"
        )
        mv_tip.setWordWrap(True)
        mv_tip.setStyleSheet("color: #64748B; font-size: 11.5px;")
        mv_lay.addWidget(mv_tip)
        layout.addWidget(mv_box)

        # Virtual Audio Cable helper card (Windows equivalent of macOS BlackHole 2ch)
        vcab_box = QGroupBox("🔌 将我方外语语音直接送入 Zoom / Teams / 腾讯会议（虚拟声卡助手）")
        vcab_lay = QVBoxLayout(vcab_box)
        vcab_lay.setSpacing(6)
        self.vcab_status_lbl = QLabel("")
        self.vcab_status_lbl.setWordWrap(True)
        vcab_lay.addWidget(self.vcab_status_lbl)

        vcab_btns = QHBoxLayout()
        self.vcab_auto_btn = QPushButton("⚡ 一键开启虚拟麦入麦")
        self.vcab_auto_btn.clicked.connect(self._select_detected_virtual_cable)
        self.vcab_test_btn = QPushButton("🧪 回环电平自检")
        self.vcab_test_btn.setToolTip("向 CABLE Input 发 440Hz 测试音并同步检测 CABLE Output 电平（> -40 dB 判通）")
        self.vcab_test_btn.clicked.connect(self._run_loopback_test)
        self.vcab_download_btn = QPushButton("📥 下载安装 VB-Cable（免费）")
        self.vcab_download_btn.clicked.connect(lambda: webbrowser.open("https://vb-audio.com/Cable/"))
        vcab_refresh_btn = QPushButton("🔄 重新检测")
        vcab_refresh_btn.clicked.connect(self._refresh_devices)
        vcab_btns.addWidget(self.vcab_auto_btn)
        vcab_btns.addWidget(self.vcab_test_btn)
        vcab_btns.addWidget(self.vcab_download_btn)
        vcab_btns.addWidget(vcab_refresh_btn)
        vcab_btns.addStretch(1)
        vcab_lay.addLayout(vcab_btns)

        self.vcab_loopback_lbl = QLabel("")
        self.vcab_loopback_lbl.setWordWrap(True)
        self.vcab_loopback_lbl.setVisible(False)
        vcab_lay.addWidget(self.vcab_loopback_lbl)

        vcab_note = QLabel(
            "注：BlackHole 2ch 为 macOS 专用 CoreAudio 驱动，Windows 端对应免费虚拟声卡为 VB-Cable。"
            "仅听取对方声音并显示双语字幕时无需任何虚拟声卡（已通过 WASAPI Loopback 原生直采）。"
        )
        vcab_note.setWordWrap(True)
        vcab_note.setStyleSheet("color: #64748B; font-size: 11.5px;")
        vcab_lay.addWidget(vcab_note)
        layout.addWidget(vcab_box)

        # Custom OpenAI-compatible TTS box
        ctts_box = QGroupBox("自定义 OpenAI 兼容 TTS 配置（仅在选择「自定义 TTS」时生效）")
        ctts_form = QFormLayout(ctts_box)
        self.ctts_url_edit = QLineEdit()
        self.ctts_url_edit.setPlaceholderText("https://api.openai.com/v1/audio/speech")
        self.ctts_key_edit, ctts_key_wrap = self._secret_edit_row("Bearer API Key")
        self.ctts_model_edit = QLineEdit()
        self.ctts_model_edit.setPlaceholderText("gpt-4o-mini-tts / eleven_flash_v2_5 / sonic-3")
        self.ctts_voice_edit = QLineEdit()
        self.ctts_voice_edit.setPlaceholderText("alloy / 你的克隆音色 ID")
        ctts_form.addRow("API URL", self.ctts_url_edit)
        ctts_form.addRow("API Key", ctts_key_wrap)
        ctts_form.addRow("Model", self.ctts_model_edit)
        ctts_form.addRow("Voice ID", self.ctts_voice_edit)
        layout.addWidget(ctts_box)
        layout.addStretch(1)
        return page

    # MARK: - Tab 4: Appearance (with macOS-style live preview!)

    def _build_appearance_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(12)

        box = QGroupBox("悬浮字幕条外观")
        form = QFormLayout(box)

        self.display_mode_combo = QComboBox()
        for m in SubtitleDisplayMode:
            self.display_mode_combo.addItem(m.display_name, m.value)
        self.display_mode_combo.currentIndexChanged.connect(self._update_appearance_preview)
        form.addRow("字幕显示模式", self.display_mode_combo)

        self.font_size_spin = QSpinBox()
        self.font_size_spin.setRange(13, 32)
        self.font_size_spin.setSuffix(" px")
        self.font_size_spin.valueChanged.connect(self._update_appearance_preview)
        form.addRow("译文字号", self.font_size_spin)

        op_row = QHBoxLayout()
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(45, 96)
        self.opacity_val = QLabel("84%")
        self.opacity_slider.valueChanged.connect(self._on_opacity_slider_changed)
        op_row.addWidget(self.opacity_slider)
        op_row.addWidget(self.opacity_val)
        form.addRow("背景不透明度", op_row)

        self.max_seg_spin = QSpinBox()
        self.max_seg_spin.setRange(1, 6)
        self.max_seg_spin.setSuffix(" 条")
        form.addRow("悬浮窗最多展示", self.max_seg_spin)
        layout.addWidget(box)

        prev_box = QGroupBox("实时效果预览（参考 macOS 暗色毛玻璃底色）")
        prev_lay = QVBoxLayout(prev_box)
        self.preview_card = QLabel("")
        self.preview_card.setWordWrap(True)
        self.preview_card.setTextFormat(Qt.TextFormat.RichText)
        self.preview_card.setMinimumHeight(92)
        prev_lay.addWidget(self.preview_card)
        layout.addWidget(prev_box)
        layout.addStretch(1)
        return page

    # MARK: - Tab 5: Extensibility Info

    def _build_extensibility_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        info = QLabel(
            "<h3>多模型可插拔架构与推荐配置</h3>"
            "<p>LiveSub Windows 将所有同传引擎抽象为统一接口 <code>RealtimeTranslateProvider</code>，"
            "已内置 5 种引擎，均支持下拉选择、在线读取可用模型列表与推荐模型提示：</p>"
            "<ul>"
            "<li><b>Google Gemini Live Translate</b>：推荐 <code>gemini-3.5-live-translate-preview</code>，低延迟 70+ 语种。</li>"
            "<li><b>阿里云百炼 · 通义千问</b>：推荐 <code>qwen3.8-livetranslate-flash-realtime</code>，国内北京节点直连、免费会话内实时音色克隆，并支持 <code>qwen3-tts-vc-realtime</code> 独立音色复刻。</li>"
            "<li><b>OpenAI Realtime API</b>：推荐 <code>gpt-realtime-translate</code> 或 <code>gpt-realtime-2</code>，支持自定义中转 WSS 地址。</li>"
            "<li><b>火山引擎 · 豆包同声传译 2.0</b>：推荐 <code>volc.service_type.10053</code>，国内直连 + 跨语种同音色迁移。</li>"
            "<li><b>自定义 OpenAI-Realtime 兼容接口</b>：填写 WSS 地址、Key、Model 与自定义 Headers 即可接入 ElevenLabs Realtime 或任意兼容网关。</li>"
            "</ul>"
        )
        info.setWordWrap(True)
        info.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(info)
        layout.addStretch(1)
        return page

    # MARK: - Helpers & State Sync

    @staticmethod
    def _secret_edit_row(placeholder: str) -> tuple[QLineEdit, QWidget]:
        edit = QLineEdit()
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        edit.setPlaceholderText(placeholder)
        eye = QPushButton("👁")
        eye.setFixedWidth(30)
        eye.setCheckable(True)
        eye.setToolTip("显示/隐藏密钥")
        eye.toggled.connect(
            lambda checked: edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(edit, stretch=1)
        row.addWidget(eye)
        wrap = QWidget()
        wrap.setLayout(row)
        return edit, wrap

    def _refresh_devices(self) -> None:
        self.refresh_devices_async()

    def refresh_devices_async(self) -> None:
        self.coordinator.refresh_hardware_catalogs_async(
            on_done=lambda: self._devices_refreshed_signal.emit()
        )

    def _on_devices_refreshed(self) -> None:
        self._populate_device_combos()
        self._update_virtual_cable_status()

    def _populate_device_combos(self) -> None:
        cfg = self.coordinator.config
        self._syncing = True
        try:
            self.remote_dev_combo.clear()
            self.remote_dev_combo.addItem("🔊 默认系统声音回采（WASAPI Loopback，免虚拟声卡）", "")
            for d in self.coordinator.loopback_devices:
                tag = " · 默认" if d.is_default else ""
                self.remote_dev_combo.addItem(f"🔊 {d.name}{tag}", d.id)
            for d in self.coordinator.input_devices:
                icon = "🔌" if d.is_virtual else "🎙️"
                self.remote_dev_combo.addItem(f"{icon} [输入] {d.name}", d.id)
            ridx = self.remote_dev_combo.findData(cfg.remote_device_id)
            self.remote_dev_combo.setCurrentIndex(max(0, ridx))

            self.local_dev_combo.clear()
            self.local_dev_combo.addItem("🎙️ 跟随 Windows 系统默认麦克风", "")
            for d in self.coordinator.input_devices:
                tag = " · 默认" if d.is_default else ""
                self.local_dev_combo.addItem(f"🎙️ {d.name}{tag}", d.id)
            lidx = self.local_dev_combo.findData(cfg.local_input_device_id)
            self.local_dev_combo.setCurrentIndex(max(0, lidx))

            self.tts_out_combo.clear()
            self.tts_out_combo.addItem("🔈 跟随 Windows 系统默认输出", "")
            for d in self.coordinator.output_devices:
                prefix = "🔌 " if d.is_virtual else ("★ " if d.is_default else "")
                self.tts_out_combo.addItem(f"{prefix}{d.name}", d.id)
            oidx = self.tts_out_combo.findData(cfg.local_tts_output_device_id)
            self.tts_out_combo.setCurrentIndex(max(0, oidx))
        finally:
            self._syncing = False

    def _update_virtual_cable_status(self) -> None:
        pairs = [p for p in self.coordinator.virtual_mic_pairs if not p.is_non_passthrough]
        apps = self.coordinator.running_meeting_apps
        app_hint = f"\n检测到运行中会议软件：{apps[0][0]}（{apps[0][1]}）" if apps else ""
        if pairs:
            p0 = pairs[0]
            self.vcab_status_lbl.setStyleSheet("color: #15803D; font-weight: 600;")
            self.vcab_status_lbl.setText(
                f"✅ 已检测到直通虚拟声卡：{p0.output_device.name} → 会议麦克风选「{p0.meeting_mic_label}」。{app_hint}"
            )
            self.vcab_auto_btn.setEnabled(True)
            self.vcab_test_btn.setEnabled(True)
        else:
            self.vcab_status_lbl.setStyleSheet("color: #B45309;")
            self.vcab_status_lbl.setText(
                "⚠️ 尚未检测到 VB-Cable / VoiceMeeter 等直通虚拟声卡（已自动降权 Steam 非直通驱动）。如需让会议对面听到英文语音，请安装免费 VB-Cable 后点「重新检测」。"
            )
            self.vcab_auto_btn.setEnabled(False)
            self.vcab_test_btn.setEnabled(False)

    def _select_detected_virtual_cable(self) -> None:
        ok, msg = self.coordinator.set_meeting_mode(True)
        if not ok:
            QMessageBox.warning(self, "无法开启虚拟麦入麦", msg)
            return
        self.load_from_coordinator()
        QMessageBox.information(
            self,
            "已开启虚拟麦入麦",
            f"✅ {msg}\n\n悬浮窗已同步点亮「入麦」按钮；会议中如需临时直接说中文原声，点击悬浮窗「原声」即可低延迟直通！",
        )

    def _run_loopback_test(self) -> None:
        pairs = [p for p in self.coordinator.virtual_mic_pairs if not p.is_non_passthrough]
        if not pairs:
            return
        self.vcab_test_btn.setEnabled(False)
        self.vcab_loopback_lbl.setVisible(True)
        self.vcab_loopback_lbl.setStyleSheet("color: #64748B; font-size: 12px;")
        self.vcab_loopback_lbl.setText("正在向虚拟声卡发送 440Hz 测试音并检测输入端回环电平…")
        self.coordinator.run_virtual_mic_loopback_test(
            pairs[0].output_device.id,
            lambda ok, db, msg: self._loopback_result_signal.emit(ok, db, msg),
        )

    def _on_loopback_test_result(self, ok: bool, _db: float, msg: str) -> None:
        self.vcab_test_btn.setEnabled(True)
        self.vcab_loopback_lbl.setVisible(True)
        self.vcab_loopback_lbl.setStyleSheet(
            "color: #15803D; font-weight: 600; font-size: 12px;"
            if ok
            else "color: #DC2626; font-size: 12px;"
        )
        self.vcab_loopback_lbl.setText(("✅ " if ok else "❌ ") + msg)

    def load_from_coordinator(self) -> None:
        """Populates all Settings form fields from current saved config (called on open)."""
        cfg = self.coordinator.config
        self._syncing = True
        try:
            pidx = self.provider_combo.findData(cfg.provider)
            if pidx >= 0:
                self.provider_combo.setCurrentIndex(pidx)
                self.provider_stack.setCurrentIndex(pidx)
                meta = ProviderRegistry.get(cfg.provider).metadata
                self.provider_desc_label.setText(meta.description)

            self.gemini_key_edit.setText(cfg.gemini_api_key)
            self._set_model_combo_value(self.gemini_model_combo, cfg.gemini_model)

            self.qwen_key_edit.setText(cfg.qwen_api_key)
            self._set_model_combo_value(self.qwen_model_combo, cfg.qwen_model)
            self.qwen_region_combo.setCurrentIndex(max(0, self.qwen_region_combo.findData(cfg.qwen_region)))
            self.qwen_workspace_edit.setText(cfg.qwen_workspace_id)
            self.qwen_custom_url_edit.setText(cfg.qwen_custom_ws_url)
            self.qwen_clone_combo.setCurrentIndex(max(0, self.qwen_clone_combo.findData(cfg.qwen_voice_clone_mode)))
            self.qwen_voice_edit.setText(cfg.qwen_voice)

            self.openai_key_edit.setText(cfg.openai_api_key)
            self._set_model_combo_value(self.openai_model_combo, cfg.openai_model)
            self.openai_url_edit.setText(cfg.openai_ws_url)
            self.openai_voice_edit.setText(cfg.openai_voice)

            self.doubao_app_edit.setText(cfg.doubao_app_key)
            self.doubao_access_edit.setText(cfg.doubao_access_key)
            self._set_model_combo_value(self.doubao_res_combo, cfg.doubao_resource_id)
            self.doubao_url_edit.setText(cfg.doubao_ws_url)
            self.doubao_mode_combo.setCurrentIndex(max(0, self.doubao_mode_combo.findData(cfg.doubao_mode)))

            self.custom_ws_edit.setText(cfg.custom_ws_url)
            self.custom_key_edit.setText(cfg.custom_api_key)
            self._set_model_combo_value(self.custom_model_combo, cfg.custom_model)
            self.custom_voice_edit.setText(cfg.custom_voice)
            self.custom_headers_edit.setText(cfg.custom_extra_headers_json)

            self.remote_lang_combo.setCurrentIndex(max(0, self.remote_lang_combo.findData(cfg.remote_target_language)))
            self.local_lang_combo.setCurrentIndex(max(0, self.local_lang_combo.findData(cfg.local_target_language)))
            self.echo_target_chk.setChecked(cfg.echo_target_language)
            self.glossary_edit.setPlainText(cfg.glossary_prompt)

            # Audio tab
            self.remote_enabled_chk.setChecked(cfg.remote_enabled)
            self.local_enabled_chk.setChecked(cfg.local_enabled)
            self.silence_gate_chk.setChecked(cfg.silence_gate_enabled)
            self.silence_db_slider.setValue(int(cfg.silence_threshold_db))
            self.play_remote_chk.setChecked(cfg.play_remote_translated_audio)
            self.remote_vol_slider.setValue(int(cfg.remote_audio_volume * 100))
            self._populate_device_combos()
            self._update_virtual_cable_status()

            # TTS & Voice Cloning summary
            self.local_tts_chk.setChecked(cfg.local_tts_enabled)
            self.tts_engine_combo.setCurrentIndex(max(0, self.tts_engine_combo.findData(cfg.local_tts_engine)))
            self.duplex_combo.setCurrentIndex(max(0, self.duplex_combo.findData(cfg.local_tts_duplex_mode)))
            self.tts_vol_slider.setValue(int(cfg.local_tts_volume * 100))

            self.ctts_url_edit.setText(cfg.custom_tts_url)
            self.ctts_key_edit.setText(cfg.custom_tts_api_key)
            self.ctts_model_edit.setText(cfg.custom_tts_model)
            self.ctts_voice_edit.setText(cfg.custom_tts_voice)

            # Appearance tab
            self.display_mode_combo.setCurrentIndex(max(0, self.display_mode_combo.findData(cfg.display_mode)))
            self.font_size_spin.setValue(int(cfg.font_size))
            self.opacity_slider.setValue(int(cfg.hud_opacity * 100))
            self.max_seg_spin.setValue(int(cfg.max_visible_segments))

            self._update_voice_clone_summary()
            self._update_appearance_preview()
        finally:
            self._syncing = False

    def refresh_from_coordinator(self) -> None:
        """Called on live coordinator ticks while Settings is open.
        Only updates live status summaries without overwriting unsaved user form edits!
        """
        self._update_voice_clone_summary()
        if self._voice_clone_dialog is not None and self._voice_clone_dialog.isVisible():
            self._voice_clone_dialog.refresh_live_status()

    def _update_voice_clone_summary(self) -> None:
        vp, vid, vname = self.coordinator.config.active_cloned_voice_summary()
        plabel = VoiceCloneProviderID(vp).short_label if vp in VoiceCloneProviderID._value2member_map_ else vp
        if vid:
            self.vc_summary_lbl.setStyleSheet("color: #15803D; font-weight: 600;")
            self.vc_summary_lbl.setText(f"✅ 当前复刻服务商：{plabel} · 已绑定音色「{vname}」（{vid}）")
        else:
            self.vc_summary_lbl.setStyleSheet("color: #B45309;")
            self.vc_summary_lbl.setText(f"当前克隆服务商：{plabel} · 尚未生成或绑定复刻音色，点击下方按钮即可录制或切换服务商。")

    @staticmethod
    def _set_model_combo_value(combo: QComboBox, model_id: str) -> None:
        mid = extract_clean_model_id(model_id)
        idx = combo.findData(mid)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        else:
            combo.setCurrentText(mid)

    def _on_provider_index_changed(self, idx: int) -> None:
        self.provider_stack.setCurrentIndex(idx)
        pid = self.provider_combo.currentData()
        if pid:
            meta = ProviderRegistry.get(str(pid)).metadata
            self.provider_desc_label.setText(meta.description)
            self.test_conn_status.setText("")

    def _on_opacity_slider_changed(self, value: int) -> None:
        self.opacity_val.setText(f"{value}%")
        self._update_appearance_preview()

    def _update_appearance_preview(self) -> None:
        opacity = max(0.45, min(0.96, self.opacity_slider.value() / 100.0))
        alpha = int(round(opacity * 238))
        main_px = self.font_size_spin.value()
        sub_px = max(11, int(round(main_px * 0.76)))
        mode_val = str(self.display_mode_combo.currentData() or SubtitleDisplayMode.BILINGUAL_TRANSLATION_FIRST.value)

        badge = (
            "<span style='background-color:rgba(56,189,248,0.18); color:#38BDF8; "
            "font-size:11px; font-weight:700; padding:2px 7px; border-radius:5px;'>对方</span>"
        )
        zh = "我们把上线时间定在下周二，先灰度放量 10%。"
        en = "Let's target next Tuesday for launch with a 10% gradual rollout."
        if mode_val == SubtitleDisplayMode.TRANSLATION_ONLY.value:
            body = f"<div style='color:#FFFFFF; font-size:{main_px}px; font-weight:600; margin-top:4px;'>{zh}</div>"
        elif mode_val == SubtitleDisplayMode.BILINGUAL_ORIGINAL_FIRST.value:
            body = (
                f"<div style='color:rgba(255,255,255,0.72); font-size:{sub_px}px; margin-top:4px;'>{en}</div>"
                f"<div style='color:#FFFFFF; font-size:{main_px}px; font-weight:600; margin-top:2px;'>{zh}</div>"
            )
        else:
            body = (
                f"<div style='color:#FFFFFF; font-size:{main_px}px; font-weight:600; margin-top:4px;'>{zh}</div>"
                f"<div style='color:rgba(255,255,255,0.68); font-size:{sub_px}px; margin-top:2px;'>{en}</div>"
            )
        self.preview_card.setStyleSheet(
            f"background-color: rgba(15, 18, 25, {alpha}); "
            "border: 1px solid rgba(255, 255, 255, 44); border-radius: 12px; padding: 12px;"
        )
        self.preview_card.setText(f"<div>{badge}</div>{body}")

    def _fetch_models(self, provider_id: str) -> None:
        self._apply_fields_to_config()
        btn = self._model_fetch_btns.get(provider_id)
        lbl = self._model_status_lbls.get(provider_id)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("读取中…")
        if lbl is not None:
            lbl.setStyleSheet("color: #64748B; font-size: 11.5px;")
            lbl.setText("正在请求服务端可用模型列表…")
        self.coordinator.fetch_models_for_provider(
            provider_id,
            lambda ok, msg, opts: self._models_fetched_signal.emit(provider_id, ok, msg, opts),
        )

    def _on_models_fetched(self, provider_id: str, ok: bool, msg: str, options: object) -> None:
        btn = self._model_fetch_btns.get(provider_id)
        lbl = self._model_status_lbls.get(provider_id)
        combo = self._model_combos.get(provider_id)
        if btn is not None:
            btn.setEnabled(True)
            btn.setText("🔄 读取模型列表")
        if combo is not None and isinstance(options, list) and options:
            self._populate_model_combo(combo, options)
        if lbl is not None:
            lbl.setStyleSheet(f"color: {'#15803D' if ok else '#B45309'}; font-size: 11.5px;")
            lbl.setText(("✅ " if ok else "⚠️ ") + msg)

    def _select_recommended_model(self, provider_id: str) -> None:
        rec = get_default_recommended_model(provider_id)
        combo = self._model_combos.get(provider_id)
        lbl = self._model_status_lbls.get(provider_id)
        if rec is None or combo is None:
            return
        self._set_model_combo_value(combo, rec.model_id)
        if lbl is not None:
            lbl.setStyleSheet("color: #15803D; font-size: 11.5px;")
            lbl.setText(f"✅ 已选中推荐模型：{rec.model_id}（{rec.note}）")

    def _open_voice_clone_studio(self) -> None:
        self._apply_fields_to_config()
        self.coordinator.save_config(restart_if_needed=False)
        if self._voice_clone_dialog is None:
            self._voice_clone_dialog = VoiceCloneDialog(self.coordinator, parent=self)
        self._voice_clone_dialog.load_from_coordinator()
        self._voice_clone_dialog.exec()
        # Sync back any updated API keys or selected TTS engine
        self.load_from_coordinator()

    def _launch_onboarding(self) -> None:
        self._apply_fields_to_config()
        self.coordinator.save_config(restart_if_needed=False)
        if self._on_open_onboarding is not None:
            self._on_open_onboarding()

    def _apply_fields_to_config(self) -> None:
        cfg = self.coordinator.config
        cfg.provider = str(self.provider_combo.currentData() or ProviderID.GEMINI.value)

        cfg.gemini_api_key = self.gemini_key_edit.text().strip()
        cfg.gemini_model = self._read_model_combo(self.gemini_model_combo, "gemini-3.5-live-translate-preview")

        cfg.qwen_api_key = self.qwen_key_edit.text().strip()
        cfg.qwen_model = self._read_model_combo(self.qwen_model_combo, "qwen3.8-livetranslate-flash-realtime")
        cfg.qwen_region = str(self.qwen_region_combo.currentData() or "cn-beijing")
        cfg.qwen_workspace_id = self.qwen_workspace_edit.text().strip()
        cfg.qwen_custom_ws_url = self.qwen_custom_url_edit.text().strip()
        cfg.qwen_voice_clone_mode = str(self.qwen_clone_combo.currentData() or "once")
        cfg.qwen_voice = self.qwen_voice_edit.text().strip() or "Cherry"

        cfg.openai_api_key = self.openai_key_edit.text().strip()
        cfg.openai_model = self._read_model_combo(self.openai_model_combo, "gpt-realtime-translate")
        cfg.openai_ws_url = self.openai_url_edit.text().strip() or "wss://api.openai.com/v1/realtime"
        cfg.openai_voice = self.openai_voice_edit.text().strip() or "alloy"

        cfg.doubao_app_key = self.doubao_app_edit.text().strip()
        cfg.doubao_access_key = self.doubao_access_edit.text().strip()
        cfg.doubao_resource_id = self._read_model_combo(self.doubao_res_combo, "volc.service_type.10053")
        cfg.doubao_ws_url = self.doubao_url_edit.text().strip() or "wss://openspeech.bytedance.com/api/v4/ast/v2/translate"
        cfg.doubao_mode = str(self.doubao_mode_combo.currentData() or "s2s")

        cfg.custom_ws_url = self.custom_ws_edit.text().strip()
        cfg.custom_api_key = self.custom_key_edit.text().strip()
        cfg.custom_model = self._read_model_combo(self.custom_model_combo, "")
        cfg.custom_voice = self.custom_voice_edit.text().strip()
        cfg.custom_extra_headers_json = self.custom_headers_edit.text().strip()

        cfg.remote_target_language = str(self.remote_lang_combo.currentData() or "zh-Hans")
        cfg.local_target_language = str(self.local_lang_combo.currentData() or "en")
        cfg.echo_target_language = self.echo_target_chk.isChecked()
        cfg.glossary_prompt = self.glossary_edit.toPlainText().strip()

        cfg.remote_enabled = self.remote_enabled_chk.isChecked()
        cfg.remote_device_id = str(self.remote_dev_combo.currentData() or "")
        cfg.local_enabled = self.local_enabled_chk.isChecked()
        cfg.local_input_device_id = str(self.local_dev_combo.currentData() or "")
        cfg.silence_gate_enabled = self.silence_gate_chk.isChecked()
        cfg.silence_threshold_db = float(self.silence_db_slider.value())
        cfg.play_remote_translated_audio = self.play_remote_chk.isChecked()
        cfg.remote_audio_volume = self.remote_vol_slider.value() / 100.0

        cfg.local_tts_enabled = self.local_tts_chk.isChecked()
        cfg.local_tts_engine = str(self.tts_engine_combo.currentData() or LocalTTSEngineMode.PROVIDER_NATIVE.value)
        cfg.local_tts_output_device_id = str(self.tts_out_combo.currentData() or "")
        cfg.local_tts_duplex_mode = str(self.duplex_combo.currentData() or DuplexMode.SMART_TURN_TAKING.value)
        cfg.local_tts_volume = self.tts_vol_slider.value() / 100.0

        cfg.custom_tts_url = self.ctts_url_edit.text().strip()
        cfg.custom_tts_api_key = self.ctts_key_edit.text().strip()
        cfg.custom_tts_model = self.ctts_model_edit.text().strip()
        cfg.custom_tts_voice = self.ctts_voice_edit.text().strip()

        cfg.display_mode = str(
            self.display_mode_combo.currentData() or SubtitleDisplayMode.BILINGUAL_TRANSLATION_FIRST.value
        )
        cfg.font_size = int(self.font_size_spin.value())
        cfg.hud_opacity = self.opacity_slider.value() / 100.0
        cfg.max_visible_segments = int(self.max_seg_spin.value())

    def _active_model_name(self) -> str:
        cfg = self.coordinator.config
        return {
            ProviderID.GEMINI.value: cfg.gemini_model,
            ProviderID.QWEN.value: cfg.qwen_model,
            ProviderID.OPENAI.value: cfg.openai_model,
            ProviderID.DOUBAO.value: cfg.doubao_resource_id,
            ProviderID.CUSTOM_REALTIME.value: cfg.custom_model or "（默认）",
        }.get(cfg.provider, "")

    def _save_all_fields(self) -> None:
        # Validate optional custom headers JSON before saving
        raw_headers = self.custom_headers_edit.text().strip()
        if raw_headers:
            try:
                parsed = json.loads(raw_headers)
                if not isinstance(parsed, dict):
                    raise ValueError("需为 JSON 对象（例如 {\"xi-api-key\":\"...\"}）")
            except Exception as exc:
                QMessageBox.critical(self, "保存失败 · 格式错误", f"自定义请求头 JSON 格式有误：\n{exc}")
                return

        was_running = self.coordinator.is_session_running
        try:
            self._apply_fields_to_config()
            self.coordinator.save_config(restart_if_needed=True)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", f"保存配置时发生错误：\n{exc}")
            return

        cfg = self.coordinator.config
        rem_lang = get_language(cfg.remote_target_language).display_name
        loc_lang = get_language(cfg.local_target_language).display_name
        reconnected_note = "\n• 正在进行的同传会话已自动重连以应用新配置。" if was_running else ""
        summary = (
            f"• 当前同传引擎：{self.coordinator.active_provider_label}\n"
            f"• 当前模型：{self._active_model_name()}\n"
            f"• 翻译方向：对方 → {rem_lang} ｜ 我 → {loc_lang}\n"
            f"• 外语语音播报 (TTS)：{'已开启' if cfg.local_tts_enabled else '已关闭'}"
            f"{reconnected_note}"
        )

        missing = cfg.missing_credentials_message()
        if missing:
            QMessageBox.warning(
                self,
                "配置已保存（待补填密钥）",
                f"设置已成功保存到本地，但当前引擎尚未配置 API 密钥：\n\n{missing}\n\n{summary}",
            )
        else:
            QMessageBox.information(
                self,
                "保存并应用成功",
                f"✅ 所有设置已保存并立即生效！\n\n{summary}",
            )

    def _run_connection_test(self) -> None:
        self._apply_fields_to_config()
        self.coordinator.save_config(restart_if_needed=False)
        self.test_conn_btn.setEnabled(False)
        self.test_conn_status.setStyleSheet("color: #64748B;")
        self.test_conn_status.setText("正在握手测试…")
        self.coordinator.test_active_provider_connection(
            lambda ok, msg: self._test_result_signal.emit(ok, msg)
        )

    def _on_test_result(self, ok: bool, msg: str) -> None:
        self.test_conn_btn.setEnabled(True)
        self.test_conn_status.setStyleSheet("color: #16A34A; font-weight: 600;" if ok else "color: #DC2626;")
        self.test_conn_status.setText(("✅ " if ok else "❌ ") + msg)

    def _run_tts_test(self) -> None:
        self._apply_fields_to_config()
        self.coordinator.save_config(restart_if_needed=False)
        self.tts_test_lbl.setText(self.coordinator.test_local_tts())
