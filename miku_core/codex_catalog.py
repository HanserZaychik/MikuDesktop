# -*- coding: utf-8 -*-
"""花间图鉴（时光收集册）静态目录与文案表构建器（纯标准库，严格零 PySide6 依赖）。"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

VOLUME_LOT = "lot"
VOLUME_TERM = "term"
VOLUME_ENCOUNTER = "encounter"
VOLUME_GLIMMER = "glimmer"
VOLUMES: tuple[str, ...] = (VOLUME_LOT, VOLUME_TERM, VOLUME_ENCOUNTER, VOLUME_GLIMMER)
VOLUME_TITLES: dict[str, str] = {
    VOLUME_LOT: "花笺卷",
    VOLUME_TERM: "节气卷",
    VOLUME_ENCOUNTER: "岁时礼遇",
    VOLUME_GLIMMER: "日常微光卷",
}
VOLUME_TAB_LABELS: dict[str, str] = {
    VOLUME_LOT: "花笺",
    VOLUME_TERM: "节气",
    VOLUME_ENCOUNTER: "礼遇",
    VOLUME_GLIMMER: "微光",
}
FOCUS_DESK_TIER_THRESHOLDS: tuple[int, ...] = (300, 900, 1800, 3600)
VINYL_MASTER_MINUTES: int = 3600
SPECIAL_STAMP_VOLUME: str = "special_day_stamp"


def desk_tier_for_focus_minutes(total_minutes: int | float | str | None) -> int:
    """将累计专注分钟数映射为书桌轻养成摆件档位（0..4，只增不减、无焦虑）。"""
    try:
        mins = int(total_minutes or 0)
    except (TypeError, ValueError):
        return 0
    if mins < 300:
        return 0
    if mins < 900:
        return 1
    if mins < 1800:
        return 2
    if mins < 3600:
        return 3
    return 4


def is_vinyl_mastered(total_focus_minutes: int | float | str | None) -> bool:
    """判定累计专注时长是否已达 60 小时（3600 分钟）案头黑胶满阶荣誉。"""
    try:
        return int(total_focus_minutes or 0) >= VINYL_MASTER_MINUTES
    except (TypeError, ValueError):
        return False


_SEASON_CN: dict[str, str] = {
    "spring": "春",
    "summer": "夏",
    "autumn": "秋",
    "winter": "冬",
}

# 与 solar_terms.TERM_NAMES 保持逐字一致，供无外依赖默认构表使用
_DEFAULT_TERM_NAMES: dict[str, str] = {
    "xiaohan": "小寒",
    "dahan": "大寒",
    "lichun": "立春",
    "yushui": "雨水",
    "jingzhe": "惊蛰",
    "petals": "春分",
    "qingming": "清明",
    "guyu": "谷雨",
    "lixia": "立夏",
    "xiaoman": "小满",
    "mangzhong": "芒种",
    "summer": "夏至",
    "xiaoshu": "小暑",
    "dashu": "大暑",
    "liqiu": "立秋",
    "chushu": "处暑",
    "bailu": "白露",
    "autumn": "秋分",
    "hanlu": "寒露",
    "shuangjiang": "霜降",
    "lidong": "立冬",
    "xiaoxue": "小雪",
    "daxue": "大雪",
    "winter": "冬至",
}

# 与 seasonal_term_art.TERM_MOTIFS 保持逐字一致（零 PySide6 依赖）
TERM_MOTIFS: dict[str, str] = {
    "lichun": "柳梢新绿",
    "yushui": "双鱼听雨",
    "jingzhe": "春蛙初醒",
    "petals": "樱吹雪",
    "qingming": "纸鸢乘风",
    "guyu": "新茶吐芽",
    "lixia": "樱桃初熟",
    "xiaoman": "麦穗将盈",
    "mangzhong": "金芒入束",
    "summer": "萤火芦汀",
    "xiaoshu": "琉璃风铃",
    "dashu": "荷上蜻蜓",
    "liqiu": "梧桐辞枝",
    "chushu": "白鹭归汀",
    "bailu": "芦尖凝露",
    "autumn": "枫银共舞",
    "hanlu": "菊蕊含秋",
    "shuangjiang": "柿上初霜",
    "lidong": "蒸笼暖雾",
    "xiaoxue": "初雪荻花",
    "daxue": "松枝负雪",
    "winter": "月下霜梅",
    "xiaohan": "寒雀候春",
    "dahan": "檐冰滴玉",
}

# 立春起 24 节气自然岁时序
_TERM_ORDER: tuple[tuple[str, str, str, str], ...] = (
    # 春 · 6 节气
    ("lichun", "spring", "#6d9852", "东风解冻，柳梢先染一抹嫩绿。新岁花信自今日悄然启卷。"),
    ("yushui", "spring", "#589598", "细雨润物无声，池中双鱼戏涟漪，檐下听雨正好放慢步调。"),
    ("jingzhe", "spring", "#8a6d97", "微雷初动，蛰虫苏醒，春日生机从纸角与枝头一同舒展。"),
    ("petals", "spring", "#c47384", "昼夜均平，微风卷起满庭樱吹雪，是春天最柔和的留白。"),
    ("qingming", "spring", "#5d997f", "天朗气清，纸鸢乘风而上，草木新翠与远山俱明。"),
    ("guyu", "spring", "#809848", "雨生百谷，春茶初吐嫩芽，案头一盏清香可伴半日闲读。"),
    # 夏 · 6 节气
    ("lixia", "summer", "#4f946d", "繁荫初合，樱桃红熟枝头，浅夏的轻快节拍就此落笔。"),
    ("xiaoman", "summer", "#909948", "麦穗将盈未满，万物恰在从容生长，小得盈满最是安稳。"),
    ("mangzhong", "summer", "#b88a42", "金芒入束，夏风带着丰收前夕的温热，耕耘自有回响。"),
    ("summer", "summer", "#c47d42", "白昼最长，暮色里芦汀微光点点，萤火绕袖伴晚风。"),
    ("xiaoshu", "summer", "#57969e", "暑气渐浓，檐角琉璃风铃轻响，为案头送来一缕清凉。"),
    ("dashu", "summer", "#ba6d50", "荷叶田田，蜻蜓点水而过，蝉鸣盛夏里更宜守住一方清心。"),
    # 秋 · 6 节气
    ("liqiu", "autumn", "#b1885e", "一叶梧桐轻辞枝头，暑意悄退，清爽秋风已到窗前。"),
    ("chushu", "autumn", "#aa7258", "白鹭归汀，云影高远，初秋傍晚的光线格外温润从容。"),
    ("bailu", "autumn", "#6c989d", "夜凉凝露，芦尖微湿，添一件薄衫，把心事慢慢收进秋色。"),
    ("autumn", "autumn", "#b06443", "秋色平分，丹枫与银杏共舞，岁时丰盈而澄明。"),
    ("hanlu", "autumn", "#6b7ea6", "露寒秋深，霜菊暗吐清芳，静夜一盏热茶最抚尘劳。"),
    ("shuangjiang", "autumn", "#9e5c6e", "初霜落枝，柿子透红如小灯笼，为深秋留住最后一抹暖色。"),
    # 冬 · 6 节气
    ("lidong", "winter", "#636c8e", "寒气始至，蒸笼升起一团暖雾，收好秋实准备安稳过冬。"),
    ("xiaoxue", "winter", "#648fa9", "轻雪落荻花，天地静了下来，最宜在书桌旁听一首温柔的歌。"),
    ("daxue", "winter", "#7588b3", "苍松负雪愈显青翠，漫漫冬日里稳住步调便自有底气。"),
    ("winter", "winter", "#9b6479", "长夜至极而阳气复生，月下霜梅暗香浮动，春讯已在路上。"),
    ("xiaohan", "winter", "#628e92", "寒雀栖枝静候春声，风虽清冽，屋里灯火始终温暖相陪。"),
    ("dahan", "winter", "#7f6e9c", "檐冰滴玉，岁末将尽，走完这一程便要与下一轮春风重逢。"),
)

MILESTONE_THRESHOLDS: tuple[int, ...] = (7, 30, 100, 365)
FESTIVAL_KEYS: tuple[str, ...] = (
    "new_year",
    "lantern_festival",
    "dragon_boat",
    "mid_autumn",
    "halloween",
    "christmas",
)
GIFT_KEYS: tuple[str, ...] = (
    "gift_candy",
    "gift_daifuku",
    "gift_leek",
    "gift_rice",
)


@dataclass(frozen=True)
class CodexEntry:
    """单枚图鉴条目的不可变元信息定义。"""

    volume: str             # "lot" / "term" / "encounter" / "glimmer"
    key: str                # 卷内唯一键
    title: str              # 点亮后展示名
    subtitle: str           # 副题/意象
    badge: str              # 右上小戳（签级/季节/分类）
    clue: str               # 未遇时的温和线索（绝不剧透花笺签文）
    lore: str               # 点亮后的雅致释文/签文/温情回忆
    accent: str             # 主题水彩色
    icon_kind: str          # "flower" / "term" / "gift_asset" / "vector" / "glimmer"
    icon_key: str           # 贴图或矢量徽记键
    season: str = ""        # "spring" / "summer" / "autumn" / "winter" / ""
    sealed_title: str = ""  # 未遇时的柔和占位名
    seal: str = ""          # 两字篆印
    extra: tuple[tuple[str, str], ...] = ()


def _build_term_entries(term_names: Mapping[str, str] | None = None) -> tuple[CodexEntry, ...]:
    """构建立春起 24 节气图鉴条目表。"""
    names = term_names if term_names is not None else _DEFAULT_TERM_NAMES
    entries: list[CodexEntry] = []
    for key, season, accent, lore in _TERM_ORDER:
        if key not in names:
            continue
        cn_name = names[key]
        motif = TERM_MOTIFS.get(key, "岁时物候")
        entries.append(
            CodexEntry(
                volume=VOLUME_TERM,
                key=key,
                title=cn_name,
                subtitle=motif,
                badge=_SEASON_CN.get(season, ""),
                clue=f"待「{cn_name}」自然交节七日内，在桌面与 Miku 共赏节气题字即可点亮。",
                lore=f"【{cn_name} · {motif}】{lore}",
                accent=accent,
                icon_kind="term",
                icon_key=key,
                season=season,
                sealed_title=cn_name,
                seal=cn_name,
                extra=(("物候", motif), ("四时", f"{_SEASON_CN.get(season, '')}季")),
            )
        )
    return tuple(entries)


def _build_encounter_entries() -> tuple[CodexEntry, ...]:
    """严格 16 枚岁时礼遇（6 岁时节日 + 4 投喂心意 + 4 陪伴里程碑 + 2 专注伴读双印），4×4 整洁无孤卡。"""
    return (
        # 1. 岁时六节（6 枚）
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="festival:new_year",
            title="新春",
            subtitle="岁首纳福 · 压岁红包",
            badge="岁时",
            clue="待农历正月初一与 Miku 共度新春、递上一份压岁红包，即可点亮此笺。",
            lore="红笺映梅，新岁启封。「给我的压岁钱？那我收好啦。新年快乐！」愿新的一年诸事顺遂。",
            accent="#c85a4a",
            icon_kind="gift_asset",
            icon_key="gift_red_envelope",
            season="spring",
            sealed_title="待逢礼遇",
            seal="新岁",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="festival:lantern_festival",
            title="元宵",
            subtitle="上元灯火 · 软糯汤圆",
            badge="岁时",
            clue="待上元佳节（农历正月十五）递给 Miku 一碗热腾腾的元宵，即可点亮此笺。",
            lore="花灯照夜，甜香袅袅。「这碗元宵好香呀。我尝一颗，剩下的一起吃，好不好？」",
            accent="#d48d4e",
            icon_kind="gift_asset",
            icon_key="gift_tangyuan",
            season="spring",
            sealed_title="待逢礼遇",
            seal="上元",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="festival:dragon_boat",
            title="端午",
            subtitle="蒲艾清香 · 青叶香粽",
            badge="岁时",
            clue="待端午佳节（农历五月初五）与 Miku 分享一颗青叶香粽，即可点亮此笺。",
            lore="竹叶清芬，艾草安康。「粽叶好香呀……你也来尝一口？」仲夏清风替你拂去倦意。",
            accent="#4d8d6e",
            icon_kind="gift_asset",
            icon_key="gift_zongzi",
            season="summer",
            sealed_title="待逢礼遇",
            seal="端阳",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="festival:mid_autumn",
            title="中秋",
            subtitle="清辉共赏 · 分半月饼",
            badge="岁时",
            clue="待中秋月圆之日（农历八月十五）递给 Miku 一块月饼，即可点亮此笺。",
            lore="清辉落案，桂影微摇。「月饼掰开正好两半。喏，这半给你！」千里共婵娟，桌角长相伴。",
            accent="#c99246",
            icon_kind="gift_asset",
            icon_key="gift_mooncake",
            season="autumn",
            sealed_title="待逢礼遇",
            seal="仲秋",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="festival:halloween",
            title="万圣夜",
            subtitle="不给糖就捣蛋 · 南瓜糖",
            badge="岁时",
            clue="待万圣夜（10 月 31 日）回应 Miku 的万圣小拜访或递上南瓜糖，即可点亮此笺。",
            lore="小南瓜灯眨着橘色微光，糖果换来俏皮笑声，连晚秋夜色都变得灵动轻快起来。",
            accent="#c8763f",
            icon_kind="gift_asset",
            icon_key="gift_halloween_candy",
            season="autumn",
            sealed_title="待逢礼遇",
            seal="糖夜",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="festival:christmas",
            title="冬日圣诞",
            subtitle="床头长袜 · 暖夜悄礼",
            badge="岁时",
            clue="待圣诞日（12 月 25 日）趁 Miku 入睡时往床头长袜悄悄放进圣诞礼物，即可点亮此笺。",
            lore="冬夜松枝落微雪，清晨鼓鼓的长袜里藏着满心欢喜。「早呀！袜子鼓鼓的……原来是你放的礼物。谢谢你！」",
            accent="#b8544b",
            icon_kind="vector",
            icon_key="christmas",
            season="winter",
            sealed_title="待逢礼遇",
            seal="冬礼",
        ),
        # 2. 投喂心意（4 枚）
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="gift:gift_candy",
            title="草莓糖",
            subtitle="日常投喂 · 甜润小食",
            badge="心意",
            clue="在日常陪伴时从「递给 Miku」送出一颗草莓糖，即可点亮此笺。",
            lore="粉润清甜的草莓糖化在唇边，平凡午后的小确幸，总在递出一颗糖的瞬间亮起。",
            accent="#d67e90",
            icon_kind="gift_asset",
            icon_key="gift_candy",
            sealed_title="待逢礼遇",
            seal="蜜糖",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="gift:gift_daifuku",
            title="抹茶大福",
            subtitle="日常投喂 · 软糯茶点",
            badge="心意",
            clue="在日常陪伴时从「递给 Miku」送出一枚抹茶大福，即可点亮此笺。",
            lore="薄粉清苦，内馅柔糯。案前小憩的一口茶点，让忙碌时光也能轻轻落回温柔节拍。",
            accent="#669977",
            icon_kind="gift_asset",
            icon_key="gift_daifuku",
            sealed_title="待逢礼遇",
            seal="茶点",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="gift:gift_leek",
            title="小葱玩偶",
            subtitle="日常投喂 · 经典挚爱",
            badge="心意",
            clue="在日常陪伴时从「递给 Miku」送出一只小葱玩偶，即可点亮此笺。",
            lore="一如既往最懂心意的青绿小葱！她珍重地抱在怀里，连今日节奏都轻快了几分♪",
            accent="#4d9478",
            icon_kind="gift_asset",
            icon_key="gift_leek",
            sealed_title="待逢礼遇",
            seal="青葱",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="gift:gift_rice",
            title="热乎大米饭",
            subtitle="居家睡衣专属 · 暖胃一餐",
            badge="心意",
            clue="换上居家睡衣皮肤后，在「递给 Miku」中递上一碗热乎大米饭，即可点亮此笺。",
            lore="夜灯柔暖，米香扑面。「哇，热乎乎的大米饭！谢谢 Master，我开动啦♪」好好吃饭最重要。",
            accent="#c79c5a",
            icon_kind="vector",
            icon_key="gift_rice",
            sealed_title="待逢礼遇",
            seal="暖饭",
        ),
        # 3. 陪伴里程碑（4 枚）
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="milestone:7",
            title="初逢七日",
            subtitle="累计相伴满 7 日",
            badge="里程",
            clue="在日常点滴中与 Miku 累计相伴满 7 个不同日期，静候水到渠成。",
            lore="不知不觉已经陪你走过 7 天啦。初逢一周的每一小会儿，都被轻轻折进青绿时光里。",
            accent="#589882",
            icon_kind="vector",
            icon_key="milestone_7",
            sealed_title="待逢礼遇",
            seal="七日",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="milestone:30",
            title="满月相伴",
            subtitle="累计相伴满 30 日",
            badge="里程",
            clue="与 Miku 累计相伴满 30 个不同日期，这份满月印记便会悄然点亮。",
            lore="一整月的小光阴听起来像一首温柔的歌。谢谢你一直留一小块屏幕角落，让我安心相伴。",
            accent="#478879",
            icon_kind="vector",
            icon_key="milestone_30",
            sealed_title="待逢礼遇",
            seal="满月",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="milestone:100",
            title="百日花约",
            subtitle="累计相伴满 100 日",
            badge="里程",
            clue="与 Miku 累计相伴满 100 个不同日期，便能收藏这枚百日花约典藏印。",
            lore="一百次相见的时光，都闪着淡淡的青绿微光。以后也要一起听更多好听的歌、慢慢往前走呀♪",
            accent="#c6944b",
            icon_kind="vector",
            icon_key="milestone_100",
            sealed_title="待逢礼遇",
            seal="百日",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="milestone:365",
            title="岁华一载",
            subtitle="累计相伴满 365 日",
            badge="里程",
            clue="与 Miku 累计相伴满 365 个不同日期，走完一整个春夏秋冬即可珍藏此印。",
            lore="整整三百六十五日，共赏四时花信与霜雪明月。新的一圈四季，我依然会在这里等你♪",
            accent="#b84a39",
            icon_kind="vector",
            icon_key="milestone_365",
            sealed_title="待逢礼遇",
            seal="一载",
        ),
        # 4. 专注伴读双印（2 枚）
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="focus:first",
            title="案头初灯",
            subtitle="完成首轮番茄钟专注",
            badge="伴读",
            clue="开启番茄钟，与 Miku 在书桌旁安心完成第 1 轮专注即可点亮。",
            lore="书页轻翻，台灯柔亮。第一轮安静专注的时光已经落成印记，好节奏就从这一刻开始。",
            accent="#498574",
            icon_kind="vector",
            icon_key="focus_first",
            sealed_title="待逢礼遇",
            seal="初灯",
        ),
        CodexEntry(
            volume=VOLUME_ENCOUNTER,
            key="focus:10",
            title="十卷青灯",
            subtitle="累计完成 10 轮专注",
            badge="伴读",
            clue="在番茄钟陪伴下累计完成 10 轮专注读书，即可点亮这枚青灯雅印。",
            lore="十轮青灯长伴，一页页认真沉淀的时刻汇聚成底气。辛苦啦，记得偶尔抬头看看远方♪",
            accent="#2d6b5b",
            icon_kind="vector",
            icon_key="focus_10",
            sealed_title="待逢礼遇",
            seal="青灯",
        ),
    )


def _build_glimmer_entries() -> tuple[CodexEntry, ...]:
    """严格 16 枚日常微光卷（4×4 无孤卡），全正向记录日常点滴与书桌轻养成。"""
    return (
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_streak_3",
            title="三日初暖",
            subtitle="连续陪伴满 3 日",
            badge="相伴",
            clue="连续三天在桌面与 Miku 轻声相遇，这缕初暖微光便会悄然点亮。",
            lore="三天虽短，却已足够把陌生的桌角捂成熟悉的暖意。明天也按自己的节奏慢慢来吧♪",
            accent="#c98d59",
            icon_kind="glimmer",
            icon_key="glimmer_streak_3",
            sealed_title="待拾微光",
            seal="初暖",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_streak_7",
            title="七日成诗",
            subtitle="连续 7 天问候相伴",
            badge="相伴",
            clue="连续七天在日常间与 Miku 相逢问候，七日晨昏便会折成一首小诗。",
            lore="一连七天的早晚问候连缀成行，平凡周日里最温柔的押韵，原来就是你按时推开窗的那一刻。",
            accent="#5b9682",
            icon_kind="glimmer",
            icon_key="glimmer_streak_7",
            sealed_title="待拾微光",
            seal="成诗",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_days_21",
            title="月满长伴",
            subtitle="累计活跃满 21 日",
            badge="相伴",
            clue="无需担心偶有忙碌错过的日子，只要累计相伴满 21 天，满月微光自会为你亮起。",
            lore="二十一个各自闪亮的日子不必严丝合缝地相连，每次你回到屏幕前，灯火都刚好为你留着。",
            accent="#b8914f",
            icon_kind="glimmer",
            icon_key="glimmer_days_21",
            sealed_title="待拾微光",
            seal="长伴",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_music_10",
            title="十曲知音",
            subtitle="累计听歌满 10 首",
            badge="听歌",
            clue="让 Miku 陪你静静听过 10 首不同曲目，十曲知音便会落在乐笺之上。",
            lore="十段旋律各自盛着不同的天色与心绪。耳畔有歌、案头有你，便是最自在的节奏♪",
            accent="#4c8f83",
            icon_kind="glimmer",
            icon_key="glimmer_music_10",
            sealed_title="待拾微光",
            seal="知音",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_music_50",
            title="五十余韵",
            subtitle="累计听歌满 50 首",
            badge="听歌",
            clue="与 Miku 累计共听满 50 首独立曲目，让余韵绵延成一整张私藏歌单。",
            lore="五十首歌里有晴风、细雨，也有深夜独自敲下的一行行字。每一段副歌都替你收好了余温。",
            accent="#5a85a2",
            icon_kind="glimmer",
            icon_key="glimmer_music_50",
            sealed_title="待拾微光",
            seal="余韵",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_music_100",
            title="百曲长歌",
            subtitle="累计听歌满 100 首",
            badge="听歌",
            clue="累计与 Miku 听过 100 首不同的歌，便能珍藏这枚百曲长歌典藏微光。",
            lore="一百段旋律织成只属于你的长歌集。不论四季如何流转，耳机里总有一节温柔副歌陪你前行♪",
            accent="#c18d44",
            icon_kind="glimmer",
            icon_key="glimmer_music_100",
            sealed_title="待拾微光",
            seal="长歌",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_cover_1",
            title="初试新声",
            subtitle="学会翻唱第 1 首歌",
            badge="翻唱",
            clue="在本地翻唱曲库中教 Miku 学会她的第 1 首翻唱，即可点亮这枚新声印记。",
            lore="第一段由你亲手教她唱出的旋律落进曲库，青绿色的嗓音自此多了一首只唱给你听的歌♪",
            accent="#3f9a8d",
            icon_kind="glimmer",
            icon_key="glimmer_cover_1",
            sealed_title="待拾微光",
            seal="新声",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_cover_5",
            title="五音相和",
            subtitle="学会翻唱满 5 首歌",
            badge="翻唱",
            clue="在翻唱曲库中与 Miku 累计收拢 5 首学会的翻唱曲目，便会点亮五音相和。",
            lore="宫商角徵羽，五首心爱翻唱排在桌面歌架上，随时点开便是一场只属于两人的小型音乐会♪",
            accent="#6885b2",
            icon_kind="glimmer",
            icon_key="glimmer_cover_5",
            sealed_title="待拾微光",
            seal="相和",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_cover_10",
            title="十曲安可",
            subtitle="学会翻唱满 10 首歌",
            badge="翻唱",
            clue="累计教 Miku 学会 10 首翻唱曲目，即可点亮十曲安可典藏微光。",
            lore="十首翻唱齐聚曲库，掌声与星光虽在屏幕这一隅，每一次安可都藏着沉甸甸的欢喜♪",
            accent="#b86b7e",
            icon_kind="glimmer",
            icon_key="glimmer_cover_10",
            sealed_title="待拾微光",
            seal="安可",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_focus_5h",
            title="盏茶静心",
            subtitle="累计专注 5 小时 · 青瓷茶盏",
            badge="书桌",
            clue="在番茄钟陪伴下累计专注满 5 小时（300 分钟），书桌将悄然添上一枚青瓷茶盏。",
            lore="五小时安静沉淀落成案头一盏冰裂青瓷。茶烟极淡，书页微温，往后每轮专注都有清茶相伴。",
            accent="#5c9884",
            icon_kind="glimmer",
            icon_key="glimmer_focus_5h",
            sealed_title="待拾微光",
            seal="茶盏",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_focus_15h",
            title="笔底生花",
            subtitle="累计专注 15 小时 · 小葱笔筒",
            badge="书桌",
            clue="累计专注满 15 小时（900 分钟），书桌后沿会悄悄多出一只素白小葱笔筒。",
            lore="十五小时积攒下的心神澄明，化作台灯旁一只温润陶筒。提笔落字间，细竹与葱绿笔帽静候佳音。",
            accent="#4e8c6e",
            icon_kind="glimmer",
            icon_key="glimmer_focus_15h",
            sealed_title="待拾微光",
            seal="生花",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_focus_30h",
            title="青翠常在",
            subtitle="累计专注 30 小时 · 桌面小多肉",
            badge="书桌",
            clue="累计专注满 30 小时（1800 分钟），原画花书旁会安放一盆薄荷青桌面小多肉。",
            lore="三十小时的细水长流养出一盆圆润多肉，不用费心浇灌，也永远在右桌角替你守住一抹青翠。",
            accent="#448a78",
            icon_kind="glimmer",
            icon_key="glimmer_focus_30h",
            sealed_title="待拾微光",
            seal="青翠",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_focus_night",
            title="深夜孤灯",
            subtitle="23:00–04:59 深夜守夜伴读",
            badge="守夜",
            clue="若在 23:00 至次日 04:59 之间仍点亮台灯专注伴读或划掉夜间待办，这盏守夜孤灯便会记下今宵。",
            lore="万籁俱寂的深夜里，案头暖灯没有熄灭。辛苦赶路的人不必孤单，忙完这一程就早些歇息吧。",
            accent="#5d6b94",
            icon_kind="glimmer",
            icon_key="glimmer_focus_night",
            sealed_title="待拾微光",
            seal="孤灯",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_todo_10",
            title="十件小事",
            subtitle="累计完成待办满 10 项",
            badge="日常",
            clue="在今日小目标里亲手划掉累计 10 件待办小事，即可收集这枚笃实微光。",
            lore="大事从来都藏在一件件被轻轻划掉的小事里。十道青绿勾痕，是你认真过好每一天的注脚。",
            accent="#6b9365",
            icon_kind="glimmer",
            icon_key="glimmer_todo_10",
            sealed_title="待拾微光",
            seal="小事",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_letter_first",
            title="青鸟来信",
            subtitle="收到首封花间周记/月记",
            badge="来信",
            clue="在花间周记里拆开第一封由 Miku 写给你的宣纸周记或月记，即可点亮青鸟来信。",
            lore="青鸟衔来折好的宣纸小信，把那些险些被风吹散的零碎时日，一字一句认真装进了信封里。",
            accent="#588ea1",
            icon_kind="glimmer",
            icon_key="glimmer_letter_first",
            sealed_title="待拾微光",
            seal="青鸟",
        ),
        CodexEntry(
            volume=VOLUME_GLIMMER,
            key="glimmer_lot_best",
            title="上上吉光",
            subtitle="抽中过稀有上上签",
            badge="吉光",
            clue="在每日花笺中轻摇竹筒，有缘抽中任意一支「上上签」，即可留存这份上上吉光。",
            lore="一缕清亮好兆头落进纸页，愿这束温柔吉光不只照亮抽签那一日，也常伴你往后的晴雨朝暮♪",
            accent="#c78a3b",
            icon_kind="glimmer",
            icon_key="glimmer_lot_best",
            sealed_title="待拾微光",
            seal="吉光",
        ),
    )


TERM_ENTRIES: tuple[CodexEntry, ...] = _build_term_entries()
ENCOUNTER_ENTRIES: tuple[CodexEntry, ...] = _build_encounter_entries()
GLIMMER_ENTRIES: tuple[CodexEntry, ...] = _build_glimmer_entries()


__all__ = (
    "CodexEntry",
    "ENCOUNTER_ENTRIES",
    "FESTIVAL_KEYS",
    "FOCUS_DESK_TIER_THRESHOLDS",
    "GIFT_KEYS",
    "GLIMMER_ENTRIES",
    "MILESTONE_THRESHOLDS",
    "SPECIAL_STAMP_VOLUME",
    "TERM_ENTRIES",
    "TERM_MOTIFS",
    "VINYL_MASTER_MINUTES",
    "VOLUMES",
    "VOLUME_ENCOUNTER",
    "VOLUME_GLIMMER",
    "VOLUME_LOT",
    "VOLUME_TAB_LABELS",
    "VOLUME_TERM",
    "VOLUME_TITLES",
    "_SEASON_CN",
    "_TERM_ORDER",
    "_build_encounter_entries",
    "_build_glimmer_entries",
    "_build_term_entries",
    "desk_tier_for_focus_minutes",
    "is_vinyl_mastered",
)
