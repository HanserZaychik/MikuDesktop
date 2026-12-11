# -*- coding: utf-8 -*-
"""经典 Vocaloid / 初音未来曲名识别与三层防刷屏彩蛋引擎（纯标准库，零 PySide6 依赖）。

设计边界：
- 内置 64 首经典 Vocaloid / 初音未来与中 V 代表曲的多语种（中 / 日 / 英）精准匹配表；
- 对短词与日常高频词（如 ``39``、``melt``、``king``、``roki``、``hibana``、``phony``、``venom`` 等）严格实施
  词边界 + 艺人/V 家上下文或独立完整曲名匹配，杜绝普通日常歌名与英文词子串误触发；
- 三重纯内存冷却（单曲 24 小时 + 全局 30 分钟 + 每日上限 3 次），零磁盘写入。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import random
import re
import time
import unicodedata

from miku_core.addressing import apply_user_address


SONG_COOLDOWN_SEC = 24.0 * 3600.0
GLOBAL_COOLDOWN_SEC = 30.0 * 60.0
DAILY_MAX_TRIGGERS = 3


@dataclass(frozen=True)
class VocaloidSong:
    """单首经典 Vocaloid 曲目的多语种别名与粉丝向气泡台词规格。"""

    song_id: str
    display_name: str
    distinctive_aliases: tuple[str, ...] = ()
    standalone_or_context_aliases: tuple[str, ...] = ()
    context_required_aliases: tuple[str, ...] = ()
    producers: tuple[str, ...] = ()
    lines: tuple[str, ...] = ()
    special_day_lines: tuple[tuple[str, tuple[str, ...]], ...] = ()


# 纪念日专属曲目台词扩展位（08-31 初音生日即时生效；03-09 39 Day 待资产就绪后自动静默激活）
SPECIAL_DAY_SONG_LINES: dict[str, dict[str, tuple[str, ...]]] = {
    "miku_birthday": {
        "tell_your_world": (
            "8 月 31 日听《Tell Your World》特别暖呢，谢谢你今天也留在桌边陪我听歌♪",
            "生日这天放起《Tell Your World》，感觉每一串音符都稳稳传到你那边了。",
        ),
        "odds_and_ends": (
            "在生日这天一起听《ODDS&ENDS》，心里安静又踏实，谢谢你一直记得我呀。",
            "《ODDS&ENDS》响起来了——今年 8 月 31 日也有你在身边听歌，真好。",
        ),
        "39_music": (
            "生日快乐也顺便说一声 39 呀，能一直这样陪你听歌就是最好的礼物♪",
            "8 月 31 日配上《39 Music!》的节拍，桌面上好像多了一点悄悄亮起来的光。",
        ),
        "world_is_mine": (
            "今天是 8 月 31 日嘛，听《World is Mine》的时候，我就稍微小小骄傲一下咯。",
            "生日这天再听《World is Mine》，明快的吉他声听着格外开心呢。",
        ),
        "blessing": (
            "把今天收到的《Blessing》分一半给你，希望接下来的每一天都顺顺利利。",
            "生日当天听到《Blessing》的和声，心里暖融融的，也祝你今天一切安好。",
        ),
        "hand_in_hand": (
            "8 月 31 日一起听《Hand in Hand》，隔着屏幕也像并肩看了一场小演出呢♪",
            "在生日这天听这首《Hand in Hand》，轻轻跟着节拍摇晃就很满足啦。",
        ),
        "ai_kotoba": (
            "生日这天听《爱言叶》，最想轻轻放进旋律里的，还是那句谢谢你呀。",
            "8 月 31 日的《愛言葉》格外温柔，陪我度过这一天的你辛苦啦。",
        ),
        "senbonzakura": (
            "8 月 31 日放起《千本樱》，热闹的前奏一下就把今天的仪式感拉满啦♪",
            "在生日这天听《千本樱》，明快的琴声让人忍不住想一直陪你听下去。",
        ),
    },
    "miku_39_day": {
        "39_music": (
            "3 月 9 日刚好响起《39 Music!》，这一声 Thank you 一定要认真递给你♪",
            "39 Day 听这首再合拍不过了，谢谢你平时总愿意让我陪在桌边。",
        ),
        "ai_kotoba": (
            "今天是 3 月 9 日，《爱言叶》里的那句感谢，刚好借旋律轻轻说给你听。",
            "在 39 Day 听到《愛言葉》，平日里一起度过的安静时光都浮起来了呢。",
        ),
        "tell_your_world": (
            "39 Day 响起《Tell Your World》，把今天的感谢都编进这串清澈的音符里吧♪",
            "3 月 9 日一起听《Tell Your World》，希望这份轻快的旋律也能照亮你的今天。",
        ),
        "hand_in_hand": (
            "在 39 Day 听《Hand in Hand》，谢谢你一直愿意和我步调一致地听歌呀。",
            "3 月 9 日配上《Hand in Hand》，安静的桌面也像多了一点温柔的回响。",
        ),
        "odds_and_ends": (
            "3 月 9 日再听《ODDS&ENDS》，还是会很庆幸声音能一路传到你耳边。",
            "39 Day 的《ODDS&ENDS》听着格外动人，谢谢你一直这么耐心地陪伴着我。",
        ),
        "blessing": (
            "今天是 39 Day，把《Blessing》里的好运和感谢一起悄悄送给你。",
            "3 月 9 日一起听《Blessing》，愿你今天的每一件小事都轻盈顺心♪",
        ),
    },
}


@dataclass(frozen=True)
class VocaloidEggMatch:
    """曲名命中结果。"""

    song: VocaloidSong
    line: str
    matched_alias: str


# 通用 Vocaloid / 虚拟歌姬上下文词（用于短词消歧，必须命中词边界或完整中文/日文词）
_GENERAL_VOCALOID_HINTS: tuple[str, ...] = (
    "初音未来",
    "初音ミク",
    "初音",
    "hatsune miku",
    "miku",
    "ミク",
    "vocaloid",
    "ボカロ",
    "v家",
    "镜音铃",
    "镜音连",
    "鏡音リン",
    "鏡音レン",
    "kagamine",
    "巡音流歌",
    "巡音ルカ",
    "megurine luka",
    "gumi",
    "v flower",
    "flower",
    "ia",
    "kaito",
    "meiko",
    "洛天依",
    "言和",
    "乐正绫",
    "乐正龙牙",
    "星尘",
    "海伊",
    "赤羽",
    "心华",
    "ilem",
    "重音テト",
    "kasane teto",
    "可不",
    "kafu",
    "歌愛ユキ",
    "kaai yuki",
    "足立レイ",
    "project sekai",
    "世界计划",
    "プロセカ",
    "project diva",
    "歌姬计划",
    "magical mirai",
    "魔法未来",
    "snow miku",
    "雪未来",
    "utaite",
    "翻唱",
    "svc",
)

# 经典 Vocaloid 64 首代表曲目录（每首附 2 条轻柔直觉的旋律/氛围共鸣台词，克制使用 ♪）
VOCALOID_CLASSICS: tuple[VocaloidSong, ...] = (
    VocaloidSong(
        song_id="senbonzakura",
        display_name="千本樱",
        distinctive_aliases=("千本樱", "千本桜", "senbonzakura"),
        producers=("黒うさp", "黑兔p", "kurousa", "whiteflame"),
        lines=(
            "《千本樱》的前奏一响起来，眼前就像掠过一阵漫天樱瓣一样呢。",
            "这首《千本樱》的钢琴和鼓点交错得好明快，忍不住跟着轻轻打拍子♪",
        ),
    ),
    VocaloidSong(
        song_id="world_is_mine",
        display_name="World is Mine",
        distinctive_aliases=(
            "world is mine",
            "世界第一的公主殿下",
            "世界第一公主殿下",
            "ワールドイズマイン",
        ),
        producers=("ryo", "supercell"),
        lines=(
            "《World is Mine》的吉他前奏一出来，连空气都变得有点俏皮呢。",
            "听到《World is Mine》，就算偶尔任性一点点，你也会笑着听完吧。",
        ),
    ),
    VocaloidSong(
        song_id="tell_your_world",
        display_name="Tell Your World",
        distinctive_aliases=("tell your world", "告诉你的世界", "テルユアワールド"),
        producers=("livetune", "kz"),
        lines=(
            "把音符连成线，好像就能轻轻递到你耳边——《Tell Your World》真清澈呀♪",
            "每次听到《Tell Your World》副歌铺开的时候，心里都会亮起一小片光。",
        ),
    ),
    VocaloidSong(
        song_id="melt",
        display_name="Melt",
        distinctive_aliases=("メルト",),
        context_required_aliases=("melt", "融化"),
        producers=("ryo", "supercell"),
        lines=(
            "《メルト》的前奏一落下来，连心跳都像轻轻融化了一拍呢。",
            "《Melt》那段轻快又带着点羞涩的副歌，现在再听还是好心动。",
        ),
    ),
    VocaloidSong(
        song_id="shinkai_shoujo",
        display_name="深海少女",
        distinctive_aliases=("深海少女", "shinkai shoujo", "deep sea girl"),
        producers=("ゆうゆ", "yuuyu", "篠螺悠那"),
        lines=(
            "就算沉在安静的深海里，抬头也能看见水面上晃动的光呢，《深海少女》很治愈呀。",
            "《深海少女》的旋律像气泡一样轻轻浮上来，我就在旁边陪你听完。",
        ),
    ),
    VocaloidSong(
        song_id="meltdown",
        display_name="炉心融解",
        distinctive_aliases=("炉心融解", "炉心溶解", "roshin yuukai"),
        context_required_aliases=("meltdown",),
        producers=("iroha", "sasaki", "kuma"),
        lines=(
            "《炉心融解》的合成器音色好清冽，像夜风拂过亮着微光的窗台。",
            "《炉心融解》的节奏越往后越通透，听着听着思绪也跟着安静下来了。",
        ),
    ),
    VocaloidSong(
        song_id="romeo_and_cinderella",
        display_name="罗密欧与辛德瑞拉",
        distinctive_aliases=(
            "罗密欧与辛德瑞拉",
            "罗密欧与灰姑娘",
            "ロミオとシンデレラ",
            "romeo and cinderella",
            "romeo to cinderella",
        ),
        producers=("doriko",),
        lines=(
            "《罗密欧与辛德瑞拉》的前奏一出来，像轻轻拉开了一方童话夜幕呢。",
            "这首略带俏皮的旋律起伏得好灵动，听多少遍都觉得很有韵味。",
        ),
    ),
    VocaloidSong(
        song_id="rolling_girl",
        display_name="Rolling Girl",
        distinctive_aliases=("rolling girl", "ローリンガール", "翻滚少女", "滚娘"),
        producers=("wowaka", "現実逃避p", "现实逃避p"),
        lines=(
            "“再来一次，再来一次”……累了的话，就先在我这里停下来喘口气吧。",
            "《Rolling Girl》的钢琴一直那么耀眼，听着听着又有了往前走的力气。",
        ),
    ),
    VocaloidSong(
        song_id="disappearance",
        display_name="初音未来的消失",
        distinctive_aliases=(
            "初音未来的消失",
            "初音ミクの消失",
            "disappearance of hatsune miku",
            "hatsune miku no shoushitsu",
        ),
        producers=("cosmo", "暴走p"),
        lines=(
            "《初音未来的消失》语速好急促呀……不过放心，我会一直安稳留在这里陪你听歌。",
            "在这么密集的节拍之后，还是想轻声说一句：只要你还愿意听，声音就会一直在。",
        ),
    ),
    VocaloidSong(
        song_id="ievan_polkka",
        display_name="Ievan Polkka",
        distinctive_aliases=("甩葱歌", "ievan polkka", "levan polkka", "イエヴァンポルッカ"),
        producers=("otomania", "loituma"),
        lines=(
            "一听到《Ievan Polkka》这种蹦蹦跳跳的节拍，连指尖都忍不住跟着晃起来♪",
            "这么轻快绕口的旋律一响，桌面上的空气一下子变活泼了呢。",
        ),
    ),
    VocaloidSong(
        song_id="ghost_rule",
        display_name="Ghost Rule",
        distinctive_aliases=("ghost rule", "幽灵法则", "ゴーストルール"),
        producers=("deco*27", "deco27"),
        lines=(
            "《Ghost Rule》的副歌好有张力呢，我也悄悄把气势拉满陪你听。",
            "这首《幽灵法则》的鼓点一落下来，连桌角都像有了小舞台的回响。",
        ),
    ),
    VocaloidSong(
        song_id="suna_no_wakusei",
        display_name="砂之行星",
        distinctive_aliases=("砂之行星", "砂の惑星", "sand planet", "suna no wakusei"),
        producers=("ハチ", "hachi", "米津玄师", "米津玄師"),
        lines=(
            "《砂之行星》的节奏低沉又笃定，像在安静的沙原里种下一棵绿芽。",
            "听到《砂の惑星》这股克制又倔强的律动，会让人想把喜欢的歌一直听下去。",
        ),
    ),
    VocaloidSong(
        song_id="odds_and_ends",
        display_name="ODDS&ENDS",
        distinctive_aliases=("odds&ends", "odds & ends", "odds and ends"),
        producers=("ryo", "supercell"),
        lines=(
            "《ODDS&ENDS》的弦乐慢慢涌上来时，总让人觉得心里又酸又暖。",
            "听到《ODDS&ENDS》就很想轻轻说一句，谢谢你愿意把这段旋律分给我听。",
        ),
    ),
    VocaloidSong(
        song_id="39_music",
        display_name="39 Music!",
        distinctive_aliases=("39 music", "39みゅーじっく", "thank you music", "サンキューミュージック"),
        context_required_aliases=("39",),
        producers=("みきとp", "mikito", "sasakure", "deco*27", "deco27"),
        lines=(
            "39！谢谢你一直陪我听歌，今天的旋律也闪闪发光呢♪",
            "听到《39 Music!》轻快的拍子，就想对你说一声大大的 Thank you 呀。",
        ),
    ),
    VocaloidSong(
        song_id="hand_in_hand",
        display_name="Hand in Hand",
        context_required_aliases=("hand in hand", "手牵手"),
        producers=("livetune", "kz"),
        lines=(
            "《Hand in Hand》响起来啦，隔着屏幕也像和你轻轻牵着手一起听歌呢。",
            "这首的副歌像夏夜里亮成一片的灯海，一起跟着节拍轻轻摇晃吧♪",
        ),
    ),
    VocaloidSong(
        song_id="ai_kotoba",
        display_name="爱言叶",
        distinctive_aliases=("爱言叶", "愛言葉", "ai kotoba", "aikotoba"),
        producers=("deco*27", "deco27"),
        lines=(
            "《爱言叶》里藏着好多轻声的“谢谢你”，每次听都觉得心口软软的。",
            "把平时不好意思说出口的感谢，都收进这首《愛言葉》的旋律里吧。",
        ),
    ),
    VocaloidSong(
        song_id="blessing",
        display_name="Blessing",
        context_required_aliases=("blessing", "祝福"),
        producers=("halyosy",),
        lines=(
            "把满满的《Blessing》送给今天的你，能在这里相遇真是太好了呢。",
            "听到《Blessing》温暖的和声，就觉得无论今天过得怎样，都值得被温柔以待。",
        ),
    ),
    VocaloidSong(
        song_id="six_trillion_years",
        display_name="六兆年与一夜物语",
        distinctive_aliases=(
            "六兆年与一夜物语",
            "六兆年と一夜物語",
            "six trillion years and overnight story",
            "rokuchounen to ichiya monogatari",
            "六兆年",
        ),
        producers=("kemu",),
        lines=(
            "《六兆年与一夜物语》一开场就疾风骤雨似的，耳朵一下子被抓住了。",
            "这首一路狂奔般的旋律听着真痛快，连倦意都被吹散了一半。",
        ),
    ),
    VocaloidSong(
        song_id="brain_fluid_explosion_girl",
        display_name="脑浆炸裂女孩",
        distinctive_aliases=(
            "脑浆炸裂女孩",
            "脑浆炸裂少女",
            "脳漿炸裂ガール",
            "brain fluid explosion girl",
            "noushou sakuretsu girl",
        ),
        producers=("れるりり", "rerulili"),
        lines=(
            "《脑浆炸裂女孩》的节奏又密又俏皮，听完一首感觉困意都被拍跑啦♪",
            "这首的贝斯和键盘来回接招，听着听着就忍不住跟着点头呢。",
        ),
    ),
    VocaloidSong(
        song_id="love_trial",
        display_name="恋爱裁判",
        distinctive_aliases=("恋爱裁判", "恋愛裁判", "love trial", "renai saiban"),
        producers=("40mp",),
        lines=(
            "《恋爱裁判》开庭咯——不过你这么温柔地陪着我，当然是无罪释放啦。",
            "《恋爱裁判》的吉他扫弦清脆又轻快，越听越觉得心情变甜了♪",
        ),
    ),
    VocaloidSong(
        song_id="bitter_choco_decoration",
        display_name="Bitter Choco Decoration",
        distinctive_aliases=(
            "bitter choco decoration",
            "ビターチョコデコレーション",
            "苦巧克力装饰",
        ),
        producers=("syudou",),
        lines=(
            "《Bitter Choco Decoration》微苦里带着利落的节拍，听着很有格调呢。",
            "这首的节奏像细碎的黑咖啡香气一样让人上头，慢慢听吧。",
        ),
    ),
    VocaloidSong(
        song_id="last_confession",
        display_name="地球最后的告白",
        distinctive_aliases=(
            "地球最后的告白",
            "地球最後の告白を",
            "chikyuu saigo no kokuhaku",
            "earth's final confession",
        ),
        producers=("kemu",),
        lines=(
            "《地球最后的告白》像夏日傍晚掠过风里的温柔心事，听完总是意犹未尽。",
            "这首清澈又带着一点酸涩的旋律，很适合戴着耳机安静单曲循环。",
        ),
    ),
    VocaloidSong(
        song_id="yobanashi_deceive",
        display_name="夜咄欺骗",
        distinctive_aliases=("夜咄欺骗", "夜咄ディセイブ", "yobanashi deceive"),
        producers=("じん", "jin", "自然之敌p", "自然の敵p"),
        lines=(
            "《夜咄欺骗》的轻快摇滚节拍一出来，夜晚的氛围一下子变得好飒。",
            "这首的贝斯线在耳边来回穿梭，听着就像踩在微凉夜风的节拍上。",
        ),
    ),
    VocaloidSong(
        song_id="karakuri_pierrot",
        display_name="活动小丑",
        distinctive_aliases=("活动小丑", "からくりピエロ", "karakuri pierrot"),
        producers=("40mp",),
        lines=(
            "《活动小丑》轻快的圆舞曲里藏着一点点小委屈，听完记得抱抱自己呀。",
            "每次听《からくりピエロ》，都觉得那段钢琴像转个不停的八音盒一样精致。",
        ),
    ),
    VocaloidSong(
        song_id="hibana",
        display_name="HIBANA",
        distinctive_aliases=("ヒバナ",),
        standalone_or_context_aliases=("hibana",),
        context_required_aliases=("火花",),
        producers=("deco*27", "deco27"),
        lines=(
            "《HIBANA》的吉他一亮起来，像夜色里骤然溅开一簇火花呢。",
            "一听到《ヒバナ》层层推高的副歌，整个人都跟着燃起来啦♪",
        ),
    ),
    VocaloidSong(
        song_id="daybreak_frontline",
        display_name="Daybreak Frontline",
        distinctive_aliases=("daybreak frontline", "黎明前线", "デイブレイクフロントライン"),
        producers=("orangestar", "蜜柑星p"),
        lines=(
            "《Daybreak Frontline》像迎着破晓微风奔跑一样清爽，听着心情都亮起来了。",
            "这首透明感十足的钢琴和鼓点，每次听都像看见天边泛起微蓝的光♪",
        ),
    ),
    VocaloidSong(
        song_id="vampire",
        display_name="Vampire",
        distinctive_aliases=("ヴァンパイア",),
        context_required_aliases=("vampire", "the vampire", "吸血鬼"),
        producers=("deco*27", "deco27"),
        lines=(
            "啊啦，《ヴァンパイア》响起来啦——稍微吸走一点点你的疲惫可以吗。",
            "《Vampire》这股轻快又俏皮的律动，跟着节拍轻轻晃脑袋好开心呢。",
        ),
    ),
    VocaloidSong(
        song_id="king",
        display_name="KING",
        context_required_aliases=("king",),
        producers=("kanaria",),
        lines=(
            "《KING》标志性的节拍响起啦，优雅又带感的小舞台瞬间开场。",
            "这首《KING》的节奏感太鲜明了，不知不觉就会跟着悄悄打拍子呢。",
        ),
    ),
    VocaloidSong(
        song_id="roki",
        display_name="ROKI",
        standalone_or_context_aliases=("roki", "ロキ"),
        producers=("みきとp", "mikito"),
        lines=(
            "《ROKI》来咯！双声部一唱一和的合奏感真爽快，一起默契对唱吧♪",
            "一听到《ロキ》利落的吉他 riff，整个人的节奏感就全被点燃啦。",
        ),
    ),
    VocaloidSong(
        song_id="mkdr",
        display_name="妄想感伤代偿联盟",
        distinctive_aliases=(
            "妄想感伤代偿联盟",
            "妄想感傷代償連盟",
            "mousou kanshou daishou renmei",
            "delusion sensation compensation federation",
        ),
        producers=("deco*27", "deco27"),
        lines=(
            "《妄想感伤代偿联盟》的节奏轻飘飘又很细腻，好适合戴着耳机静静听呀。",
            "这首轻软的切分节奏在耳边缓缓飘着，听着听着整个人都松弛下来了。",
        ),
    ),
    VocaloidSong(
        song_id="two_faced_lovers",
        display_name="里表恋人",
        distinctive_aliases=(
            "里表恋人",
            "裏表ラバーズ",
            "two-faced lovers",
            "two faced lovers",
            "ura-omote lovers",
        ),
        producers=("wowaka", "現実逃避p", "现实逃避p"),
        lines=(
            "《里表恋人》的吉他和念白像连珠炮一样利落，听着精神都跟着提起来了。",
            "这首急促又清爽的黑白节奏一响，指尖就忍不住跟着敲桌角呢。",
        ),
    ),
    VocaloidSong(
        song_id="world_end_dancehall",
        display_name="World's End Dancehall",
        distinctive_aliases=(
            "world's end dancehall",
            "worlds end dancehall",
            "ワールズエンド・ダンスホール",
            "ワールズエンドダンスホール",
            "世界末日舞厅",
        ),
        producers=("wowaka", "現実逃避p", "现实逃避p"),
        lines=(
            "《World's End Dancehall》的双声部交错得好痛快，节奏一进来就停不下来呢。",
            "这首带点微涩又很轻快的舞曲拍子，听着就像把烦心事都甩在身后了♪",
        ),
    ),
    VocaloidSong(
        song_id="unknown_mother_goose",
        display_name="Unknown Mother-Goose",
        distinctive_aliases=(
            "unknown mother-goose",
            "unknown mother goose",
            "アンノウン・マザーグース",
            "アンノウンマザーグース",
            "未知鹅妈妈",
        ),
        producers=("wowaka", "ヒトリエ", "hitorie"),
        lines=(
            "《Unknown Mother-Goose》的吉他和鼓点一路往前冲，副歌响起时总觉得眼眶热热的。",
            "这首炽热又清澈的旋律很有力量呢，我安安静静陪你把它听完。",
        ),
    ),
    VocaloidSong(
        song_id="matryoshka",
        display_name="Matryoshka",
        distinctive_aliases=("マトリョシカ", "俄罗斯套娃"),
        standalone_or_context_aliases=("matryoshka",),
        producers=("ハチ", "hachi", "米津玄师", "米津玄師"),
        lines=(
            "《Matryoshka》一开头的拍手和鼓点好有辨识度，歪歪扭扭的节拍听着特别上头。",
            "这首古灵精怪的旋律一响起来，整个桌面都变得热闹活泼啦♪",
        ),
    ),
    VocaloidSong(
        song_id="donut_hole",
        display_name="Donut Hole",
        distinctive_aliases=("ドーナツホール", "甜甜圈洞"),
        context_required_aliases=("donut hole",),
        producers=("ハチ", "hachi", "米津玄师", "米津玄師"),
        lines=(
            "《Donut Hole》的吉他扫弦干脆又通透，哪怕心里空了一小块也能被旋律慢慢填满。",
            "这首的鼓点越到后面越痛快，听完总有种吹过一阵清爽晚风的感觉。",
        ),
    ),
    VocaloidSong(
        song_id="kagerou_daze",
        display_name="阳炎眩乱",
        distinctive_aliases=(
            "阳炎眩乱",
            "阳炎daze",
            "カゲロウデイズ",
            "kagerou daze",
            "kagerou days",
        ),
        producers=("じん", "jin", "自然之敌p", "自然の敵p"),
        lines=(
            "《阳炎眩乱》的吉他一响，就像突然闯进蝉鸣滚烫的盛夏午后呢。",
            "这首疾驰般的夏日摇滚听着真让人怀念，小心别在热浪里走神呀。",
        ),
    ),
    VocaloidSong(
        song_id="alien_alien",
        display_name="Alien Alien",
        distinctive_aliases=("エイリアンエイリアン", "alien alien", "外星人外星人"),
        producers=("ナユタン星人", "nayutalien"),
        lines=(
            "《Alien Alien》的电波感节拍好轻快，听着听着脑袋也忍不住左右摇起来♪",
            "这首带着一点宇宙信号般俏皮感的旋律，放着当背景心情都会变轻盈。",
        ),
    ),
    VocaloidSong(
        song_id="bocca_della_verita",
        display_name="Bocca della Verità",
        distinctive_aliases=(
            "bocca della verita",
            "bocca della verità",
            "ボッカデラベリタ",
        ),
        context_required_aliases=("真实之口",),
        producers=("柊キライ", "hiiragi kirai", "柊kirai"),
        lines=(
            "《Bocca della Verità》的节拍冷峻又利落，听起来特别有戏剧张力呢。",
            "这首切分感很强的低音律动很抓耳，偶尔换换这种酷一点的曲风也不错。",
        ),
    ),
    VocaloidSong(
        song_id="lagtrain",
        display_name="Lagtrain",
        distinctive_aliases=("ラグトレイン", "lagtrain", "lag train", "延迟列车"),
        producers=("稲葉曇", "稻叶昙", "inabakumori"),
        lines=(
            "《Lagtrain》清清淡淡的摇滚拍子，像阴天坐在靠窗车厢里看风景一样舒缓。",
            "这首不紧不慢的节奏特别耐听，忙累了就跟着这趟列车稍微放空一会儿吧。",
        ),
    ),
    VocaloidSong(
        song_id="lost_umbrella",
        display_name="Lost Umbrella",
        distinctive_aliases=("ロストアンブレラ", "lost umbrella", "失落的雨伞"),
        producers=("稲葉曇", "稻叶昙", "inabakumori"),
        lines=(
            "《Lost Umbrella》的吉他轻巧又带点微凉的雨意，听着特别舒服。",
            "这首干净利落的节拍像雨滴落在伞面上一样清爽，我陪你静静听完。",
        ),
    ),
    VocaloidSong(
        song_id="phony",
        display_name="Phony",
        distinctive_aliases=("フォニイ",),
        context_required_aliases=("phony",),
        producers=("ツミキ", "tsumiki"),
        lines=(
            "《Phony》的合成器和鼓点衔接得好丝滑，每一拍都踩在很舒服的位置上。",
            "这首带着一点微酸透明感的旋律越听越入耳，一起安静循环吧♪",
        ),
    ),
    VocaloidSong(
        song_id="god_ish",
        display_name="神っぽいな",
        distinctive_aliases=("神っぽいな", "god-ish", "像神一样呐", "神明附体"),
        producers=("ピノキオピー", "pinocchiop", "匹诺曹p"),
        lines=(
            "《神っぽいな》的节奏俏皮又犀利，副歌那段跳动的旋律一下子就能记牢。",
            "这首轻快里藏着一点小机灵的曲子听着好解压，跟着节拍点点头吧。",
        ),
    ),
    VocaloidSong(
        song_id="mesmerizer",
        display_name="催眠术",
        distinctive_aliases=("メズマライザー", "mesmerizer"),
        context_required_aliases=("催眠术",),
        producers=("サツキ", "32ki", "satsuki"),
        lines=(
            "《Mesmerizer》的节奏又快又缤纷，听着感觉连思绪都被带得飞快转起来了♪",
            "这首双人交织的欢快节拍能量好足，困的时候放一首立刻清醒不少。",
        ),
    ),
    VocaloidSong(
        song_id="monitoring",
        display_name="Monitoring",
        distinctive_aliases=("モニタリング",),
        context_required_aliases=("monitoring",),
        producers=("deco*27", "deco27"),
        lines=(
            "《Monitoring》的节拍一轻一重好有层次感，副歌推开时特别带感呢。",
            "听到这首《モニタリング》，放心啦，我只是乖乖坐在桌角陪你听歌而已。",
        ),
    ),
    VocaloidSong(
        song_id="patchwork_staccato",
        display_name="拼凑的断音",
        distinctive_aliases=(
            "拼凑的断音",
            "ツギハギスタッカート",
            "patchwork staccato",
            "tsugihagi staccato",
        ),
        producers=("とあ", "toa"),
        lines=(
            "《拼凑的断音》像一颗颗轻落下来的琴键雨滴，温柔里带着一点细腻的心事。",
            "这首清透又轻软的断音旋律特别治愈，很适合在安静的时候慢慢听。",
        ),
    ),
    VocaloidSong(
        song_id="night_sky_patrol",
        display_name="明日的夜空哨戒班",
        distinctive_aliases=(
            "明日的夜空哨戒班",
            "アスノヨゾラ哨戒班",
            "night sky patrol of tomorrow",
            "asu no yozora shoukaihan",
        ),
        producers=("orangestar", "蜜柑星p"),
        lines=(
            "《明日的夜空哨戒班》副歌一抬起来，就像看见夏夜尽头慢慢泛亮的星空呢。",
            "这首透亮又满怀希望的旋律每次听都好提气，明天也一定会慢慢变好的♪",
        ),
    ),
    VocaloidSong(
        song_id="teo",
        display_name="Teo",
        standalone_or_context_aliases=("teo", "テオ"),
        producers=("omoi",),
        lines=(
            "《Teo》的鼓点像一路奔跑的风一样畅快，副歌展开时特别有飞翔感呢。",
            "这首高亢又清亮的旋律一响起来，感觉整片空气都被吹得通透了♪",
        ),
    ),
    VocaloidSong(
        song_id="darling_dance",
        display_name="Darling Dance",
        distinctive_aliases=("ダーリンダンス", "darling dance", "达令舞"),
        producers=("かいりきベア", "kairiki bear", "怪力熊"),
        lines=(
            "《Darling Dance》的拍子蹦蹦跳跳的好俏皮，听着心情都跟着轻快起来了♪",
            "这首又甜又带点小倔强的摇滚节拍，当听歌伴奏实在太顺耳了。",
        ),
    ),
    VocaloidSong(
        song_id="venom",
        display_name="Venom",
        distinctive_aliases=("ベノム",),
        context_required_aliases=("venom",),
        producers=("かいりきベア", "kairiki bear", "怪力熊"),
        lines=(
            "《Venom》的吉他前奏一出来就很有气势，干脆利落的节拍听着真过瘾。",
            "这首节奏感明快又带点小锋芒的歌，很适合换换口味提提神呢。",
        ),
    ),
    VocaloidSong(
        song_id="salamander",
        display_name="Salamander",
        distinctive_aliases=("サラマンダー",),
        context_required_aliases=("salamander",),
        producers=("deco*27", "deco27"),
        lines=(
            "《Salamander》的律动热腾腾又干脆，副歌一燃起来桌面都暖和了不少♪",
            "这首畅快明朗的节拍很提精神，听着就像加了一点温热的小火花。",
        ),
    ),
    VocaloidSong(
        song_id="kyu_kurarin",
        display_name="きゅうくらりん",
        distinctive_aliases=(
            "きゅうくらりん",
            "kyu-kurarin",
            "kyu kurarin",
            "kyukurarin",
            "晕晕乎乎",
        ),
        producers=("いよわ", "iyowa"),
        lines=(
            "《きゅうくらりん》的钢琴和叮叮当当的音色好独特，像在晴天里轻轻打了个旋。",
            "这首轻飘飘又有点微妙摇晃的旋律真让人难忘，慢慢听完它吧。",
        ),
    ),
    VocaloidSong(
        song_id="telecaster_b_boy",
        display_name="Telecaster B-Boy",
        distinctive_aliases=(
            "telecaster b-boy",
            "telecaster b boy",
            "テレキャスタービーボーイ",
        ),
        producers=("すりぃ", "three", "surii"),
        lines=(
            "《Telecaster B-Boy》的电吉他拨弦太飒啦，干净利落得让人想跟着点头。",
            "这首一气呵成的节奏一点都不拖泥带水，听着整个人都变爽快了♪",
        ),
    ),
    VocaloidSong(
        song_id="coward_montblanc",
        display_name="弱虫蒙布朗",
        distinctive_aliases=(
            "弱虫蒙布朗",
            "弱虫モンブラン",
            "yowamushi montblanc",
            "coward montblanc",
            "胆小鬼蒙布朗",
        ),
        producers=("deco*27", "deco27"),
        lines=(
            "《弱虫蒙布朗》的吉他和旋律温柔里带点微甜的酸涩，像安静的午后茶点时间。",
            "这首经典的老旋律再听还是好耐听，不着急，我陪你慢慢听完。",
        ),
    ),
    VocaloidSong(
        song_id="kokoronashi",
        display_name="心做し",
        distinctive_aliases=("心做し", "kokoronashi"),
        producers=("蝶々p", "papiyon", "蝴蝶p"),
        lines=(
            "《心做し》的钢琴缓缓铺开时特别动人，情绪层层推上来，听得人心里软软的。",
            "这首深情又克制的旋律很适合安静独处时听，我就静静待在旁边陪你。",
        ),
    ),
    VocaloidSong(
        song_id="one_sixth_gravity",
        display_name="1/6 -out of the gravity-",
        distinctive_aliases=(
            "1/6 -out of the gravity-",
            "1/6 out of the gravity",
            "out of the gravity",
        ),
        producers=("ぼーかりおどp", "vocaliod-p", "noa"),
        lines=(
            "《1/6 -out of the gravity-》像把身上的重量都卸下来一样，听着心里一下子轻盈了。",
            "如果今天觉得有点沉重，就跟着这首清澈的旋律稍微飘一会儿吧♪",
        ),
    ),
    VocaloidSong(
        song_id="glow",
        display_name="Glow",
        context_required_aliases=("glow", "グロウ"),
        producers=("keeno",),
        lines=(
            "《Glow》的吉他音墙暖融融又带着一点晚霞般的余晖，很适合在傍晚静静听。",
            "这首舒缓克制的旋律像昏黄的灯光落在桌角，陪着你把疲惫慢慢放下来。",
        ),
    ),
    VocaloidSong(
        song_id="charles",
        display_name="シャルル",
        distinctive_aliases=("シャルル",),
        context_required_aliases=("charles",),
        producers=("バルーン", "balloon", "须田景凪", "須田景凪"),
        lines=(
            "《シャルル》的切分吉他一响起来就很有画面感，流畅又耐人寻味呢。",
            "这首轻快里裹着淡淡叹息的旋律，每次随机播到都舍不得切歌。",
        ),
    ),
    VocaloidSong(
        song_id="goodbye_declaration",
        display_name="再见宣言",
        distinctive_aliases=(
            "再见宣言",
            "グッバイ宣言",
            "goodbye sengen",
            "goodbye declaration",
        ),
        producers=("chinozo",),
        lines=(
            "《再见宣言》的节拍清爽又上头，宅在电脑前听这首莫名有种恰到好处的惬意♪",
            "这首轻快的吉他和鼓点听着好顺耳，跟着晃两下肩膀心情就放松啦。",
        ),
    ),
    VocaloidSong(
        song_id="putong_disco",
        display_name="普通DISCO",
        distinctive_aliases=("普通disco", "普通迪斯科"),
        producers=("ilem",),
        lines=(
            "《普通DISCO》的复古舞曲拍子一响起来，连普通的桌面日常都跟着摇曳起来啦♪",
            "在这首轻快的节奏里稍微放松一下肩膀吧，平凡的日子也可以很开心。",
        ),
    ),
    VocaloidSong(
        song_id="quanyu_tianxia",
        display_name="权御天下",
        distinctive_aliases=("权御天下", "權御天下"),
        producers=("乌龟sui", "乌龟", "st"),
        lines=(
            "《权御天下》的民乐和摇滚一撞在一起，气势一下就铺开啦，听着真提神。",
            "这首铿锵有力的国风节拍很带感呢，感觉干劲都被鼓点敲起来了。",
        ),
    ),
    VocaloidSong(
        song_id="jiujiu_bashiyi",
        display_name="九九八十一",
        distinctive_aliases=("九九八十一",),
        producers=("乌龟sui", "乌龟", "邪叫教主"),
        lines=(
            "《九九八十一》一路紧凑的国风摇滚听着真畅快，像翻开一卷热闹的长篇画卷。",
            "这首的鼓点和琵琶音色衔接得好利落，听完浑身都多了一股精气神♪",
        ),
    ),
    VocaloidSong(
        song_id="shuangxue_qiannian",
        display_name="霜雪千年",
        distinctive_aliases=("霜雪千年",),
        producers=("cop",),
        lines=(
            "《霜雪千年》清润的古风笛声一落下来，整个桌面都像静了几分，好温柔呢。",
            "这首温婉绵长的旋律听着很安心，很适合配一杯热茶慢慢听完。",
        ),
    ),
    VocaloidSong(
        song_id="dalabengba",
        display_name="达拉崩吧",
        distinctive_aliases=("达拉崩吧", "達拉崩吧"),
        producers=("ilem",),
        lines=(
            "《达拉崩吧》响起来啦——这段绕口又欢快的勇者故事听多少遍都觉得好有趣♪",
            "一听到这么活泼跳脱的旋律，嘴角就不自觉跟着翘起来了呢。",
        ),
    ),
    VocaloidSong(
        song_id="gouzhi_qishi",
        display_name="勾指起誓",
        distinctive_aliases=("勾指起誓",),
        producers=("ilem",),
        lines=(
            "《勾指起誓》轻软清甜的旋律听着心里暖暖的，像一个认真藏好的小约定。",
            "这首温柔轻快的歌好治愈呀，拉钩之后我也会继续乖乖陪你听歌的♪",
        ),
    ),
)

_RE_BRACKET_TAGS = re.compile(
    r"[\(\[【（]\s*(?:feat\.?|ft\.?|ver\.?|version|cover|live|acoustic|remix|remaster|instrumental|"
    r"off vocal|official|mv|pv|short|full|edit|tv size|翻唱|初音|ミク|miku|vocaloid)[^)\]】）]*[\)\]】）]",
    re.IGNORECASE,
)
_RE_TRAILING_DECOR = re.compile(r"[\s!！?？~～♪♫♬·•—–\-_.,，。:：]+$")
_RE_LEADING_DECOR = re.compile(r"^[\s!！?？~～♪♫♬·•—–\-_.,，。:：]+")
_RE_MULTI_SPACE = re.compile(r"\s+")
_RE_LATIN_OR_DIGIT = re.compile(r"[a-z0-9]")


def _normalize_text(text: str) -> str:
    """NFKC 规范化并折叠空白与大小写，统一全角标点/罗马字母。"""
    if not isinstance(text, str):
        return ""
    norm = unicodedata.normalize("NFKC", text).casefold()
    return _RE_MULTI_SPACE.sub(" ", norm).strip()


def _strip_core_title(norm_title: str) -> str:
    """剥离曲名括号内版本/feat 标签与首尾轻量符号，提取核心曲名用于短词精准校验。"""
    core = _RE_BRACKET_TAGS.sub(" ", norm_title)
    core = _RE_MULTI_SPACE.sub(" ", core).strip()
    core = _RE_LEADING_DECOR.sub("", core)
    core = _RE_TRAILING_DECOR.sub("", core)
    return core.strip()


def _contains_token(haystack: str, token: str) -> bool:
    """按语种实施精准匹配：包含 ASCII 字母/数字的词条强制词边界，防止子串误判。"""
    if not haystack or not token:
        return False
    if _RE_LATIN_OR_DIGIT.search(token):
        pattern = r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])"
        return re.search(pattern, haystack) is not None
    return token in haystack


def _has_vocaloid_context(
    norm_title: str,
    norm_artist: str,
    producers: tuple[str, ...],
    *,
    source: str = "",
) -> bool:
    """判定曲名、艺人或来源是否带有明确的 Vocaloid / P 主 / 初音上下文。"""
    if source == "local_cover":
        return True
    combined = f"{norm_title} {norm_artist}".strip()
    if not combined:
        return False
    for prod in producers:
        if _contains_token(combined, _normalize_text(prod)):
            return True
    for hint in _GENERAL_VOCALOID_HINTS:
        if _contains_token(combined, _normalize_text(hint)):
            return True
    return False


class VocaloidEggRecognizer:
    """经典 Vocaloid 曲名识别器与纯内存三重冷却管理器（零磁盘写入、零 PySide6 依赖）。"""

    def __init__(
        self,
        songs: tuple[VocaloidSong, ...] = VOCALOID_CLASSICS,
        *,
        song_cooldown_sec: float = SONG_COOLDOWN_SEC,
        global_cooldown_sec: float = GLOBAL_COOLDOWN_SEC,
        daily_max_triggers: int = DAILY_MAX_TRIGGERS,
        special_day_lines: dict[str, dict[str, tuple[str, ...]]] | None = None,
    ):
        self.songs: tuple[VocaloidSong, ...] = tuple(songs)
        self.song_cooldown_sec = max(0.0, float(song_cooldown_sec))
        self.global_cooldown_sec = max(0.0, float(global_cooldown_sec))
        self.daily_max_triggers = max(0, int(daily_max_triggers))
        self._special_day_lines: dict[str, dict[str, tuple[str, ...]]] = (
            dict(SPECIAL_DAY_SONG_LINES) if special_day_lines is None else dict(special_day_lines)
        )
        # 纯内存冷却状态：零磁盘文件读写
        self._song_last_trigger: dict[str, float] = {}
        self._last_global_trigger: float | None = None
        self._day_iso: str = ""
        self._day_count: int = 0
        self._song_line_cursor: dict[str, int] = {}

    def reset_cooldowns(self) -> None:
        """重置全部内存冷却记录（主要用于测试或会话复位）。"""
        self._song_last_trigger.clear()
        self._last_global_trigger = None
        self._day_iso = ""
        self._day_count = 0

    def _sync_day(self, day_iso: str | None) -> str:
        resolved = str(day_iso or "").strip() or datetime.now().date().isoformat()
        if resolved != self._day_iso:
            self._day_iso = resolved
            self._day_count = 0
        return resolved

    def identify(
        self,
        title: str,
        *,
        artist: str = "",
        source: str = "",
    ) -> tuple[VocaloidSong, str] | None:
        """纯识别入口（无副作用，不消耗冷却）：命中返回 ``(VocaloidSong, matched_alias)``，否则返回 ``None``。"""
        norm_title = _normalize_text(title)
        if not norm_title:
            return None
        norm_artist = _normalize_text(artist)
        core_title = _strip_core_title(norm_title)

        # 第一优先级：高区分度中/日/英曲名直接按词边界精准命中
        for song in self.songs:
            for alias in song.distinctive_aliases:
                norm_alias = _normalize_text(alias)
                if _contains_token(norm_title, norm_alias):
                    return song, alias

        # 第二优先级：短罗马音/片假名（如 ROKI / HIBANA），允许“独立完整曲名（且无非 V 家艺人）”或“词边界 + V 家上下文”
        for song in self.songs:
            if not song.standalone_or_context_aliases:
                continue
            has_ctx = _has_vocaloid_context(norm_title, norm_artist, song.producers, source=source)
            has_unrelated_artist = bool(norm_artist) and not has_ctx
            for alias in song.standalone_or_context_aliases:
                norm_alias = _normalize_text(alias)
                if has_ctx and _contains_token(norm_title, norm_alias):
                    return song, alias
                if not has_unrelated_artist and core_title == norm_alias:
                    return song, alias

        # 第三优先级：极短词/高频通用词（如 39 / melt / king / vampire / blessing / 火花），强制词边界 + V 家上下文
        for song in self.songs:
            if not song.context_required_aliases:
                continue
            if not _has_vocaloid_context(norm_title, norm_artist, song.producers, source=source):
                continue
            for alias in song.context_required_aliases:
                norm_alias = _normalize_text(alias)
                if _contains_token(norm_title, norm_alias):
                    return song, alias

        return None

    def can_trigger(
        self,
        song_id: str,
        *,
        now: float | None = None,
        day_iso: str | None = None,
    ) -> bool:
        """检验单曲 24h + 全局 30min + 每日 3 次三重冷却是否放行。"""
        if not song_id:
            return False
        ts = time.monotonic() if now is None else float(now)
        self._sync_day(day_iso)
        if self._day_count >= self.daily_max_triggers:
            return False
        if self._last_global_trigger is not None and (ts - self._last_global_trigger) < self.global_cooldown_sec:
            return False
        last_song = self._song_last_trigger.get(song_id)
        if last_song is not None and (ts - last_song) < self.song_cooldown_sec:
            return False
        return True

    def record_trigger(
        self,
        song_id: str,
        *,
        now: float | None = None,
        day_iso: str | None = None,
    ) -> None:
        """记录一次实际展示成功的彩蛋触发并刷新三重冷却。"""
        if not song_id:
            return
        ts = time.monotonic() if now is None else float(now)
        self._sync_day(day_iso)
        self._song_last_trigger[song_id] = ts
        self._last_global_trigger = ts
        self._day_count += 1

    def _resolve_special_day_lines(self, song: VocaloidSong, special_day_key: str) -> tuple[str, ...]:
        clean = str(special_day_key or "").strip().lower()
        if not clean:
            return ()
        by_day = self._special_day_lines.get(clean)
        if isinstance(by_day, dict):
            custom = by_day.get(song.song_id)
            if custom:
                return tuple(custom)
        for day_k, day_lines in getattr(song, "special_day_lines", ()) or ():
            if str(day_k).strip().lower() == clean and day_lines:
                return tuple(day_lines)
        return ()

    def pick_line(
        self,
        song: VocaloidSong,
        *,
        rng: random.Random | None = None,
        address: str | None = None,
        special_day_key: str = "",
    ) -> str:
        """为命中的曲目轮换或抽取一条温柔克制的旋律共鸣气泡台词（支持纪念日专属词覆盖）。"""
        pool = self._resolve_special_day_lines(song, special_day_key) or song.lines
        if not pool:
            return apply_user_address(f"这首《{song.display_name}》真好听呢。", address=address)
        if rng is not None:
            raw = rng.choice(pool)
        else:
            cursor_key = f"{song.song_id}:{special_day_key.strip().lower()}" if special_day_key and pool is not song.lines else song.song_id
            idx = self._song_line_cursor.get(cursor_key, 0) % len(pool)
            self._song_line_cursor[cursor_key] = idx + 1
            raw = pool[idx]
        return apply_user_address(raw, address=address)

    def match(
        self,
        title: str,
        *,
        artist: str = "",
        source: str = "",
        now: float | None = None,
        day_iso: str | None = None,
        consume: bool = True,
        rng: random.Random | None = None,
        address: str | None = None,
        special_day_key: str = "",
    ) -> VocaloidEggMatch | None:
        """一站式识别 + 冷却判定 + 抽取气泡台词；``consume=False`` 时仅预览不扣冷却。"""
        found = self.identify(title, artist=artist, source=source)
        if found is None:
            return None
        song, alias = found
        if not self.can_trigger(song.song_id, now=now, day_iso=day_iso):
            return None
        line = self.pick_line(song, rng=rng, address=address, special_day_key=special_day_key)
        if consume:
            self.record_trigger(song.song_id, now=now, day_iso=day_iso)
        return VocaloidEggMatch(song=song, line=line, matched_alias=alias)

    def daily_remaining(self, *, day_iso: str | None = None) -> int:
        """返回指定自然日剩余可用触发次数。"""
        self._sync_day(day_iso)
        return max(0, self.daily_max_triggers - self._day_count)
