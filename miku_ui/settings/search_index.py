# -*- coding: utf-8 -*-
"""陪伴设置页静态检索索引与匹配引擎（覆盖 5 页签全 15 张卡片与高频同义词，零 Qt 依赖）。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SettingSearchEntry:
    """单条设置检索元数据：仅声明定位目标，不持有或改动任何控件可见性状态。"""

    entry_id: str
    title: str
    tab_index: int
    tab_title: str
    card_title: str
    widget_attr: str
    card_attr: str
    keywords: tuple[str, ...]
    description: str
    collapsible_key: str = ""


TAB_TITLES: tuple[str, ...] = (
    "外观显示",
    "对话人设",
    "音乐白噪",
    "作息按键",
    "初音语音",
)

# 全量 15 张卡片的规范名清单（供测试与完整性审计核对）
ALL_SETTINGS_CARDS: tuple[tuple[int, str, str], ...] = (
    # Tab 0: 外观显示 (3)
    (0, "appearance_basic_card", "形象与尺寸"),
    (0, "appearance_interact_card", "互动与防打扰"),
    (0, "appearance_weather_card", "节气、节日与当地天气"),
    # Tab 1: 对话人设 (2)
    (1, "ai_conn_card", "对话连接与一键预设"),
    (1, "ai_persona_card", "人设与扩展目录"),
    # Tab 2: 音乐白噪 (2)
    (2, "media_music_card", "音乐播放联动"),
    (2, "media_audio_card", "专注白噪音与微音效"),
    # Tab 3: 作息按键 (3)
    (3, "schedule_rhythm_card", "陪伴节奏与作息"),
    (3, "schedule_hotkey_card", "全局快捷键（点击按键直接录制）"),
    (3, "schedule_diag_card", "档案备份、补丁更新与诊断"),
    # Tab 4: 初音语音 (5)
    (4, "voice_vol_card", "通用语音音量"),
    (4, "voice_pack_card", "内置离线初音语音包"),
    (4, "voice_tts_card", "实时动态 TTS（AI 自由聊天朗读）"),
    (4, "asr_card", "语音输入（按住说话 PTT）"),
    (4, "sing_local_card", "本机初音翻唱联动（可选高级）"),
)


SETTINGS_SEARCH_ENTRIES: tuple[SettingSearchEntry, ...] = (
    # ---- Tab 0: 外观显示 ----
    SettingSearchEntry(
        entry_id="skin_choice",
        title="装扮皮肤",
        tab_index=0,
        tab_title="外观显示",
        card_title="形象与尺寸",
        widget_attr="skin_choice",
        card_attr="appearance_basic_card",
        keywords=("皮肤", "装扮", "换装", "花间汉服", "汉服", "明制冬装", "冬装", "居家睡衣", "睡衣", "自动换装", "skin"),
        description="按时段自动或手动切换花间汉服、明制冬装、居家睡衣",
    ),
    SettingSearchEntry(
        entry_id="pajama_sleep_style",
        title="睡衣入睡视觉风格",
        tab_index=0,
        tab_title="外观显示",
        card_title="形象与尺寸",
        widget_attr="pajama_sleep_style",
        card_attr="appearance_basic_card",
        keywords=("睡衣", "入睡", "小憩", "睡觉", "床铺", "插画", "q版", "pajama"),
        description="切换 Q 版睡衣窝枕小憩或经典水彩床铺插画",
    ),
    SettingSearchEntry(
        entry_id="size",
        title="桌宠尺寸与体型",
        tab_index=0,
        tab_title="外观显示",
        card_title="形象与尺寸",
        widget_attr="size",
        card_attr="appearance_basic_card",
        keywords=("尺寸", "体型", "大小", "缩放", "像素", "size"),
        description="调整桌宠窗口显示大小（160–440 px）",
    ),
    SettingSearchEntry(
        entry_id="daylight_lighting",
        title="四时段柔和昼夜光影",
        tab_index=0,
        tab_title="外观显示",
        card_title="形象与尺寸",
        widget_attr="daylight_lighting",
        card_attr="appearance_basic_card",
        keywords=("昼夜", "光影", "清晨", "傍晚", "深夜", "明暗", "daylight"),
        description="随本地时间叠加柔和的昼夜环境光影层次",
    ),
    SettingSearchEntry(
        entry_id="sing_stage_fx",
        title="唱歌副歌舞台微粒",
        tab_index=0,
        tab_title="外观显示",
        card_title="形象与尺寸",
        widget_attr="sing_stage_fx",
        card_attr="appearance_basic_card",
        keywords=("唱歌", "舞台", "微粒", "特效", "葱绿", "副歌", "演出"),
        description="唱歌模式副歌段点缀极淡葱绿微粒与舞台微光",
    ),
    SettingSearchEntry(
        entry_id="roam_gaze_idle",
        title="桌面散步、视线跟随与闲暇小动作",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="roam",
        card_attr="appearance_interact_card",
        keywords=("散步", "摆动", "鼠标", "视线", "看鼠标", "小动作", "fufu", "花瓣", "纸风车", "互动"),
        description="控制桌面散步、偶尔看鼠标以及闲暇抱 fufu 等小动作",
    ),
    SettingSearchEntry(
        entry_id="respect_fullscreen",
        title="全屏自动避让与隐藏",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="fullscreen",
        card_attr="appearance_interact_card",
        keywords=("全屏", "避让", "隐藏", "防打扰", "免打扰", "游戏", "视频", "静音", "fullscreen"),
        description="检测到全屏窗口时自动安静并隐藏，退出后恢复陪伴",
    ),
    SettingSearchEntry(
        entry_id="meeting_auto_dnd",
        title="会议 / 录屏自动免打扰",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="meeting_auto_dnd",
        card_attr="appearance_interact_card",
        keywords=("会议", "录屏", "免打扰", "防打扰", "静音", "腾讯会议", "zoom", "obs", "钉钉", "飞书", "teams", "占麦", "dnd"),
        description="检测到会议或录屏白名单进程时自动静音并隐藏气泡，退出无损恢复",
    ),
    SettingSearchEntry(
        entry_id="focus_typing_companion",
        title="专注模式键鼠节奏伴读",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="focus_typing_companion",
        card_attr="appearance_interact_card",
        keywords=("专注", "伴读", "键鼠", "打字", "节奏", "学习", "番茄钟"),
        description="专注学习期间依据只读活跃节奏轻柔点头或翻页呼应",
    ),
    SettingSearchEntry(
        entry_id="fullscreen_same_monitor",
        title="多屏仅同屏全屏时隐藏",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="fullscreen_same_monitor",
        card_attr="appearance_interact_card",
        keywords=("全屏", "多屏", "同屏", "显示器", "避让", "防打扰"),
        description="多显示器环境下仅当前台全屏与 Miku 同屏时隐藏",
        collapsible_key="tab0_advanced",
    ),
    SettingSearchEntry(
        entry_id="fullscreen_other_monitor_quiet",
        title="副屏全屏时保持安静免打扰",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="fullscreen_other_monitor_quiet",
        card_attr="appearance_interact_card",
        keywords=("副屏", "跨屏", "多屏", "全屏", "静默", "静音", "免打扰", "防打扰"),
        description="另一块屏幕全屏时保留桌宠可见但自动静默语音与主动打扰",
        collapsible_key="tab0_advanced",
    ),
    SettingSearchEntry(
        entry_id="ambient_keep_in_fullscreen",
        title="全屏避让时保持白噪音播放",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="ambient_keep_in_fullscreen",
        card_attr="appearance_interact_card",
        keywords=("全屏", "白噪音", "静音", "避让", "防打扰", "专注"),
        description="全屏避让隐藏桌宠时仍继续轻柔播放专注白噪音",
        collapsible_key="tab0_advanced",
    ),
    SettingSearchEntry(
        entry_id="focus_agenda_silent",
        title="专注模式期间日程提醒静默",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="focus_agenda_silent",
        card_attr="appearance_interact_card",
        keywords=("专注", "日程", "提醒", "静默", "静音", "防打扰", "免打扰", "番茄钟"),
        description="专注计时期间日程到点保持静默，不发声打断心流",
        collapsible_key="tab0_advanced",
    ),
    SettingSearchEntry(
        entry_id="window_sitting",
        title="窗口标题栏吸附坐下",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="window_sitting",
        card_attr="appearance_interact_card",
        keywords=("窗口", "标题栏", "吸附", "坐下", "拖拽", "停靠"),
        description="将 Miku 拖到活动窗口标题栏顶部松手即可坐下",
        collapsible_key="tab0_advanced",
    ),
    SettingSearchEntry(
        entry_id="system_sensors",
        title="低电量关心与 CPU 高负载摇扇提醒",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="system_sensors",
        card_attr="appearance_interact_card",
        keywords=("电量", "低电量", "电池", "cpu", "发热", "高负载", "摇扇", "传感器", "提醒"),
        description="笔记本低电量温柔提醒与 CPU 高负载偶发摇扇互动",
        collapsible_key="tab0_advanced",
    ),
    SettingSearchEntry(
        entry_id="context_awareness",
        title="场景知觉（进程白名单）",
        tab_index=0,
        tab_title="外观显示",
        card_title="互动与防打扰",
        widget_attr="context_awareness",
        card_attr="appearance_interact_card",
        keywords=("场景", "知觉", "进程", "隐私", "白名单", "写代码", "写文档", "防打扰"),
        description="仅按本地前台进程文件名白名单做粗粒度场景感知（默认关闭）",
        collapsible_key="tab0_advanced",
    ),
    SettingSearchEntry(
        entry_id="seasonal_festivals_weather",
        title="节气、节日与当地天气",
        tab_index=0,
        tab_title="外观显示",
        card_title="节气、节日与当地天气",
        widget_attr="local_weather",
        card_attr="appearance_weather_card",
        keywords=("天气", "当地天气", "城市", "地点", "撑伞", "下雨", "下雪", "高温", "节气", "二十四节气", "节日", "换装", "试穿", "预览"),
        description="开启二十四节气微风、节日限定换装、当地天气定位与场景预览",
    ),
    SettingSearchEntry(
        entry_id="weather_place",
        title="天气地点与城市定位",
        tab_index=0,
        tab_title="外观显示",
        card_title="节气、节日与当地天气",
        widget_attr="weather_place",
        card_attr="appearance_weather_card",
        keywords=("天气", "地点", "城市", "省市区", "经纬度", "定位", "weather"),
        description="输入中国省市区县或经纬度以同步当地天气效果",
    ),
    # ---- Tab 1: 对话人设 ----
    SettingSearchEntry(
        entry_id="chat_backend",
        title="对话方式与模型接口预设",
        tab_index=1,
        tab_title="对话人设",
        card_title="对话连接与一键预设",
        widget_attr="chat_backend",
        card_attr="ai_conn_card",
        keywords=("对话", "聊天", "api", "接口", "deepseek", "openai", "通义千问", "硅基流动", "ollama", "模型", "密钥", "key", "拉取", "打字机", "流式", "ai"),
        description="配置通用对话 API、一键平台预设、API Key、模型名与打字机流式回复",
    ),
    SettingSearchEntry(
        entry_id="api_model",
        title="对话模型与密钥配置",
        tab_index=1,
        tab_title="对话人设",
        card_title="对话连接与一键预设",
        widget_attr="api_model",
        card_attr="ai_conn_card",
        keywords=("模型", "api_model", "api_key", "密钥", "地址", "base_url", "拉取模型", "deepseek", "gpt", "qwen"),
        description="填写或拉取可用对话模型并配置加密保存的 API 密钥",
    ),
    SettingSearchEntry(
        entry_id="api_system_prompt",
        title="称呼与自定义人设",
        tab_index=1,
        tab_title="对话人设",
        card_title="人设与扩展目录",
        widget_attr="api_system_prompt",
        card_attr="ai_persona_card",
        keywords=("人设", "性格", "称呼", "昵称", "master", "提示词", "prompt", "温柔日常", "元气歌姬", "自习学伴", "古风小笺", "表情包", "miku_bot", "机器人目录"),
        description="切换人设风格模板、自定义称呼、提示词以及表情包与扩展目录",
    ),
    SettingSearchEntry(
        entry_id="memory_embedding_enabled",
        title="手账记忆语义向量检索",
        tab_index=1,
        tab_title="对话人设",
        card_title="人设与扩展目录",
        widget_attr="memory_embedding_enabled",
        card_attr="ai_persona_card",
        keywords=("记忆", "手账", "语义", "向量", "检索", "embedding", "回忆"),
        description="复用对话 API 增强记忆手账语义回忆，失败自动降级本地检索",
    ),
    # ---- Tab 2: 音乐白噪 ----
    SettingSearchEntry(
        entry_id="music_source",
        title="音乐播放联动与 QQ 音乐歌单",
        tab_index=2,
        tab_title="音乐白噪",
        card_title="音乐播放联动",
        widget_attr="music_source",
        card_attr="media_music_card",
        keywords=("音乐", "听歌", "播放器", "qq音乐", "网易云", "酷狗", "spotify", "歌单", "鼓点", "踩点", "wasapi", "smtc"),
        description="选择音乐联动来源、QQ 音乐路径歌单与实时鼓点踩点",
    ),
    SettingSearchEntry(
        entry_id="music_browser_smtc",
        title="浏览器网页音乐联动",
        tab_index=2,
        tab_title="音乐白噪",
        card_title="音乐播放联动",
        widget_attr="music_browser_smtc",
        card_attr="media_music_card",
        keywords=("浏览器", "b站", "bilibili", "网页", "网页音乐", "网易云网页", "音乐", "smtc", "edge", "chrome"),
        description="可选识别 B站、网易云网页版等浏览器音频播放状态（默认关闭）",
    ),
    SettingSearchEntry(
        entry_id="focus_ambient",
        title="专注白噪音与音量",
        tab_index=2,
        tab_title="音乐白噪",
        card_title="专注白噪音与微音效",
        widget_attr="focus_ambient",
        card_attr="media_audio_card",
        keywords=("白噪音", "白噪", "环境音", "雨声", "微风", "书房", "暖炉", "虫鸣", "混音", "音量", "专注", "静音"),
        description="选择专注白噪音模式与调节白噪音音量",
    ),
    SettingSearchEntry(
        entry_id="ui_sfx",
        title="治愈微音效",
        tab_index=2,
        tab_title="音乐白噪",
        card_title="专注白噪音与微音效",
        widget_attr="ui_sfx",
        card_attr="media_audio_card",
        keywords=("音效", "微音效", "风铃", "摇签", "提示音", "静音", "声音"),
        description="控制番茄钟结束、日程提醒、摇签抽花笺与投喂时的轻柔微音效",
    ),
    # ---- Tab 3: 作息按键 ----
    SettingSearchEntry(
        entry_id="quiet_hours",
        title="深夜安静陪伴与勿扰时段",
        tab_index=3,
        tab_title="作息按键",
        card_title="陪伴节奏与作息",
        widget_attr="quiet",
        card_attr="schedule_rhythm_card",
        keywords=("深夜", "安静", "勿扰", "作息", "时段", "夜晚", "防打扰", "免打扰", "静音", "睡眠"),
        description="开关深夜安静模式并自定义起止小时（00–23 时，支持跨零点）",
    ),
    SettingSearchEntry(
        entry_id="autonomy_pace",
        title="动作活跃度与互动节奏",
        tab_index=3,
        tab_title="作息按键",
        card_title="陪伴节奏与作息",
        widget_attr="autonomy_pace",
        card_attr="schedule_rhythm_card",
        keywords=(
            "互动节奏", "动作活跃度", "动作节奏", "活泼", "适中", "悠闲", "几乎不动",
            "轻呼吸", "活跃", "安静", "节奏",
        ),
        description="按活泼、适中、悠闲或几乎不动四档调节桌面漫步、小动作与自发互动频率",
    ),
    SettingSearchEntry(
        entry_id="proactive_and_frequency",
        title="主动搭话、主动频率与自定义间隔",
        tab_index=3,
        tab_title="作息按键",
        card_title="陪伴节奏与作息",
        widget_attr="proactive",
        card_attr="schedule_rhythm_card",
        keywords=(
            "主动", "搭话", "打招呼", "定时随机搭话", "离开回来打招呼",
            "主动频率", "搭话频率", "自定义间隔", "极简少打扰", "互动节奏",
            "启动", "问候", "频率", "久坐", "休息", "提醒", "节奏",
        ),
        description="控制定时随机搭话与回来打招呼子开关、预设或自定义分钟间隔、启动问候与久坐提醒",
    ),
    SettingSearchEntry(
        entry_id="pomodoro_and_props",
        title="番茄钟时长与书桌摆件陈列",
        tab_index=3,
        tab_title="作息按键",
        card_title="陪伴节奏与作息",
        widget_attr="focus_minutes",
        card_attr="schedule_rhythm_card",
        keywords=("番茄钟", "专注", "短休", "长休", "计时", "书桌", "摆件", "茶盏", "笔筒", "多肉", "黑胶"),
        description="设置番茄钟专注/短休/长休分钟数与自由显隐已解锁书桌摆件",
    ),
    SettingSearchEntry(
        entry_id="global_hotkeys",
        title="全局快捷键录制",
        tab_index=3,
        tab_title="作息按键",
        card_title="全局快捷键（点击按键直接录制）",
        widget_attr="chat_hotkey",
        card_attr="schedule_hotkey_card",
        keywords=("快捷键", "热键", "按键", "聊天快捷键", "穿透", "按住说话", "ptt", "hotkey"),
        description="录制或清除聊天、穿透模式与按住说话全局快捷键",
    ),
    SettingSearchEntry(
        entry_id="profile_backup",
        title="伴侣档案备份与迁徙",
        tab_index=3,
        tab_title="作息按键",
        card_title="档案备份、补丁更新与诊断",
        widget_attr="profile_backup_button",
        card_attr="schedule_diag_card",
        keywords=("备份", "迁徙", "导出", "还原", "档案", "数据", "记忆", "手账", "迁移"),
        description="一键导出或跨机还原手账、聊天、图鉴、周记、日程与歌单",
    ),
    SettingSearchEntry(
        entry_id="patch_update",
        title="增量补丁更新与诊断包",
        tab_index=3,
        tab_title="作息按键",
        card_title="档案备份、补丁更新与诊断",
        widget_attr="patch_update_button",
        card_attr="schedule_diag_card",
        keywords=("补丁", "更新", "升级", "版本", "诊断", "日志", "排查", "脱敏"),
        description="导入便携版增量补丁包升级，或导出自动脱敏运行诊断包",
    ),
    # ---- Tab 4: 初音语音 ----
    SettingSearchEntry(
        entry_id="voice_volume",
        title="通用语音音量",
        tab_index=4,
        tab_title="初音语音",
        card_title="通用语音音量",
        widget_attr="volume",
        card_attr="voice_vol_card",
        keywords=("音量", "语音", "声音", "静音", "大小", "volume"),
        description="调节初音语音播放音量（0–100%，遵守静音与深夜勿扰）",
    ),
    SettingSearchEntry(
        entry_id="voice_pack_enabled",
        title="内置离线初音语音包",
        tab_index=4,
        tab_title="初音语音",
        card_title="内置离线初音语音包",
        widget_attr="voice_pack_enabled",
        card_attr="voice_pack_card",
        keywords=("语音", "语音包", "离线", "试听", "摸头", "投喂", "问候", "零延迟"),
        description="启用或试听内置 72 句零显卡零额度离线初音陪伴语音包",
    ),
    SettingSearchEntry(
        entry_id="tts_mode",
        title="实时动态 TTS（AI 自由聊天朗读）",
        tab_index=4,
        tab_title="初音语音",
        card_title="实时动态 TTS（AI 自由聊天朗读）",
        widget_attr="tts_mode",
        card_attr="voice_tts_card",
        keywords=("tts", "语音", "朗读", "合成", "音色", "语速", "复用", "fish", "openai", "本机", "云端", "彩蛋", "额度"),
        description="配置本机离线或外部 API 实时动态 TTS、初音音色、语速与一键复用对话 API",
    ),
    SettingSearchEntry(
        entry_id="asr_mode",
        title="语音输入（按住说话 PTT / ASR）",
        tab_index=4,
        tab_title="初音语音",
        card_title="语音输入（按住说话 PTT）",
        widget_attr="asr_mode",
        card_attr="asr_card",
        keywords=("语音", "语音输入", "asr", "ptt", "按住说话", "语音识别", "麦克风", "录音", "sensevoice", "whisper", "转写"),
        description="配置外部 API 或本机离线语音识别服务，支持按住说话转写发送",
    ),
    SettingSearchEntry(
        entry_id="sing_local_enabled",
        title="本机初音翻唱联动（边听边学）",
        tab_index=4,
        tab_title="初音语音",
        card_title="本机初音翻唱联动（可选高级）",
        widget_attr="sing_local_enabled",
        card_attr="sing_local_card",
        keywords=("翻唱", "唱歌", "边听边学", "学歌", "歌单", "svc", "语音", "音乐", "本机翻唱"),
        description="连接本机初音 SVC 翻唱服务，开启小播放器学唱与翻唱歌单入口",
        collapsible_key="tab4_advanced",
    ),
    SettingSearchEntry(
        entry_id="legacy_miku_bot_voice",
        title="兼容本地 Miku_bot 语音",
        tab_index=4,
        tab_title="初音语音",
        card_title="本机初音翻唱联动（可选高级）",
        widget_attr="voice",
        card_attr="voice_bot_compat_card",
        keywords=("miku_bot", "兼容", "旧版", "本地机器人", "语音"),
        description="仅在使用本地 Miku_bot 目录后端时启用旧版语音兼容通道",
        collapsible_key="tab4_advanced",
    ),
)


def _entry_match_score(entry: SettingSearchEntry, raw_query: str, tokens: list[str]) -> int:
    """计算设置条目与查询词的相关度分值；不满足全部词元时返回 0。"""
    title_l = entry.title.lower()
    card_l = entry.card_title.lower()
    tab_l = entry.tab_title.lower()
    desc_l = entry.description.lower()
    attr_l = entry.widget_attr.lower()
    kw_list = tuple(k.lower() for k in entry.keywords)
    combined = " ".join((title_l, card_l, tab_l, desc_l, attr_l, " ".join(kw_list)))

    for tok in tokens:
        if tok not in combined:
            return 0

    score = 0
    q_l = raw_query.lower()
    if q_l == title_l or q_l in kw_list:
        score += 120
    elif q_l in title_l:
        score += 90

    for tok in tokens:
        if tok == title_l or tok in kw_list:
            score += 50
        elif tok in title_l:
            score += 35
        elif any(tok in k for k in kw_list):
            score += 25
        elif tok in card_l or tok in tab_l:
            score += 15
        elif tok in desc_l or tok in attr_l:
            score += 10
    return score


def search_settings_entries(query: str) -> list[SettingSearchEntry]:
    """按空格分词执行大小写无关 AND 检索，返回按相关度与页签顺序排好的命中列表。"""
    cleaned = " ".join(str(query or "").strip().split())
    if not cleaned:
        return []
    tokens = [tok.lower() for tok in cleaned.split(" ") if tok]
    if not tokens:
        return []

    scored: list[tuple[int, int, int, SettingSearchEntry]] = []
    for order_idx, entry in enumerate(SETTINGS_SEARCH_ENTRIES):
        score = _entry_match_score(entry, cleaned, tokens)
        if score > 0:
            scored.append((-score, entry.tab_index, order_idx, entry))
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored]


__all__ = (
    "ALL_SETTINGS_CARDS",
    "SETTINGS_SEARCH_ENTRIES",
    "SettingSearchEntry",
    "TAB_TITLES",
    "search_settings_entries",
)
