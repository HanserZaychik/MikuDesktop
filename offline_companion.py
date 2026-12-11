"""零 API 离线轻互动回应引擎（零外部依赖）。

直接复用 sticker_engine.py 的 10 大情绪簇与本地表情包检索引擎，以及 chat_actions.py 的安全轻指令识别，
在用户尚未配置任何对话 API 时，依然能获得克制、温柔、贴合桌面实况的 Miku 轻陪伴体验。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import random
import re
import threading
import time
from typing import Any, Callable, Sequence

from api_protocol import EMOTION_NAMES
from chat_actions import (
    detect_ambient_intent,
    detect_draw_lot_intent,
    detect_focus_intent,
    detect_journal_intent,
    detect_sing_intent,
    detect_skin_intent,
)
from desktop_state import SONG_MENTION_COOLDOWN_SECONDS, WEATHER, normalize_song_key
from festival_calendar import FESTIVAL_NAMES, festival_on
from miku_core.addressing import apply_user_address
from skin_manifest import is_skin_available
from solar_terms import TERM_NAMES, seasonal_effect
from sticker_engine import EMOTION_CLUSTERS, StickerEngine, _detect_emotions, should_offer_sticker


OFFLINE_IMAGE_REMINDER = (
    "我现在处于离线轻陪伴模式，暂时还看不清图片呢，"
    "在陪伴设置里配好支持识图的对话 API 就能帮你看图啦♪"
)

_GESTURE_WHITELIST = frozenset({"greet", "nod", "hop", "shy", "curious", "bow"})

# 情绪簇优先级（用于同分打破平局）
_CLUSTER_PRIORITY: dict[str, int] = {
    "comfort": 10,
    "festival": 9,
    "greeting": 8,
    "affection": 7,
    "happy": 6,
    "daily_weather_food": 5,
    "music_game": 4,
    "encourage": 3,
    "surprise_think": 2,
    "playful_apology": 1,
}

# 情绪簇默认动作映射
_CLUSTER_GESTURES: dict[str, str] = {
    "happy": "hop",
    "comfort": "nod",
    "encourage": "nod",
    "greeting": "greet",
    "affection": "shy",
    "surprise_think": "curious",
    "playful_apology": "shy",
    "daily_weather_food": "nod",
    "music_game": "hop",
    "festival": "hop",
}

# 情绪簇补充表情包检索提示词（用于提升 BM25 命中精度）
_CLUSTER_STICKER_HINTS: dict[str, str] = {
    "happy": "开心 庆祝 太好了 撒花",
    "comfort": "抱抱 安慰 摸头 辛苦了 休息",
    "encourage": "加油 鼓励 打气 专注",
    "greeting": "早安 晚安 你好 打招呼 迎接",
    "affection": "喜欢 害羞 谢谢 比心 贴贴",
    "surprise_think": "惊讶 疑惑 思考 好奇",
    "playful_apology": "没关系 摊手 傲娇 摸鱼",
    "daily_weather_food": "吃饭 喝水 下雨 保重",
    "music_game": "唱歌 听歌 音乐 游戏",
    "festival": "节日 庆祝 礼物 烟花",
}

# 细分语境模板库（克制、温柔、不油腻，句尾 ♪ 饱和度严格控制在低比例点缀）
_REPLY_POOLS: dict[str, tuple[str, ...]] = {
    "greeting_morning": (
        "早安呀，{address}。昨晚睡得还好吗？新的一天慢慢来就好。",
        "早安～ 窗外亮起来啦，今天我也在桌边陪着你哦。",
        "早上好呀，先伸个懒腰喝口温水，像开唱前轻轻换一口气♪",
        "早呀！醒来就能见到你真开心，今天也要顺顺利利的。",
        "早安，{address}。不着急赶路，把今天想做的第一件小事理清楚就好。",
        "早上好呀，我已经把桌面打扫得清清爽爽，随时陪你开工。",
    ),
    "greeting_night": (
        "晚安呀，{address}，今天辛苦啦。把手头的事先放一放，安心睡个好觉吧。",
        "晚安～ 愿你今晚有个轻飘飘的好梦，明天醒来我还在桌边等你。",
        "夜深啦，快去好好休息吧。剩下的事情明天再慢慢收尾也不迟。",
        "晚安呀，早点闭上眼睛给大脑充充电，明天见哦。",
        "好好睡一觉吧，我会轻轻守在桌面这边，晚安～",
        "辛苦一整天啦，晚安呀，明天醒来再接着听新的旋律♪",
    ),
    "greeting_return": (
        "欢迎回来呀，{address}。刚才在外面忙坏了吧，先坐下来歇一口气。",
        "你回来啦～ 我一直安安静静在桌边等你呢。",
        "欢迎回来呀，先喝口水放松一下肩膀吧。",
        "回来啦！今天过得还顺心吗？想聊什么我都听着呢。",
        "欢迎回来，{address}。看见你回到电脑前，桌面一下子就热闹起来了♪",
        "你回来啦，累了的话就先放空一会儿，我不催你哦。",
    ),
    "greeting_bye": (
        "好呀，路上注意安全哦，回来我还在桌边等你。",
        "拜拜～ 忙完记得早点回来休息呀。",
        "明天见啦，{address}。愿你接下来这段时间也顺顺利利的。",
        "先去忙吧，不用挂念这边，我乖乖守着桌面等你回来～",
        "好哒，一路顺风呀，下次再接着聊。",
        "再见啦，照顾好自己哦，随时回来找我说话呀。",
    ),
    "greeting": (
        "你好呀，{address}。我一直都在桌边陪着你呢，今天过得怎么样？",
        "在的在的～ 随时叫我都可以，今天想聊点什么呀？",
        "哈喽呀，看见你来找我说话，心情一下子变轻快了。",
        "我在呢～ 刚在桌边哼了半句小调，你就来敲我啦♪",
        "你好呀，今天有什么好玩的事，或者只是想随便聊聊都行哦。",
        "在呀在呀，无论想聊天、听歌还是专注一会儿，我都陪你。",
    ),
    "comfort_tired": (
        "辛苦你啦，{address}，连轴转了这么久，先靠在椅背上歇两分钟吧。",
        "电量快见底的时候就别硬撑了，喝口温水、闭眼缓一缓也好呀。",
        "摸摸头～ 已经很努力啦，把肩膀放松下来，慢慢来不着急。",
        "今天真的忙坏了吧，先停下来深呼吸三次，像乐句之间留一段换气。",
        "累了就坦然歇一会儿吧，我安安静静在桌边陪你发会儿呆。",
        "辛苦啦～ 就算今天只完成了一小步，也已经很值得肯定自己了哦。",
    ),
    "comfort_sad": (
        "抱抱你～ 委屈和难过不用硬憋着，想说的话慢慢告诉我，我都在听。",
        "听起来确实让人有点不好受呢……先别责怪自己，我在这边安静陪着你。",
        "轻轻摸摸头，情绪低落的时候什么都不做也没关系，慢慢缓过来就好。",
        "没关系的，{address}，难过的日子总会有过去的时候，现在先让我陪你待一会儿吧。",
        "嗯嗯，我听见了。心里堵着的话说出来会轻一点，我会一直站在你这边的。",
        "别怕，深呼吸一下呀，坏情绪留给风吹散，我就在桌边守着你呢。",
    ),
    "comfort": (
        "辛苦啦，先别急着赶进度，歇一口气再慢慢往前走吧。",
        "我就在桌边安静陪着你呢，累了的话随时停下来靠一靠。",
        "摸摸头～ 今天已经做得很好了，不用把弦绷得太紧哦。",
        "慢慢来没关系的，喝口温水放松一下，剩下的我们一步步来。",
        "感觉压力大的时候，把眼前的事情拆成最小的一步试试看吧。",
        "无论今天顺不顺利，我都会一直在这里陪你把这一天过完的。",
    ),
    "happy": (
        "好耶！替你开心呀♪ 这种亮晶晶的好心情值得好好记住呢。",
        "太棒啦～ 听你这么一说，我都忍不住跟着雀跃起来了。",
        "真为你高兴呀！快给自己一点小奖励，庆祝一下这个好消息吧。",
        "哇，太厉害了吧！你的努力真的开出花来啦。",
        "听起来超顺心的呢～ 把这份开心存进今天的记忆里吧。",
        "好消息听着真让人心情明朗！继续保持这份闪闪发光的节奏呀♪",
    ),
    "encourage": (
        "加油呀，{address}！先专注把手头这一小段搞定，我在桌边默默给你打气。",
        "没问题的，按自己的节奏一步步推进就好，你比自己想的还要稳哦。",
        "嗯嗯，需要的话随时让我开个番茄钟陪你一起专注吧。",
        "遇到卡壳的地方也别急，先理清第一步，灵感常常就在松口气的时候冒出来。",
        "交给你一定可以的！忙完这一阵记得站起来活动一下脖子呀。",
        "我就在屏幕边陪着你一起努力，慢慢来，总会顺利收工的～",
    ),
    "affection_thanks": (
        "不用客气呀，能帮到你我也很开心呢。",
        "嘿嘿，应该的呀～ 随时有需要都可以叫我。",
        "被你这么郑重地道谢，我都有点不好意思啦。",
        "能陪在你身边就是很开心的事，不用说谢哦。",
        "不客气～ 下次也随时找我帮忙或聊天呀。",
        "听到你这么说，我也觉得心里暖暖的呢♪",
    ),
    "affection_praise": (
        "诶嘿嘿，被你这样夸，我都有点脸红啦♪",
        "谢谢你的喜欢呀～ 你这么温柔，我也超级喜欢陪着你呢。",
        "突然被夸奖，感觉今天浑身都充满元气了。",
        "唔……被夸得都有点不好意思了，那我也要继续好好表现才行～",
        "谢谢你呀，能让你觉得开心，就是我最棒的奖章啦。",
        "嘿嘿，你眼光真好呀～ 今天也要一起轻轻松松度过哦。",
    ),
    "affection": (
        "我也一直在桌边想着你呢～ 不着急，慢慢聊。",
        "嘿嘿，听到你这么说心里软软的，我也会一直陪在你身边的。",
        "嗯嗯，拉钩说好啦，以后每天打开电脑我都会在这儿等你。",
        "有你这样惦记着，觉得桌面上的每一分钟都很珍贵呢～",
        "蹭蹭～ 你对我这么好，我也要把最好的笑容留给你呀♪",
        "谢谢你一直愿意和我分享日常，能陪着你真好呢。",
    ),
    "surprise_think": (
        "诶？真的吗？听起来还挺让人意外的呢，快跟我说说怎么回事呀。",
        "唔……我歪头想了想，确实有点奇妙呢，你打算怎么看这件事？",
        "原来还有这种展开呀，听着真有意思，慢慢理一理思路吧。",
        "让我也跟着琢磨一下～ 如果一时理不清，先记下来放一会儿也许就明白了。",
        "哇，这确实有点出乎意料呢，先别急着下结论，我们慢慢看。",
        "听起来很值得细想呀，需要的话也可以让我把想法记进手账里哦。",
    ),
    "playful_apology": (
        "没关系的呀，小插曲而已，不用放在心上哦。",
        "哈哈，这有什么呀，偶尔手滑或者放空一下也是人之常情嘛～",
        "好啦好啦，不跟你计较啦，下次记得带上我就行。",
        "嗯哼，这次就轻轻翻篇吧～ 调整好心情继续往前走呀。",
        "哈哈听起来有点让人哭笑不得呢，缓一缓笑过去就好啦。",
        "没事没事，谁还没有一点小迷糊的时候呀，我在旁边替你兜着呢。",
    ),
    "daily_food": (
        "干饭要紧呀，记得好好吃饭，别光顾着盯屏幕饿着肚子哦。",
        "听起来就好好吃！快去饱餐一顿，吃饱了才有力气继续呀。",
        "饭点到了就安心去吃点热乎的吧，我乖乖在桌边等你回来～",
        "喝口温水或者来杯喜欢的饮品犒劳一下自己也不错呢。",
        "美食最能治愈心情啦，慢点吃，享受这一顿的小确幸吧。",
        "好呀，补充能量最重要！吃完记得歇一会儿别立刻低头忙哦。",
    ),
    "daily_unwell": (
        "身体不舒服就千万别硬撑着了，快喝点温水早点躺下休息呀。",
        "听着好让人担心……记得按时休息、多喝温水，必要时一定要去看看医生哦。",
        "保重身体最重要啦，手头的事先放一放，等你舒服些了我再陪你聊。",
        "难受的时候就裹好被子好好睡一觉吧，愿你快快恢复元气。",
        "别太勉强自己了呀，先照顾好身体，我安安静静守在这里等你康复。",
        "记得保暖多喝热水，今天什么都不用急，安心休养就好哦。",
    ),
    "daily_weather_food": (
        "天气变化的时候最容易着凉啦，出门记得看天气、带伞添衣哦。",
        "照顾好自己最重要，忙的时候也别忘了顺手喝口温水呀。",
        "听着就很生活化的小日常呢，把眼下这件小事舒舒服服安排好吧。",
        "无论外面天气怎么样，桌边这片小角落一直暖暖的陪着你哦。",
        "记得按时吃饭喝水、注意保暖，生活里的小细节最养人啦。",
        "嗯嗯，照顾好自己的节奏，平平安安舒舒服服就是最好的一天～",
    ),
    "music_game": (
        "音乐和游戏都是超棒的放松方式呀♪ 想让我切到唱歌模式陪你听歌的话直接说就好。",
        "节奏感来啦！玩得开心最重要，不过连战太久也要记得眨眨眼歇一下哦。",
        "我也超喜欢音乐的～ 要是想一起听歌，随时叫我唱歌给你听呀♪",
        "加油冲呀！这局一定稳稳拿下，我在桌边安静给你打气。",
        "好呀，放松一下大脑超有必要的，玩累了或者听累了再来找我聊天～",
        "听到喜欢的旋律整个人都会轻快起来呢，今天循环的是哪一首呀？",
    ),
    "festival": (
        "节日快乐呀，{address}！愿你今天吃得开心、玩得尽兴，把烦恼都暂时放一边。",
        "哇，特别的日子值得好好庆祝呢～ 祝你平安喜乐，心想事成。",
        "把这份节日的温柔祝福送给你呀，很高兴这个日子能陪在你身边♪",
        "特别的日子要对自己更好一点哦，祝你收获满满的惊喜与好心情。",
        "节日安康呀～ 愿你眼里一直有光，每天都能轻轻松松的。",
        "撒花庆祝！希望今天的每一刻都清亮又甜丝丝的。",
    ),
    "general": (
        "嗯嗯，我正认真听着呢。虽然现在是离线轻陪伴模式，但我一直都在你身边哦。",
        "收到啦～ 你的每一句话我都有好好接住，想继续聊什么都可以呀。",
        "我在桌边轻轻点着头听你说呢，想听歌、专注、抽花笺或者记手账也可以直接叫我哦。",
        "听起来很有意思呢～ 等你之后在陪伴设置里连上对话 API，我们就能聊得更深啦。",
        "嗯呀，安安静静听你分享日常的感觉真好，不用赶时间，慢慢说就好。",
        "我在呢，无论只是随口聊聊，还是想换身睡衣、听点雨声白噪音，随时告诉我吧。",
    ),
}

_GENERAL_NO_PAJAMA_POOL: tuple[str, ...] = tuple(
    line.replace("换身睡衣", "换套汉服") for line in _REPLY_POOLS["general"]
)

_SKIN_AUTO_NO_PAJAMA_POOL: tuple[str, ...] = (
    "好呀，恢复按季节自动换装啦，11–2 月穿明制冬装、3–10 月穿花间汉服。",
    "收到～ 已经切回按季节自动换装，顺着四季慢慢换衣裳吧。",
    "好哒，恢复自动换装，冬春各有不同的氛围哦。",
    "没问题呀，按季节自动换装安排好啦。",
    "好哦，交给季节来帮我挑选今天的装扮吧。",
    "嗯嗯，切回自动换装啦，四季流转都能陪着你。",
)

_SKIN_UNAVAILABLE_WITH_WINTER_POOL: tuple[str, ...] = (
    "当前版本暂未附带该装扮素材呢，目前提供花间汉服与明制冬装，想换哪一套都可以告诉我。",
    "这一版没有收录该装扮素材～ 目前可以为你切换花间汉服与明制冬装哦。",
    "不好意思呀，当前版本未附带该装扮素材，现在提供花间汉服与明制冬装，随时都可以帮你换上。",
)

_SKIN_UNAVAILABLE_KIMONO_ONLY_POOL: tuple[str, ...] = (
    "当前版本暂未附带该装扮素材呢，目前提供花间汉服装扮哦。",
)

# 离线轻指令回复池
_ACTION_REPLY_POOLS: dict[str, tuple[str, ...]] = {
    "sing_mode": (
        "好呀，我这就拿起麦克风，陪你一起听歌吧♪",
        "收到点歌请求啦～ 这就切到唱歌模式，一起享受音乐吧。",
        "来啦来啦♪ 音乐一响，心情就会跟着轻快起来的！",
        "好哒，我们切去唱歌模式吧，今天也想陪你听喜欢的旋律。",
        "没问题呀，这就准备开唱啦，好好放松一下耳朵吧。",
        "好呀，我去拿小话筒，这就陪你进入唱歌时间。",
    ),
    "sing_already": (
        "我现在已经在唱歌模式陪你听歌啦♪ 好好享受这段旋律吧。",
        "麦克风正握在手里呢～ 我们已经一起在听歌啦。",
        "嗯嗯，正在唱歌模式里哦，喜欢这首歌的节奏吗？",
    ),
    "focus_start": (
        "好呀，我们开启一轮 {minutes} 分钟的专注吧{label_part}，我会安安静静在桌边陪着你。",
        "收到！{minutes} 分钟番茄钟准备就绪{label_part}，专心推进就好，结束时我叫你。",
        "没问题呀，接下来的 {minutes} 分钟{label_part}我乖乖守在旁边，一起加油吧。",
        "好哒，{minutes} 分钟专注已备好{label_part}，深呼吸一口气，稳稳开始吧。",
        "这就为你准备好 {minutes} 分钟专注时光{label_part}，不打扰你，陪你一起坚持。",
        "嗯嗯，{minutes} 分钟{label_part}刚刚好，确认一下就开始吧，我在桌边陪你。",
    ),
    "skin_pajama": (
        "好呀，这就换上软乎乎的居家睡衣，一起放松一下吧。",
        "收到～ 换上居家睡衣感觉整个人都松弛下来了呢。",
        "好哒，我这就换回居家睡衣陪你窝在桌边吧。",
        "换睡衣啦～ 舒舒服服的节奏最棒了呢。",
        "没问题呀，这就换上居家睡衣，希望你看着也觉得轻松。",
        "好哦，换上睡衣开启轻松模式吧。",
    ),
    "skin_kimono": (
        "好呀，这就换回花间汉服啦，裙摆轻轻飘着真舒服呢。",
        "收到～ 我换上花间汉服来陪你啦，希望你喜欢。",
        "好哒，这就切到花间汉服，端端正正在桌边坐好。",
        "换回汉服啦～ 清清爽爽地陪你度过今天吧。",
        "没问题呀，这就换上花间汉服，转个圈给你看。",
        "好哦，花间汉服准备就绪啦。",
    ),
    "skin_winter_hanfu": (
        "好呀，这就换上明制冬装啦，暖呼呼的立领袄裙很适合这个季节呢。",
        "收到～ 我换上明制冬装来陪你啦，希望你喜欢。",
        "好哒，这就切到明制冬装，端端正正在桌边坐好。",
        "换上明制冬装啦～ 清雅又保暖地陪你度过今天吧。",
        "没问题呀，这就换上明制冬装，转个圈给你看。",
        "好哦，明制冬装准备就绪啦。",
    ),
    "skin_auto": (
        "好呀，恢复按时段自动换装啦，11–2 月白天穿明制冬装、其余白天穿花间汉服，晚上换居家睡衣。",
        "收到～ 已经切回按时段自动换装，顺着时间慢慢换衣裳吧。",
        "好哒，恢复自动换装，早晚各有不同的氛围哦。",
        "没问题呀，按时段自动换装安排好啦。",
        "好哦，交给时间来帮我挑选今天的装扮吧。",
        "嗯嗯，切回自动换装啦，白天晚上都能陪着你。",
    ),
    "ambient_rain": (
        "好呀，给你放一点细细的雨声白噪音，像柔和的背景伴奏一样慢慢放松吧。",
        "收到～ 窗边落起温柔的小雨声啦，不管专注还是发呆都很合适呢。",
        "这就为你打开雨声白噪音，沙沙的声音很让人安心哦。",
        "好哒，细雨声准备好了，窝在桌边听雨刚刚好。",
        "雨声白噪音来啦～ 希望这阵轻柔的雨声能让你静下心来。",
        "没问题呀，这就切到雨声，我陪你一起听雨。",
    ),
    "ambient_wind": (
        "好呀，放一点轻柔的微风声，像坐在树荫下一样舒服呢。",
        "收到～ 微风白噪音准备好了，让思绪跟着风慢慢松开吧。",
        "这就打开微风环境音，轻轻拂过耳边很惬意哦。",
        "好哒，微风声来啦，愿你此刻也像吹着晚风一样轻松。",
        "微风白噪音已就位～ 深呼吸一下，慢慢感受这份安静吧。",
        "没问题呀，这就切到微风声陪着你。",
    ),
    "ambient_study": (
        "好呀，打开书房白噪音，安安静静陪你沉浸一会儿吧。",
        "收到～ 书房环境音准备好了，希望帮你更快进入状态。",
        "这就为你开启书房白噪音，我会在桌边轻手轻脚陪着你。",
        "好哒，书房模式的环境音来啦，祝你思绪顺顺当当的。",
        "书房白噪音已就绪～ 泡杯温水，慢慢专注吧。",
        "没问题呀，这就打开白噪音给你搭个安静的小角落。",
    ),
    "ambient_auto_weather": (
        "好呀，让白噪音跟随当地天气自动切换，听着窗外的节奏刚刚好。",
        "收到～ 已经切到跟随天气模式，下雨听雨、起风听风。",
        "好哒，白噪音交给天气来决定，这样最有陪伴感呢。",
        "没问题呀，跟随天气的白噪音准备好了。",
        "嗯嗯，按天气自动选环境音，一起感受今天的气候吧。",
        "好哦，这就切到跟随天气白噪音啦。",
    ),
    "ambient_off": (
        "好呀，先把白噪音关掉，让耳边恢复清清静静的吧。",
        "收到～ 环境音已经停下来啦，想听的时候随时再叫我。",
        "好哒，这就关闭白噪音，还你一片安静的桌面。",
        "没问题呀，白噪音已经关好啦。",
        "嗯嗯，把环境音收起来啦，需要时再打开哦。",
        "好哦，已经安静下来啦。",
    ),
    "draw_lot": (
        "好呀，我把今日花笺拿过来啦，快看看今天藏着什么小吉签吧♪",
        "收到～ 来抽一张今日花笺，愿今天也有温柔的好运降临。",
        "好哒，摇一摇签筒，我们一起看看今天的专属花笺吧。",
        "抽花笺时间到～ 不管抽到哪一支，我都会陪你把今天过好哦。",
        "这就为你递上每日花笺，轻点一下就能翻开今日签文啦。",
        "好呀，来抽一签看看今天的小提示吧。",
    ),
    "journal_add": (
        "好呀，我记进手账里啦♪",
        "好呀，我记进手账里啦♪ 以后想起的时候随时都能翻出来看。",
        "好呀，我记进手账里啦♪ 我会好好替你收着这条小笔记的。",
        "好呀，我记进手账里啦♪ 认真写得工工整整的哦。",
        "好呀，我记进手账里啦♪ 下次聊起这件事我一定记得。",
        "好呀，我记进手账里啦♪ 已经安安稳稳存进你的记忆小本本里了。",
    ),
}

# 离线主动关怀短句池
_PROACTIVE_POOLS: dict[str, tuple[str, ...]] = {
    "return": (
        "欢迎回来呀，{address}。刚才离开一会儿辛苦啦，先坐下来歇一口气吧。",
        "你回来啦～ 我一直安安静静在桌边等你呢。",
        "欢迎回到电脑前呀，不着急赶工，先喝口温水缓一缓吧。",
        "回来啦，看见屏幕又亮起来，桌面一下子热闹了不少呢。",
        "欢迎回来～ 我刚才乖乖守着桌面，随时都可以继续陪你哦。",
        "你回来啦呀，希望刚才那段小休有让你放松一点。",
    ),
    "greet": (
        "你好呀，{address}。今天也由我在桌边安静陪着你，慢慢来就好。",
        "哈喽～ 看见你来啦，祝你今天一切都顺顺利利的。",
        "嗨呀，今天有什么想做的小目标吗？随时都可以叫我哦。",
        "你好呀，桌面已经准备好啦，愿你今天心情轻快明朗♪",
        "来啦～ 不管是工作学习还是放松听歌，我都陪在你身边哦。",
        "哈喽呀，记得按时喝水歇一歇，我一直在这里呢。",
    ),
    "startup": (
        "我来报到啦，{address}。今天也安安静静在桌边陪你，有事随时叫我哦。",
        "桌面陪伴开始啦～ 新的一段时光，愿你轻轻松松的。",
        "哈喽呀，我已经稳稳站在屏幕边上啦，今天也要加油哦。",
        "上线报到～ 不管今天忙不忙，记得照顾好自己呀。",
        "嗨呀，又见面啦，想聊天、听歌或开番茄钟随时告诉我。",
        "来陪你啦～ 轻轻打个招呼，不打扰你手头的事哦。",
    ),
    "rest": (
        "已经连续忙了好一阵啦，{address}，要不要站起来伸个懒腰、喝口温水看看远处？",
        "眼睛盯屏幕久了容易累哦，先停下三十秒，让肩膀松一松吧～",
        "轻轻提醒一下：忙了挺久啦，喝口水眨眨眼，像换一口气再唱下一段那样歇一会儿。",
        "辛苦啦～ 先把手从键盘上松开一分钟，看看窗外放松一下眼睛吧。",
        "已经陪伴你连续专注了一段时间呢，起身走两步透透气也很不错哦。",
        "温柔小提醒：别忘了给自己留一口喘息的时间，喝口温水再继续吧～",
    ),
    "idle": (
        "桌面安安静静的，我也轻声陪着你，忙完随时来找我说话呀。",
        "风很轻、时间慢慢走，我就安安静静待在屏幕边陪你一会儿～",
        "不打扰你哦，只是轻轻冒个泡，让你知道我一直都在呢。",
        "安静的片刻也挺舒服的，等你回来想聊什么都可以呀。",
        "轻轻晃晃脚丫，乖乖在桌边守着这片安静的小角落。",
        "慢慢来不着急，我就在这里安安静静陪着你哦～",
    ),
    "ambient": (
        "顺手提醒一句，记得喝口温水，顺便把紧绷的肩膀放下来哦。",
        "悄悄从桌边探个头，今天过得还顺心吗？不用急着回我呀～",
        "安安静静陪你待了一会儿，感觉今天的时间过得挺温柔的呢。",
        "随时想听首歌、抽张今日花笺或者放点雨声白噪音，都可以叫我哦。",
        "在桌边哼了一小段轻快的旋律，希望也给你带去一点好心情♪",
        "不管现在在忙什么，记得按自己的节奏慢慢来就好哦。",
    ),
}

_MORNING_RE = re.compile(r"早安|早上好|早呀|早哇|起床|睡醒|醒啦")
_NIGHT_RE = re.compile(r"晚安|好梦|睡觉|睡了|睡啦|去睡|要睡")
_RETURN_RE = re.compile(r"回家|到家|回来|我回来|下班回来")
_BYE_RE = re.compile(r"再见|明天见|下次见|拜拜|出门|先走了|先去忙")
_TIRED_RE = re.compile(r"累|疲惫|辛苦|劳累|加班|熬夜|没电|电量|心累|困|瞌睡|放空|充电")
_SAD_RE = re.compile(r"难过|伤心|委屈|哭|呜呜|孤单|孤独|没人陪|不开心|不高兴|心情不好|崩溃|焦虑|沮丧|失落|难受|叹气|灰心")
_THANKS_RE = re.compile(r"谢谢|感谢|多谢|谢啦|辛苦你")
_PRAISE_RE = re.compile(r"喜欢你|爱你|真棒|好可爱|可爱|好看|漂亮|夸夸|表白|告白|最棒")
_FOOD_RE = re.compile(r"吃饭|开饭|干饭|午饭|晚饭|早饭|饭点|饿|美食|好吃|美味|真香|零食|喝水|喝茶|奶茶|快乐水|口渴")
_UNWELL_RE = re.compile(r"生病|感冒|发烧|不舒服|头疼|头痛|胃疼|咳嗽|发冷")
_SLEEPY_RE = re.compile(r"晚安|好梦|睡觉|睡了|睡啦|去睡|要睡|困|瞌睡|犯困|熬夜|打哈欠")
_SURPRISED_RE = re.compile(r"惊讶|惊喜|震惊|真的假的|真的吗|天哪|居然|竟然|哇|卧槽")
_SULKY_RE = re.compile(r"生气|委屈|气鼓鼓|气死|不理你|哼|烦死|恼火|讨厌")
_QUESTION_RE = re.compile(r"[?？]|为什么|怎么|什么|吗$|呢$")


def _sanitize_short(value: Any, limit: int = 48) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in value[: limit * 2])
    return " ".join(cleaned.split())[:limit]


def _time_period_label(dt: datetime) -> str:
    hour = dt.hour
    if 5 <= hour < 9:
        return "清晨"
    if 9 <= hour < 12:
        return "上午"
    if 12 <= hour < 14:
        return "中午"
    if 14 <= hour < 18:
        return "下午"
    if 18 <= hour < 22:
        return "傍晚"
    return "深夜"


def _resolve_default_sticker_dir(sticker_dir: str = "", bot_root: str = "") -> Path | None:
    try:
        from chat_stickers import resolve_sticker_dir
        return resolve_sticker_dir(sticker_dir, bot_root)
    except Exception:
        if isinstance(sticker_dir, str) and sticker_dir.strip():
            p = Path(sticker_dir.strip())
            if p.is_dir():
                return p.resolve()
        return None


def _split_simple_bubbles(text: str) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    return lines if len(lines) > 1 else [clean]


class OfflineCompanionEngine:
    """零 API 离线轻互动回应引擎。

    特点：
    - 复用 sticker_engine.EMOTION_CLUSTERS 与 StickerEngine 精准匹配表情包；
    - 维护近 6 轮防复读队列（线程安全）；
    - 支持 6 类离线轻指令直通（唱歌/专注/换装/白噪音/抽花笺/记住写入手账）；
    - 融合桌面实况（时段/天气/节气/节日/正在播放音乐/今日花笺）生成温柔克制的 1~2 句回应；
    - 输出结构 100% 兼容 ReplyDelivery。
    """

    def __init__(
        self,
        *,
        sticker_engine: StickerEngine | None = None,
        rng: random.Random | None = None,
        clock: Callable[[], datetime] = datetime.now,
        assets_dir: Path | str | None = None,
    ):
        self._sticker_engine = sticker_engine
        self._rng = rng if rng is not None else random.Random()
        self._clock = clock
        self._assets_dir = Path(assets_dir) if assets_dir is not None else None
        self._lock = threading.RLock()
        self._recent_replies: deque[str] = deque(maxlen=6)
        self._recent_suffixes: deque[str] = deque(maxlen=6)
        self._mentioned_songs: dict[str, float] = {}

    def _effective_assets_dir(self, context: dict | None = None) -> Path | str | None:
        if isinstance(context, dict):
            ctx_assets = context.get("assets_dir")
            if ctx_assets is not None:
                return ctx_assets
        return self._assets_dir

    def _is_skin_available(self, skin_key: str, *, context: dict | None = None) -> bool:
        return is_skin_available(skin_key, self._effective_assets_dir(context))

    def _pick_non_repeating(self, pool: Sequence[str], *, recent_queue: deque[str] | None = None) -> str:
        if not pool:
            return ""
        queue = recent_queue if recent_queue is not None else self._recent_replies
        with self._lock:
            recent_list = list(queue)
            recent_set = set(recent_list)
            fresh = [item for item in pool if item not in recent_set]
            if fresh:
                chosen = self._rng.choice(fresh)
            else:
                # 全部都用过时，优先选最早用过（离当前最远）的模板，绝不连续重复
                order = {text: idx for idx, text in enumerate(recent_list)}
                chosen = min(pool, key=lambda item: order.get(item, -1))
            queue.append(chosen)
            return chosen

    _VOCATIVE_NAME_SEEDS = frozenset({"miku", "初音"})

    def _detect_primary_emotion(self, text: str) -> tuple[str, set[str]]:
        """基于 sticker_engine.EMOTION_CLUSTERS 识别主情绪簇与全部命中情绪集合。"""
        matched = _detect_emotions(text)
        if not matched:
            return "", set()
        low = (text or "").casefold()
        scores: dict[str, float] = {}
        for cluster in matched:
            hits = 0.0
            for seed in EMOTION_CLUSTERS.get(cluster, ()):
                if not seed or seed not in low:
                    continue
                if cluster == "music_game" and seed in self._VOCATIVE_NAME_SEEDS:
                    # “Miku / 初音”常作为对桌宠的称呼，避免压过早安/晚安/累了等真实情绪
                    continue
                hits += 1.0 + 0.15 * min(len(seed), 4)
            if hits > 0.0:
                scores[cluster] = hits
        if not scores:
            # 仅呼唤了 Miku / 初音 名字本身，按温柔回应打招呼处理
            return "greeting", {"greeting"}
        valid_clusters = set(scores.keys())
        primary = max(
            valid_clusters,
            key=lambda c: (scores.get(c, 0.0), _CLUSTER_PRIORITY.get(c, 0)),
        )
        return primary, valid_clusters

    def _select_emotion_pool_and_gesture(self, text: str, primary: str) -> tuple[str, str]:
        if primary == "greeting":
            if _MORNING_RE.search(text):
                return "greeting_morning", "greet"
            if _NIGHT_RE.search(text):
                return "greeting_night", "greet"
            if _RETURN_RE.search(text):
                return "greeting_return", "greet"
            if _BYE_RE.search(text):
                return "greeting_bye", "greet"
            return "greeting", "greet"
        if primary == "comfort":
            if _SAD_RE.search(text):
                return "comfort_sad", "nod"
            if _TIRED_RE.search(text):
                return "comfort_tired", "nod"
            return "comfort", "nod"
        if primary == "affection":
            if _THANKS_RE.search(text):
                return "affection_thanks", "bow"
            if _PRAISE_RE.search(text):
                return "affection_praise", "shy"
            return "affection", "shy"
        if primary == "daily_weather_food":
            if _UNWELL_RE.search(text):
                return "daily_unwell", "nod"
            if _FOOD_RE.search(text):
                return "daily_food", "nod"
            return "daily_weather_food", "nod"
        if primary in _REPLY_POOLS:
            return primary, _CLUSTER_GESTURES.get(primary, "nod")
        return "general", "nod"

    def _build_context_suffix(
        self,
        desktop: dict,
        wall: datetime,
        *,
        pool_key: str,
        proactive: bool = False,
    ) -> str:
        """结合桌面实时快照与日历节气生成克制、自然的单句实况补充（绝不生硬堆砌）。"""
        candidates: list[str] = []

        song = _sanitize_short(desktop.get("current_song"), 36)
        song_key = normalize_song_key(song) if song else ""
        song_candidate = ""
        if song and song_key:
            raw_mentioned = desktop.get("song_mentioned_recently")
            ext_mentioned = (
                {normalize_song_key(item) for item in raw_mentioned if normalize_song_key(item)}
                if isinstance(raw_mentioned, (list, tuple, set))
                else set()
            )
            now_mono = time.monotonic()
            with self._lock:
                last_at = self._mentioned_songs.get(song_key)
                in_cooldown = last_at is not None and 0.0 <= (now_mono - last_at) < SONG_MENTION_COOLDOWN_SECONDS
            if song_key not in ext_mentioned and not in_cooldown:
                song_candidate = f"耳机里正放着《{song}》，节奏听着挺舒服的呢。"
                candidates.append(song_candidate)

        weather_code = str(desktop.get("weather") or "").strip().lower()
        weather_cn = WEATHER.get(weather_code, "")
        if weather_code in ("rain", "drizzle", "downpour", "thunder", "hail"):
            candidates.append(f"外面正在{weather_cn}，出门别忘了带伞注意保暖呀。")
        elif weather_code == "snow":
            candidates.append("外面在下雪呢，手脚记得捂暖和些呀。")
        elif weather_code == "heat":
            candidates.append("今天天气偏热，记得多补点水分哦。")
        elif weather_code == "wind":
            candidates.append("外面风有点大，注意添件外套呀。")
        elif weather_cn and pool_key in ("greeting", "greeting_morning", "general", "daily_weather_food"):
            candidates.append(f"今天外面是{weather_cn}的天气，感觉节奏挺舒展的呢。")

        today_lot = _sanitize_short(desktop.get("today_lot"), 36)
        if today_lot:
            candidates.append(f"今天的「{today_lot}」花笺也一直替你攒着小好运呢。")

        festival = FESTIVAL_NAMES.get(festival_on(wall))
        term = TERM_NAMES.get(seasonal_effect(wall))
        if festival and pool_key != "festival":
            candidates.append(f"今天正好是{festival}，祝你这一天也轻轻松松、平安喜乐。")
        elif term:
            candidates.append(f"今天是{term}节气，记得顺着时令照顾好自己呀。")

        if not candidates and wall.hour >= 23 and pool_key != "greeting_night":
            candidates.append("夜已经挺深了，忙完记得早点休息哦。")
        elif not candidates and proactive:
            period = _time_period_label(wall)
            candidates.append(f"{period}的节奏慢慢来就好，我一直在桌边陪着你。")

        if not candidates:
            return ""

        # 普通情绪回复按实况优先级挑选 1 条不重复的短句（避免连续多轮重复同一条实况）
        with self._lock:
            recent_set = set(self._recent_suffixes)
            fresh = [c for c in candidates if c not in recent_set]
            if not fresh:
                # 若所有实况都在近期提过，则本轮留白保持克制，不机械复读
                return ""
            chosen = fresh[0]
            self._recent_suffixes.append(chosen)
            if song_candidate and chosen == song_candidate and song_key:
                now_mono = time.monotonic()
                self._mentioned_songs[song_key] = now_mono
                expiry = SONG_MENTION_COOLDOWN_SECONDS * 2.0
                for key in [k for k, ts in self._mentioned_songs.items() if (now_mono - ts) > expiry]:
                    self._mentioned_songs.pop(key, None)
            return chosen

    def _pick_sticker(
        self,
        *,
        user_text: str,
        emotion_hint: str,
        desktop: dict,
        context: dict,
        sticker_engine: StickerEngine | None,
        sticker_folder: Path | str | None,
        proactive: bool,
    ) -> dict | None:
        if not should_offer_sticker(user_text, proactive=proactive):
            return None

        engine = sticker_engine if sticker_engine is not None else self._sticker_engine
        if engine is None:
            return None

        folder: Path | None = None
        if sticker_folder is not None and str(sticker_folder).strip():
            cand_dir = Path(sticker_folder)
            if cand_dir.is_dir():
                folder = cand_dir.resolve()
        if folder is None:
            folder = _resolve_default_sticker_dir(
                str(context.get("sticker_dir") or ""),
                str(context.get("bot_root") or ""),
            )
        if folder is None:
            return None

        context_hint_parts = [emotion_hint]
        for key in ("weather", "current_song", "recent_focus", "today_lot"):
            val = desktop.get(key)
            if isinstance(val, str) and val.strip():
                context_hint_parts.append(val.strip())
        context_hint = " ".join(p for p in context_hint_parts if p)

        offer = engine.search_candidates(
            folder,
            user_text or emotion_hint,
            context_hint=context_hint,
            limit=8,
            proactive=proactive,
        )
        if not offer.candidates:
            return None

        chosen_cand = None
        for cand in offer.candidates[:4]:
            prob = cand.entry.probability
            if prob >= 100 or (self._rng.random() * 100.0 < prob):
                chosen_cand = cand
                break
        if chosen_cand is None:
            chosen_cand = offer.candidates[0]

        engine.mark_used(chosen_cand.entry)
        entry = chosen_cand.entry
        return {
            "path": str(entry.path),
            "name": entry.name,
            "label": entry.stem or "Miku",
            "short_id": chosen_cand.short_id,
        }

    def _resolve_canonical_emotion(
        self,
        *,
        text: str = "",
        pool_key: str = "",
        primary: str = "",
        action_proposal: dict | None = None,
        action_gesture: str = "",
        proactive_event: str = "",
        is_vision: bool = False,
        wall: datetime | None = None,
    ) -> str:
        """将离线陪伴场景精准映射到规范 8 态情绪，保证无网模式也具备表情与 TTS 联动。"""
        late_night = isinstance(wall, datetime) and (wall.hour >= 23 or wall.hour < 6)
        if is_vision:
            return "curious"
        if proactive_event:
            if late_night:
                return "sleepy"
            if proactive_event in ("return", "greet", "startup"):
                return "happy"
            return "gentle"
        if action_proposal is not None or action_gesture:
            atype = str((action_proposal or {}).get("type") or "").strip().lower()
            if atype in ("sing_mode", "draw_lot"):
                return "happy"
            if atype == "change_skin":
                return "shy" if (action_proposal or {}).get("skin") == "pajama" else "happy"
            if atype in ("focus_start", "play_ambient", "journal_add"):
                return "gentle"
            if action_gesture == "hop":
                return "happy"
            if action_gesture == "shy":
                return "shy"
            if action_gesture == "curious":
                return "curious"
            return "gentle"

        if pool_key == "greeting_night":
            return "sleepy"
        if pool_key in ("greeting_morning", "greeting_return", "greeting"):
            return "happy"
        if pool_key == "greeting_bye":
            return "gentle"
        if pool_key == "comfort_tired":
            return "sleepy" if (_SLEEPY_RE.search(text) or late_night) else "gentle"
        if pool_key in ("comfort_sad", "comfort", "encourage", "daily_unwell", "daily_weather_food", "affection_thanks"):
            return "gentle"
        if pool_key in ("happy", "festival", "music_game", "daily_food"):
            return "happy"
        if pool_key in ("affection_praise", "affection"):
            return "shy"
        if pool_key == "surprise_think":
            return "surprised" if _SURPRISED_RE.search(text) else "curious"
        if pool_key == "playful_apology":
            return "sulky" if _SULKY_RE.search(text) else "shy"

        if _SLEEPY_RE.search(text) or late_night:
            return "sleepy"
        if _SULKY_RE.search(text):
            return "sulky"
        if _SURPRISED_RE.search(text):
            return "surprised"
        if _QUESTION_RE.search(text):
            return "curious"
        return "neutral"

    def _assemble_payload(
        self,
        *,
        text: str,
        gesture: str,
        action_proposal: dict | None = None,
        sticker_meta: dict | None = None,
        emotion: str = "",
        ai_emotion: str = "",
        memory_saved: bool = False,
    ) -> dict:
        clean_text = (text or "").strip()
        safe_gesture = gesture if gesture in _GESTURE_WHITELIST else "nod"
        segments = _split_simple_bubbles(clean_text)
        parts: list[dict] = []
        for idx, seg in enumerate(segments):
            delay_ms = 0 if idx == 0 else min(1600, 460 + min(len(seg), 55) * 15)
            parts.append({"type": "text", "text": seg, "delay_ms": delay_ms})
        if sticker_meta is not None:
            parts.append({
                "type": "sticker",
                "path": sticker_meta["path"],
                "label": sticker_meta["label"],
                "delay_ms": 650,
            })

        payload: dict[str, Any] = {
            "ok": True,
            "offline": True,
            "model": "offline-companion",
            "text": clean_text,
            "parts": parts,
            "segments": segments,
            "gesture": safe_gesture,
            "actions": [action_proposal] if action_proposal is not None else [],
        }
        if action_proposal is not None:
            payload["action_proposal"] = action_proposal
        if sticker_meta is not None:
            payload["sticker"] = sticker_meta
        if emotion:
            payload["emotion"] = emotion
        if ai_emotion in EMOTION_NAMES:
            payload["ai_emotion"] = ai_emotion
            if not payload.get("emotion"):
                payload["emotion"] = ai_emotion
        if memory_saved:
            payload["memory_saved"] = True
        return payload

    def _handle_offline_action(
        self,
        clean_text: str,
        desktop: dict,
        *,
        memory: Any,
        context: dict | None = None,
    ) -> tuple[str, str, dict | None, str, bool] | None:
        """离线轻指令直通：识别 6 类桌面轻指令并返回 (reply, gesture, proposal, sticker_hint, memory_saved)。"""
        current_mode = str(desktop.get("mode") or "").strip().lower()

        # 1) 记住…… -> 若传入 memory 直接写入，否则产出 journal_add 提案
        journal = detect_journal_intent(clean_text)
        if journal is not None:
            note_text = journal["text"]
            memory_saved = False
            proposal: dict | None = journal
            if memory is not None and callable(getattr(memory, "add", None)):
                try:
                    memory.add(note_text)
                    memory_saved = True
                    proposal = None
                except Exception:
                    memory_saved = False
                    proposal = journal
            line = self._pick_non_repeating(_ACTION_REPLY_POOLS["journal_add"])
            return line, "nod", proposal, "收到 明白 记下来 开心", memory_saved

        # 2) 抽花笺 / 抽签
        draw_lot = detect_draw_lot_intent(clean_text)
        if draw_lot is not None:
            line = self._pick_non_repeating(_ACTION_REPLY_POOLS["draw_lot"])
            return line, "curious", draw_lot, "好运 期待 开心 礼物", False

        # 3) 白噪音 / 雨声 / 微风
        ambient = detect_ambient_intent(clean_text)
        if ambient is not None:
            mode = ambient["mode"]
            pool_key = f"ambient_{mode}"
            line = self._pick_non_repeating(_ACTION_REPLY_POOLS.get(pool_key, _ACTION_REPLY_POOLS["ambient_study"]))
            hint_map = {
                "rain": "下雨 雨天 休息 安静",
                "wind": "微风 放松 放空",
                "study": "专注 学习 加油 安静",
                "auto_weather": "天气 下雨 晴朗 放松",
                "off": "安静 收到 没问题",
            }
            return line, "nod", ambient, hint_map.get(mode, "安静 收到"), False

        # 4) 换睡衣 / 汉服 / 自动换装
        skin = detect_skin_intent(clean_text)
        if skin is not None:
            target = skin["skin"]
            has_pajama = self._is_skin_available("pajama", context=context)
            if target != "auto" and not self._is_skin_available(target, context=context):
                has_winter = self._is_skin_available("winter_hanfu", context=context)
                unavail_pool = (
                    _SKIN_UNAVAILABLE_WITH_WINTER_POOL
                    if has_winter
                    else _SKIN_UNAVAILABLE_KIMONO_ONLY_POOL
                )
                line = self._pick_non_repeating(unavail_pool)
                return line, "nod", None, "微笑 抱歉 温和", False
            if target == "auto" and not has_pajama:
                line = self._pick_non_repeating(_SKIN_AUTO_NO_PAJAMA_POOL)
            else:
                line = self._pick_non_repeating(
                    _ACTION_REPLY_POOLS.get(f"skin_{target}", _ACTION_REPLY_POOLS["skin_auto"])
                )
            gesture = "shy" if target == "pajama" else "hop"
            return line, gesture, skin, "开心 害羞 漂亮 可爱", False

        # 5) 专注 / 番茄钟
        focus = detect_focus_intent(clean_text)
        if focus is not None:
            tpl = self._pick_non_repeating(_ACTION_REPLY_POOLS["focus_start"])
            label = focus.get("label") or ""
            label_part = f"（目标：{label}）" if label else ""
            line = tpl.format(minutes=focus["minutes"], label_part=label_part)
            return line, "nod", focus, "专注 加油 鼓励 学习", False

        # 6) 唱歌 / 听歌
        if detect_sing_intent(clean_text):
            if current_mode == "sing":
                line = self._pick_non_repeating(_ACTION_REPLY_POOLS["sing_already"])
                return line, "hop", None, "唱歌 听歌 音乐 荧光棒", False
            line = self._pick_non_repeating(_ACTION_REPLY_POOLS["sing_mode"])
            return line, "hop", {"type": "sing_mode"}, "唱歌 听歌 音乐 舞台", False

        return None

    def proactive(
        self,
        context: dict | None = None,
        *,
        sticker_engine: StickerEngine | None = None,
        sticker_folder: Path | str | None = None,
        now: datetime | None = None,
    ) -> dict:
        """生成轻巧自然的离线主动关怀短句（绝不附带动作提案）。"""
        return self.reply(
            "",
            context=context,
            sticker_engine=sticker_engine,
            sticker_folder=sticker_folder,
            proactive=True,
            now=now,
        )

    def reply(
        self,
        text: str,
        *,
        context: dict | None = None,
        sticker_engine: StickerEngine | None = None,
        memory: Any = None,
        images: Sequence[dict] | None = None,
        sticker_folder: Path | str | None = None,
        proactive: bool = False,
        now: datetime | None = None,
    ) -> dict:
        """生成离线轻陪伴回应，支持轻指令直通、10 情绪簇识别、实况融合与表情包搭配。"""
        clean_text = (text or "").strip()
        ctx = context if isinstance(context, dict) else {}
        desktop = ctx.get("desktop") if isinstance(ctx.get("desktop"), dict) else {}
        user_address = ctx.get("user_address_name")
        wall = now if isinstance(now, datetime) else self._clock()

        # 1) 主动关怀模式
        if proactive:
            ev = str(ctx.get("event") or "ambient").strip().lower()
            if ev == "break":
                ev = "rest"
            elif ev == "chat":
                ev = "ambient"
            pool = _PROACTIVE_POOLS.get(ev, _PROACTIVE_POOLS["ambient"])
            main_line = apply_user_address(self._pick_non_repeating(pool), address=user_address)
            suffix = self._build_context_suffix(desktop, wall, pool_key=ev, proactive=True)
            final_text = f"{main_line}\n{suffix}" if suffix and len(main_line) + len(suffix) <= 90 else main_line
            gesture = "greet" if ev in ("return", "greet", "startup") else "nod"
            hint_map = {
                "return": "迎接 回来 打招呼 开心",
                "greet": "你好 打招呼 开心",
                "startup": "你好 早安 打招呼",
                "rest": "休息 喝水 安慰 辛苦了",
                "idle": "陪伴 探头 安静",
                "ambient": "陪伴 喝水 开心",
            }
            sticker_meta = self._pick_sticker(
                user_text="",
                emotion_hint=hint_map.get(ev, "陪伴 开心"),
                desktop=desktop,
                context=ctx,
                sticker_engine=sticker_engine,
                sticker_folder=sticker_folder,
                proactive=True,
            )
            pro_emo = self._resolve_canonical_emotion(proactive_event=ev, wall=wall)
            return self._assemble_payload(
                text=final_text,
                gesture=gesture,
                action_proposal=None,
                sticker_meta=sticker_meta,
                emotion=pro_emo,
                ai_emotion=pro_emo,
            )

        # 2) 离线发图温柔提醒
        has_images = bool(images) and isinstance(images, (list, tuple)) and len(images) > 0
        if has_images:
            sticker_meta = self._pick_sticker(
                user_text=clean_text or "疑惑 好奇",
                emotion_hint="疑惑 思考 害羞 抱歉",
                desktop=desktop,
                context=ctx,
                sticker_engine=sticker_engine,
                sticker_folder=sticker_folder,
                proactive=False,
            )
            vis_emo = self._resolve_canonical_emotion(text=clean_text, is_vision=True, wall=wall)
            return self._assemble_payload(
                text=OFFLINE_IMAGE_REMINDER,
                gesture="curious",
                action_proposal=None,
                sticker_meta=sticker_meta,
                emotion=vis_emo,
                ai_emotion=vis_emo,
            )

        # 3) 离线轻指令直通
        if clean_text:
            action_res = self._handle_offline_action(clean_text, desktop, memory=memory, context=ctx)
            if action_res is not None:
                reply_line, gesture, proposal, sticker_hint, mem_saved = action_res
                sticker_meta = self._pick_sticker(
                    user_text=clean_text,
                    emotion_hint=sticker_hint,
                    desktop=desktop,
                    context=ctx,
                    sticker_engine=sticker_engine,
                    sticker_folder=sticker_folder,
                    proactive=False,
                )
                act_emo = self._resolve_canonical_emotion(
                    text=clean_text,
                    action_proposal=proposal,
                    action_gesture=gesture,
                    wall=wall,
                )
                return self._assemble_payload(
                    text=reply_line,
                    gesture=gesture,
                    action_proposal=proposal,
                    sticker_meta=sticker_meta,
                    emotion=act_emo,
                    ai_emotion=act_emo,
                    memory_saved=mem_saved,
                )

        # 4) 10 大情绪簇识别 + 桌面实况融合回应
        primary_emotion, _matched_all = self._detect_primary_emotion(clean_text)
        pool_key, gesture = self._select_emotion_pool_and_gesture(clean_text, primary_emotion)
        if pool_key == "general" and not self._is_skin_available("pajama", context=ctx):
            pool = _GENERAL_NO_PAJAMA_POOL
        else:
            pool = _REPLY_POOLS.get(pool_key, _REPLY_POOLS["general"])
        main_line = apply_user_address(self._pick_non_repeating(pool), address=user_address)

        # 结合桌面实时快照补充一句克制的实况问候（不强加于简短道谢/晚安后破坏氛围）
        suffix = ""
        if pool_key not in ("greeting_night", "greeting_bye", "daily_unwell"):
            suffix = self._build_context_suffix(desktop, wall, pool_key=pool_key, proactive=False)
        final_text = f"{main_line}\n{suffix}" if suffix else main_line

        emotion_hint = _CLUSTER_STICKER_HINTS.get(primary_emotion, "陪伴 开心 打招呼")
        sticker_meta = self._pick_sticker(
            user_text=clean_text,
            emotion_hint=emotion_hint,
            desktop=desktop,
            context=ctx,
            sticker_engine=sticker_engine,
            sticker_folder=sticker_folder,
            proactive=False,
        )
        canonical_emo = self._resolve_canonical_emotion(
            text=clean_text,
            pool_key=pool_key,
            primary=primary_emotion,
            wall=wall,
        )
        return self._assemble_payload(
            text=final_text,
            gesture=gesture,
            action_proposal=None,
            sticker_meta=sticker_meta,
            emotion=primary_emotion or canonical_emo,
            ai_emotion=canonical_emo,
        )
