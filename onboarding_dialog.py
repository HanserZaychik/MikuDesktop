"""首次启动上手引导：展示桌面高频玩法，提供桌宠手感预览与可选在线 AI 折叠配置。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app_paths import app_root
from chat_panel import API_PROVIDER_PRESETS, STYLE
from cn_cities_geo import lookup_city
from miku_core.contracts import controller_settings
from miku_services.voice_text_and_pack import VoicePackCatalog
from seasonal import location_input
from settings_widgets import (
    ElidedComboBox,
    _AutoHeightLabel,
    ensure_ui_icons_registered,
    install_no_wheel_guard,
)
from skin_manifest import available_skins_dict, is_skin_available

ROOT = app_root()

_ONBOARDING_STYLE = STYLE + """
QDialog#onboardingDialog { background: #f5faf7; }
QScrollArea#onboardingScroll, QWidget#onboardingScrollBody {
    background: transparent;
    border: 0;
}
QDialog#onboardingDialog QLineEdit {
    padding: 5px 10px;
}
QFrame#guideCard {
    background: #ffffff;
    border: 1px solid #dceae2;
    border-radius: 12px;
}
QLabel#cardStep {
    color: #2c6d5e;
    font-size: 13px;
    font-weight: 700;
}
QLabel#guideLead {
    color: #5b7c73;
    font-size: 12px;
}
QFrame#playTile {
    background: #f4faf7;
    border: 1px solid #e0eee7;
    border-radius: 9px;
}
QLabel#playTileTitle {
    color: #245c50;
    font-size: 12px;
    font-weight: 700;
    background: transparent;
}
QLabel#playTileDesc {
    color: #54746c;
    font-size: 11px;
    background: transparent;
}
QPushButton#aiToggleBtn {
    background: #f0f8f4;
    border: 1px solid #d5e7de;
    border-radius: 8px;
    padding: 6px 10px;
    text-align: left;
    font-size: 12px;
    font-weight: 600;
    color: #2b675a;
}
QPushButton#aiToggleBtn:hover {
    background: #e3f2ea;
    border-color: #9dc9b9;
}
QPushButton#aiToggleBtn:checked {
    background: #e7f4ee;
    border-color: #88bda9;
    color: #22584c;
}
QPushButton#presetChip[active="true"] {
    background: #397e6e;
    border-color: #2f6c5d;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#presetChip[active="true"]:hover {
    background: #2f6c5d;
}
"""

_ONBOARDING_PRESET_KEYS = ("deepseek", "qwen", "ollama", "openai", "siliconflow")

_PLAY_GUIDE_ITEMS = (
    ("轻点摸头 / 拖拽", "摸头会有小反应，拖到窗口标题栏或任务栏上就能坐下"),
    ("右键菜单与换装", "右键可切换花间汉服、明制冬装、居家睡衣与节日装扮"),
    ("随时聊天", "双击 Miku 或按 Ctrl+Alt+M，离线也能聊天、发表情包、听语音"),
    ("专注书桌与白噪音", "打开番茄钟陪读，自由搭配雨声、炉火等 5 轨白噪音"),
    ("鼠标一键穿透", "工作或游戏时按 Ctrl+Alt+P 开启穿透，鼠标靠近自动淡出"),
    ("听歌自动联动", "打开常用桌面音乐软件放歌，Miku 会自动跟着节拍律动"),
)

_ONBOARDING_SKIN_LABELS = {
    "auto": "按季节昼夜自动换装",
    "kimono": "花间汉服",
    "winter_hanfu": "明制冬装",
    "pajama": "居家睡衣",
}

_AI_TOGGLE_COLLAPSED_TEXT = "▶ 已有在线 AI 接口？点这里顺便配置（可选）"
_AI_TOGGLE_EXPANDED_TEXT = "▼ 收起在线 AI 接口配置"
_WELCOME_BUBBLE_TEXT = (
    "你好呀，以后就在桌面陪着你啦♪ "
    "轻摸我的头、双击打开聊天，或者把我拖到窗口标题栏上坐着试试看吧～"
)


def _resolve_onboarding_assets_dir(controller) -> Path:
    ctrl_assets = getattr(controller, "assets_dir", None)
    if ctrl_assets is not None:
        return Path(ctrl_assets)
    pet = getattr(controller, "pet", None)
    pipeline = getattr(pet, "skin_pipeline", None) if pet is not None else None
    pipe_assets = getattr(pipeline, "assets_dir", None) if pipeline is not None else None
    if pipe_assets is not None:
        return Path(pipe_assets)
    return ROOT / "assets"


def _detect_onboarding_voice_pack(controller, assets_dir: Path) -> bool:
    explicit_assets = getattr(controller, "assets_dir", None)
    vm = getattr(controller, "voice_manager", None)
    if explicit_assets is not None:
        target_pack_dir = Path(explicit_assets) / "voice_pack"
        if vm is not None:
            vm_pack_dir = getattr(vm, "pack_dir", None)
            catalog = getattr(vm, "catalog", None)
            has_clips = getattr(catalog, "has_clips", None)
            if vm_pack_dir is not None and callable(has_clips):
                try:
                    if Path(vm_pack_dir).resolve() == target_pack_dir.resolve():
                        return bool(has_clips())
                except OSError:
                    pass
        return VoicePackCatalog(target_pack_dir).has_clips()
    if vm is not None:
        catalog = getattr(vm, "catalog", None)
        has_clips = getattr(catalog, "has_clips", None)
        if callable(has_clips):
            return bool(has_clips())
    return VoicePackCatalog(assets_dir / "voice_pack").has_clips()


def _build_play_guide_items(*, has_pajama: bool, has_voice_pack: bool) -> tuple[tuple[str, str], ...]:
    items: list[tuple[str, str]] = []
    for title, desc in _PLAY_GUIDE_ITEMS:
        adj_desc = desc
        if not has_pajama:
            adj_desc = adj_desc.replace("、居家睡衣", "").replace("居家睡衣", "")
        if not has_voice_pack:
            adj_desc = adj_desc.replace("、听语音", "")
        items.append((title, adj_desc))
    return tuple(items)


def should_show_onboarding(store, args) -> bool:
    """仅当普通全新启动且尚未完成首次向导时返回 True。"""
    if store is None or args is None:
        return False
    if args.smoke_test:
        return False
    if args.offline:
        return False
    if store.established:
        return False
    settings = store.settings
    if isinstance(settings, dict) and settings.get("onboarding_done"):
        return False
    return True


def _available_screen_height(widget: QWidget) -> int:
    """获取当前窗口所在屏幕的可用逻辑高度（无屏幕时返回 0）。"""
    screen = widget.screen() or QGuiApplication.primaryScreen()
    return screen.availableGeometry().height() if screen is not None else 0


class OnboardingDialog(QDialog):
    """首次启动上手引导（玩法速览 / 桌面手感与装扮 / 可折叠可选在线 AI）。"""

    should_show_onboarding = staticmethod(should_show_onboarding)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        ensure_ui_icons_registered()
        self.controller = controller
        settings = controller_settings(controller)
        assets_dir = _resolve_onboarding_assets_dir(controller)
        has_pajama = is_skin_available("pajama", assets_dir)
        has_voice_pack = _detect_onboarding_voice_pack(controller, assets_dir)
        self._assets_dir = assets_dir
        self._has_pajama = has_pajama
        self._has_voice_pack = has_voice_pack
        self._initial_size = int(settings.get("size", 270))
        self._initial_skin = str(settings.get("skin", "auto") or "auto")
        self._skin_changed = False
        self.skipped = False
        self._finalized = False
        self.last_city_match = None
        self._selected_preset = ""

        self.setObjectName("onboardingDialog")
        self.setWindowTitle("欢迎来到 Miku · 上手引导")
        self.setStyleSheet(_ONBOARDING_STYLE)
        self.setMinimumSize(500, 480)
        default_height = 680
        avail_h = _available_screen_height(self)
        if avail_h > 0:
            default_height = max(self.minimumHeight(), min(default_height, avail_h - 40))
        self.resize(540, default_height)
        ico = QIcon(str(ROOT / "assets" / "miku.ico"))
        if not ico.isNull():
            self.setWindowIcon(ico)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 14, 20, 14)
        outer.setSpacing(8)

        # ---- 温和欢迎抬头（固定顶部不滚动） ----
        header = QHBoxLayout()
        header.setSpacing(12)
        self.avatar_label = QLabel()
        if not ico.isNull():
            self.avatar_label.setPixmap(ico.pixmap(52, 52))
        header.addWidget(self.avatar_label)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        eyebrow = QLabel("MIKU · 欢迎来到桌面")
        eyebrow.setObjectName("eyebrow")
        title = QLabel("你好呀，我是初音未来♪")
        title.setObjectName("title")
        lead = _AutoHeightLabel(
            "以后就在屏幕一角安静陪着你啦。先看看几个顺手的小玩法，下面的配置都可以留空直接开始。"
        )
        lead.setObjectName("guideLead")
        titles.addWidget(eyebrow)
        titles.addWidget(title)
        titles.addWidget(lead)
        header.addLayout(titles, 1)
        outer.addLayout(header)

        # ---- 中部三张引导卡片放入无边框滚动区，避免 150% DPI 低逻辑高度下压扁输入框 ----
        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("onboardingScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        cards_body = QWidget()
        cards_body.setObjectName("onboardingScrollBody")
        cards_layout = QVBoxLayout(cards_body)
        cards_layout.setContentsMargins(0, 2, 4, 2)
        cards_layout.setSpacing(8)

        # ---- 卡片 ①：进来怎么玩（2 列 × 3 行高频玩法网格） ----
        play_card = self._make_card("① 进来怎么玩")
        play_layout = play_card.layout()
        play_grid = QGridLayout()
        play_grid.setContentsMargins(0, 1, 0, 0)
        play_grid.setSpacing(6)
        play_grid.setColumnStretch(0, 1)
        play_grid.setColumnStretch(1, 1)
        for idx, (item_title, item_desc) in enumerate(
            _build_play_guide_items(has_pajama=has_pajama, has_voice_pack=has_voice_pack)
        ):
            tile = self._make_play_tile(item_title, item_desc)
            play_grid.addWidget(tile, idx // 2, idx % 2)
        play_layout.addLayout(play_grid)
        cards_layout.addWidget(play_card)

        # ---- 卡片 ②：挑个舒服的桌面手感（大小 + 装扮 + 可选城市天气） ----
        feel_card = self._make_card("② 挑个舒服的桌面手感")
        feel_layout = feel_card.layout()
        feel_form = QFormLayout()
        feel_form.setContentsMargins(0, 1, 0, 0)
        feel_form.setHorizontalSpacing(10)
        feel_form.setVerticalSpacing(7)
        feel_form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        feel_form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        size_row = QHBoxLayout()
        size_row.setContentsMargins(0, 0, 0, 0)
        size_row.setSpacing(8)
        self.size_slider = QSlider(Qt.Horizontal)
        self.size_slider.setRange(160, 440)
        self.size_slider.setValue(max(160, min(440, self._initial_size)))
        self.size_slider.setAccessibleName("桌宠大小滑块")
        self.size_value_label = QLabel()
        self.size_value_label.setMinimumWidth(116)
        self.size_value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.size_slider.valueChanged.connect(self._on_size_changed)
        size_row.addWidget(self.size_slider, 1)
        size_row.addWidget(self.size_value_label)
        self._update_size_label(self.size_slider.value())
        feel_form.addRow("桌宠大小", size_row)

        self.skin_choice = ElidedComboBox()
        self.skin_choice.setAccessibleName("装扮偏好")
        self.skin_choice.setMinimumHeight(34)
        self.skin_choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.skin_choice.setMinimumContentsLength(8)
        self.skin_choice.setMinimumWidth(0)
        self.skin_choice.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        skin_labels = dict(_ONBOARDING_SKIN_LABELS)
        if not has_pajama:
            skin_labels["auto"] = "按季节自动换装"
        for skin_key, default_label in available_skins_dict(assets_dir).items():
            label = skin_labels.get(skin_key, default_label)
            self.skin_choice.addItem(label, skin_key)
        init_skin_idx = self.skin_choice.findData(self._initial_skin)
        self.skin_choice.setCurrentIndex(init_skin_idx if init_skin_idx >= 0 else 0)
        self.skin_choice.currentIndexChanged.connect(self._on_skin_changed)
        feel_form.addRow("装扮偏好", self.skin_choice)

        city_col = QVBoxLayout()
        city_col.setContentsMargins(0, 0, 0, 0)
        city_col.setSpacing(3)
        self.city_edit = QLineEdit(str(settings.get("weather_place", "") or ""))
        self.city_edit.setMinimumHeight(34)
        self.city_edit.setMaxLength(100)
        self.city_edit.setPlaceholderText("输入中国省市区县，如 北京、杭州余杭、成都（可留空跳过）")
        self.city_edit.textChanged.connect(self._on_city_changed)
        self.city_match_label = _AutoHeightLabel()
        city_col.addWidget(self.city_edit)
        city_col.addWidget(self.city_match_label)
        self._on_city_changed(self.city_edit.text())
        feel_form.addRow("所在城市", city_col)

        feel_layout.addLayout(feel_form)
        cards_layout.addWidget(feel_card)

        # ---- 卡片 ③：离线开箱即用 · 在线 AI 对话（默认折叠降压） ----
        ai_card = self._make_card("③ 离线开箱即用 · 在线 AI 对话（可选）")
        ai_layout = ai_card.layout()
        ai_sub_text = (
            "什么都不填直接点「开始陪伴」，就能离线聊天、发表情包、听初音离线语音、用番茄钟和听歌联动。"
            if has_voice_pack
            else "什么都不填直接点「开始陪伴」，就能离线聊天、发表情包、用番茄钟和听歌联动。"
        )
        ai_sub = _AutoHeightLabel(ai_sub_text)
        ai_sub.setObjectName("hint")
        ai_layout.addWidget(ai_sub)

        self.ai_toggle_button = QPushButton(_AI_TOGGLE_COLLAPSED_TEXT)
        self.ai_toggle_button.setObjectName("aiToggleBtn")
        self.ai_toggle_button.setCheckable(True)
        self.ai_toggle_button.setCursor(Qt.PointingHandCursor)
        ai_layout.addWidget(self.ai_toggle_button)

        self.ai_config_box = QWidget()
        ai_box_layout = QVBoxLayout(self.ai_config_box)
        ai_box_layout.setContentsMargins(0, 4, 0, 0)
        ai_box_layout.setSpacing(7)

        preset_grid = QGridLayout()
        preset_grid.setContentsMargins(0, 0, 0, 2)
        preset_grid.setSpacing(6)
        self.preset_buttons: dict[str, QPushButton] = {}
        for idx, key in enumerate(_ONBOARDING_PRESET_KEYS):
            spec = API_PROVIDER_PRESETS[key]
            btn = QPushButton(spec["label"])
            btn.setObjectName("presetChip")
            btn.setProperty("active", False)
            btn.clicked.connect(lambda _checked=False, k=key: self.apply_preset(k))
            self.preset_buttons[key] = btn
            preset_grid.addWidget(btn, idx // 3, idx % 3)
        ai_box_layout.addLayout(preset_grid)

        ai_form = QFormLayout()
        ai_form.setContentsMargins(0, 0, 0, 0)
        ai_form.setVerticalSpacing(7)
        ai_form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        self.api_base_url = QLineEdit(str(settings.get("api_base_url", "") or ""))
        self.api_base_url.setMinimumHeight(34)
        self.api_base_url.resize(self.api_base_url.width(), 34)
        self.api_base_url.setPlaceholderText("API 地址，如 https://api.deepseek.com/v1（可留空）")
        ai_form.addRow("接口地址", self.api_base_url)

        self.api_model = QLineEdit(str(settings.get("api_model", "") or ""))
        self.api_model.setMinimumHeight(34)
        self.api_model.resize(self.api_model.width(), 34)
        self.api_model.setPlaceholderText("模型名，如 deepseek-chat / qwen-plus / qwen2.5:7b")
        ai_form.addRow("模型名称", self.api_model)

        self.api_key = QLineEdit(str(settings.get("api_key", "") or ""))
        self.api_key.setMinimumHeight(34)
        self.api_key.resize(self.api_key.width(), 34)
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("填写你的 API Key（本地 Ollama 或稍后配置可留空）")
        self.api_key_toggle = QPushButton("显示")
        self.api_key_toggle.setObjectName("clearChip")
        self.api_key_toggle.setCheckable(True)
        self.api_key_toggle.toggled.connect(self._toggle_key_visibility)
        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        key_row.addWidget(self.api_key, 1)
        key_row.addWidget(self.api_key_toggle)
        ai_form.addRow("API Key", key_row)
        ai_box_layout.addLayout(ai_form)

        self.api_hint_label = _AutoHeightLabel(
            "密钥仅保存在本机 data/settings.json（Windows 自动加密）。"
        )
        self.api_hint_label.setObjectName("hint")
        ai_box_layout.addWidget(self.api_hint_label)
        ai_layout.addWidget(self.ai_config_box)

        has_existing_ai = bool(
            str(settings.get("api_base_url", "") or "").strip()
            or str(settings.get("api_key", "") or "").strip()
        )
        self.ai_toggle_button.toggled.connect(self._set_ai_config_expanded)
        self._set_ai_config_expanded(has_existing_ai)

        cards_layout.addWidget(ai_card)
        cards_layout.addStretch(1)

        self.scroll_area.setWidget(cards_body)
        outer.addWidget(self.scroll_area, 1)

        # ---- 底部主次操作栏（固定底部不滚动） ----
        self.error_label = _AutoHeightLabel()
        self.error_label.setStyleSheet("color: #b4473a; font-size: 12px;")
        self.error_label.hide()
        outer.addWidget(self.error_label)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.skip_button = QPushButton("先直接开始")
        self.skip_button.setToolTip("保留默认离线陪伴配置直接启动，之后随时可在「陪伴设置」里调整")
        self.skip_button.clicked.connect(self.skip_onboarding)
        self.finish_button = QPushButton("开始陪伴")
        self.finish_button.setObjectName("primary")
        self.finish_button.setDefault(True)
        self.finish_button.clicked.connect(self.complete_onboarding)
        actions.addWidget(self.skip_button)
        actions.addStretch(1)
        actions.addWidget(self.finish_button)
        outer.addLayout(actions)
        install_no_wheel_guard(self)

    @staticmethod
    def _make_card(title: str) -> QFrame:
        card = QFrame()
        card.setObjectName("guideCard")
        box = QVBoxLayout(card)
        box.setContentsMargins(13, 9, 13, 10)
        box.setSpacing(6)
        label = QLabel(title)
        label.setObjectName("cardStep")
        box.addWidget(label)
        return card

    @staticmethod
    def _make_play_tile(title: str, desc: str) -> QFrame:
        tile = QFrame()
        tile.setObjectName("playTile")
        tile.setMinimumWidth(0)
        tile.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        box = QVBoxLayout(tile)
        box.setContentsMargins(9, 6, 9, 6)
        box.setSpacing(2)
        title_lbl = _AutoHeightLabel(title)
        title_lbl.setObjectName("playTileTitle")
        desc_lbl = _AutoHeightLabel(desc)
        desc_lbl.setObjectName("playTileDesc")
        box.addWidget(title_lbl)
        box.addWidget(desc_lbl)
        return tile

    def _set_ai_config_expanded(self, expanded: bool) -> None:
        flag = bool(expanded)
        if self.ai_toggle_button.isChecked() != flag:
            prev = self.ai_toggle_button.blockSignals(True)
            try:
                self.ai_toggle_button.setChecked(flag)
            finally:
                self.ai_toggle_button.blockSignals(prev)
        self.ai_toggle_button.setText(
            _AI_TOGGLE_EXPANDED_TEXT if flag else _AI_TOGGLE_COLLAPSED_TEXT
        )
        self.ai_config_box.setVisible(flag)

    def _update_size_label(self, value: int):
        tag = "精致小巧" if value < 220 else "大气清晰" if value > 330 else "舒适默认"
        self.size_value_label.setText(f"{int(value)} px · {tag}")

    def _apply_pet_size(self, value: int) -> None:
        pet = getattr(self.controller, "pet", None)
        if pet is not None:
            pet.set_size(int(value))

    def _apply_skin_preview(self, skin_key: str) -> bool:
        setter = getattr(self.controller, "set_skin", None)
        if callable(setter):
            setter(skin_key, save=False, announce=False)
            return True
        return False

    def _on_size_changed(self, value: int):
        self._update_size_label(value)
        self._apply_pet_size(value)

    def _on_skin_changed(self, _index: int):
        chosen = str(self.skin_choice.currentData() or self._initial_skin or "auto")
        self._skin_changed = True
        self._apply_skin_preview(chosen)

    def _on_city_changed(self, text: str):
        cleaned = (text or "").strip()
        if not cleaned:
            self.last_city_match = None
            self.city_match_label.setStyleSheet("color: #7a918b; font-size: 12px;")
            self.city_match_label.setText("留空即可跳过，之后随时可以在「外观显示」里开启天气联动。")
            return
        hit = lookup_city(cleaned)
        self.last_city_match = hit
        if hit is not None:
            lat, lon, canonical = hit
            self.city_match_label.setStyleSheet("color: #2b7a5a; font-size: 12px; font-weight: 600;")
            self.city_match_label.setText(f"✓ 离线瞬时匹配成功：{canonical}（{lat:.2f}, {lon:.2f}）")
            return
        try:
            coords = location_input(cleaned)
        except ValueError as exc:
            self.city_match_label.setStyleSheet("color: #b4473a; font-size: 12px;")
            self.city_match_label.setText(str(exc))
            return
        if coords is not None:
            self.city_match_label.setStyleSheet("color: #2b7a5a; font-size: 12px; font-weight: 600;")
            self.city_match_label.setText(f"✓ 坐标格式有效：{coords[0]:.2f}, {coords[1]:.2f}")
        else:
            self.city_match_label.setStyleSheet("color: #6b8880; font-size: 12px;")
            self.city_match_label.setText("未在内置离线表中直接命中，保存后将通过在线地理编码自动解析。")

    def _toggle_key_visibility(self, checked: bool):
        self.api_key.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        self.api_key_toggle.setText("隐藏" if checked else "显示")

    def apply_preset(self, provider_key: str) -> bool:
        """一键填入常见服务商接口地址与推荐模型，自动展开配置区且不误清已输入的 API Key。"""
        spec = API_PROVIDER_PRESETS.get(provider_key)
        if spec is None:
            return False
        self._set_ai_config_expanded(True)
        self._selected_preset = provider_key
        for key, btn in self.preset_buttons.items():
            btn.setProperty("active", key == provider_key)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.api_base_url.setText(spec["base_url"])
        self.api_model.setText(spec["model"])
        if not spec.get("requires_key", True):
            self.api_key.setPlaceholderText("本地 Ollama 无需 API Key，留空即可")
            self.api_hint_label.setStyleSheet("color: #2b7a5a; font-size: 12px; font-weight: 600;")
            self.api_hint_label.setText(spec["hint"])
        else:
            self.api_key.setPlaceholderText("填写你的 API Key（本地 Ollama 或稍后配置可留空）")
            self.api_hint_label.setStyleSheet("color: #4a8478; font-size: 12px;")
            self.api_hint_label.setText(spec["hint"])
        return True

    def _save_settings(self) -> bool:
        saver = getattr(self.controller, "save_settings_safe", None)
        if callable(saver):
            result = saver()
            return result is not False
        store = getattr(self.controller, "store", None)
        if store is not None and hasattr(store, "save_settings"):
            store.save_settings()
        return True

    def _sync_panel(self):
        panel = getattr(self.controller, "panel", None)
        if panel is not None:
            panel.sync_from_settings()

    def _rollback_and_mark_done(self):
        if self._finalized:
            return
        self._finalized = True
        self.skipped = True
        self.api_key_toggle.setChecked(False)
        self._apply_pet_size(self._initial_size)
        settings = controller_settings(self.controller)
        if self._skin_changed:
            if not self._apply_skin_preview(self._initial_skin):
                settings["skin"] = self._initial_skin
        settings["onboarding_done"] = True
        self._save_settings()
        self._sync_panel()

    def _say_welcome_tip(self):
        """完成或跳过首次引导后，若桌宠可见则弹出温和自然的桌面欢迎气泡。"""
        c = self.controller
        if c is None or getattr(c, "closing", False):
            return
        if getattr(c, "active_mode", "normal") != "normal":
            return
        if getattr(c, "manual_hidden", False) or getattr(c, "speech_suppressed", False) or getattr(c, "paused", False):
            return
        pet = getattr(c, "pet", None)
        if pet is None or not pet.isVisible():
            return
        if pet.bubble is not None:
            pet.bubble.say(_WELCOME_BUBBLE_TEXT, 7)
        pet.perform_action("greet")

    def skip_onboarding(self) -> bool:
        """跳过首次配置并以离线/默认设置启动，同时标记 onboarding_done=True 避免重复弹出。"""
        self._rollback_and_mark_done()
        super().reject()
        self._say_welcome_tip()
        return True

    def reject(self):
        """点击右上角关闭按钮或按 Esc 退出向导时自动回滚桌宠尺寸与装扮并记录已完成引导。"""
        self._rollback_and_mark_done()
        super().reject()

    def complete_onboarding(self) -> bool:
        """校验并保存首次引导配置，热应用桌宠大小、装扮、天气与可选 AI 连接。"""
        self.error_label.hide()
        settings = self.controller.store.settings
        city = self.city_edit.text().strip()
        if city:
            try:
                location_input(city)
            except ValueError as exc:
                self.error_label.setText(str(exc))
                self.error_label.show()
                self.city_edit.setFocus()
                return False

        chosen_size = int(self.size_slider.value())
        settings["size"] = chosen_size

        chosen_skin = str(self.skin_choice.currentData() or self._initial_skin or "auto")
        if self._skin_changed or chosen_skin != self._initial_skin:
            if not self._apply_skin_preview(chosen_skin):
                settings["skin"] = chosen_skin
        else:
            settings["skin"] = chosen_skin

        if city:
            settings["weather_place"] = city
            settings["local_weather"] = True

        base_url = self.api_base_url.text().strip()
        model = self.api_model.text().strip()
        api_key = self.api_key.text().strip()
        ai_configured = bool(base_url or model or api_key)
        if ai_configured:
            settings["api_base_url"] = base_url
            settings["api_model"] = model
            settings["api_key"] = api_key
            if base_url and settings.get("chat_backend") == "miku_bot":
                settings["chat_backend"] = "api"

        settings["onboarding_done"] = True
        if not self._save_settings():
            self.error_label.setText("配置保存失败，请检查数据目录写入权限。")
            self.error_label.show()
            return False

        self._apply_pet_size(chosen_size)
        ambience = getattr(self.controller, "ambience", None)
        if ambience is not None:
            ambience.configure()
        self._sync_panel()

        if ai_configured:
            bridge = getattr(self.controller, "bridge", None)
            chat_avail = getattr(self.controller, "chat_available", False)
            if bridge is not None and chat_avail and not bridge.busy:
                bridge.send("status")

        self.api_key_toggle.setChecked(False)
        self._finalized = True
        self.skipped = False
        self.accept()
        self._say_welcome_tip()
        return True
