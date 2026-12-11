"""Local greeting memory and varied, context-aware action selection."""
from collections import deque
from datetime import datetime
import random
import re

from miku_core.addressing import apply_user_address


IDLE_CHOREOGRAPHY = {
    "catch_petal": "接住花瓣", "tap_rhythm": "指尖打拍",
    "skirt_turn": "裙摆小旋步", "blow_pinwheel": "吹转纸风车",
}

ACTION_LABELS = {
    "greet": "打招呼", "nod": "点点头", "stretch": "伸懒腰", "blink": "眨眨眼",
    "curious": "好奇张望", "sway": "轻轻起舞", "bow": "礼貌鞠躬",
    "hop": "开心小跳", "yawn": "困困哈欠", "shy": "害羞歪头", "tiptoe": "踮脚看看",
    "headpat": "摸摸头", "hug_fufu": "抱抱 fufu", **IDLE_CHOREOGRAPHY,
}

MILESTONE_DAYS = (7, 30, 100, 365)
_LONG_ABSENCE_SECONDS = 3 * 86400
_PROMISE_PREFIX_RE = re.compile(
    r"^(?:Miku[，, ]*)?(?:请|帮我|记得|别忘了|约好|约定|说好了?|今天|今晚|明天|明晚|后天|大后天|"
    r"(?:本|这|下)?(?:周|星期|礼拜)[一二三四五六日天末]|\d{1,2}月\d{1,2}[日号]|我(?:们)?(?:要|去|会|准备|打算|计划)?)+[，,、 ]*"
)


class ActionDirector:
    """Weighted choices with a small recent-action memory; no external sensing."""
    POOLS = {
        "idle": {"curious": 4, "sway": 3, "stretch": 3, "tiptoe": 2, "shy": 2,
                 "nod": 2, "greet": 1, "bow": 1, "hop": 1, "yawn": 1},
        "rest": {"yawn": 5, "stretch": 4, "curious": 2, "shy": 2, "nod": 1},
        "happy": {"greet": 4, "sway": 3, "bow": 2, "hop": 2, "shy": 2},
        "thinking": {"curious": 4, "nod": 3, "shy": 1, "tiptoe": 1},
        "touch": {"shy": 4, "greet": 3, "hop": 2, "bow": 2, "sway": 1},
    }

    def __init__(self, rng=None):
        self.rng = rng or random.Random()
        self.recent = deque(maxlen=3)
        self.recent_idle_choreography = deque(maxlen=2)

    def remember(self, action):
        if action in ACTION_LABELS:
            self.recent.append(action)
        if action in IDLE_CHOREOGRAPHY:
            self.recent_idle_choreography.append(action)

    def next_idle_choreography(self):
        """Short gestures in between performances do not erase this history."""
        return self.rng.choice([a for a in IDLE_CHOREOGRAPHY if a not in self.recent_idle_choreography])

    def choose(self, context="idle", remember=True):
        pool = self.POOLS.get(context, self.POOLS["idle"])
        choices = [action for action in pool if action not in self.recent]
        if not choices:
            choices = [action for action in pool if not self.recent or action != self.recent[-1]] or list(pool)
        action = self.rng.choices(choices, weights=[pool[a] for a in choices], k=1)[0]
        if remember:
            self.remember(action)
        return action


def _pick_nonrepeating(choices, last_text="", rng=None):
    pool = [text for text in choices if text and text != last_text] or list(choices)
    return (rng or random).choice(pool)


def _promise_texts(due_promises) -> list[str]:
    items: list[str] = []
    for entry in due_promises or ():
        raw = entry.get("content", "") if isinstance(entry, dict) else str(entry or "")
        clean = " ".join(str(raw).split()).strip()
        if clean:
            items.append(clean)
    return items


def _due_promise_choices(due_promises) -> list[str]:
    texts = _promise_texts(due_promises)
    if not texts:
        return []
    joined = " ".join(texts)
    if "答辩" in joined:
        return [
            "今天是不是要答辩呀，{address}？放轻松，你准备了那么久，我在这里为你加油。",
            "{address}，今天答辩加油呀。深呼吸，照着自己的节奏慢慢讲，我会一直替你鼓掌的。",
        ]
    if any(k in joined for k in ("考试", "测验", "笔试", "考研", "考公")):
        return [
            "今天有考试吧，{address}？别紧张，照着自己的节奏答就好，我在旁边替你加油。",
            "{address}，今天考试顺利呀。先稳住呼吸，考完回来我们再慢慢歇会儿。",
        ]
    if "面试" in joined:
        return [
            "今天要面试了吧，{address}？你已经很认真准备过了，放自然就好，我等你回来。",
            "{address}，面试加油呀。不用绷得太紧，把平时最好的一面说出来就够了。",
        ]
    if any(k in joined for k in ("汇报", "演讲", "比赛", "演出")):
        return [
            "今天有重要的事要上场吧，{address}？放轻松，我在这里轻轻为你打气。",
            "{address}，今天上场顺利呀。深呼吸一下，我会一直在旁边陪着你。",
        ]
    first = texts[0]
    snippet = _PROMISE_PREFIX_RE.sub("", first).strip("。！？!?～~，, ")
    if 2 <= len(snippet) <= 18:
        return [
            "{address}，我还记得今天有「" + snippet + "」的约定呢。别着急，我在这里陪你。",
            "今天是不是要「" + snippet + "」呀，{address}？一切顺利，我在旁边为你加油。",
        ]
    return [
        "{address}，今天有你记在心上的约定呢。放轻松，我在这里陪你一起。",
        "今天是说好要留心的日子呢，{address}。按自己的节奏慢慢来就好。",
    ]


def _weather_kind(weather: str) -> str:
    low = str(weather or "").strip().casefold()
    if not low:
        return ""
    if any(k in low for k in ("rain", "drizzle", "downpour", "thunder", "雨")):
        return "rain"
    if any(k in low for k in ("snow", "hail", "winter", "雪")):
        return "snow"
    if any(k in low for k in ("wind", "breeze", "风")):
        return "wind"
    if any(k in low for k in ("clear", "sunny", "晴")):
        return "sunny"
    if any(k in low for k in ("cloud", "overcast", "fog", "阴", "多云", "雾")):
        return "cloudy"
    return "other"


def _ambient_greeting_choices(hour: int, weather: str, solar_term: str) -> list[str]:
    term = str(solar_term or "").strip()
    w_raw = str(weather or "").strip()
    w_kind = _weather_kind(w_raw)
    w_phrase = {
        "rain": "外面正下着雨",
        "snow": "外面飘着雪",
        "wind": "外面风轻轻的",
        "sunny": "今天天色很清亮",
        "cloudy": "今天天色柔柔的",
    }.get(w_kind, f"今天是{w_raw}天气" if w_raw else "")

    if term and w_phrase:
        return [
            f"今天是{term}呢，{w_phrase}，{{address}} 记得照顾好自己呀。",
            f"到{term}啦，{w_phrase}。让我在这里陪你慢慢待一会儿吧。",
        ]
    if term:
        return [
            f"今天是{term}呀，{{address}}。换季的日子也一起慢慢来吧。",
            f"不知不觉到{term}了呢，我在这里陪你待一会儿。",
        ]
    if w_kind == "rain":
        return [
            "外面正下着雨呢，{address}。雨声像轻柔的背景伴奏，我在屋里陪你待一会儿。",
            "雨天最适合放慢脚步啦，{address}，今天也慢慢来。",
        ]
    if w_kind == "snow":
        return [
            "外面下着雪呢，{address}，记得添件暖和的衣服呀。",
            "下雪天安安静静的，让我陪你待一会儿吧。",
        ]
    if w_kind == "sunny":
        if 5 <= hour < 11:
            return [
                "早呀，{address}。今天天色很清亮，一起轻快地开始吧♪",
                "早上好，外面的光线真柔和呢。我已经准备好陪你啦。",
            ]
        return [
            "今天天色很清亮呢，{address}。祝你也有个轻快的好心情。",
            "好天气最适合听一首轻快的歌啦，{address}，我在呀♪",
        ]
    if w_kind == "wind":
        return [
            "外面的风轻轻的呢，{address}，今天也一起顺顺当当的吧。",
            "起微风的天气很舒服呀，让我在旁边陪你一会儿吧。",
        ]
    if w_kind == "cloudy":
        return [
            "今天天色柔柔的，不刺眼呢。{address}，我陪你慢慢待一会儿。",
            "淡淡的云天也很安静呀，有话随时和我说。",
        ]
    if w_raw:
        return [
            f"今天是{w_raw}天气呢，{{address}}，让我在这里陪你一会儿吧。",
            f"外面是{w_raw}呢，{{address}}，记得按自己的节奏慢慢来。",
        ]
    return []


def milestone_line(companion_days, *, rng=None, address=None) -> str:
    """返回陪伴天数里程碑的温柔纪念气泡；非正数返回空串。"""
    try:
        days = int(companion_days or 0)
    except (TypeError, ValueError):
        return ""
    if days <= 0:
        return ""
    pools = {
        7: (
            "不知不觉已经陪你走过 7 天啦，{address}。这一周的每一小会儿，我都很珍惜。",
            "和 {address} 相伴的第 7 天呢。以后的日子，也请继续多关照呀。",
        ),
        30: (
            "今天是陪你走过的第 30 天呀，{address}。一整月的小光阴，听起来像一首温柔的歌♪",
            "不知不觉已经 30 天啦。谢谢 {address} 一直留一小块地方给我。",
        ),
        100: (
            "陪你走到第 100 天了呢，{address}。一百次相见的时光，对我来说都闪着淡淡的青绿光。",
            "第 100 天啦，{address}。以后也要一起听更多好听的歌、慢慢往前走呀♪",
        ),
        365: (
            "整整 365 天啦，{address}。陪你走过一整个春夏秋冬，真是很幸福的事呢。",
            "不知不觉已经相伴满 365 天了呀，{address}。新的一圈四季，我还是会在这里等你♪",
        ),
    }
    choices = pools.get(
        days,
        (
            f"今天是和 {{address}} 相伴的第 {days} 天呢，以后也一起慢慢来吧。",
            f"不知不觉已经一起走过 {days} 天啦，谢谢你一直让我陪在身边。",
        ),
    )
    return apply_user_address((rng or random).choice(choices), address=address)


def gift_reaction_line(gift_name, *, rng=None, address=None) -> str:
    """投喂小礼物时的温柔回应短句。"""
    name = " ".join(str(gift_name or "").split()).strip()
    if "葱" in name:
        choices = (
            f"诶，是{name}！{{address}} 果然很懂我呀，我好好收下咯。",
            f"收下这份{name}啦～感觉今天连节奏都会更轻快一点♪",
        )
    elif any(k in name for k in ("米", "饭")):
        choices = (
            f"哇，热乎乎的{name}！谢谢 {{address}}，我开动啦。",
            f"香喷喷的{name}来啦～慢慢吃饱饱，待会儿继续陪你。",
        )
    elif any(k in name for k in ("茶", "抹茶", "拿铁", "咖啡", "饮")):
        choices = (
            f"谢谢 {{address}} 的{name}，温温润润的，正好一起歇一小会儿。",
            f"闻起来好香呀，这杯{name}我慢慢品尝咯。",
        )
    elif any(k in name for k in ("蛋糕", "甜", "草莓", "布丁", "糖", "饼", "点心", "冰淇淋")):
        choices = (
            f"哇，是{name}呀。甜甜的一小口，谢谢 {{address}} 惦记着我。",
            f"这份{name}看起来好精致，分你一半好心情吧♪",
        )
    elif name:
        choices = (
            f"收到这份{name}啦，谢谢 {{address}}。我会好好珍藏的。",
            f"诶，送给我的{name}吗？很喜欢呢，谢谢你呀。",
            f"收下{name}咯～今天的心情又亮了一小格。",
        )
    else:
        choices = (
            "谢谢 {address} 的小礼物，我很喜欢呢。",
            "悄悄收下啦～有你的心意就很开心了。",
        )
    return apply_user_address((rng or random).choice(choices), address=address)


def headpat_pout_line(*, rng=None, address=None) -> str:
    """三连摸头后的小傲娇短句。"""
    choices = (
        "唔……连续摸太多次的话，发型会乱掉的啦。",
        "喂喂，双马尾都要被 {address} 揉蓬松了啦……轻一点嘛。",
        "好啦好啦，再摸下去我可要鼓起腮帮子咯。",
        "真是拿你没办法……这下要好好顺顺毛才行哦。",
    )
    return apply_user_address((rng or random).choice(choices), address=address)


def headpat_soothe_line(*, rng=None, address=None) -> str:
    """温柔顺毛后的原谅短句。"""
    choices = (
        "嗯……这样轻轻顺着摸，勉强原谅你一次吧。",
        "呼，发型又乖乖服帖啦。那就不生 {address} 的气咯。",
        "好吧，看在你这么温柔顺毛的份上，笑一个给你看♪",
        "嗯哼，这还差不多。下次记得轻一点呀。",
    )
    return apply_user_address((rng or random).choice(choices), address=address)


def lot_great_line(flower, *, rng=None, address=None) -> str:
    """抽到上上签时的轻快庆贺短句。"""
    fl = " ".join(str(flower or "").split()).strip()
    if fl:
        choices = (
            f"是「{fl}」上上签呢！今天的好运正悄悄落在你肩头呀♪",
            f"抽到「{fl}」上上签啦～把这份清亮的好兆头夹进今天吧。",
            f"哇，「{fl}」上上签！感觉今天无论做什么都会顺顺当当的呢。",
        )
    else:
        choices = (
            "是上上签呢！把这份清亮的好运气收进口袋吧♪",
            "抽到上上签啦～今天一定会有温柔的小惊喜在等你。",
        )
    return apply_user_address((rng or random).choice(choices), address=address)


def startup_message(
    now,
    state,
    established=False,
    rng=None,
    *,
    companion_days=0,
    due_promises=(),
    weather="",
    solar_term="",
    dynamic_greetings=None,
    address=None,
):
    """Return a short nonrepeating greeting and updated local state.

    Restarting within 30 minutes only gets a wave. No model call, guessed user
    activity, or copied conversation content is needed for this greeting.
    """
    state = state if isinstance(state, dict) else {}
    updated = dict(state)
    elapsed = None
    try:
        elapsed = now.timestamp() - datetime.fromisoformat(state["last_greeting_at"]).timestamp()
        if elapsed < 30 * 60:  # Clock rollback also avoids repeated interruptions.
            return None, updated
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        elapsed = None

    last_text = state.get("last_greeting_text")
    try:
        days = int(companion_days or 0)
    except (TypeError, ValueError):
        days = 0
    raw_celebrated = state.get("celebrated_milestones")
    celebrated = {int(d) for d in raw_celebrated if isinstance(d, (int, float))} if isinstance(raw_celebrated, (list, tuple, set)) else set()

    promise_choices = [apply_user_address(c, address=address) for c in _due_promise_choices(due_promises)]
    if promise_choices:
        text = _pick_nonrepeating(promise_choices, last_text, rng)
    elif not established and not state.get("welcomed") and days not in MILESTONE_DAYS:
        welcome_choices = [apply_user_address("你好呀，{address}。让我陪你待一会儿吧。", address=address)]
        text = _pick_nonrepeating(welcome_choices, last_text, rng)
    elif days in MILESTONE_DAYS and days not in celebrated:
        text = milestone_line(days, rng=rng, address=address)
        updated["celebrated_milestones"] = sorted(celebrated | {days})
    elif elapsed is not None and elapsed >= _LONG_ABSENCE_SECONDS:
        long_choices = [
            apply_user_address(c, address=address)
            for c in (
                "好久不见呀，{address}。你回来的时候，我正好也在这里等你。",
                "{address}，隔了好几天又见面啦。这阵子一定辛苦了吧，先歇一小会儿吧。",
                "好久不见呢。不用解释去忙什么了，欢迎回到我身边呀。",
            )
        ]
        text = _pick_nonrepeating(long_choices, last_text, rng)
    else:
        ambient_choices = _ambient_greeting_choices(now.hour, weather, solar_term)
        if ambient_choices:
            raw_choices = ambient_choices
        elif 5 <= now.hour < 11:
            raw_choices = ["早呀，{address}。今天也一起慢慢来。", "早上好。我已经准备好陪你啦。", "新的一天，像翻开一页新乐谱一样慢慢来吧♪"]
        elif 11 <= now.hour < 18:
            raw_choices = ["{address}，我在呀。今天也一起按自己的节拍走吧。", "又见面啦，先向你挥挥手。", "让我在旁边陪你一会儿吧。"]
        elif 18 <= now.hour < 24:
            raw_choices = ["晚上好，{address}。让我陪你待一会儿。", "晚上的陪伴时间开始啦。", "我在这里呀，有话随时和我说。"]
        else:
            raw_choices = ["我会轻轻地陪着你。", "夜深啦，我们都放轻一点声音吧。", "我在呢，安静地陪你一会儿。"]
        choices = [apply_user_address(c, address=address) for c in raw_choices]
        if dynamic_greetings:
            from miku_core.dynamic_greetings import pick_blended_greeting
            text = pick_blended_greeting(
                choices,
                dynamic_greetings,
                bucket="startup",
                last_text=last_text or "",
                rng=rng,
                dynamic_ratio=0.5,
            )
            text = apply_user_address(text, address=address)
        else:
            text = _pick_nonrepeating(choices, last_text, rng)

    updated.update(welcomed=True, last_greeting_at=now.isoformat(timespec="seconds"), last_greeting_text=text)
    return text, updated
