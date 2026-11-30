"""Multi-tab Settings window with pluggable provider selector, WASAPI audio devices,
local/custom TTS routing, Gemini My Voice wizard, and HUD appearance customization.
"""

from __future__ import annotations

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
    QProgressBar,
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
)
from livesub.providers import GeminiVoiceService, ProviderRegistry


class SettingsDialog(QDialog):
    _test_result_signal = Signal(bool, str)

    def __init__(self, coordinator: MeetingTranslatorCoordinator, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.coordinator = coordinator
        self._syncing = False

        self.setWindowTitle("LiveSub Windows 设置")
        self.resize(720, 680)
        self.setMinimumSize(620, 520)

        self._test_result_signal.connect(self._on_test_result)

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)

        self.tabs.addTab(self._wrap_scroll(self._build_provider_tab()), "模型与 API")
        self.tabs.addTab(self._wrap_scroll(self._build_audio_tab()), "音频捕获 (WASAPI)")
        self.tabs.addTab(self._wrap_scroll(self._build_tts_tab()), "TTS 与我的音色")
        self.tabs.addTab(self._wrap_scroll(self._build_appearance_tab()), "字幕外观")
        self.tabs.addTab(self._wrap_scroll(self._build_extensibility_tab()), "多模型说明")

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        save_btn = QPushButton("保存并应用")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._save_all_fields)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(save_btn)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self.refresh_from_coordinator()

    @staticmethod
    def _wrap_scroll(inner: QWidget) -> QScrollArea:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QScrollArea.Shape.NoFrame)
        sc.setWidget(inner)
        return sc

    # MARK: - Tab 1: Pluggable Provider & API

    def _build_provider_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(12)

        # Provider selector card
        sel_box = QGroupBox("选择实时同传引擎（支持随时切换，各平台密钥独立保存）")
        sel_form = QFormLayout(sel_box)

        self.provider_combo = QComboBox()
        for meta in ProviderRegistry.all_metadata():
            tag = " · 国内直连" if meta.china_direct_friendly else ""
            clone = " · 自带实时克隆" if meta.supports_native_voice_clone else ""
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
        self.test_conn_btn = QPushButton("测试当前模型连接")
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
        self.glossary_edit.setMaximumHeight(80)
        lang_form.addRow("术语与上下文", self.glossary_edit)
        layout.addWidget(lang_box)
        layout.addStretch(1)
        return page

    def _build_gemini_form(self) -> QWidget:
        box = QGroupBox("Google Gemini Live Translate 配置")
        form = QFormLayout(box)
        self.gemini_key_edit = self._secret_edit("填入 Gemini API Key (AIzaSy...)")
        self.gemini_model_edit = QLineEdit()
        self.gemini_model_edit.setPlaceholderText("gemini-3.5-live-translate-preview")
        form.addRow("Gemini API Key", self.gemini_key_edit)
        form.addRow("模型名称", self.gemini_model_edit)
        return box

    def _build_qwen_form(self) -> QWidget:
        box = QGroupBox("阿里云百炼 · 通义千问 LiveTranslate 配置（国内直连 + 免费实时音色克隆）")
        form = QFormLayout(box)
        self.qwen_key_edit = self._secret_edit("填入 DashScope API Key (sk-...)")
        self.qwen_model_combo = QComboBox()
        self.qwen_model_combo.setEditable(True)
        self.qwen_model_combo.addItems(
            [
                "qwen3.8-livetranslate-flash-realtime",
                "qwen3.5-livetranslate-flash-realtime",
                "qwen3-livetranslate-flash-realtime",
            ]
        )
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
        form.addRow("DashScope API Key", self.qwen_key_edit)
        form.addRow("模型名称", self.qwen_model_combo)
        form.addRow("接入地域", self.qwen_region_combo)
        form.addRow("Workspace ID（可选）", self.qwen_workspace_edit)
        form.addRow("自定义 WSS（可选）", self.qwen_custom_url_edit)
        form.addRow("实时声音复刻", self.qwen_clone_combo)
        form.addRow("备用音色名", self.qwen_voice_edit)
        return box

    def _build_openai_form(self) -> QWidget:
        box = QGroupBox("OpenAI Realtime API 配置")
        form = QFormLayout(box)
        self.openai_key_edit = self._secret_edit("填入 OpenAI API Key (sk-...)")
        self.openai_model_combo = QComboBox()
        self.openai_model_combo.setEditable(True)
        self.openai_model_combo.addItems(["gpt-realtime-translate", "gpt-realtime-2", "gpt-4o-realtime-preview"])
        self.openai_url_edit = QLineEdit()
        self.openai_url_edit.setPlaceholderText("wss://api.openai.com/v1/realtime")
        self.openai_voice_edit = QLineEdit()
        self.openai_voice_edit.setPlaceholderText("alloy / ash / coral / verse")
        form.addRow("OpenAI API Key", self.openai_key_edit)
        form.addRow("模型名称", self.openai_model_combo)
        form.addRow("WebSocket 地址", self.openai_url_edit)
        form.addRow("内置音色", self.openai_voice_edit)
        return box

    def _build_doubao_form(self) -> QWidget:
        box = QGroupBox("火山引擎 · 豆包同声传译 2.0（Seed LiveInterpret 2.0）配置")
        form = QFormLayout(box)
        self.doubao_app_edit = QLineEdit()
        self.doubao_app_edit.setPlaceholderText("火山引擎控制台 App ID / App Key")
        self.doubao_access_edit = self._secret_edit("火山引擎 Access Token / Access Key")
        self.doubao_res_edit = QLineEdit()
        self.doubao_res_edit.setPlaceholderText("volc.service_type.10053")
        self.doubao_url_edit = QLineEdit()
        self.doubao_url_edit.setPlaceholderText("wss://openspeech.bytedance.com/api/v4/ast/v2/translate")
        self.doubao_mode_combo = QComboBox()
        self.doubao_mode_combo.addItem("同声传译语音 + 双语字幕 (s2s)", "s2s")
        self.doubao_mode_combo.addItem("仅双语字幕 (s2t)", "s2t")
        form.addRow("App Key (App ID)", self.doubao_app_edit)
        form.addRow("Access Key", self.doubao_access_edit)
        form.addRow("Resource ID", self.doubao_res_edit)
        form.addRow("WebSocket 地址", self.doubao_url_edit)
        form.addRow("工作模式", self.doubao_mode_combo)
        return box

    def _build_custom_rt_form(self) -> QWidget:
        box = QGroupBox("自定义 OpenAI-Realtime 兼容接口（ElevenLabs Realtime / 中转网关 / 新模型）")
        form = QFormLayout(box)
        self.custom_ws_edit = QLineEdit()
        self.custom_ws_edit.setPlaceholderText("wss://your-provider.example.com/v1/realtime")
        self.custom_key_edit = self._secret_edit("Bearer API Key")
        self.custom_model_edit = QLineEdit()
        self.custom_model_edit.setPlaceholderText("模型 ID（可选）")
        self.custom_voice_edit = QLineEdit()
        self.custom_voice_edit.setPlaceholderText("音色 ID（可选）")
        self.custom_headers_edit = QLineEdit()
        self.custom_headers_edit.setPlaceholderText('可选额外请求头 JSON，如 {"xi-api-key":"..."}')
        form.addRow("WSS 地址", self.custom_ws_edit)
        form.addRow("API Key", self.custom_key_edit)
        form.addRow("模型名", self.custom_model_edit)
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

    # MARK: - Tab 3: Local TTS & My Voice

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

        # Gemini My Voice section
        mv_box = QGroupBox("我的音色（Gemini 声音复刻 · 需已填 Gemini API Key）")
        mv_layout = QVBoxLayout(mv_box)
        mv_tip = QLabel(
            "若使用「阿里云千问 Qwen3.8」，同传时原生自动免费克隆你的声音，无需在此录制。"
            "若使用 Gemini / 其他引擎，可在此录两段音频生成专属 Gemini 复刻音色："
        )
        mv_tip.setWordWrap(True)
        mv_tip.setStyleSheet("color: #64748B; font-size: 12px;")
        mv_layout.addWidget(mv_tip)

        self.vc_status_label = QLabel("")
        self.vc_status_label.setWordWrap(True)
        self.vc_status_label.setVisible(False)
        mv_layout.addWidget(self.vc_status_label)

        self.vc_active_row = QWidget()
        ar_lay = QHBoxLayout(self.vc_active_row)
        ar_lay.setContentsMargins(0, 0, 0, 0)
        self.vc_active_lbl = QLabel("")
        del_vc_btn = QPushButton("删除此音色")
        del_vc_btn.clicked.connect(self.coordinator.delete_my_voice)
        ar_lay.addWidget(self.vc_active_lbl, stretch=1)
        ar_lay.addWidget(del_vc_btn)
        mv_layout.addWidget(self.vc_active_row)

        mv_layout.addWidget(QLabel("① 参考音频（10–30 秒，自然朗读）"))
        ref_script = QLabel(
            "示例：大家好，很高兴今天能和各位一起交流。接下来我想简单介绍一下最近正在推进的项目，"
            "包括产品定位、核心功能，以及下一阶段的上线安排。整个演示大概需要十分钟，随时可以打断我讨论。"
        )
        ref_script.setWordWrap(True)
        ref_script.setStyleSheet("color: #64748B; font-size: 11.5px;")
        mv_layout.addWidget(ref_script)

        ref_row = QHBoxLayout()
        self.rec_ref_btn = QPushButton("● 开始录制")
        self.rec_ref_btn.clicked.connect(lambda: self._toggle_sample_record("reference"))
        self.ref_level_bar = QProgressBar()
        self.ref_level_bar.setRange(0, 100)
        self.ref_level_bar.setFixedWidth(100)
        self.ref_level_bar.setTextVisible(False)
        self.ref_level_bar.setVisible(False)
        self.ref_info_lbl = QLabel("")
        self.play_ref_btn = QPushButton("▶ 试听")
        self.play_ref_btn.clicked.connect(lambda: self.coordinator.play_sample("reference"))
        ref_row.addWidget(self.rec_ref_btn)
        ref_row.addWidget(self.ref_level_bar)
        ref_row.addWidget(self.ref_info_lbl)
        ref_row.addWidget(self.play_ref_btn)
        ref_row.addStretch(1)
        mv_layout.addLayout(ref_row)

        con_hdr = QHBoxLayout()
        con_hdr.addWidget(QLabel("② 授权声明（清晰完整念出下面这句）"))
        con_hdr.addStretch(1)
        self.consent_lang_combo = QComboBox()
        self.consent_lang_combo.addItem("中文 (zh-CN)", "zh-CN")
        self.consent_lang_combo.addItem("English (en-US · 核验通过率最高)", "en-US")
        self.consent_lang_combo.currentIndexChanged.connect(self._on_consent_lang_changed)
        con_hdr.addWidget(self.consent_lang_combo)
        mv_layout.addLayout(con_hdr)

        self.consent_phrase_lbl = QLabel("")
        self.consent_phrase_lbl.setWordWrap(True)
        self.consent_phrase_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.consent_phrase_lbl.setStyleSheet("font-weight: 600; font-size: 13px;")
        mv_layout.addWidget(self.consent_phrase_lbl)

        con_row = QHBoxLayout()
        self.rec_con_btn = QPushButton("● 开始录制")
        self.rec_con_btn.clicked.connect(lambda: self._toggle_sample_record("consent"))
        self.con_level_bar = QProgressBar()
        self.con_level_bar.setRange(0, 100)
        self.con_level_bar.setFixedWidth(100)
        self.con_level_bar.setTextVisible(False)
        self.con_level_bar.setVisible(False)
        self.con_info_lbl = QLabel("")
        self.play_con_btn = QPushButton("▶ 试听")
        self.play_con_btn.clicked.connect(lambda: self.coordinator.play_sample("consent"))
        con_row.addWidget(self.rec_con_btn)
        con_row.addWidget(self.con_level_bar)
        con_row.addWidget(self.con_info_lbl)
        con_row.addWidget(self.play_con_btn)
        con_row.addStretch(1)
        mv_layout.addLayout(con_row)

        gen_row = QHBoxLayout()
        self.my_voice_name_edit = QLineEdit("我的音色")
        self.my_voice_name_edit.setFixedWidth(180)
        self.gen_voice_btn = QPushButton("✨ ③ 生成我的音色")
        self.gen_voice_btn.clicked.connect(
            lambda: self.coordinator.create_my_voice(self.my_voice_name_edit.text())
        )
        gen_row.addWidget(self.my_voice_name_edit)
        gen_row.addWidget(self.gen_voice_btn)
        gen_row.addStretch(1)
        mv_layout.addLayout(gen_row)
        layout.addWidget(mv_box)

        # Custom OpenAI-compatible TTS box
        ctts_box = QGroupBox("自定义 OpenAI 兼容 TTS 配置（仅在选择「自定义 TTS」时生效）")
        ctts_form = QFormLayout(ctts_box)
        self.ctts_url_edit = QLineEdit()
        self.ctts_url_edit.setPlaceholderText("https://api.openai.com/v1/audio/speech")
        self.ctts_key_edit = self._secret_edit("Bearer API Key")
        self.ctts_model_edit = QLineEdit()
        self.ctts_model_edit.setPlaceholderText("gpt-4o-mini-tts / eleven_flash_v2_5 / sonic-3")
        self.ctts_voice_edit = QLineEdit()
        self.ctts_voice_edit.setPlaceholderText("alloy / 你的克隆音色 ID")
        ctts_form.addRow("API URL", self.ctts_url_edit)
        ctts_form.addRow("API Key", self.ctts_key_edit)
        ctts_form.addRow("Model", self.ctts_model_edit)
        ctts_form.addRow("Voice ID", self.ctts_voice_edit)
        layout.addWidget(ctts_box)
        layout.addStretch(1)
        return page

    # MARK: - Tab 4: Appearance

    def _build_appearance_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        box = QGroupBox("悬浮字幕条外观")
        form = QFormLayout(box)

        self.display_mode_combo = QComboBox()
        for m in SubtitleDisplayMode:
            self.display_mode_combo.addItem(m.display_name, m.value)
        form.addRow("字幕显示模式", self.display_mode_combo)

        self.font_size_spin = QSpinBox()
        self.font_size_spin.setRange(13, 32)
        self.font_size_spin.setSuffix(" px")
        form.addRow("译文字号", self.font_size_spin)

        op_row = QHBoxLayout()
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(40, 96)
        self.opacity_val = QLabel("84%")
        self.opacity_slider.valueChanged.connect(lambda v: self.opacity_val.setText(f"{v}%"))
        op_row.addWidget(self.opacity_slider)
        op_row.addWidget(self.opacity_val)
        form.addRow("背景不透明度", op_row)

        self.max_seg_spin = QSpinBox()
        self.max_seg_spin.setRange(1, 6)
        self.max_seg_spin.setSuffix(" 条")
        form.addRow("悬浮窗最多展示", self.max_seg_spin)

        layout.addWidget(box)
        layout.addStretch(1)
        return page

    # MARK: - Tab 5: Extensibility Info

    def _build_extensibility_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        info = QLabel(
            "<h3>多模型可插拔架构说明</h3>"
            "<p>LiveSub Windows 将所有同传引擎抽象为统一接口 <code>RealtimeTranslateProvider</code>"
            "（位于 <code>livesub/providers/base.py</code>），已内置 5 种即选即用实现：</p>"
            "<ul>"
            "<li><b>Google Gemini Live Translate</b>：<code>gemini-3.5-live-translate-preview</code>，低延迟 70+ 语种 + 支持 Gemini 我的音色复刻。</li>"
            "<li><b>阿里云百炼 · 通义千问</b>：<code>qwen3.8-livetranslate-flash-realtime</code>，国内北京节点直连、免费会话内实时音色克隆。</li>"
            "<li><b>OpenAI Realtime API</b>：<code>gpt-realtime-translate</code> / <code>gpt-realtime-2</code>，句法重排稳健，支持自定义中转地址。</li>"
            "<li><b>火山引擎 · 豆包同声传译 2.0</b>：<code>volc.service_type.10053</code>，国内直连 + 跨语种同音色迁移。</li>"
            "<li><b>自定义 OpenAI-Realtime 兼容接口</b>：直接填 WSS 地址、Key、Model 与自定义 Headers 即可接入 ElevenLabs Realtime 或未来任意新模型。</li>"
            "</ul>"
            "<p>如需新增全新协议模型，只需在 <code>livesub/providers/</code> 新建一个继承 "
            "<code>RealtimeTranslateProvider</code> 的文件并调用 <code>ProviderRegistry.register(...)</code>，"
            "下拉列表与测试连接即可自动识别。</p>"
        )
        info.setWordWrap(True)
        info.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(info)
        layout.addStretch(1)
        return page

    # MARK: - Helpers & State Sync

    @staticmethod
    def _secret_edit(placeholder: str) -> QLineEdit:
        e = QLineEdit()
        e.setEchoMode(QLineEdit.EchoMode.Password)
        e.setPlaceholderText(placeholder)
        return e

    def _refresh_devices(self) -> None:
        self.coordinator.refresh_hardware_catalogs()
        self._populate_device_combos()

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

    def refresh_from_coordinator(self) -> None:
        cfg = self.coordinator.config
        self._syncing = True
        try:
            # Provider tab
            pidx = self.provider_combo.findData(cfg.provider)
            if pidx >= 0:
                self.provider_combo.setCurrentIndex(pidx)
                self.provider_stack.setCurrentIndex(pidx)
                meta = ProviderRegistry.get(cfg.provider).metadata
                self.provider_desc_label.setText(meta.description)

            if not self.gemini_key_edit.hasFocus():
                self.gemini_key_edit.setText(cfg.gemini_api_key)
            if not self.gemini_model_edit.hasFocus():
                self.gemini_model_edit.setText(cfg.gemini_model)

            if not self.qwen_key_edit.hasFocus():
                self.qwen_key_edit.setText(cfg.qwen_api_key)
            self.qwen_model_combo.setCurrentText(cfg.qwen_model)
            self.qwen_region_combo.setCurrentIndex(max(0, self.qwen_region_combo.findData(cfg.qwen_region)))
            if not self.qwen_workspace_edit.hasFocus():
                self.qwen_workspace_edit.setText(cfg.qwen_workspace_id)
            if not self.qwen_custom_url_edit.hasFocus():
                self.qwen_custom_url_edit.setText(cfg.qwen_custom_ws_url)
            self.qwen_clone_combo.setCurrentIndex(max(0, self.qwen_clone_combo.findData(cfg.qwen_voice_clone_mode)))
            if not self.qwen_voice_edit.hasFocus():
                self.qwen_voice_edit.setText(cfg.qwen_voice)

            if not self.openai_key_edit.hasFocus():
                self.openai_key_edit.setText(cfg.openai_api_key)
            self.openai_model_combo.setCurrentText(cfg.openai_model)
            if not self.openai_url_edit.hasFocus():
                self.openai_url_edit.setText(cfg.openai_ws_url)
            if not self.openai_voice_edit.hasFocus():
                self.openai_voice_edit.setText(cfg.openai_voice)

            if not self.doubao_app_edit.hasFocus():
                self.doubao_app_edit.setText(cfg.doubao_app_key)
            if not self.doubao_access_edit.hasFocus():
                self.doubao_access_edit.setText(cfg.doubao_access_key)
            if not self.doubao_res_edit.hasFocus():
                self.doubao_res_edit.setText(cfg.doubao_resource_id)
            if not self.doubao_url_edit.hasFocus():
                self.doubao_url_edit.setText(cfg.doubao_ws_url)
            self.doubao_mode_combo.setCurrentIndex(max(0, self.doubao_mode_combo.findData(cfg.doubao_mode)))

            if not self.custom_ws_edit.hasFocus():
                self.custom_ws_edit.setText(cfg.custom_ws_url)
            if not self.custom_key_edit.hasFocus():
                self.custom_key_edit.setText(cfg.custom_api_key)
            if not self.custom_model_edit.hasFocus():
                self.custom_model_edit.setText(cfg.custom_model)
            if not self.custom_voice_edit.hasFocus():
                self.custom_voice_edit.setText(cfg.custom_voice)
            if not self.custom_headers_edit.hasFocus():
                self.custom_headers_edit.setText(cfg.custom_extra_headers_json)

            self.remote_lang_combo.setCurrentIndex(max(0, self.remote_lang_combo.findData(cfg.remote_target_language)))
            self.local_lang_combo.setCurrentIndex(max(0, self.local_lang_combo.findData(cfg.local_target_language)))
            self.echo_target_chk.setChecked(cfg.echo_target_language)
            if not self.glossary_edit.hasFocus():
                self.glossary_edit.setPlainText(cfg.glossary_prompt)

            # Audio tab
            self.remote_enabled_chk.setChecked(cfg.remote_enabled)
            self.local_enabled_chk.setChecked(cfg.local_enabled)
            self.silence_gate_chk.setChecked(cfg.silence_gate_enabled)
            self.silence_db_slider.setValue(int(cfg.silence_threshold_db))
            self.play_remote_chk.setChecked(cfg.play_remote_translated_audio)
            self.remote_vol_slider.setValue(int(cfg.remote_audio_volume * 100))
            if self.remote_dev_combo.count() == 0:
                self._populate_device_combos()

            # TTS & My Voice tab
            self.local_tts_chk.setChecked(cfg.local_tts_enabled)
            self.tts_engine_combo.setCurrentIndex(max(0, self.tts_engine_combo.findData(cfg.local_tts_engine)))
            self.duplex_combo.setCurrentIndex(max(0, self.duplex_combo.findData(cfg.local_tts_duplex_mode)))
            self.tts_vol_slider.setValue(int(cfg.local_tts_volume * 100))

            if not self.ctts_url_edit.hasFocus():
                self.ctts_url_edit.setText(cfg.custom_tts_url)
            if not self.ctts_key_edit.hasFocus():
                self.ctts_key_edit.setText(cfg.custom_tts_api_key)
            if not self.ctts_model_edit.hasFocus():
                self.ctts_model_edit.setText(cfg.custom_tts_model)
            if not self.ctts_voice_edit.hasFocus():
                self.ctts_voice_edit.setText(cfg.custom_tts_voice)

            self.consent_lang_combo.setCurrentIndex(max(0, self.consent_lang_combo.findData(cfg.consent_language)))
            self.consent_phrase_lbl.setText(f"“{GeminiVoiceService.consent_phrase(cfg.consent_language)}”")

            has_voice = bool(cfg.my_voice_id)
            self.vc_active_row.setVisible(has_voice)
            self.vc_active_lbl.setText(f"✅ 已生成：{cfg.my_voice_name}（{cfg.my_voice_id}）")

            msg = self.coordinator.voice_clone_message
            self.vc_status_label.setVisible(bool(msg))
            if msg:
                color = "#EF4444" if self.coordinator.recording_sample_kind else (
                    "#16A34A" if self.coordinator.voice_clone_succeeded else "#D97706"
                )
                self.vc_status_label.setStyleSheet(f"color: {color}; font-weight: 500; padding: 4px;")
                self.vc_status_label.setText(msg)

            rec_kind = self.coordinator.recording_sample_kind
            # Reference sample row
            is_ref = rec_kind == "reference"
            self.rec_ref_btn.setText("■ 停止录制" if is_ref else ("重录" if self.coordinator.reference_sample_seconds > 0 else "● 开始录制"))
            self.rec_ref_btn.setEnabled(rec_kind is None or is_ref)
            self.ref_level_bar.setVisible(is_ref)
            self.ref_level_bar.setValue(int(self.coordinator.recording_level * 100))
            self.ref_info_lbl.setText(
                f"● {self.coordinator.recording_seconds:.1f} s"
                if is_ref
                else (f"已录 {self.coordinator.reference_sample_seconds:.1f} 秒" if self.coordinator.reference_sample_seconds > 0 else "")
            )
            self.play_ref_btn.setVisible(not is_ref and self.coordinator.reference_sample_seconds > 0)

            # Consent sample row
            is_con = rec_kind == "consent"
            self.rec_con_btn.setText("■ 停止录制" if is_con else ("重录" if self.coordinator.consent_sample_seconds > 0 else "● 开始录制"))
            self.rec_con_btn.setEnabled(rec_kind is None or is_con)
            self.con_level_bar.setVisible(is_con)
            self.con_level_bar.setValue(int(self.coordinator.recording_level * 100))
            self.con_info_lbl.setText(
                f"● {self.coordinator.recording_seconds:.1f} s"
                if is_con
                else (f"已录 {self.coordinator.consent_sample_seconds:.1f} 秒" if self.coordinator.consent_sample_seconds > 0 else "")
            )
            self.play_con_btn.setVisible(not is_con and self.coordinator.consent_sample_seconds > 0)

            self.gen_voice_btn.setEnabled(self.coordinator.can_create_my_voice)
            self.gen_voice_btn.setText("上传核验中…" if self.coordinator.voice_clone_busy else "✨ ③ 生成我的音色")

            # Appearance tab
            self.display_mode_combo.setCurrentIndex(max(0, self.display_mode_combo.findData(cfg.display_mode)))
            self.font_size_spin.setValue(int(cfg.font_size))
            self.opacity_slider.setValue(int(cfg.hud_opacity * 100))
            self.max_seg_spin.setValue(int(cfg.max_visible_segments))
        finally:
            self._syncing = False

    def _on_provider_index_changed(self, idx: int) -> None:
        self.provider_stack.setCurrentIndex(idx)
        pid = self.provider_combo.currentData()
        if pid:
            meta = ProviderRegistry.get(str(pid)).metadata
            self.provider_desc_label.setText(meta.description)

    def _on_consent_lang_changed(self, _idx: int) -> None:
        if self._syncing:
            return
        code = str(self.consent_lang_combo.currentData() or "zh-CN")
        self.coordinator.config.consent_language = code
        self.consent_phrase_lbl.setText(f"“{GeminiVoiceService.consent_phrase(code)}”")
        self.coordinator.save_config()

    def _toggle_sample_record(self, kind: str) -> None:
        self._apply_fields_to_config()
        if self.coordinator.recording_sample_kind == kind:
            self.coordinator.stop_sample_recording()
        else:
            self.coordinator.start_sample_recording(kind)

    def _apply_fields_to_config(self) -> None:
        cfg = self.coordinator.config
        cfg.provider = str(self.provider_combo.currentData() or ProviderID.GEMINI.value)

        cfg.gemini_api_key = self.gemini_key_edit.text().strip()
        cfg.gemini_model = self.gemini_model_edit.text().strip() or "gemini-3.5-live-translate-preview"

        cfg.qwen_api_key = self.qwen_key_edit.text().strip()
        cfg.qwen_model = self.qwen_model_combo.currentText().strip() or "qwen3.8-livetranslate-flash-realtime"
        cfg.qwen_region = str(self.qwen_region_combo.currentData() or "cn-beijing")
        cfg.qwen_workspace_id = self.qwen_workspace_edit.text().strip()
        cfg.qwen_custom_ws_url = self.qwen_custom_url_edit.text().strip()
        cfg.qwen_voice_clone_mode = str(self.qwen_clone_combo.currentData() or "once")
        cfg.qwen_voice = self.qwen_voice_edit.text().strip() or "Cherry"

        cfg.openai_api_key = self.openai_key_edit.text().strip()
        cfg.openai_model = self.openai_model_combo.currentText().strip() or "gpt-realtime-translate"
        cfg.openai_ws_url = self.openai_url_edit.text().strip() or "wss://api.openai.com/v1/realtime"
        cfg.openai_voice = self.openai_voice_edit.text().strip() or "alloy"

        cfg.doubao_app_key = self.doubao_app_edit.text().strip()
        cfg.doubao_access_key = self.doubao_access_edit.text().strip()
        cfg.doubao_resource_id = self.doubao_res_edit.text().strip() or "volc.service_type.10053"
        cfg.doubao_ws_url = self.doubao_url_edit.text().strip() or "wss://openspeech.bytedance.com/api/v4/ast/v2/translate"
        cfg.doubao_mode = str(self.doubao_mode_combo.currentData() or "s2s")

        cfg.custom_ws_url = self.custom_ws_edit.text().strip()
        cfg.custom_api_key = self.custom_key_edit.text().strip()
        cfg.custom_model = self.custom_model_edit.text().strip()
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

        cfg.display_mode = str(self.display_mode_combo.currentData() or SubtitleDisplayMode.BILINGUAL_TRANSLATION_FIRST.value)
        cfg.font_size = int(self.font_size_spin.value())
        cfg.hud_opacity = self.opacity_slider.value() / 100.0
        cfg.max_visible_segments = int(self.max_seg_spin.value())

    def _save_all_fields(self) -> None:
        self._apply_fields_to_config()
        self.coordinator.save_config(restart_if_needed=True)

    def _run_connection_test(self) -> None:
        self._apply_fields_to_config()
        self.coordinator.save_config()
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
        self.coordinator.save_config()
        self.tts_test_lbl.setText(self.coordinator.test_local_tts())
