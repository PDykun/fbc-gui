"""Категория «AI и плагины»: LLM, генерация обложек и озвучка TTS -> M4B."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIntValidator
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget

from core.i18n import tr
from ui.pages.settings.common import _is_true, _register_card, _register_row
from ui.theme import FormatComboBox, PillSelector, create_section_card


def _make_service_toggle_widget(selector, status_label):
    wrap = QWidget()
    lay = QHBoxLayout(wrap)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    status_label.setObjectName("RowDesc")
    lay.addWidget(status_label)
    lay.addWidget(selector)
    return wrap


def _build_ai_section(win, s_layout):
    from core.ai import DEFAULT_IMAGE_URLS, DEFAULT_LLM_URLS

    ai_on = lambda: _is_true(win, "ai_enabled", "false")  # noqa: E731
    llm_on = lambda: ai_on() and _is_true(win, "ai_llm_enabled", "false")  # noqa: E731
    img_on = lambda: ai_on() and _is_true(win, "ai_image_enabled", "false")  # noqa: E731
    tts_on = lambda: ai_on() and _is_true(win, "ai_tts_enabled", "false")  # noqa: E731
    cur_llm_prov = lambda: str(win.app_settings.get("ai_llm_provider", "ollama") or "ollama").strip().lower()  # noqa: E731
    cur_img_prov = lambda: str(win.app_settings.get("ai_image_provider", "comfyui") or "comfyui").strip().lower()  # noqa: E731

    # 1. Общие настройки AI
    title_gen = tr("settings.sec_ai_general")
    card_gen, l_gen = create_section_card(title_gen)
    _register_card(win, card_gen, "ai", title_gen)

    win.ai_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("ai_enabled", "false")),
        callback=lambda v: win.on_ai_setting_changed("ai_enabled", v),
    )
    _register_row(
        win, card_gen, "ai", l_gen,
        tr("settings.lbl_ai_enabled"),
        tr("settings.desc_ai_enabled"),
        win.ai_enabled_selector,
    )

    win.ai_allow_local_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("ai_allow_local_endpoints", "true")),
        callback=lambda v: win.on_ai_setting_changed("ai_allow_local_endpoints", v),
    )
    _register_row(
        win, card_gen, "ai", l_gen,
        tr("settings.lbl_ai_allow_local"),
        tr("settings.desc_ai_allow_local"),
        win.ai_allow_local_selector,
        cond=ai_on,
    )

    cache_widget = QWidget()
    cache_lay = QHBoxLayout(cache_widget)
    cache_lay.setContentsMargins(0, 0, 0, 0)
    cache_lay.setSpacing(8)
    win.lbl_ai_cache_stats = QLabel(tr("settings.ai_cache_stats", count=0, size="0 B"))
    win.lbl_ai_cache_stats.setObjectName("RowDesc")
    cache_lay.addWidget(win.lbl_ai_cache_stats)
    win.btn_ai_clear_cache = QPushButton(tr("settings.btn_ai_clear_cache"))
    win.btn_ai_clear_cache.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_clear_cache.clicked.connect(win.clear_ai_cache_clicked)
    cache_lay.addWidget(win.btn_ai_clear_cache)
    _register_row(
        win, card_gen, "ai", l_gen,
        tr("settings.lbl_ai_cache"),
        tr("settings.desc_ai_cache"),
        cache_widget,
        cond=ai_on,
    )
    s_layout.addWidget(card_gen)

    # 2. Языковая модель (LLM)
    title_llm = tr("settings.sec_ai_llm")
    card_llm, l_llm = create_section_card(title_llm)
    _register_card(win, card_llm, "ai", title_llm)

    win.ai_llm_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("ai_llm_enabled", "false")),
        callback=lambda v: win.on_ai_setting_changed("ai_llm_enabled", v),
    )
    win.lbl_ai_llm_status = QLabel("")
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_enabled"),
        tr("settings.desc_ai_llm_enabled"),
        _make_service_toggle_widget(win.ai_llm_enabled_selector, win.lbl_ai_llm_status),
        cond=ai_on,
    )

    win.ai_llm_provider_combo = FormatComboBox()
    win.ai_llm_provider_combo.setMinimumWidth(240)
    for lbl_k, val in (
        ("settings.opt_ai_llm_ollama", "ollama"),
        ("settings.opt_ai_llm_openai_compat", "openai_compat"),
        ("settings.opt_ai_llm_openai", "openai"),
        ("settings.opt_ai_llm_openrouter", "openrouter"),
        ("settings.opt_ai_llm_gemini", "gemini"),
    ):
        win.ai_llm_provider_combo.addItem(tr(lbl_k), val)
    llm_idx = win.ai_llm_provider_combo.findData(cur_llm_prov())
    win.ai_llm_provider_combo.setCurrentIndex(llm_idx if llm_idx >= 0 else 0)
    win.ai_llm_provider_combo.currentIndexChanged.connect(
        lambda idx: win.on_ai_setting_changed("ai_llm_provider", win.ai_llm_provider_combo.itemData(idx))
        if idx >= 0 and win.ai_llm_provider_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_provider"),
        tr("settings.desc_ai_llm_provider"),
        win.ai_llm_provider_combo,
        cond=llm_on,
    )

    win.ai_llm_url_edit = QLineEdit(str(win.app_settings.get("ai_llm_base_url", DEFAULT_LLM_URLS["ollama"])))
    win.ai_llm_url_edit.setPlaceholderText(DEFAULT_LLM_URLS["ollama"])
    win.ai_llm_url_edit.setMinimumWidth(260)
    win.ai_llm_url_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_llm_base_url", v))
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_url"),
        tr("settings.desc_ai_llm_url"),
        win.ai_llm_url_edit,
        cond=llm_on,
    )

    llm_model_widget = QWidget()
    llm_model_lay = QHBoxLayout(llm_model_widget)
    llm_model_lay.setContentsMargins(0, 0, 0, 0)
    llm_model_lay.setSpacing(8)
    win.ai_llm_model_edit = QLineEdit(str(win.app_settings.get("ai_llm_model", "")))
    win.ai_llm_model_edit.setPlaceholderText(tr("settings.ph_ai_llm_model"))
    win.ai_llm_model_edit.setMinimumWidth(190)
    win.ai_llm_model_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_llm_model", v))
    llm_model_lay.addWidget(win.ai_llm_model_edit, 1)
    win.btn_ai_llm_fetch_models = QPushButton(tr("settings.btn_ollama_models"))
    win.btn_ai_llm_fetch_models.setObjectName("SecondaryButton")
    win.btn_ai_llm_fetch_models.setProperty("variant", "secondary")
    win.btn_ai_llm_fetch_models.setToolTip(tr("settings.tip_ollama_models_llm"))
    win.btn_ai_llm_fetch_models.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_llm_fetch_models.clicked.connect(win.fetch_ai_llm_ollama_models_clicked)
    llm_model_lay.addWidget(win.btn_ai_llm_fetch_models)
    win.btn_ai_llm_pull_model = QPushButton(tr("settings.btn_ollama_pull"))
    win.btn_ai_llm_pull_model.setObjectName("SecondaryButton")
    win.btn_ai_llm_pull_model.setProperty("variant", "secondary")
    win.btn_ai_llm_pull_model.setToolTip(tr("settings.tip_ollama_pull_llm"))
    win.btn_ai_llm_pull_model.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_llm_pull_model.clicked.connect(win.pull_ai_llm_ollama_model_clicked)
    llm_model_lay.addWidget(win.btn_ai_llm_pull_model)
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_model"),
        tr("settings.desc_ai_llm_model"),
        llm_model_widget,
        cond=llm_on,
    )

    win.ai_llm_num_ctx_selector = PillSelector(
        [
            (tr("settings.opt_auto"), "auto"),
            ("2048", "2048"),
            ("4096", "4096"),
            ("8192", "8192"),
        ],
        default=str(win.app_settings.get("ai_llm_num_ctx", "auto") or "auto"),
        callback=lambda v: win.on_ai_setting_changed("ai_llm_num_ctx", v),
    )
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_num_ctx"),
        tr("settings.desc_ai_llm_num_ctx"),
        win.ai_llm_num_ctx_selector,
        cond=lambda: llm_on() and cur_llm_prov() == "ollama",
    )

    win.ai_llm_key_edit = QLineEdit(str(win.app_settings.get("ai_llm_api_key", "")))
    win.ai_llm_key_edit.setPlaceholderText(tr("settings.ph_ai_api_key"))
    win.ai_llm_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.ai_llm_key_edit.setMinimumWidth(240)
    win.ai_llm_key_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_llm_api_key", v))
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_key"),
        tr("settings.desc_ai_llm_key"),
        win.ai_llm_key_edit,
        cond=lambda: llm_on() and cur_llm_prov() != "ollama",
    )

    win.btn_ai_test_llm = QPushButton(tr("settings.btn_ai_test"))
    win.btn_ai_test_llm.setObjectName("SecondaryButton")
    win.btn_ai_test_llm.setProperty("variant", "secondary")
    win.btn_ai_test_llm.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_test_llm.clicked.connect(win.test_ai_llm_connection_clicked)
    _register_row(
        win, card_llm, "ai", l_llm,
        tr("settings.lbl_ai_llm_test"),
        tr("settings.desc_ai_llm_test"),
        win.btn_ai_test_llm,
        cond=llm_on,
    )
    s_layout.addWidget(card_llm)

    # 3. Генерация изображений (Cover Studio AI)
    title_img = tr("settings.sec_ai_image")
    card_img_ai, l_img_ai = create_section_card(title_img)
    _register_card(win, card_img_ai, "ai", title_img)

    win.ai_image_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("ai_image_enabled", "false")),
        callback=lambda v: win.on_ai_setting_changed("ai_image_enabled", v),
    )
    win.lbl_ai_image_status = QLabel("")
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_enabled"),
        tr("settings.desc_ai_image_enabled"),
        _make_service_toggle_widget(win.ai_image_enabled_selector, win.lbl_ai_image_status),
        cond=ai_on,
    )

    win.ai_image_provider_combo = FormatComboBox()
    win.ai_image_provider_combo.setMinimumWidth(240)
    for lbl_k, val in (
        ("settings.opt_ai_img_comfyui", "comfyui"),
        ("settings.opt_ai_img_flux", "comfyui_flux"),
        ("settings.opt_ai_img_a1111", "a1111"),
        ("settings.opt_ai_img_forge", "forge"),
        ("settings.opt_ai_img_openai", "openai_images"),
    ):
        win.ai_image_provider_combo.addItem(tr(lbl_k), val)
    img_idx = win.ai_image_provider_combo.findData(cur_img_prov())
    win.ai_image_provider_combo.setCurrentIndex(img_idx if img_idx >= 0 else 0)
    win.ai_image_provider_combo.currentIndexChanged.connect(
        lambda idx: win.on_ai_setting_changed("ai_image_provider", win.ai_image_provider_combo.itemData(idx))
        if idx >= 0 and win.ai_image_provider_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_provider"),
        tr("settings.desc_ai_image_provider"),
        win.ai_image_provider_combo,
        cond=img_on,
    )

    win.ai_image_url_edit = QLineEdit(str(win.app_settings.get("ai_image_base_url", DEFAULT_IMAGE_URLS["comfyui"])))
    win.ai_image_url_edit.setPlaceholderText(DEFAULT_IMAGE_URLS["comfyui"])
    win.ai_image_url_edit.setMinimumWidth(260)
    win.ai_image_url_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_image_base_url", v))
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_url"),
        tr("settings.desc_ai_image_url"),
        win.ai_image_url_edit,
        cond=img_on,
    )

    img_model_widget = QWidget()
    img_model_lay = QHBoxLayout(img_model_widget)
    img_model_lay.setContentsMargins(0, 0, 0, 0)
    img_model_lay.setSpacing(8)
    win.ai_image_model_edit = QLineEdit(str(win.app_settings.get("ai_image_model", "")))
    win.ai_image_model_edit.setPlaceholderText(tr("settings.ph_ai_image_model"))
    win.ai_image_model_edit.setMinimumWidth(190)
    win.ai_image_model_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_image_model", v))
    img_model_lay.addWidget(win.ai_image_model_edit, 1)
    win.btn_ai_image_fetch_models = QPushButton(tr("settings.btn_ai_image_models"))
    win.btn_ai_image_fetch_models.setObjectName("SecondaryButton")
    win.btn_ai_image_fetch_models.setProperty("variant", "secondary")
    win.btn_ai_image_fetch_models.setToolTip(tr("settings.tip_ai_image_models"))
    win.btn_ai_image_fetch_models.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_image_fetch_models.clicked.connect(win.fetch_ai_image_models_clicked)
    img_model_lay.addWidget(win.btn_ai_image_fetch_models)
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_model"),
        tr("settings.desc_ai_image_model"),
        img_model_widget,
        cond=img_on,
    )

    win.ai_image_timeout_edit = QLineEdit(str(win.app_settings.get("ai_image_timeout_sec", "600")))
    win.ai_image_timeout_edit.setPlaceholderText("600")
    win.ai_image_timeout_edit.setValidator(QIntValidator(0, 86400, win.ai_image_timeout_edit))
    win.ai_image_timeout_edit.setFixedWidth(96)
    win.ai_image_timeout_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.ai_image_timeout_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_image_timeout_sec", v))
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_timeout"),
        tr("settings.desc_ai_image_timeout"),
        win.ai_image_timeout_edit,
        cond=img_on,
    )

    win.ai_image_key_edit = QLineEdit(str(win.app_settings.get("ai_image_api_key", "")))
    win.ai_image_key_edit.setPlaceholderText(tr("settings.ph_ai_api_key"))
    win.ai_image_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    win.ai_image_key_edit.setMinimumWidth(240)
    win.ai_image_key_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_image_api_key", v))
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_key"),
        tr("settings.desc_ai_image_key"),
        win.ai_image_key_edit,
        cond=lambda: img_on() and cur_img_prov() == "openai_images",
    )

    win.btn_ai_test_image = QPushButton(tr("settings.btn_ai_test"))
    win.btn_ai_test_image.setObjectName("SecondaryButton")
    win.btn_ai_test_image.setProperty("variant", "secondary")
    win.btn_ai_test_image.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_test_image.clicked.connect(win.test_ai_image_connection_clicked)
    _register_row(
        win, card_img_ai, "ai", l_img_ai,
        tr("settings.lbl_ai_image_test"),
        tr("settings.desc_ai_image_test"),
        win.btn_ai_test_image,
        cond=img_on,
    )
    s_layout.addWidget(card_img_ai)

    # 4. Озвучка в аудиокнигу (TTS -> M4B)
    from core.ai import DEFAULT_TTS_URLS, OPENAI_COMPAT_TTS_ENGINES, TTS_BITRATES

    cur_tts_eng = lambda: str(win.app_settings.get("ai_tts_engine", "kokoro") or "kokoro").strip().lower()  # noqa: E731
    title_tts = tr("settings.sec_ai_tts")
    card_tts, l_tts = create_section_card(title_tts)
    _register_card(win, card_tts, "ai", title_tts)

    win.ai_tts_enabled_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("ai_tts_enabled", "false")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_enabled", v),
    )
    win.lbl_ai_tts_status = QLabel("")
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_enabled"),
        tr("settings.desc_ai_tts_enabled"),
        _make_service_toggle_widget(win.ai_tts_enabled_selector, win.lbl_ai_tts_status),
        cond=ai_on,
    )

    win.ai_tts_engine_combo = FormatComboBox()
    win.ai_tts_engine_combo.setMinimumWidth(260)
    for lbl_k, val in (
        ("settings.opt_ai_tts_kokoro", "kokoro"),
        ("settings.opt_ai_tts_qwen3", "qwen3_tts"),
        ("settings.opt_ai_tts_f5", "f5_tts"),
        ("settings.opt_ai_tts_chatterbox", "chatterbox"),
        ("settings.opt_ai_tts_xtts_v2", "xtts_v2"),
        ("settings.opt_ai_tts_ollama", "ollama_tts"),
        ("settings.opt_ai_tts_piper", "piper"),
        ("settings.opt_ai_tts_silero", "silero"),
        ("settings.opt_ai_tts_edge", "edge_tts"),
        ("settings.opt_ai_tts_system", "system"),
    ):
        win.ai_tts_engine_combo.addItem(tr(lbl_k), val)
    tts_idx = win.ai_tts_engine_combo.findData(cur_tts_eng())
    win.ai_tts_engine_combo.setCurrentIndex(tts_idx if tts_idx >= 0 else 0)
    win.ai_tts_engine_combo.currentIndexChanged.connect(
        lambda idx: win.on_ai_setting_changed("ai_tts_engine", win.ai_tts_engine_combo.itemData(idx))
        if idx >= 0 and win.ai_tts_engine_combo.itemData(idx)
        else None
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_engine"),
        tr("settings.desc_ai_tts_engine"),
        win.ai_tts_engine_combo,
        cond=tts_on,
    )

    win.lbl_ai_tts_ollama_note = QLabel(tr("settings.ai_tts_ollama_lang_badge"))
    win.lbl_ai_tts_ollama_note.setObjectName("RowDesc")
    win.lbl_ai_tts_ollama_note.setToolTip(tr("settings.desc_ai_tts_ollama_note"))
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_ollama_note"),
        tr("settings.desc_ai_tts_ollama_note"),
        win.lbl_ai_tts_ollama_note,
        cond=lambda: tts_on() and cur_tts_eng() == "ollama_tts",
    )

    win.ai_tts_url_edit = QLineEdit(str(win.app_settings.get("ai_tts_base_url", DEFAULT_TTS_URLS["kokoro"])))
    win.ai_tts_url_edit.setPlaceholderText(DEFAULT_TTS_URLS.get(cur_tts_eng(), DEFAULT_TTS_URLS["kokoro"]))
    win.ai_tts_url_edit.setMinimumWidth(260)
    win.ai_tts_url_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_tts_base_url", v))
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_url"),
        tr("settings.desc_ai_tts_url"),
        win.ai_tts_url_edit,
        cond=lambda: tts_on() and cur_tts_eng() in (*OPENAI_COMPAT_TTS_ENGINES, "ollama_tts", "silero"),
    )

    tts_voice_widget = QWidget()
    tts_voice_lay = QHBoxLayout(tts_voice_widget)
    tts_voice_lay.setContentsMargins(0, 0, 0, 0)
    tts_voice_lay.setSpacing(8)
    win.ai_tts_voice_edit = QLineEdit(str(win.app_settings.get("ai_tts_voice", "")))
    win.ai_tts_voice_edit.setPlaceholderText(tr("settings.ph_ai_tts_voice"))
    win.ai_tts_voice_edit.setMinimumWidth(190)
    win.ai_tts_voice_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_tts_voice", v))
    tts_voice_lay.addWidget(win.ai_tts_voice_edit, 1)
    win.btn_ai_tts_fetch_voices = QPushButton(tr("settings.btn_ai_tts_fetch_voices"))
    win.btn_ai_tts_fetch_voices.setObjectName("SecondaryButton")
    win.btn_ai_tts_fetch_voices.setProperty("variant", "secondary")
    win.btn_ai_tts_fetch_voices.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_tts_fetch_voices.clicked.connect(win.fetch_ai_tts_voices_clicked)
    tts_voice_lay.addWidget(win.btn_ai_tts_fetch_voices)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_voice"),
        tr("settings.desc_ai_tts_voice"),
        tts_voice_widget,
        cond=tts_on,
    )

    tts_clone_widget = QWidget()
    tts_clone_lay = QHBoxLayout(tts_clone_widget)
    tts_clone_lay.setContentsMargins(0, 0, 0, 0)
    tts_clone_lay.setSpacing(8)
    cur_prof = str(win.app_settings.get("ai_tts_voice_profile") or "").strip()
    win.lbl_ai_tts_voice_profile = QLabel(
        tr("settings.ai_tts_profile_active", slug=cur_prof) if cur_prof else tr("settings.ai_tts_profile_none")
    )
    win.lbl_ai_tts_voice_profile.setObjectName("RowDesc")
    tts_clone_lay.addWidget(win.lbl_ai_tts_voice_profile, 1)
    win.btn_ai_tts_voice_profiles = QPushButton(tr("settings.btn_ai_tts_voice_profiles"))
    win.btn_ai_tts_voice_profiles.setObjectName("SecondaryButton")
    win.btn_ai_tts_voice_profiles.setProperty("variant", "secondary")
    win.btn_ai_tts_voice_profiles.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_tts_voice_profiles.clicked.connect(win.manage_ai_tts_voice_profiles_clicked)
    tts_clone_lay.addWidget(win.btn_ai_tts_voice_profiles)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_voice_profile"),
        tr("settings.desc_ai_tts_voice_profile"),
        tts_clone_widget,
        cond=lambda: tts_on() and cur_tts_eng() in ("qwen3_tts", "f5_tts", "chatterbox", "xtts_v2"),
    )

    win.ai_tts_instruct_edit = QLineEdit(str(win.app_settings.get("ai_tts_instruct", "")))
    win.ai_tts_instruct_edit.setPlaceholderText(tr("settings.ph_ai_tts_instruct"))
    win.ai_tts_instruct_edit.setMinimumWidth(260)
    win.ai_tts_instruct_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_tts_instruct", v))
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_instruct"),
        tr("settings.desc_ai_tts_instruct"),
        win.ai_tts_instruct_edit,
        cond=lambda: tts_on() and cur_tts_eng() == "qwen3_tts",
    )

    cb_params_widget = QWidget()
    cb_params_lay = QHBoxLayout(cb_params_widget)
    cb_params_lay.setContentsMargins(0, 0, 0, 0)
    cb_params_lay.setSpacing(8)
    cb_params_lay.addWidget(QLabel(tr("settings.lbl_ai_tts_exaggeration")))
    win.ai_tts_exag_edit = QLineEdit(str(win.app_settings.get("ai_tts_exaggeration", "0.5")))
    win.ai_tts_exag_edit.setFixedWidth(64)
    win.ai_tts_exag_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.ai_tts_exag_edit.textEdited.connect(lambda v: win.on_ai_setting_changed("ai_tts_exaggeration", v))
    cb_params_lay.addWidget(win.ai_tts_exag_edit)
    cb_params_lay.addWidget(QLabel(tr("settings.lbl_ai_tts_cfg_weight")))
    win.ai_tts_cfg_edit = QLineEdit(str(win.app_settings.get("ai_tts_cfg_weight", "0.5")))
    win.ai_tts_cfg_edit.setFixedWidth(64)
    win.ai_tts_cfg_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    win.ai_tts_cfg_edit.textEdited.connect(lambda v: win.on_ai_setting_changed("ai_tts_cfg_weight", v))
    cb_params_lay.addWidget(win.ai_tts_cfg_edit)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_chatterbox_params"),
        tr("settings.desc_ai_tts_chatterbox_params"),
        cb_params_widget,
        cond=lambda: tts_on() and cur_tts_eng() == "chatterbox",
    )

    tts_model_widget = QWidget()
    tts_model_lay = QHBoxLayout(tts_model_widget)
    tts_model_lay.setContentsMargins(0, 0, 0, 0)
    tts_model_lay.setSpacing(8)
    win.ai_tts_model_edit = QLineEdit(str(win.app_settings.get("ai_tts_model", "")))
    win.ai_tts_model_edit.setPlaceholderText(tr("settings.ph_ai_tts_model"))
    win.ai_tts_model_edit.setMinimumWidth(190)
    win.ai_tts_model_edit.textChanged.connect(lambda v: win.on_ai_setting_changed("ai_tts_model", v))
    tts_model_lay.addWidget(win.ai_tts_model_edit, 1)
    win.btn_ai_tts_fetch_models = QPushButton(tr("settings.btn_ollama_models"))
    win.btn_ai_tts_fetch_models.setObjectName("SecondaryButton")
    win.btn_ai_tts_fetch_models.setProperty("variant", "secondary")
    win.btn_ai_tts_fetch_models.setToolTip(tr("settings.tip_ollama_models_tts"))
    win.btn_ai_tts_fetch_models.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_tts_fetch_models.clicked.connect(win.fetch_ai_tts_ollama_models_clicked)
    tts_model_lay.addWidget(win.btn_ai_tts_fetch_models)
    win.btn_ai_tts_pull_model = QPushButton(tr("settings.btn_ollama_pull"))
    win.btn_ai_tts_pull_model.setObjectName("SecondaryButton")
    win.btn_ai_tts_pull_model.setProperty("variant", "secondary")
    win.btn_ai_tts_pull_model.setToolTip(tr("settings.tip_ollama_pull_tts"))
    win.btn_ai_tts_pull_model.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_tts_pull_model.clicked.connect(win.pull_ai_tts_ollama_model_clicked)
    tts_model_lay.addWidget(win.btn_ai_tts_pull_model)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_model"),
        tr("settings.desc_ai_tts_model"),
        tts_model_widget,
        cond=lambda: tts_on() and cur_tts_eng() in (*OPENAI_COMPAT_TTS_ENGINES, "ollama_tts", "piper"),
    )

    win.ai_tts_bitrate_selector = PillSelector(
        [(b, b) for b in TTS_BITRATES],
        default=str(win.app_settings.get("ai_tts_bitrate", "64k")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_bitrate", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_bitrate"),
        tr("settings.desc_ai_tts_bitrate"),
        win.ai_tts_bitrate_selector,
        cond=tts_on,
    )

    win.ai_tts_mode_selector = PillSelector(
        [
            (tr("settings.opt_ai_tts_mode_standard"), "standard"),
            (tr("settings.opt_ai_tts_mode_pro"), "professional"),
        ],
        default=str(win.app_settings.get("ai_tts_mode", "standard") or "standard"),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_mode", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_mode"),
        tr("settings.desc_ai_tts_mode"),
        win.ai_tts_mode_selector,
        cond=tts_on,
    )

    win.ai_tts_norm_ru_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("ai_tts_normalize_ru", "true")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_normalize_ru", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_normalize_ru"),
        tr("settings.desc_ai_tts_normalize_ru"),
        win.ai_tts_norm_ru_selector,
        cond=tts_on,
    )

    win.ai_tts_ruaccent_selector = PillSelector(
        [(tr("settings.opt_off"), "false"), (tr("settings.opt_on"), "true")],
        default=str(win.app_settings.get("ai_tts_ruaccent", "false")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_ruaccent", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_ruaccent"),
        tr("settings.desc_ai_tts_ruaccent"),
        win.ai_tts_ruaccent_selector,
        cond=lambda: tts_on() and _is_true(win, "ai_tts_normalize_ru", "true"),
    )

    win.ai_tts_loudnorm_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("ai_tts_loudnorm", "true")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_loudnorm", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_loudnorm"),
        tr("settings.desc_ai_tts_loudnorm"),
        win.ai_tts_loudnorm_selector,
        cond=tts_on,
    )

    win.ai_tts_resume_selector = PillSelector(
        [(tr("settings.opt_on"), "true"), (tr("settings.opt_off"), "false")],
        default=str(win.app_settings.get("ai_tts_resume_enabled", "true")),
        callback=lambda v: win.on_ai_setting_changed("ai_tts_resume_enabled", v),
    )
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_resume"),
        tr("settings.desc_ai_tts_resume"),
        win.ai_tts_resume_selector,
        cond=tts_on,
    )

    win.btn_ai_tts_setup = QPushButton(tr("settings.btn_ai_tts_setup"))
    win.btn_ai_tts_setup.setObjectName("SecondaryButton")
    win.btn_ai_tts_setup.setProperty("variant", "secondary")
    win.btn_ai_tts_setup.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_tts_setup.clicked.connect(win.open_ai_tts_setup_clicked)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_setup"),
        tr("settings.desc_ai_tts_setup"),
        win.btn_ai_tts_setup,
        cond=tts_on,
    )

    win.btn_ai_test_tts = QPushButton(tr("settings.btn_ai_test"))
    win.btn_ai_test_tts.setObjectName("SecondaryButton")
    win.btn_ai_test_tts.setProperty("variant", "secondary")
    win.btn_ai_test_tts.setCursor(Qt.CursorShape.PointingHandCursor)
    win.btn_ai_test_tts.clicked.connect(win.test_ai_tts_connection_clicked)
    _register_row(
        win, card_tts, "ai", l_tts,
        tr("settings.lbl_ai_tts_test"),
        tr("settings.desc_ai_tts_test"),
        win.btn_ai_test_tts,
        cond=tts_on,
    )
    s_layout.addWidget(card_tts)

    if hasattr(win, "refresh_ai_cache_stats_label"):
        win.refresh_ai_cache_stats_label()
    if hasattr(win, "refresh_ai_status_badges"):
        win.refresh_ai_status_badges()
    if hasattr(win, "refresh_ai_ollama_controls"):
        win.refresh_ai_ollama_controls()
