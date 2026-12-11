"""纯标准库用户记忆提取、精准降噪与时间代谢推断引擎（零 PySide6 / 零 numpy）。"""
from __future__ import annotations

import calendar
from datetime import date, timedelta
import hashlib
import json
import re
import sqlite3
from typing import Any

from local_memory_index import (
    _SINGLE_CHAR_ENTITIES,
    _coerce_base_date,
    extract_due_day,
    match_concept_clusters,
)

_extract_due_day = extract_due_day

LABELS = {"preference": "喜好", "promise": "约定", "news": "近况", "note": "手记"}
VALID_MEMORY_KINDS = frozenset(LABELS.keys())

_MIKU_MEMORY_BLOCK_RE = re.compile(r"<miku_memory\b[^>]*>(.*?)</miku_memory\s*>", re.I | re.S)
_MIKU_MEMORY_LINE_RE = re.compile(
    r"(?m)^[ \t]*<miku_memory\b[^>]*>.*?</miku_memory\s*>[ \t]*(?:\r?\n|$)",
    re.I | re.S,
)
_MIKU_MEMORY_ANY_RE = re.compile(
    r"<miku_memory\b[^>]*>.*?(?:</miku_memory\s*>|$)|</?miku_memory\b[^>]*(?:>|$)",
    re.I | re.S,
)
_NAMED_ENTITY_RE = re.compile(
    r"(?:名叫|绰号(?:叫|写成|是)?|名字(?:叫|是)?|叫做|小名(?:叫|是)?|叫作|"
    r"(?:养了|收养了).{0,8}?叫|小?[猫狗兔鸟鱼]叫)"
    r"[「『“\"《]?([\u4e00-\u9fffA-Za-z0-9_·]{1,10})[」』”\"》]?"
)
_WORK_TITLE_RE = re.compile(r"《([^》\r\n]{1,24})》")
_NAMED_ENTITY_STOP = frozenset({
    "什么", "这个", "那个", "一下", "一声", "起床", "起来", "帮忙",
    "自己", "别人", "大家", "我们", "你们", "他们", "今天", "明天",
})

FOLLOWUP_PROMPT_TEMPLATES_DAY1: tuple[str, ...] = (
    "昨天的「{topic}」进展还顺利吗？忙完记得好好歇一歇♪",
    "昨天那件「{topic}」还顺利吗？告一段落的话，可以给自己泡杯热茶啦。",
    "对了，昨天的「{topic}」都还顺利吧？不用急着回我，累了就先放空一会儿。",
    "前一天挂念的「{topic}」还算顺利吗？不管怎样，你已经很认真啦。",
    "昨天的「{topic}」顺顺利利收尾了吗？记得伸个懒腰，把节奏放慢半拍♪",
    "昨天忙完「{topic}」之后还顺利吗？有空的时候再慢慢跟我说说就好。",
)
FOLLOWUP_PROMPT_TEMPLATES_LATER: tuple[str, ...] = (
    "前两天的「{topic}」后来还顺利吗？忙完一阵子记得好好歇口气♪",
    "前阵子记在心上的「{topic}」都还顺利吧？有空的时候慢慢和我聊聊就好。",
    "隔了一两天才见面呢，之前的「{topic}」进展还顺利吗？先给自己倒杯温水吧。",
    "对了，前两天的「{topic}」顺顺利利告一段落了吗？辛苦啦，今天按自己步调来♪",
    "之前惦记着的「{topic}」后来还顺利吗？不用特地回复，累了就歇一会儿。",
    "前两天那件「{topic}」都还顺利吧？不管结果如何，认真走过这一程就很棒啦。",
)
FOLLOWUP_PROMPT_TEMPLATES: tuple[str, ...] = (
    FOLLOWUP_PROMPT_TEMPLATES_DAY1 + FOLLOWUP_PROMPT_TEMPLATES_LATER
)

# 第一人称主语后的第三人称关系排除：避免把“我朋友喜欢…/我室友讨厌…”误判为用户个人偏好。
_REL_EXCLUSION = (
    r"(?!的?(?:朋友|好友|闺蜜|哥们|室友|同学|同事|老板|领导|上司|导师|老师|"
    r"家人|亲戚|邻居|爸爸?|妈妈?|父亲|母亲|姐姐?|哥哥?|弟弟?|妹妹?|"
    r"对象|男友|女友|男朋友|女朋友|老公|老婆|伴侣|前任|孩子|儿子|女儿))"
)

# 强制第一人称锚定的个人偏好/身份/昵称/常听曲目匹配，不再匹配无主语或第三人称的“他/朋友喜欢…”。
_PREF = re.compile(
    rf"(?:我{_REL_EXCLUSION}|本人)(?:平时|一直|最近|现在|目前|其实|本来)?(?:都|很|不太|不|也|最|特别|比较|更|超|挺|非常|真的|一直|平时){{0,4}}"
    r"(?:喜欢|喜爱|偏爱|爱吃|爱听|爱喝|讨厌|偏好|习惯)"
    rf"|(?:我{_REL_EXCLUSION}|本人)是.{{0,12}}(?:控|爱好者|素食者)"
    rf"|(?:我{_REL_EXCLUSION}|本人)(?:吃不了|不吃|不能吃|不喝|不爱)"
    rf"|(?:我{_REL_EXCLUSION}|本人)对.{{1,16}}过敏"
    r"|(?:以后|平时|你可以|你就|直接)?(?:叫我|喊我|称呼我)(?!起床|起来|醒|一下|一声|帮忙|去|来|做|吃|喝|看|听|玩|买|写|发|拿|给|走|回|不要|别)[\u4e00-\u9fffA-Za-z0-9_·-]{1,12}"
    r"|我的?(?:昵称|网名|英文名|小名|称呼)(?:叫|是)[^\s，,。！？!?]{1,18}"
    rf"|(?:我{_REL_EXCLUSION}|本人)(?:目前|现在)?(?:是|是一名|是一位|在做|从事).{{0,12}}(?:程序员|开发者|工程师|设计师|学生|研究生|博士生|硕士生|本科生|高中生|大学生|老师|教师|医生|护士|画师|插画师|音乐人|剪辑师|策划|运营|产品经理|科研人员|研究员|学者|律师|会计|自由职业者|独立开发者|前端|后端|全栈|算法)"
    r"|我的?(?:职业|工作|身份)(?:是|为)[^\s，,。！？!?]{1,18}"
    rf"|(?:我{_REL_EXCLUSION}|本人)(?:学的是|专业是|主修|在读).{{1,18}}"
    rf"|(?:我{_REL_EXCLUSION}|本人)(?:最爱|最常听|本命|入坑|单曲循环)(?:的)?(?:一?首)?(?:歌|曲子?|音乐|专辑|歌手|乐队)(?:是|叫)"
    rf"|(?:我{_REL_EXCLUSION}|本人)(?:一直|平时|最近|超|很|挺)?(?:单曲循环|循环听|常听).{{1,24}}"
)

_PLAN = re.compile(
    r"约好|约定|说好了?|一言为定|别忘了|说定了|下次.{0,24}一起"
    r"|(?:今晚|明天|明晚|后天|大后天|下周|下个?月|本周[一二三四五六日天末]|周[一二三四五六日天末]|星期[一二三四五六日天]|\d+[月号日点]|以后)"
    r".{0,30}(?:一起|见面|庆祝|提醒|要去|记得)"
    rf"|(?:我{_REL_EXCLUSION}|我们)(?:决定|打算|计划|准备)"
)

_NEWS = re.compile(
    rf"我{_REL_EXCLUSION}(?:家|叫|最近|这几天|这周|今天|昨天|刚|已经|正在|终于|养了|换了|开始|考上|通过|搬|明天|后天|大后天|下周|要去|在学|在做|在准备|生日|的.{{0,10}}(?:叫|是|在|过了|好了))"
    rf"|(?:最近|这几天|上周|这周|今天|昨天|明天|后天|大后天|下周|刚刚|终于).{{0,6}}"
    rf"(?:我{_REL_EXCLUSION}|开始|搬家|搬到|毕业|入职|离职|上班|考试|答辩|面试|出差|生病|准备|学会|报了|通过|拿到)"
    r"|(?:(?:本|下)?周[一二三四五六日天末]|\d+月\d+[日号]).{0,10}(?:答辩|考试|面试|毕业|入职|出差)"
)

_REMEMBER = re.compile(r"^(?:Miku[，, ]*)?(?:请|帮我|要|你要|一定要|你)?(?:记住|记一下|记下来|记得)[，,:： ]*(.{2,})", re.I)

_QUESTION = re.compile(
    r"[？?]|(?:吗|么|是不是|记不记得|还记得|能不能|要不要|什么|猜猜|会不会|有没有|对不对|行不行|好不好|信不信)"
)

# 1) 全句扫描玩笑、戏谑、反讽、假设与反事实（彻底移除句首 ^ 锚点死锁！）
_JOKE_HYPOTHETICAL_COUNTERFACTUAL_RE = re.compile(
    r"开玩笑|开个玩笑|玩笑(?:而已|话)?|逗你|骗你|骗人|哄你|才怪|鬼才|"
    r"吹牛|瞎说|胡说|乱说|乱编|编的|装的|别当真|不当真|说反话|反话|讽刺|嘲讽|做梦(?:吧|呢|去)|想得美|"
    r"(?:哈哈|嘿嘿|嘻嘻)+.{0,8}(?:假|骗|玩|编|逗|才怪)|"
    r"如果|假如|假设|要是|倘若|万一|哪怕|就算|即使|比如|例如|譬如|举个例子|打个比方|"
    r"(?:本来|原本)(?:打算|想|想要|准备|计划|要|以为)|"
    r"差点(?:就)?|要不是|可惜没|"
    r"结果(?:睡着|忘了|没去|没买|没做|没吃|没成|取消|黄了|鸽了|算了|放弃)|"
    r"最后(?:算了|没去|放弃|黄了|鸽了)"
)

# 2) 全句反问与反驳否定句型（保留“我不太喜欢草莓”这类真实负偏好，拦截“谁喜欢熬夜呀”“难道我喜欢加班啊”“我可不是讨厌下雨”）
_RHETORICAL_OR_NEGATED_RE = re.compile(
    r"难道|谁(?:会|能|愿意|想|爱|喜欢|讨厌|不)|哪有(?:人|谁)?|岂(?:不是|能|会)|何必|怎么(?:可能|会)|"
    r"我(?:可不是|才不是|并不是|才不|可不|哪是|并非)(?:喜欢|喜爱|爱|讨厌|偏爱|想|要|打算|准备|计划)|"
    r"(?:并不是|才不是|不是说|哪有说|谁说)我|"
    r"我没有说|我没说过|别误会"
)

# 3) 第三人称陈述开头拦截（如“他很喜欢…/室友讨厌…/朋友明天要出差/我同事喜欢…”）
_THIRD_PERSON_LEAD_RE = re.compile(
    r"^(?:其实|对了|话说|听说|刚才|刚刚)?[，, ]*"
    r"(?:他|她|它|TA|他们|她们|别人|人家|他人|大家|有人|网友|"
    r"我的?(?:朋友|好友|闺蜜|哥们|室友|同学|同事|老板|领导|上司|导师|老师|家人|亲戚|邻居|爸爸?|妈妈?|父亲|母亲|姐姐?|哥哥?|弟弟?|妹妹?|对象|男友|女友|男朋友|女朋友|老公|老婆|伴侣)|"
    r"(?:朋友|好友|闺蜜|哥们|室友|同学|同事|老板|领导|上司|导师|老师))"
    r"(?:平时|一直|最近|都|很|挺|超|最|特别|比较|更|也|不太|不|明天|后天|下周|今天|昨天|打算|准备|计划|要|喜欢|喜爱|偏爱|爱吃|爱听|爱喝|讨厌|习惯|去|在)",
    re.I,
)

# 4) 仅在整句已通过全部否决检查的前提下，放行“前半已成立事实 + 后半纯向 Miku 求鼓励/打气”的唯一极窄白名单
_SUPPORT_ASK_CLAUSE_RE = re.compile(
    r"^(?:你|Miku)?(?:会|能|可以|要不要|能不能|会不会)(?:来)?(?:为我|给我|帮我|陪我|替我).{0,10}(?:加油|打气|祈祷|祝福|陪伴)",
    re.I,
)

# 5) 净化过滤：拦截 Markdown 代码块、Traceback/报错堆栈、路径、URL、日志、转述与任意长度的引号/歌词片段
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)")
_TRACEBACK_BLOCK_RE = re.compile(
    r"(?im)^[ \t]*Traceback\s*\(most recent call last\):[\s\S]*?"
    r"(?:^[ \t]*[A-Za-z_][\w.]*(?:Error|Exception|Warning|Interrupt|Exit)\s*:[^\n]*|\Z)"
)
_BLOCKQUOTE_LINE_RE = re.compile(r"(?m)^[ \t]*>[^\n]*$")
_POLLUTION_RE = re.compile(
    r"(?i)https?://|ftp://|\bwww\.[a-z0-9-]+\.[a-z]{2,}"
    r"|(?<![A-Za-z0-9_])(?:[A-Za-z]:\\|\\\\[A-Za-z0-9_.-]+\\)[^\s\"']+"
    r"|(?<![A-Za-z0-9_])/(?:usr|etc|var|opt|home|root|tmp|bin|sbin|lib|dev|proc|sys|mnt|Users|Applications|System|Library|Volumes)(?:/[^\s\"']*)?"
    r"|(?<![A-Za-z0-9_])/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*"
    r"|Traceback\s*\(|\bFile\s+\"[^\"]+\",\s*line\s+\d+"
    r"|\b[A-Z][A-Za-z0-9_]*(?:Error|Exception)\s*:"
    r"|\b(?:Syntax|Type|Value|Key|Index|Attribute|Import|ModuleNotFound|Name|Runtime|OS|IO|FileNotFound|Permission|Connection|Timeout|ZeroDivision|Assertion|Memory|Recursion|SQLite|Operational|Integrity|Reference|Range|NullPointer|IllegalArgument)Error\b"
    r"|^\s*at\s+[A-Za-z0-9_.$<>]+\s*\("
    r"|^\s*(?:\[?\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}|\[\s*(?:INFO|WARN|WARNING|ERROR|DEBUG|TRACE|FATAL|CRITICAL)\s*\]|(?:INFO|WARN|WARNING|ERROR|DEBUG|FATAL|CRITICAL)\s*:)"
    r"|^\s*(?:报错|错误|异常|日志|堆栈|原文|引用)(?:信息|内容|如下)?\s*[:：]"
    r"|^\s*(?:def |async def |class |import |from \w+ import |function |const |let |var |return |SELECT |INSERT |UPDATE |DELETE |CREATE TABLE|curl |pip |npm |git |python |pytest )"
    r"|\"[A-Za-z0-9_]+\"\s*:\s*[\"{\[\d]"
    r"|</?[A-Za-z][A-Za-z0-9]*(?:\s+[^>]*)?>"
)

# 转述与歌词/台词/题干标记：全句检测媒体来源转述，句首检测他人转述（保留“我最喜欢抹茶，朋友说这家店不错。”）
_REPORTED_RE = re.compile(
    r"^\s*(?:(?:其实|对了|话说|好像|听说|刚才|刚刚|刚刚看到|我看)[，, ]*)?(?:"
    r"(?:别人|人家|他人|大家|有人|朋友|同学|同事|老师|老板|网上|评论区|热评|题目|题干|试卷|考题|作业|课文|书里|书中|小说里|漫画里|歌词里|电影里|剧情里|新闻里|文章里|帖子里|他说|她说|TA说|它说)"
    r"(?:总|都|老|常|还|曾|刚|刚才|刚刚)?(?:说|写|讲|提|问|觉得|以为|认为|称|叫|让|要求|设定)"
    r"|(?:假设|假如|如果|要是|比如|例如|譬如|举个例子|打个比方|开玩笑说?|乱说的|编的)(?:我|我们)?"
    r"|(?:谁说|哪有|别误会|并不是|才不是|不是说|我没有说|我没说过)(?:我|我们)?"
    r")"
)
_MEDIA_QUOTE_SOURCE_RE = re.compile(
    r"(?:歌词|台词|原话|原文|诗句|诗里|书里|书中|小说里|漫画里|电影里|剧情里|新闻里|文章里|帖子里|评论区|题目|题干|试卷|考题|课文)"
    r"(?:里|中)?(?:写|唱|说|讲|提|写道|唱道|写着|唱着|说的是|是|[:：])"
)
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ("“", "”"),
    ("‘", "’"),
    ("「", "」"),
    ("『", "』"),
    ('"', '"'),
    ("'", "'"),
)
_INNER_QUOTED_RE = re.compile(r'[“‘「『"\']([^”’」』"\']{2,160})[”’」』"\']')

_PAST_DONE_RE = re.compile(
    r"昨天|前天|上周|上个?月|去年|已经.{0,8}(?:完|结束|通过|过了)|(?:考|答辩|面试|忙)完了|结束了|已经过去了"
)
_UPCOMING_EVENT_RE = re.compile(
    r"答辩|考试|测验|笔试|面试|出发|出差|演讲|汇报|比赛|演出|体检|复查|见面|聚餐|庆祝|提醒|要去|参加|准备|打算|计划|提交|截止|ddl|上线|发布|开会|组会|答疑|生日|约好|约定|一起",
    re.I,
)
_SHORT_DAY_STATUS_RE = re.compile(
    r"感冒|发烧|发热|咳嗽|头疼|头痛|发冷|发炎|牙疼|胃疼|肚子疼|拉肚子|嗓子疼|生病|不舒服|吃药|打针|熬夜|通宵|失眠|好累|太累|好困|头晕|情绪低落|心情不好|今天|今晚|今日"
)
_SHORT_WEEK_STATUS_RE = re.compile(
    r"这周|本周|这几天|这两天|最近忙|最近|近期|这段时间|赶工|赶ddl|连轴转",
    re.I,
)
_FOLLOWUP_PREFIX_RE = re.compile(
    r"^(?:我|我们)?(?:今天|今晚|今日|明天|明晚|明早|明日|后天|大后天|下(?:个)?(?:周|星期|礼拜)[一二三四五六日天末]|(?:本|这)(?:个)?(?:周|星期|礼拜)[一二三四五六日天末]|(?:周|星期|礼拜)[一二三四五六日天末]|(?:20\d{2}[年/-])?\d{1,2}月\d{1,2}[日号])*"
    r"(?:上午|下午|晚上|早上|中午)?(?:要|要去|去|得|准备|打算|计划|要参加|参加|一起)?\s*"
)


def infer_memory_expiry(kind: str, content: str, now=None, *, pinned: bool = False) -> tuple[str, str]:
    """根据记忆类别、内容与时间锚点自动推断 ``(expires_day, followup_day)``。"""
    if pinned:
        return "", ""
    kind_norm = str(kind or "").strip().lower()
    if kind_norm in ("preference", "identity"):
        return "", ""
    text = str(content or "").strip()
    if not text:
        return "", ""

    base_day = _coerce_base_date(now)
    is_past = bool(_PAST_DONE_RE.search(text))

    if kind_norm in ("promise", "event", "news") and not is_past:
        due_day = _extract_due_day(text, base_day)
        if due_day:
            try:
                due_date = date.fromisoformat(due_day)
            except ValueError:
                due_date = None
            if due_date is not None:
                is_event_like = (
                    kind_norm in ("promise", "event")
                    or due_date > base_day
                    or bool(_UPCOMING_EVENT_RE.search(text))
                )
                if is_event_like:
                    followup = (due_date + timedelta(days=1)).isoformat()
                    return due_day, followup

    if kind_norm in ("status", "news", "event"):
        if _SHORT_DAY_STATUS_RE.search(text):
            return (base_day + timedelta(days=3)).isoformat(), ""
        if _SHORT_WEEK_STATUS_RE.search(text):
            return (base_day + timedelta(days=7)).isoformat(), ""

    return "", ""


def extract_followup_topic(content: str) -> str:
    """从到期事件原句中提炼干净简短的主题短语（供追问模板与系统上下文使用）。"""
    clean = str(content or "").strip().rstrip("。！？!?～~，,；;")
    topic = _FOLLOWUP_PREFIX_RE.sub("", clean).strip(" ，,：:、")
    if not topic or len(topic) < 2:
        topic = clean
    if len(topic) > 22:
        topic = topic[:21] + "…"
    return topic


def _build_followup_prompt(
    content: str,
    *,
    days_since: int = 1,
    variant_seed: str = "",
    variant_index: int | None = None,
) -> str:
    """将近期到期事件整理为轻柔自然的追问句，支持 6 套模板按日/事件平滑轮换。"""
    topic = extract_followup_topic(content)
    pool = FOLLOWUP_PROMPT_TEMPLATES_DAY1 if int(days_since or 1) <= 1 else FOLLOWUP_PROMPT_TEMPLATES_LATER
    if variant_index is not None:
        idx = int(variant_index) % len(pool)
    else:
        seed = f"{variant_seed or topic}:{int(days_since or 1)}"
        idx = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return pool[idx].format(topic=topic)


def is_clean_memory_candidate(text: str) -> bool:
    """校验候选文本是否通过污染、玩笑/反事实、反问否定、转述与第三人称安全过滤器。"""
    if not isinstance(text, str):
        return False
    clean = " ".join(text.split()).strip()
    if not clean or len(clean) > 450:
        return False
    if _is_polluted(clean):
        return False
    if (
        _JOKE_HYPOTHETICAL_COUNTERFACTUAL_RE.search(clean)
        or _RHETORICAL_OR_NEGATED_RE.search(clean)
        or _REPORTED_RE.search(clean)
        or _THIRD_PERSON_LEAD_RE.search(clean)
    ):
        return False
    return True


def extract_structured_clues(text: str, kind: str = "") -> dict[str, Any]:
    """离线基于扩展概念簇与单字实体白名单提取结构化 entity / tags / clues（永不抛异常）。"""
    empty: dict[str, Any] = {"entity": "", "tags": [], "clues": []}
    if not isinstance(text, str):
        return empty
    cleaned = _sanitize_text(text).strip()
    if not cleaned:
        return empty

    entity = ""
    tags: list[str] = []
    clues: list[str] = []

    def _push_unique(bucket: list[str], val: str, *, max_len: int, cap: int) -> None:
        item = " ".join(str(val or "").split()).strip(" ，,。！？!?：:；;、\"'「」『』《》")
        if not item:
            return
        item = item[:max_len]
        if item not in bucket and len(bucket) < cap:
            bucket.append(item)

    # 1) 显式命名实体（如“小猫叫布丁”“绰号写成翡翠”）与《作品/曲名》
    m_named = _NAMED_ENTITY_RE.search(cleaned)
    if m_named:
        cand = m_named.group(1).strip()
        if cand and cand not in _NAMED_ENTITY_STOP and not _POLLUTION_RE.search(cand):
            entity = cand[:24]
            _push_unique(tags, entity, max_len=20, cap=12)
            _push_unique(clues, entity, max_len=32, cap=8)

    for m_work in _WORK_TITLE_RE.finditer(cleaned):
        work = m_work.group(1).strip()
        if work and not _POLLUTION_RE.search(work):
            if not entity:
                entity = work[:24]
            _push_unique(tags, work, max_len=20, cap=12)
            _push_unique(clues, work, max_len=32, cap=8)

    # 2) 概念簇主题名与命中关键词
    specific_hits: list[str] = []
    for cluster_name, hit_words in match_concept_clusters(cleaned):
        _push_unique(tags, cluster_name, max_len=20, cap=12)
        for hw in hit_words:
            _push_unique(tags, hw, max_len=20, cap=12)
            if len(hw) >= 2:
                specific_hits.append(hw)
            _push_unique(clues, hw, max_len=32, cap=8)

    # 3) 单字高价值实体白名单
    single_hits: list[str] = []
    for ch in cleaned:
        if ch in _SINGLE_CHAR_ENTITIES and ch not in single_hits:
            single_hits.append(ch)
            _push_unique(tags, ch, max_len=20, cap=12)

    if not entity:
        if specific_hits:
            entity = specific_hits[0][:24]
        elif single_hits:
            entity = single_hits[0]

    due_day = _extract_due_day(cleaned)
    if due_day:
        _push_unique(clues, due_day, max_len=32, cap=8)
    kind_norm = str(kind or "").strip().lower()
    if kind_norm in LABELS:
        _push_unique(clues, LABELS[kind_norm], max_len=32, cap=8)

    return {"entity": entity, "tags": tags, "clues": clues}


def _clean_short_str_list(raw: Any, *, max_len: int, cap: int) -> list[str]:
    if isinstance(raw, str):
        items = [seg for seg in re.split(r"[,，、;；\s]+", raw) if seg.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw if isinstance(x, (str, int, float))]
    else:
        return []
    out: list[str] = []
    for item in items:
        s = " ".join(str(item).split()).strip(" ，,。！？!?：:；;\"'「」『』")
        if not s:
            continue
        s = s[:max_len]
        if _POLLUTION_RE.search(s) or _JOKE_HYPOTHETICAL_COUNTERFACTUAL_RE.search(s):
            continue
        if s not in out:
            out.append(s)
            if len(out) >= cap:
                break
    return out


def _validate_miku_memory_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    kind = str(item.get("kind") or "").strip().lower()
    if kind not in VALID_MEMORY_KINDS:
        return None

    raw_entity = item.get("entity")
    entity = " ".join(str(raw_entity).split()).strip()[:24] if isinstance(raw_entity, str) else ""
    if entity and (
        _POLLUTION_RE.search(entity)
        or _JOKE_HYPOTHETICAL_COUNTERFACTUAL_RE.search(entity)
        or _RHETORICAL_OR_NEGATED_RE.search(entity)
    ):
        return None

    raw_content = item.get("content") if isinstance(item.get("content"), str) else item.get("summary")
    content = " ".join(str(raw_content).split()).strip()[:180] if isinstance(raw_content, str) else ""
    if content and not is_clean_memory_candidate(content):
        return None

    tags = _clean_short_str_list(item.get("tags"), max_len=20, cap=8)
    clues = _clean_short_str_list(item.get("clues"), max_len=32, cap=6)
    if entity and entity not in tags and len(tags) < 8:
        tags.insert(0, entity)

    # 联合文本再过一次污染与玩笑拦截，阻断拼凑式垃圾写入
    probe = " ".join(part for part in (entity, *tags, *clues) if part).strip()
    if probe and (
        _POLLUTION_RE.search(probe)
        or _JOKE_HYPOTHETICAL_COUNTERFACTUAL_RE.search(probe)
        or _RHETORICAL_OR_NEGATED_RE.search(probe)
        or _REPORTED_RE.search(probe)
        or _THIRD_PERSON_LEAD_RE.search(probe)
    ):
        return None

    if not entity and not tags and not content:
        return None
    out: dict[str, Any] = {"kind": kind, "entity": entity, "tags": tags, "clues": clues}
    if content:
        out["content"] = content
    return out


def parse_miku_memory_tag(text: str) -> tuple[str, list[dict[str, Any]]]:
    """安全解析并剥离回复中的隐藏 <miku_memory>...</miku_memory> 标签（单对象或列表，绝不抛异常）。"""
    if not isinstance(text, str) or not text:
        return "", []
    parsed_items: list[dict[str, Any]] = []
    if "<miku_memory" in text.lower():
        for match in _MIKU_MEMORY_BLOCK_RE.finditer(text):
            raw_json = (match.group(1) or "").strip()
            if not raw_json:
                continue
            try:
                obj = json.loads(raw_json)
            except (ValueError, TypeError):
                continue
            candidates = obj if isinstance(obj, list) else ([obj] if isinstance(obj, dict) else [])
            for cand in candidates:
                valid = _validate_miku_memory_item(cand)
                if valid is not None:
                    parsed_items.append(valid)
                    if len(parsed_items) >= 4:
                        break
            if len(parsed_items) >= 4:
                break

    cleaned = _MIKU_MEMORY_LINE_RE.sub("", text)
    cleaned = _MIKU_MEMORY_ANY_RE.sub("", cleaned)
    return cleaned.strip(), parsed_items


def merge_structured_clues(base: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """合并离线提取线索与可选在线 <miku_memory> 结构化线索，实体优先采用非空精确项。"""
    entity = str(base.get("entity") or "").strip()[:24]
    tags = [str(t).strip() for t in (base.get("tags") or ()) if str(t).strip()]
    clues = [str(c).strip() for c in (base.get("clues") or ()) if str(c).strip()]
    if isinstance(extra, dict):
        ext_entity = str(extra.get("entity") or "").strip()[:24]
        if ext_entity:
            entity = ext_entity
        for t in extra.get("tags") or ():
            s = str(t).strip()[:20]
            if s and s not in tags and len(tags) < 16:
                tags.append(s)
        for c in extra.get("clues") or ():
            s = str(c).strip()[:32]
            if s and s not in clues and len(clues) < 12:
                clues.append(s)
    if entity and entity not in tags and len(tags) < 16:
        tags.insert(0, entity)
    return {"entity": entity, "tags": tags, "clues": clues}


def plan_turn_memory_writes(
    notes: list[tuple[str, str]],
    raw_text: Any,
    llm_memories: Any = None,
) -> list[tuple[str, str, dict[str, Any] | None]]:
    """将离线正则提取条目与可选在线 <miku_memory> 结构化条目对齐合并，返回待写入列表。"""
    valid_llm = [
        m for m in (llm_memories or ())
        if isinstance(m, dict) and str(m.get("kind") or "").strip().lower() in VALID_MEMORY_KINDS
    ]
    used_llm: set[int] = set()
    planned: list[tuple[str, str, dict[str, Any] | None]] = []
    for kind, part in notes:
        matched_extra: dict[str, Any] | None = None
        for i, item in enumerate(valid_llm):
            if i in used_llm:
                continue
            ent = str(item.get("entity") or "").strip()
            item_tags = item.get("tags") or ()
            if (
                (ent and ent in part)
                or any(str(t) and str(t) in part for t in item_tags)
                or (len(notes) == 1 and str(item.get("kind") or "").strip().lower() == kind)
            ):
                matched_extra = item
                used_llm.add(i)
                break
        planned.append((kind, part, matched_extra))

    clean_raw = " ".join(str(raw_text or "").split()).strip()[:240]
    for i, item in enumerate(valid_llm):
        if i in used_llm:
            continue
        body = str(item.get("content") or "").strip() or (clean_raw if is_clean_memory_candidate(clean_raw) else "")
        if body and 2 <= len(body) <= 450 and is_clean_memory_candidate(body):
            planned.append((str(item["kind"]).strip().lower(), body, item))
    return planned


def query_recent_memory_topics(
    db: sqlite3.Connection,
    space: str,
    owner: str,
    limit: int = 8,
) -> list[str]:
    """从 memory_tags（退化时从近期活跃卡片概念簇）读取去重高频短标签，严禁返回隐私原文。"""
    cap = max(0, int(limit))
    if cap <= 0:
        return []
    topics: list[str] = []
    try:
        rows = db.execute(
            "SELECT t.tag, COUNT(*) AS freq, MAX(m.updated) AS latest "
            "FROM memory_tags t "
            "JOIN memory_cards m ON m.id = t.card_id "
            "LEFT JOIN journal_memory_meta meta ON meta.card_id = m.id "
            "WHERE m.space=? AND m.owner=? AND m.status='active' "
            "AND COALESCE(meta.archived, 0) = 0 AND t.kind IN ('topic', 'entity') "
            "GROUP BY t.tag ORDER BY freq DESC, latest DESC, t.tag ASC LIMIT ?",
            (space, owner, cap * 3),
        ).fetchall()
        for r in rows:
            tag = str(r[0] or "").strip()
            if 2 <= len(tag) <= 10 and " " not in tag and not _is_polluted(tag) and tag not in topics:
                topics.append(tag)
                if len(topics) >= cap:
                    return topics
    except sqlite3.OperationalError:
        pass
    if topics:
        return topics
    cards = db.execute(
        "SELECT m.content, m.kind FROM memory_cards m "
        "LEFT JOIN journal_memory_meta meta ON meta.card_id = m.id "
        "WHERE m.space=? AND m.owner=? AND m.status='active' "
        "AND COALESCE(meta.archived, 0) = 0 ORDER BY m.updated DESC LIMIT 24",
        (space, owner),
    ).fetchall()
    counts: dict[str, int] = {}
    for c_row in cards:
        clues = extract_structured_clues(str(c_row[0] or ""), kind=str(c_row[1] or ""))
        for t in clues.get("tags") or ():
            if 2 <= len(t) <= 10 and " " not in t and not _is_polluted(t):
                counts[t] = counts.get(t, 0) + 1
    return [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:cap]]


def query_monthly_companion_imprint(db: sqlite3.Connection, year: int, month: int) -> dict[str, Any]:
    """统计指定自然月的温和月度印记（相伴天数、专注时长、最常伴读时段、当月最常听曲目，零 KPI 焦虑）。"""
    yr, mo = int(year), max(1, min(12, int(month)))
    last_day = calendar.monthrange(yr, mo)[1]
    start_iso, end_iso = f"{yr:04d}-{mo:02d}-01", f"{yr:04d}-{mo:02d}-{last_day:02d}"
    day_row = db.execute(
        "SELECT COUNT(*) FROM journal_days WHERE day BETWEEN ? AND ?", (start_iso, end_iso)
    ).fetchone()
    day_cnt = int(day_row[0] or 0) if day_row else 0
    f_rows = db.execute(
        "SELECT minutes, completed_at FROM journal_focus WHERE day BETWEEN ? AND ?",
        (start_iso, end_iso),
    ).fetchall()
    hours: list[int] = []
    focus_mins = 0
    for mins, comp_at in f_rows:
        focus_mins += max(0, int(mins or 0))
        raw_at = str(comp_at or "").strip()
        if len(raw_at) >= 13 and raw_at[11:13].isdigit():
            hours.append(int(raw_at[11:13]))
    song_row = db.execute(
        "SELECT title FROM journal_songs_daily WHERE day BETWEEN ? AND ? AND seconds > 0 "
        "GROUP BY title ORDER BY SUM(seconds) DESC, title ASC LIMIT 1",
        (start_iso, end_iso),
    ).fetchone()
    top_song = str(song_row[0]).strip() if song_row and song_row[0] else ""
    if not top_song and (day_cnt > 0 or focus_mins > 0):
        has_daily = db.execute("SELECT 1 FROM journal_songs_daily LIMIT 1").fetchone()
        if has_daily is None:
            fb = db.execute(
                "SELECT title FROM journal_songs WHERE seconds > 0 ORDER BY seconds DESC, title ASC LIMIT 1"
            ).fetchone()
            top_song = str(fb[0]).strip() if fb and fb[0] else ""
    return {
        "month_key": f"{yr:04d}-{mo:02d}",
        "year": yr,
        "month": mo,
        "companion_days": day_cnt,
        "focus_sessions": len(f_rows),
        "focus_minutes": focus_mins,
        "favorite_focus_period": classify_focus_period(hours),
        "top_song": top_song,
    }


def classify_focus_period(hours: list[int] | tuple[int, ...]) -> str:
    """依据专注完成小时列表统计最常伴读时段标签，无有效时间戳返回空串。"""
    counts: dict[str, int] = {}
    for raw_h in hours or ():
        try:
            h = int(raw_h) % 24
        except (TypeError, ValueError):
            continue
        if 5 <= h < 11:
            label = "清晨/上午"
        elif 11 <= h < 14:
            label = "午间"
        elif 14 <= h < 18:
            label = "午后"
        elif 18 <= h < 23:
            label = "傍晚/夜读"
        else:
            label = "深夜伴读"
        counts[label] = counts.get(label, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _is_quoted_fragment(segment: str) -> bool:
    """识别整句被引号包裹（不论长短）或由歌词/台词/引用主导的短片段，放行《书名/歌名》。"""
    stripped = segment.strip()
    if not stripped:
        return False
    core = stripped.rstrip("。！？!?～~")
    for left, right in _QUOTE_PAIRS:
        if len(core) >= 2 and core.startswith(left) and core.endswith(right):
            return True
    if _MEDIA_QUOTE_SOURCE_RE.search(stripped):
        return True
    # 若句中存在引号片段且触发词（喜欢/讨厌/打算/约好等）只落在引号内部，说明是引语/歌词而非本人陈述。
    quoted_spans = list(_INNER_QUOTED_RE.finditer(stripped))
    if quoted_spans:
        outside = _INNER_QUOTED_RE.sub("", stripped).strip(" ，,。！？!?：:；;~～")
        if len(outside) <= 4:
            return True
        if not (_PREF.search(outside) or _PLAN.search(outside) or _NEWS.search(outside)):
            return True
    return False


def _is_polluted(segment: str) -> bool:
    if not segment:
        return True
    if _POLLUTION_RE.search(segment):
        return True
    if _is_quoted_fragment(segment):
        return True
    return False


def _sanitize_text(text: str) -> str:
    cleaned = _FENCED_CODE_RE.sub("\n", text[:6000])
    cleaned = _TRACEBACK_BLOCK_RE.sub("\n", cleaned)
    cleaned = _BLOCKQUOTE_LINE_RE.sub("", cleaned)
    return cleaned


def _extract_safe_fact_before_support_question(part: str) -> str:
    """仅当后半句是向 Miku 求鼓励/打气且前半句为干净第一人称事实时返回前半句，否则整句拦截。"""
    clauses = [c.strip() for c in re.split(r"[，,；;]", part) if c.strip()]
    if len(clauses) < 2:
        return ""
    q_idx = next((i for i, c in enumerate(clauses) if _QUESTION.search(c)), -1)
    if q_idx <= 0:
        return ""
    tail_clauses = clauses[q_idx:]
    if len(tail_clauses) != 1 or not _SUPPORT_ASK_CLAUSE_RE.search(tail_clauses[0]):
        return ""
    head = "，".join(clauses[:q_idx]).strip()
    if not head or _QUESTION.search(head):
        return ""
    return head


def extract_notes(text):
    """高精度提取用户本人真实喜好、约定、近况与显式手记，彻底拦截玩笑/假设/反讽/转述/第三人称/短引号歌词。"""
    if not isinstance(text, str):
        return
    cleaned = _sanitize_text(text)
    for part in re.findall(r"[^。！？!?\n]+[。！？!?]?", cleaned):
        part = part.strip()
        if not part or _is_polluted(part):
            continue
        if re.search(r"别记(?:下来|住|录)|不要记(?:下来|住|录)|别写进手账", part):
            continue
        explicit = _REMEMBER.match(part)
        if explicit:
            body = explicit[1].strip()
            if (
                not 2 <= len(body) <= 450
                or _is_polluted(body)
                or _REPORTED_RE.search(body)
                or _JOKE_HYPOTHETICAL_COUNTERFACTUAL_RE.search(part)
                or _RHETORICAL_OR_NEGATED_RE.search(part)
                or _QUESTION.search(part)
            ):
                continue
            part = body
        else:
            # 先对完整原句做全句否决扫描（绝不在扫描前截断，避免丢掉后半句“开玩笑的你信吗？”）
            if (
                _JOKE_HYPOTHETICAL_COUNTERFACTUAL_RE.search(part)
                or _RHETORICAL_OR_NEGATED_RE.search(part)
                or _REPORTED_RE.search(part)
                or _THIRD_PERSON_LEAD_RE.search(part)
            ):
                continue
            if _QUESTION.search(part):
                part = _extract_safe_fact_before_support_question(part)
                if not part:
                    continue
            if not 2 <= len(part) <= 450 or _is_polluted(part) or _THIRD_PERSON_LEAD_RE.search(part):
                continue

        kind = (
            "preference" if _PREF.search(part)
            else "promise" if _PLAN.search(part)
            else "news" if _NEWS.search(part)
            else "note" if explicit
            else ""
        )
        if kind:
            yield kind, part


__all__ = (
    "LABELS",
    "VALID_MEMORY_KINDS",
    "FOLLOWUP_PROMPT_TEMPLATES",
    "FOLLOWUP_PROMPT_TEMPLATES_DAY1",
    "FOLLOWUP_PROMPT_TEMPLATES_LATER",
    "_PREF",
    "_PLAN",
    "_NEWS",
    "_REMEMBER",
    "_QUESTION",
    "_FENCED_CODE_RE",
    "_TRACEBACK_BLOCK_RE",
    "_BLOCKQUOTE_LINE_RE",
    "_POLLUTION_RE",
    "_REPORTED_RE",
    "_PAST_DONE_RE",
    "_UPCOMING_EVENT_RE",
    "_SHORT_DAY_STATUS_RE",
    "_SHORT_WEEK_STATUS_RE",
    "_FOLLOWUP_PREFIX_RE",
    "_JOKE_HYPOTHETICAL_COUNTERFACTUAL_RE",
    "_RHETORICAL_OR_NEGATED_RE",
    "_THIRD_PERSON_LEAD_RE",
    "_extract_due_day",
    "infer_memory_expiry",
    "extract_followup_topic",
    "_build_followup_prompt",
    "is_clean_memory_candidate",
    "extract_structured_clues",
    "parse_miku_memory_tag",
    "merge_structured_clues",
    "plan_turn_memory_writes",
    "query_recent_memory_topics",
    "query_monthly_companion_imprint",
    "classify_focus_period",
    "_is_polluted",
    "_sanitize_text",
    "extract_notes",
)
