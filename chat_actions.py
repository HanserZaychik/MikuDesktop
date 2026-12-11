"""聊天内“轻指令卡片”协议层（零 GUI 依赖，供 bridge worker 与主界面共用）。"""
from datetime import datetime
import json
import re


ACTION_PROMPT = (
    "当用户在对话中明确提出以下桌面请求之一时，可在正文之后、动作与表情标记之前，单独附一行 JSON 指令标记。"
    "普通闲聊绝对不要附带此标记。仅支持以下八种白名单格式：\n"
    '1) 添加日程（需用户点击卡片确认）：<miku_action>{"type":"agenda_add","when":"YYYY-MM-DD HH:MM","text":"提醒内容"}</miku_action>\n'
    '2) 开启专注（需用户点击卡片确认）：<miku_action>{"type":"focus_start","minutes":25,"label":"任务名(可选)"}</miku_action>\n'
    '3) 切换唱歌模式（用户明确表达现在想听歌、让 Miku 唱歌/放歌或切到唱歌模式时附带，系统会自动切入唱歌模式；若用户只是聊以前听过的歌、不想听歌或当前已在唱歌模式，请勿附带）：'
    '<miku_action>{"type":"sing_mode"}</miku_action>\n'
    '4) 切换装扮（skin 仅限 auto/kimono/winter_hanfu/pajama）：<miku_action>{"type":"change_skin","skin":"pajama"}</miku_action>\n'
    '5) 白噪音切换（mode 仅限 off/rain/wind/study/fireplace/night/auto_weather/random/mixer）：<miku_action>{"type":"play_ambient","mode":"rain"}</miku_action>\n'
    '6) 抽取每日花笺（用户明确想抽签/抽今日花笺时附带）：<miku_action>{"type":"draw_lot"}</miku_action>\n'
    '7) 写入记忆手账（用户明确要求记住某件事或写进手账时附带，text 限 200 字内）：'
    '<miku_action>{"type":"journal_add","text":"要记住的内容"}</miku_action>\n'
    '8) 添加今日专注待办（用户明确想往今日专注待办/小目标列表加一项任务时附带，text 限 48 字内）：'
    '<miku_action>{"type":"todo_add","text":"待办任务内容"}</miku_action>\n'
    "时间请根据系统提供的当前本地时间推算成精确的本地 YYYY-MM-DD HH:MM；拿不准具体时间时请先追问，不要胡猜。"
)

VALID_SKIN_MODES = frozenset({"auto", "kimono", "winter_hanfu", "pajama"})
VALID_AMBIENT_MODES = frozenset({
    "off",
    "rain",
    "wind",
    "study",
    "fireplace",
    "night",
    "auto_weather",
    "random",
    "mixer",
})
JOURNAL_TEXT_LIMIT = 200
TODO_TEXT_LIMIT = 48

_SKIN_DISPLAY_NAMES = {
    "auto": "按时段自动换装",
    "kimono": "花间汉服",
    "winter_hanfu": "明制冬装",
    "pajama": "居家睡衣",
}
_AMBIENT_DISPLAY_NAMES = {
    "off": "关闭白噪音",
    "rain": "雨声白噪音",
    "wind": "微风白噪音",
    "study": "书房白噪音",
    "fireplace": "暖炉白噪音",
    "night": "夏夜虫鸣白噪音",
    "auto_weather": "跟随天气白噪音",
    "random": "随机氛围白噪音",
    "mixer": "多轨调音台白噪音",
}

ACTION_MARKER = re.compile(r"<miku_action>\s*(\{.*?\})\s*</miku_action>", re.I | re.S)
ANY_ACTION_MARKUP = re.compile(
    r"<miku_action\b[^>]*>.*?(?:</miku_action\s*>|$)|</?miku_action\b[^>]*(?:>|$)",
    re.I | re.S,
)

# 明确否定、停止或退出听歌/唱歌的语境，命中的句子绝不触发唱歌模式。
_SING_NEGATION = re.compile(
    r"不想听|不要听|别听|不听歌|不听你唱|不想让你唱|不想听你唱|先不听|暂不听"
    r"|别唱|不要唱|不用唱|先别唱|先不唱|不唱歌|不用放歌|别放歌|不要放歌"
    r"|停止唱歌|退出唱歌|关闭唱歌|关掉音乐|暂停唱歌|切回日常|不用点歌"
)
# 仅回忆或询问过去听过/唱过的歌，且无当下点歌诉求时排除。
_SING_PAST_OR_QUESTION = re.compile(
    r"(?:昨天|前天|上次|之前|以前|刚才|刚刚|曾经|小时候).{0,10}(?:听过?|唱过?)"
    r"|(?:你|平时|平常|一般).{0,4}(?:喜欢|爱|会|常)听歌"
    r"|你会唱歌吗|你喜欢唱歌吗"
    r"|听你唱(?:过|的).{0,8}(?:叫什么|是什么|哪首)"
)
_SING_POSITIVE = (
    # 显式模式切换指令
    re.compile(r"(?:切换|切到|切去|进入|开启|打开|转到).{0,5}唱歌(?:模式)?|^唱歌模式$"),
    # 明确表达现在想听歌 / 想听 Miku 唱
    re.compile(r"(?:我想|想要|好想|有点想|真想|想).{0,3}听.{0,4}(?:你)?(?:唱歌|歌)"),
    re.compile(r"一起听.{0,2}歌|陪我听.{0,2}歌|听(?:会儿|一会|一下|点)?歌(?:吧|呀|呗|啦)"),
    re.compile(r"(?:想|要|来|给我|帮我)?听你唱(?:一?首|几首|个|点|歌)?"),
    # 明确请 Miku 唱歌 / 放歌 / 点歌
    re.compile(r"(?:给|帮|替|为|陪|跟)我.{0,3}(?:唱|放|播|点).{0,4}(?:歌|曲)"),
    re.compile(r"(?:给|帮|替|为|陪|跟)我唱(?:一首|首|一曲|曲|两首|几首|个|一下|听|吧|呀|呗)"),
    re.compile(r"(?:你|miku|初音).{0,4}(?:唱|放).{0,3}(?:一首|首|点|几首|个)?歌"),
    re.compile(r"唱歌给我听|放首歌给我听"),
    re.compile(r"(?:^|[，,。！!？?、\s])(?:请|快|再|先|去)?(?:唱|放|来|点)(?:一?首|几首|点|些|个)歌"),
    re.compile(r"(?:^|[，,。！!？?、\s])(?:唱|来)(?:一首|一曲)(?:吧|呀|呗|嘛|听听|好不好|好吗|可以吗|行吗)?(?:$|[，,。！!？?~\s♪～])"),
    re.compile(r"(?:^|[，,。！!？?、\s])(?:我想听歌|想听歌|听歌吧|唱歌吧|去唱歌|开唱歌模式)(?:$|[，,。！!？?~\s♪～呀啊啦嘛呗呢哦好不好好吗可以吗行吗])"),
)


_SING_QUOTED_QUERY_RE = re.compile(
    r"(?:唱|放|播|来一?首|点一?首|听你唱).{0,8}[《「]([^《》「」]{1,60})[》」]"
    r"|[《「]([^《》「」]{1,60})[》」].{0,6}(?:唱给我听|唱一?下|唱一?首|唱吧|放给我听)"
)
_SING_UNQUOTED_QUERY_PATTERNS = (
    re.compile(r"(?:给|帮|替|为|陪|跟)我.{0,2}(?:唱|放|播)(?:一首|那首|这首|一下|一曲|首)?\s*([^\s，,。！!？?；;~～♪]{1,40})"),
    re.compile(r"(?:想|要|请|快|再|先|去)?(?:听你唱|唱那首|唱这首|唱一下|唱一首|唱首|来一首|来首|点一首|点首)\s*([^\s，,。！!？?；;~～♪]{1,40})"),
    re.compile(r"^(?:miku[，,\s]*|初音[，,\s]*)?(?:请|快|再|先)?唱(?:一下|一首|那首|这首|首)?\s*([^\s，,。！!？?；;~～♪]{1,40})", re.I),
)
_SING_QUERY_TAIL_RE = re.compile(
    r"(?:给我听|听听|听一下|听一会|好不好|好吗|可以吗|行吗|吧|呀|呗|啦|嘛|哦|呢|啊|哈|咯|♪|～|~)+$"
)
_GENERIC_SING_QUERIES = frozenset({
    "歌",
    "首歌",
    "一首歌",
    "一首",
    "一曲",
    "曲",
    "曲子",
    "歌曲",
    "音乐",
    "几首",
    "几首歌",
    "两首",
    "两首歌",
    "个歌",
    "个",
    "点歌",
    "点",
    "些歌",
    "唱歌",
    "唱歌模式",
    "模式",
    "那首歌",
    "这首歌",
    "那首",
    "这首",
    "什么歌",
    "什么",
    "一下",
    "一会",
    "一会儿",
    "好听",
    "真好听",
})


def _clean_song_query(raw: str) -> str:
    candidate = str(raw or "").strip()
    candidate = candidate.strip("《》「」『』\"'“”‘’()（） ")
    while True:
        trimmed = _SING_QUERY_TAIL_RE.sub("", candidate).strip()
        trimmed = trimmed.strip("《》「」『』\"'“”‘’()（） ")
        if trimmed == candidate:
            break
        candidate = trimmed
    if not candidate or len(candidate) > 60:
        return ""
    if candidate[0] in ("的", "得", "了", "过", "完", "着"):
        return ""
    low = candidate.casefold()
    if low in _GENERIC_SING_QUERIES or low.endswith("唱歌模式"):
        return ""
    return candidate


def extract_sing_song_query(text) -> str:
    """保守提取聊天点唱中的具体歌名（如「唱那首《星辰》」「唱一下起风了」「帮我唱千本樱」），排除否定与泛指。"""
    if not isinstance(text, str):
        return ""
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > 300:
        return ""
    low_cleaned = cleaned.lower()
    if _SING_NEGATION.search(low_cleaned):
        return ""
    clauses = re.split(r"[，,。！!？?；;]", cleaned) if _SING_PAST_OR_QUESTION.search(low_cleaned) else [cleaned]
    for clause in clauses:
        part = clause.strip()
        if not part:
            continue
        low_part = part.lower()
        if _SING_NEGATION.search(low_part) or _SING_PAST_OR_QUESTION.search(low_part):
            continue
        m_quoted = _SING_QUOTED_QUERY_RE.search(part)
        if m_quoted:
            hit = _clean_song_query(m_quoted.group(1) or m_quoted.group(2) or "")
            if hit:
                return hit
        for pat in _SING_UNQUOTED_QUERY_PATTERNS:
            m_unq = pat.search(part)
            if m_unq:
                hit = _clean_song_query(m_unq.group(1) or "")
                if hit:
                    return hit
    return ""


def detect_sing_intent(text):
    """保守识别用户在聊天中表达的当下“想听歌 / 让 Miku 唱歌”请求，作为模型标签的兜底。"""
    if not isinstance(text, str):
        return False
    cleaned = " ".join(text.strip().lower().split())
    if not cleaned or len(cleaned) > 300:
        return False
    if _SING_NEGATION.search(cleaned):
        return False
    if extract_sing_song_query(text):
        return True
    if _SING_PAST_OR_QUESTION.search(cleaned):
        # 若前半句提到过去、但后半句明确提出新的当下点歌（如“昨天听了那首歌，现在想听你唱一首”），仍以当下请求为准。
        clauses = re.split(r"[，,。！!？?；;]", cleaned)
        return any(
            not _SING_PAST_OR_QUESTION.search(clause)
            and any(pat.search(clause) for pat in _SING_POSITIVE)
            for clause in clauses
            if clause.strip()
        )
    return any(pat.search(cleaned) for pat in _SING_POSITIVE)


_FOCUS_NEGATION = re.compile(
    r"不想专注|不要专注|别专注|停止专注|退出专注|取消专注|结束专注"
    r"|关掉番茄钟|关闭番茄钟|停止番茄钟|取消番茄钟"
    r"|刚完成.{0,8}专注|刚才.{0,6}专注|完成了.{0,8}专注|专注(?:好难|不了)"
)
_FOCUS_POSITIVE = (
    re.compile(r"(?:开启|开始|启动|打开|来个|来一?轮|开个|开一?个|设置|设个|帮我开|陪我).{0,10}(?:专注|番茄钟)"),
    re.compile(r"(?:专注|番茄钟).{0,6}(?:\d+|半|一|两|二|三|四|五|六|七|八|九|十)+.{0,4}(?:分钟|小时|刻钟)"),
    re.compile(r"^(?:专注模式|开启专注|开始专注|番茄钟|来个番茄钟|进入专注)(?:吧|呀|啦|哦|！|!)?$"),
)
_SKIN_NEGATION = re.compile(r"不想换|不要换|别换|不用换|先不换|不穿|别穿|不要穿")
_SKIN_AUTO_RE = re.compile(r"(?:恢复|切回|切换|开启|打开|改成|按).{0,4}(?:自动换装|按时段(?:自动)?换装)")
_SKIN_PAJAMA_RE = re.compile(
    r"(?:换回|换上|换成|换件|换套|换一下|换|切到|切换(?:到|成|为)?|穿上|穿回|改穿).{0,5}(?:居家)?睡衣"
    r"|^睡衣(?:模式|装扮)$"
)
_SKIN_WINTER_RE = re.compile(
    r"(?:换回|换上|换成|换件|换套|换一下|换|切到|切换(?:到|成|为)?|穿上|穿回|改穿).{0,5}(?:明制)?冬装(?:汉服)?"
    r"|^明制冬装$|^冬装(?:模式|装扮|汉服)$"
)
_SKIN_KIMONO_RE = re.compile(
    r"(?:换回|换上|换成|换件|换套|换一下|换|切到|切换(?:到|成|为)?|穿上|穿回|改穿).{0,5}(?:花间)?(?:汉服|和服)"
    r"|^汉服(?:模式|装扮)$"
)
_AMBIENT_OFF_RE = re.compile(
    r"(?:关闭|关掉|停掉|停止|关了|取消|不要|别放|别播).{0,6}(?:白噪音|环境音|雨声|下雨声|微风声?|风声|书房声?|暖炉声?|壁炉声?|篝火声?|柴火声?|夏夜声?|虫鸣声?|蝉鸣声?|蛐蛐声?|助眠音)"
)
_AMBIENT_AUTO_RE = re.compile(
    r"(?:白噪音|环境音).{0,6}(?:跟随天气|随天气|按天气|自动天气)"
    r"|(?:跟随天气|按天气|自动天气).{0,6}(?:放|开|播|切)?.{0,4}(?:白噪音|环境音)"
)
_AMBIENT_RANDOM_RE = re.compile(
    r"(?:随机|随便).{0,4}(?:放点?|开点?|开个|来点?|播(?:放)?|切(?:换|到)?)?.{0,3}(?:白噪音|环境音|氛围音?)"
    r"|(?:白噪音|环境音).{0,4}(?:随机|随便)"
)
_AMBIENT_MIXER_RE = re.compile(
    r"(?:多轨|调音台|混音).{0,4}(?:白噪音|环境音|氛围音?)"
    r"|(?:白噪音|环境音|氛围音?).{0,4}(?:多轨|调音台|混音)"
    r"|(?:打开|开启|切到|切换(?:到|成|为)?).{0,4}多轨(?:调音台|混音)"
)
_AMBIENT_TRIGGER_RE = re.compile(
    r"放点|放一?段|播(?:放)?|打开|开启|开点|开个|来点|来一?段|听点|听听|听一下|切到|切换|白噪音|环境音|助眠"
)
_AMBIENT_FIREPLACE_RE = re.compile(r"暖炉|壁炉|篝火|柴火")
_AMBIENT_NIGHT_RE = re.compile(r"夏夜|虫鸣|蝉鸣|蛐蛐")
_AMBIENT_RAIN_RE = re.compile(r"下雨声|雨声|落雨声|雨滴声|听雨")
_AMBIENT_WIND_RE = re.compile(r"微风声?|清风声?|风声")
_AMBIENT_STUDY_RE = re.compile(r"书房(?:白噪音|环境音|声)?|翻书声|写字声|白噪音|环境音")

_DRAW_LOT_NEGATION = re.compile(
    r"不想抽|不要抽|别抽|不用抽|抽过(?:一?[张支个次]?(?:花笺|签文|签))?了?|已经抽|刚才抽|今天抽到|抽到的|花笺写得"
)
_DRAW_LOT_POSITIVE = (
    re.compile(r"(?:抽|来|求|开|翻|看看).{0,6}(?:今日|每日|一张|张|个|支|一)?(?:花笺|签文|运势签|签)"),
    re.compile(r"^(?:抽签|抽花笺|每日花笺|今日花笺|来一签|抽一签)(?:吧|呀|啦|哦|呗|！|!)?$"),
)

_JOURNAL_NEGATION = re.compile(
    r"别记(?:下来|住|录)|不要记(?:下来|住|录)|别写进手账|不要写进手账|记不记得|还记得|记得我.{0,12}(?:吗|什么)"
)
_JOURNAL_PREFIX_RE = re.compile(
    r"^(?:miku[，,\s]*)?(?:请|帮我|麻烦|要|你要|一定要|你)?(?:记住|记一下|记下来|写进手账|记进手账|写入手账|加进手账|记到手账(?:里|中)?)[，,:： ]*(.{2,})$",
    re.I,
)
_JOURNAL_BA_RE = re.compile(
    r"^(?:miku[，,\s]*)?(?:请|帮我|麻烦)?把(.{2,}?)(?:写进手账|记进手账|写入手账|记到手账(?:里|中)?|记下来|记住)(?:吧|呀|哦|啦|！|!|。)?$",
    re.I,
)
_JOURNAL_QUESTION_RE = re.compile(r"[？?]$|(?:吗|么)[？?]?$")

_TODO_NEGATION = re.compile(
    r"别加(?:待办|小目标)|不要加(?:待办|小目标)|不用加(?:待办|小目标)|取消(?:待办|小目标)|删(?:除|掉)(?:待办|小目标)|有什么(?:待办|小目标)|几项(?:待办|小目标)"
)
_TODO_BA_RE = re.compile(
    r"^(?:miku[，,\s]*)?(?:请|帮我|麻烦)?把(.{2,}?)(?:加入|加到|加进|添加到|添加进|写进|写入|记进|放到|放进)(?:今天|今日)?(?:的)?(?:专注)?(?:待办|小目标|清单)(?:里|中)?(?:吧|呀|哦|啦|！|!|。)?$",
    re.I,
)
_TODO_PREFIX_RE = re.compile(
    r"^(?:miku[，,\s]*)?(?:请|帮我|麻烦)?(?:添加|新增|新建|加一?个?|记一?个?|加上|加入|写一?个?)(?:今天|今日)?(?:的)?(?:专注)?(?:待办|小目标)(?:任务|事项)?[，,:：\s]+(.{2,})$",
    re.I,
)
_TODO_HEAD_ADD_RE = re.compile(
    r"^(?:miku[，,\s]*)?(?:今天|今日)?(?:的)?(?:专注)?(?:待办|小目标)(?:加上|添加|新增|加一?个?)[，,:：\s]*(.{2,})$",
    re.I,
)

_CN_DIGIT_MAP = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _parse_cn_small_int(raw: str) -> int | None:
    s = (raw or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if "十" in s:
        left, right = s.split("十", 1)
        tens = 1 if not left else _CN_DIGIT_MAP.get(left)
        ones = 0 if not right else _CN_DIGIT_MAP.get(right)
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(s) == 1 and s in _CN_DIGIT_MAP:
        return _CN_DIGIT_MAP[s]
    return None


def _extract_focus_minutes(cleaned: str) -> int:
    m_hour_num = re.search(r"(\d+)\s*(?:个)?(?:小时|钟头)", cleaned)
    if m_hour_num:
        return max(1, min(240, int(m_hour_num.group(1)) * 60))
    if re.search(r"一(?:个)?半小时", cleaned):
        return 90
    if re.search(r"半(?:个)?小时", cleaned):
        return 30
    if re.search(r"(?:两|二)(?:个)?小时", cleaned):
        return 120
    if re.search(r"一(?:个)?小时", cleaned):
        return 60
    m_min_num = re.search(r"(\d+)\s*(?:分钟|分)", cleaned)
    if m_min_num:
        return max(1, min(240, int(m_min_num.group(1))))
    m_min_cn = re.search(r"([一二两三四五六七八九十]{1,3})\s*(?:分钟|分)", cleaned)
    if m_min_cn:
        val = _parse_cn_small_int(m_min_cn.group(1))
        if val:
            return max(1, min(240, val))
    return 25


def detect_focus_intent(text):
    """保守识别“开启专注 / 番茄钟”自然语言请求，返回校验后的 focus_start 提议或 None。"""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > 300:
        return None
    if _FOCUS_NEGATION.search(cleaned):
        return None
    if not any(pat.search(cleaned) for pat in _FOCUS_POSITIVE):
        return None
    minutes = _extract_focus_minutes(cleaned)
    label = ""
    m_colon = re.search(r"(?:专注|番茄钟)[：:]\s*([^\s，,。！!？?]{2,24})", cleaned)
    if m_colon:
        label = m_colon.group(1)
    else:
        m_task = re.search(
            r"(?:分钟|小时|番茄钟|专注)(?:的)?(?:来|去)?(写[^\s，,。！!？?]{1,14}|读[^\s，,。！!？?]{1,14}|看[^\s，,。！!？?]{1,14}|背[^\s，,。！!？?]{1,14}|学[^\s，,。！!？?]{1,14}|做[^\s，,。！!？?]{1,14}|复习[^\s，,。！!？?]{0,12}|改[^\s，,。！!？?]{1,14})",
            cleaned,
        )
        if m_task:
            label = m_task.group(1)
    label = re.sub(r"(?:吧|呀|啦|哦|呢|啊|一下|一会)+$", "", label).strip()
    return validate_action_proposal({"type": "focus_start", "minutes": minutes, "label": label})


def detect_skin_intent(text):
    """保守识别“换睡衣 / 换汉服 / 自动换装”请求，返回 change_skin 提议或 None。"""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > 300:
        return None
    if _SKIN_NEGATION.search(cleaned):
        return None
    if _SKIN_AUTO_RE.search(cleaned):
        return validate_action_proposal({"type": "change_skin", "skin": "auto"})
    if _SKIN_PAJAMA_RE.search(cleaned):
        return validate_action_proposal({"type": "change_skin", "skin": "pajama"})
    if _SKIN_WINTER_RE.search(cleaned):
        return validate_action_proposal({"type": "change_skin", "skin": "winter_hanfu"})
    if _SKIN_KIMONO_RE.search(cleaned):
        return validate_action_proposal({"type": "change_skin", "skin": "kimono"})
    return None


def detect_ambient_intent(text):
    """保守识别白噪音切换请求（雨声/微风/书房/暖炉/夏夜/跟随天气/随机/多轨/关闭），排除普通天气闲聊。"""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > 300:
        return None
    if _AMBIENT_OFF_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "off"})
    if _AMBIENT_AUTO_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "auto_weather"})
    if _AMBIENT_RANDOM_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "random"})
    if _AMBIENT_MIXER_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "mixer"})
    if not _AMBIENT_TRIGGER_RE.search(cleaned):
        return None
    if _AMBIENT_FIREPLACE_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "fireplace"})
    if _AMBIENT_NIGHT_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "night"})
    if _AMBIENT_RAIN_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "rain"})
    if _AMBIENT_WIND_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "wind"})
    if _AMBIENT_STUDY_RE.search(cleaned):
        return validate_action_proposal({"type": "play_ambient", "mode": "study"})
    return None


def detect_draw_lot_intent(text):
    """保守识别“抽花笺 / 抽签”请求，返回 draw_lot 提议或 None。"""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > 300:
        return None
    if _DRAW_LOT_NEGATION.search(cleaned):
        return None
    if any(pat.search(cleaned) for pat in _DRAW_LOT_POSITIVE):
        return validate_action_proposal({"type": "draw_lot"})
    return None


def detect_journal_intent(text):
    """保守识别“记住…… / 写进手账……”请求，返回清洗并限长的 journal_add 提议或 None。"""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > 400:
        return None
    if _JOURNAL_NEGATION.search(cleaned):
        return None
    body = ""
    m_ba = _JOURNAL_BA_RE.match(cleaned)
    if m_ba:
        body = m_ba.group(1).strip()
    else:
        m_pre = _JOURNAL_PREFIX_RE.match(cleaned)
        if m_pre:
            body = m_pre.group(1).strip()
    if not body or _JOURNAL_QUESTION_RE.search(body):
        return None
    body = body.strip("“”\"'「」『』 ")
    if len(body) < 2:
        return None
    return validate_action_proposal({"type": "journal_add", "text": body})


def detect_todo_intent(text):
    """保守识别“添加今日待办 / 加入专注小目标”自然语言请求，返回校验后的 todo_add 提议或 None。"""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > 300:
        return None
    if _TODO_NEGATION.search(cleaned):
        return None
    body = ""
    for pat in (_TODO_BA_RE, _TODO_PREFIX_RE, _TODO_HEAD_ADD_RE):
        m = pat.match(cleaned)
        if m:
            body = m.group(1).strip()
            break
    if not body or _JOURNAL_QUESTION_RE.search(body):
        return None
    body = body.strip("“”\"'「」『』 ，,。！？!?")
    body = re.sub(r"(?:吧|呀|啦|哦|呗)+$", "", body).strip()
    if len(body) < 2:
        return None
    return validate_action_proposal({"type": "todo_add", "text": body})


def detect_fallback_action(text, *, current_mode=None, include_journal=False):
    """统一的保守自然语言轻指令兜底识别，供离线轻陪伴与模型漏吐标签时复用。"""
    todo = detect_todo_intent(text)
    if todo is not None:
        return todo
    if include_journal:
        journal = detect_journal_intent(text)
        if journal is not None:
            return journal
    for detector in (
        detect_draw_lot_intent,
        detect_ambient_intent,
        detect_skin_intent,
        detect_focus_intent,
    ):
        proposal = detector(text)
        if proposal is not None:
            return proposal
    if current_mode != "sing" and detect_sing_intent(text):
        song_query = extract_sing_song_query(text)
        if song_query:
            return {"type": "sing_mode", "song_query": song_query}
        return {"type": "sing_mode"}
    return None


def _clean_text(value, limit):
    if not isinstance(value, str):
        return ""
    cleaned = "".join(c if c.isprintable() else " " for c in value)
    return " ".join(cleaned.split())[:limit]


def _parse_local_datetime(value):
    if not isinstance(value, str):
        return None
    text = value.strip().replace("/", "-").replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.replace(second=0, microsecond=0)
        except ValueError:
            continue
    return None


def validate_action_proposal(payload):
    """按严格白名单校验指令提议，返回规范化 dict 或 None。"""
    if not isinstance(payload, dict):
        return None
    kind = payload.get("type")
    if not kind and payload.get("action") == "todo_add":
        kind = "todo_add"
    if kind == "agenda_add":
        dt = _parse_local_datetime(payload.get("when"))
        text = _clean_text(payload.get("text"), 160)
        if dt is None or not text:
            return None
        return {
            "type": "agenda_add",
            "when": dt.strftime("%Y-%m-%d %H:%M"),
            "text": text,
        }
    if kind == "focus_start":
        minutes = payload.get("minutes")
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            return None
        if not 1 <= minutes <= 240:
            return None
        label = _clean_text(payload.get("label"), 40)
        return {
            "type": "focus_start",
            "minutes": minutes,
            "label": label,
        }
    if kind == "sing_mode":
        raw_query = _clean_text(payload.get("song_query"), 80).strip("《》「」『』 ")
        if raw_query:
            return {"type": "sing_mode", "song_query": raw_query}
        return {"type": "sing_mode"}
    if kind == "change_skin":
        raw_skin = payload.get("skin")
        if not isinstance(raw_skin, str):
            return None
        skin = raw_skin.strip().lower()
        if skin not in VALID_SKIN_MODES:
            return None
        return {"type": "change_skin", "skin": skin}
    if kind == "play_ambient":
        raw_mode = payload.get("mode")
        if not isinstance(raw_mode, str):
            return None
        mode = raw_mode.strip().lower()
        if mode not in VALID_AMBIENT_MODES:
            return None
        return {"type": "play_ambient", "mode": mode}
    if kind == "draw_lot":
        return {"type": "draw_lot"}
    if kind == "journal_add":
        text = _clean_text(payload.get("text"), JOURNAL_TEXT_LIMIT)
        if not text:
            return None
        return {"type": "journal_add", "text": text}
    if kind == "todo_add":
        text = _clean_text(payload.get("text"), TODO_TEXT_LIMIT)
        if not text:
            return None
        return {"type": "todo_add", "text": text}
    return None


def execute_todo_add(proposal, *, memory=None, todo_store=None, on_added=None, day=None) -> tuple[bool, str]:
    """校验并执行 `todo_add` 轻指令，写入今日专注待办并返回柔和确认回执。"""
    valid = validate_action_proposal(proposal)
    if valid is None or valid.get("type") != "todo_add":
        return False, "待办内容不能为空，请告诉我想加入哪件小目标呀。"
    text = valid["text"]
    target_day = day if day is not None else datetime.now().date()
    try:
        if callable(on_added):
            res = on_added(text)
            if res is False:
                return False, "暂时未能加入今日小目标，请稍后再试。"
        elif todo_store is not None and callable(getattr(todo_store, "add_item", None)):
            todo_store.add_item(target_day, text)
        elif memory is not None and callable(getattr(memory, "add_todo", None)):
            memory.add_todo(text, day=target_day)
        else:
            return False, "当前未配置待办存储，无法写入今日小目标。"
    except ValueError as exc:
        msg = str(exc).strip() or "今日待办已满或内容无效。"
        return False, msg
    except OSError:
        return False, "写入今日待办失败，请检查数据目录是否可写。"
    return True, f"已为你加入今日小目标：「{text}」♪"


def extract_action_proposal(raw):
    """从模型原始回复中剥离 <miku_action> 标记，并提取首个合法白名单提议。"""
    if not isinstance(raw, str):
        return "", None
    proposal = None
    matches = list(ACTION_MARKER.finditer(raw))
    if len(matches) == 1:
        try:
            parsed = json.loads(matches[0].group(1))
            proposal = validate_action_proposal(parsed)
        except (ValueError, TypeError):
            proposal = None
    cleaned = ANY_ACTION_MARKUP.sub("", raw)
    return cleaned, proposal


def describe_proposal(proposal):
    """生成给用户确认卡片展示的清晰中文摘要。"""
    if not isinstance(proposal, dict):
        return "", "", ""
    kind = proposal.get("type")
    if kind == "agenda_add":
        return (
            "轻指令提议 · 添加日程",
            f"时间：{proposal['when']}\n内容：{proposal['text']}",
            "确认添加",
        )
    if kind == "focus_start":
        label = proposal.get("label")
        detail = f"时长：{proposal['minutes']} 分钟" + (f" · 目标：{label}" if label else "")
        return (
            "轻指令提议 · 开启专注读书",
            detail,
            "开始专注",
        )
    if kind == "change_skin":
        skin = proposal.get("skin", "")
        skin_label = _SKIN_DISPLAY_NAMES.get(skin, skin)
        return (
            "轻指令提议 · 切换装扮",
            f"装扮：{skin_label}",
            "确认换装",
        )
    if kind == "play_ambient":
        mode = proposal.get("mode", "")
        mode_label = _AMBIENT_DISPLAY_NAMES.get(mode, mode)
        return (
            "轻指令提议 · 白噪音",
            f"模式：{mode_label}",
            "确认切换",
        )
    if kind == "draw_lot":
        return (
            "轻指令提议 · 每日花笺",
            "打开今日花笺，抽一张专属签文",
            "去抽签",
        )
    if kind == "journal_add":
        return (
            "轻指令提议 · 写入记忆手账",
            f"内容：{proposal.get('text', '')}",
            "记进手账",
        )
    if kind == "todo_add":
        return (
            "轻指令提议 · 添加今日小目标",
            f"待办：{proposal.get('text', '')}",
            "加入待办",
        )
    return "", "", ""
