"""纯标准库内置 SQLite + FTS5 长期记忆索引引擎（零外部仓库依赖）。

与 Miku_bot 的 MemoryIndex 保持 100% SQL 表结构、版本快照与接口语义兼容，
支持便携版无外仓独立运行，并在缺少 FTS5 扩展的退化 SQLite 环境中自动切换 LIKE 检索。
修改类方法不主动提交事务，事务边界由调用方统一管理。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import operator
import os
import re
import sqlite3
import threading
import time
import uuid

CHUNK_SIZE = 900
CHUNK_OVERLAP = 100
STOP = frozenset({
    "什么", "怎么", "这个", "那个", "可以", "一下", "一个", "就是", "觉得", "我们", "你们", "有没有",
})
_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")

EXACT_TOKEN_WEIGHT = 1.0
SYNONYM_TOKEN_WEIGHT = 0.55
TAG_ENTITY_WEIGHT = 0.48
TAG_TOPIC_WEIGHT = 0.28
TWO_HOP_ENTITY_SCORE = 0.42
TWO_HOP_TOPIC_SCORE = 0.30
ARCHIVED_SCORE_MULTIPLIER = 0.25

# 单字高价值实体白名单：避免中文 Bigram 切分将高价值单字实体（如猫、茶、雨、书等）全部丢弃
_SINGLE_CHAR_ENTITIES = frozenset(
    "猫狗茶雨雪葱书歌画琴花海山星月梦课考病药家鱼鸟兔酒风云春夏秋冬"
)

# 58 组高频日常中文主题/场景概念簇（兼顾离线同义查询扩展与结构化主题标签提取，精确词权重 1.0 > 同义词 0.55）
CONCEPT_CLUSTERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("学习科研", ("论文", "科研", "实验", "答辩", "开题", "投稿", "仿真", "期刊", "毕设", "课题", "审稿", "文献", "算法", "导师", "中期", "查重")),
    ("编程开发", ("代码", "编程", "开发", "调试", "debug", "bug", "报错", "重构", "编译", "接口", "程序", "脚本", "前端", "后端", "部署", "上线")),
    ("加班疲惫", ("加班", "熬夜", "太累", "疲惫", "赶工", "通宵", "困倦", "犯困", "好累", "累坏", "连轴转", "ddl", "赶稿", "爆肝")),
    ("茶饮咖啡", ("茶", "喝茶", "咖啡", "拿铁", "抹茶", "奶茶", "饮品", "乌龙", "茉莉", "美式", "汽水", "酸梅汤", "果汁", "手冲", "冷泡", "绿茶", "红茶", "花茶")),
    ("听歌音乐", ("歌", "听歌", "单曲", "歌单", "翻唱", "旋律", "音乐", "专辑", "歌曲", "演唱", "演唱会", "耳机", "循环", "术力口", "vocaloid", "初音", "miku", "live")),
    ("考试备考", ("考", "考试", "复习", "背书", "刷题", "成绩", "测验", "笔试", "考证", "考研", "备考", "自习", "四六级", "雅思", "托福", "期末", "期中")),
    ("运动健身", ("跑步", "健身", "散步", "减肥", "运动", "锻炼", "瑜伽", "游泳", "骑行", "夜跑", "健走", "拉伸", "羽毛球", "篮球", "爬山")),
    ("健康看病", ("病", "药", "感冒", "发烧", "咳嗽", "生病", "不舒服", "吃药", "头疼", "头痛", "发冷", "嗓子疼", "看病", "体检", "复查", "医院", "挂号", "牙疼", "胃疼")),
    ("三餐美食", ("做饭", "外卖", "米饭", "晚餐", "火锅", "美食", "午饭", "早餐", "夜宵", "烤肉", "拉面", "聚餐", "下厨", "烧烤", "炒菜", "面条", "饺子", "寿司")),
    ("甜品零食", ("蛋糕", "甜品", "甜点", "冰淇淋", "饼干", "巧克力", "布丁", "千层", "零食", "下午茶", "泡芙", "蛋挞", "舒芙蕾", "曲奇")),
    ("睡眠作息", ("梦", "睡觉", "失眠", "早睡", "晚安", "午睡", "补觉", "做梦", "起床", "赖床", "早起", "睡着", "困了")),
    ("天气气象", ("雨", "雪", "风", "云", "下雨", "晴天", "降温", "刮风", "下雪", "天气", "打伞", "台风", "多云", "升温", "寒潮", "雷雨", "梅雨")),
    ("旅行出行", ("海", "山", "旅游", "旅行", "出差", "出发", "机票", "高铁", "景点", "海边", "度假", "露营", "酒店", "攻略", "自驾", "车票")),
    ("求职职场", ("面试", "入职", "离职", "简历", "offer", "跳槽", "实习", "述职", "汇报", "开会", "组会", "秋招", "春招", "转正", "试用期", "晋升")),
    ("阅读写作", ("书", "看书", "读书", "阅读", "小说", "笔记", "摘抄", "书单", "绘本", "写作", "日记", "散文", "诗歌", "图书馆", "书店", "kindle")),
    ("影视动漫", ("电影", "追剧", "动漫", "番剧", "二次元", "漫画", "新番", "影院", "剧场版", "纪录片", "综艺", "日剧", "美剧")),
    ("电子游戏", ("游戏", "手柄", "联机", "通关", "副本", "开黑", "抽卡", "音游", "steam", "switch", "主机", "手游", "攻略")),
    ("养花绿植", ("花", "养花", "浇水", "绿植", "多肉", "花店", "向日葵", "樱花", "鲜花", "盆栽", "插花", "换盆", "发芽", "开花", "月季", "绣球")),
    ("养猫宠物", ("猫", "猫咪", "小猫", "猫猫", "喵星人", "猫粮", "猫砂", "猫条", "驱虫", "疫苗", "绝育", "兽医", "宠物", "宠物医院", "撸猫", "铲屎")),
    ("狗狗小宠", ("狗", "鱼", "鸟", "兔", "小狗", "狗狗", "汪星人", "遛狗", "狗粮", "兔子", "仓鼠", "鹦鹉", "金鱼", "养鱼", "宠物")),
    ("情绪心情", ("开心", "高兴", "难过", "焦虑", "郁闷", "压力", "崩溃", "委屈", "放松", "治愈", "心情", "感动", "紧张", "烦躁", "平静")),
    ("节日纪念", ("生日", "纪念日", "周年", "庆祝", "礼物", "聚会", "节日", "圣诞", "新年", "跨年", "春节", "中秋", "端午", "国庆", "元宵")),
    ("居家家务", ("家", "打扫", "收拾", "整理", "搬家", "租房", "房间", "洗衣", "断舍离", "大扫除", "装修", "家具", "房东", "合租")),
    ("购物消费", ("快递", "网购", "超市", "购物", "下单", "拆箱", "退货", "攒钱", "记账", "预算", "发工资", "报销", "折扣")),
    ("乐器编曲", ("琴", "吉他", "钢琴", "弹琴", "指弹", "练琴", "小提琴", "尤克里里", "古筝", "编曲", "作曲", "和弦", "乐理", "贝斯")),
    ("绘画手作", ("画", "画画", "插画", "手绘", "板绘", "水彩", "素描", "速写", "手账", "手工", "拼豆", "钩织", "粘土", "折纸", "涂鸦")),
    ("摄影剪辑", ("剪辑", "摄影", "拍照", "相机", "镜头", "修图", "调色", "vlog", "拍片", "胶片", "微单", "扫街", "构图")),
    ("专注计划", ("专注", "番茄钟", "待办", "计划", "清单", "效率", "摸鱼", "拖延", "打卡", "目标", "复盘", "日程", "提醒", "自律")),
    ("校园课堂", ("课", "上课", "下课", "早八", "作业", "教室", "食堂", "宿舍", "室友", "选课", "学分", "校园", "社团", "毕业")),
    ("外语学习", ("英语", "日语", "单词", "听力", "口语", "翻译", "语法", "背单词", "五十音", "jlpt", "n1", "n2", "外语")),
    ("数码硬件", ("电脑", "笔记本", "手机", "平板", "键盘", "鼠标", "显示器", "显卡", "内存", "硬盘", "装机", "路由器", "系统")),
    ("人工智能", ("模型", "训练", "数据集", "推理", "提示词", "微调", "深度学习", "神经网络", "机器学习", "大模型", "ai", "gpu")),
    ("信号雷达", ("雷达", "信号", "杂波", "滤波", "跟踪", "卡尔曼", "检测", "频谱", "天线", "阵列", "波形", "matlab", "目标跟踪")),
    ("酒水小酌", ("酒", "喝酒", "精酿", "啤酒", "红酒", "梅子酒", "鸡尾酒", "威士忌", "微醺", "小酌", "清酒", "果酒")),
    ("水果鲜食", ("水果", "草莓", "西瓜", "芒果", "橘子", "橙子", "苹果", "樱桃", "葡萄", "桃子", "蓝莓", "荔枝", "杨梅", "柚子", "榴莲")),
    ("烘焙料理", ("烘焙", "烤箱", "空气炸锅", "面包", "吐司", "司康", "炖汤", "煲汤", "焖饭", "食谱", "菜谱", "买菜")),
    ("口味忌口", ("葱", "香菜", "微辣", "清淡", "甜口", "咸口", "忌口", "素食", "乳糖", "过敏", "挑食", "重口")),
    ("自然风光", ("星", "月", "星星", "月亮", "晚霞", "日落", "日出", "星空", "公园", "湖边", "森林", "海浪", "赏月", "看海", "踏青")),
    ("四季节气", ("春", "夏", "秋", "冬", "春天", "夏天", "秋天", "冬天", "节气", "立春", "清明", "夏至", "立秋", "秋分", "冬至", "大雪", "换季")),
    ("穿搭造型", ("衣服", "穿搭", "外套", "卫衣", "裙子", "汉服", "睡衣", "围巾", "毛衣", "大衣", "鞋子", "理发", "剪头发", "染发")),
    ("护肤养生", ("护肤", "防晒", "面膜", "润唇", "泡脚", "艾灸", "按摩", "推拿", "肩颈", "护眼", "滴眼液", "维生素", "喝水", "保温杯")),
    ("空间氛围", ("咖啡馆", "书房", "阳台", "窗边", "台灯", "香薰", "蜡烛", "白噪音", "桌搭", "阳光", "绿意")),
    ("亲友社交", ("朋友", "聚会", "约饭", "聊天", "见面", "老同学", "闺蜜", "哥们", "家人", "回家", "团聚", "探亲", "过年")),
    ("情感陪伴", ("恋爱", "约会", "表白", "暗恋", "心动", "思念", "异地", "结婚", "婚礼", "纪念", "陪伴")),
    ("交通通勤", ("地铁", "公交", "打车", "开车", "堵车", "通勤", "驾照", "科目二", "科目三", "学车", "电动车", "单车", "早高峰")),
    ("理财规划", ("股票", "基金", "理财", "定投", "存款", "储蓄", "房贷", "信用卡", "年终奖", "副业")),
    ("竞赛荣誉", ("比赛", "竞赛", "建模", "获奖", "决赛", "初赛", "评奖", "奖学金", "国奖", "评优", "冠军", "证书")),
    ("演讲汇报", ("演讲", "汇报", "ppt", "演示", "展示", "路演", "宣讲", "脱稿", "答疑", "评审", "总结")),
    ("开源社区", ("github", "开源", "pr", "issue", "仓库", "版本", "发布", "发版", "文档", "readme", "星标")),
    ("周边谷子", ("手办", "谷子", "吧唧", "立牌", "痛包", "漫展", "cos", "周边", "粘土人", "景品", "fufu", "玩偶")),
    ("国风传统", ("古风", "诗词", "书法", "毛笔", "茶道", "焚香", "花笺", "印章", "宣纸", "博物馆", "故宫")),
    ("桌游休闲", ("桌游", "剧本杀", "密室", "麻将", "象棋", "围棋", "扑克", "狼人杀", "拼图", "乐高", "积木")),
    ("志愿公益", ("志愿", "志愿者", "公益", "献血", "捐款", "义工", "支教", "流浪猫", "领养", "救助")),
    ("证件办事", ("证件", "身份证", "户口", "护照", "签证", "社保", "医保", "公证", "合同", "签字", "办理")),
    ("维修琐事", ("空调", "暖气", "冰箱", "水电", "停电", "断网", "wifi", "维修", "修电脑", "换电池", "贴膜")),
    ("播客有声", ("播客", "电台", "有声书", "相声", "脱口秀", "广播", "听书", "asmr", "音频")),
    ("城市打卡", ("展览", "美术馆", "市集", "夜市", "书展", "音乐节", "livehouse", "游乐园", "动物园", "植物园", "海洋馆")),
    ("自我关怀", ("冥想", "正念", "呼吸", "独处", "慢下来", "松弛", "边界感", "内耗", "充电", "自我照顾", "习惯")),
)
SYNONYM_CLUSTERS: tuple[tuple[str, ...], ...] = tuple(words for _, words in CONCEPT_CLUSTERS)

_WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6, "末": 5}
_FULL_DATE_RE = re.compile(r"(?<!\d)(20\d{2})\s*(?:年|[-/.])\s*(1[0-2]|0?[1-9])\s*(?:月|[-/.])\s*(3[01]|[12]\d|0?[1-9])(?:\s*[日号])?(?!\d)")
_MONTH_DAY_RE = re.compile(r"(?<!\d)(1[0-2]|0?[1-9])\s*月\s*(3[01]|[12]\d|0?[1-9])\s*[日号]")
_NEXT_WEEKDAY_RE = re.compile(r"下(?:个)?(?:周|星期|礼拜)([一二三四五六日天末])")
_THIS_WEEKDAY_RE = re.compile(r"(?:本|这)(?:个)?(?:周|星期|礼拜)([一二三四五六日天末])")
_BARE_WEEKDAY_RE = re.compile(r"(?<![每上本这下])(?:周|星期|礼拜)([一二三四五六日天末])")
_DAY_AFTER_TOMORROW2_RE = re.compile(r"大后天")
_DAY_AFTER_TOMORROW_RE = re.compile(r"后天")
_TOMORROW_RE = re.compile(r"明天|明晚|明早|明日")
_TODAY_RE = re.compile(r"今天|今晚|今日")


def _coerce_base_date(stamp=None) -> date:
    """将时间基准安全转换为本地 date，默认使用当前本地日期。"""
    if stamp is None:
        return datetime.now().date()
    if isinstance(stamp, datetime):
        return stamp.date()
    if isinstance(stamp, date):
        return stamp
    if isinstance(stamp, (int, float)):
        if stamp > 0:
            try:
                return datetime.fromtimestamp(float(stamp)).date()
            except (OSError, OverflowError, ValueError):
                return datetime.now().date()
        return datetime.now().date()
    if isinstance(stamp, str) and stamp.strip():
        raw = stamp.strip()
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            pass
    return datetime.now().date()


def extract_due_day(text: str, stamp=None) -> str:
    """按基准日期 stamp 将文本中的相对/明确日期解析为 YYYY-MM-DD；无有效日期返回空串。"""
    if not isinstance(text, str) or not text.strip():
        return ""
    base = _coerce_base_date(stamp)

    m = _FULL_DATE_RE.search(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return ""

    m = _MONTH_DAY_RE.search(text)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        for yr in (base.year, base.year + 1):
            try:
                cand = date(yr, mo, d)
            except ValueError:
                continue
            if cand >= base or yr > base.year:
                return cand.isoformat()
        # 处理非闰年输入 2月29日 等情况：最多向前探寻 4 年找到合法闰年，否则判定无效。
        if mo == 2 and d == 29:
            for offset in range(2, 5):
                try:
                    return date(base.year + offset, 2, 29).isoformat()
                except ValueError:
                    continue
        return ""

    if _DAY_AFTER_TOMORROW2_RE.search(text):
        return (base + timedelta(days=3)).isoformat()
    if _DAY_AFTER_TOMORROW_RE.search(text):
        return (base + timedelta(days=2)).isoformat()
    if _TOMORROW_RE.search(text):
        return (base + timedelta(days=1)).isoformat()

    monday = base - timedelta(days=base.weekday())
    m = _NEXT_WEEKDAY_RE.search(text)
    if m:
        wd = _WEEKDAY_MAP[m.group(1)]
        return (monday + timedelta(days=7 + wd)).isoformat()

    m = _THIS_WEEKDAY_RE.search(text)
    if m:
        wd = _WEEKDAY_MAP[m.group(1)]
        return (monday + timedelta(days=wd)).isoformat()

    m = _BARE_WEEKDAY_RE.search(text)
    if m:
        wd = _WEEKDAY_MAP[m.group(1)]
        delta = wd - base.weekday()
        if delta < 0:
            delta += 7
        return (base + timedelta(days=delta)).isoformat()

    if _TODAY_RE.search(text):
        return base.isoformat()

    return ""

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: dict[str, bool] = {}


def _db_cache_key(conn: sqlite3.Connection) -> str | None:
    """获取磁盘 SQLite 主库的归一化绝对路径；内存库/临时库返回 None（不做进程级缓存）。"""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        if row[1] == "main":
            raw = str(row[2] or "").strip()
            if not raw or raw == ":memory:":
                return None
            return raw.lower() if os.name == "nt" else raw
    return None


def tokens(text: str) -> list[str]:
    """将中英文混合文本切分为中文 Bigram、单字高价值实体与英文词元，去重保序。"""
    result: list[str] = []
    for word in _TOKEN_RE.findall(str(text or "").lower()):
        if _CJK_RE.search(word):
            if len(word) >= 2:
                result.extend(
                    word[i : i + 2]
                    for i in range(len(word) - 1)
                    if word[i : i + 2] not in STOP
                )
                for ch in word:
                    if ch in _SINGLE_CHAR_ENTITIES:
                        result.append(ch)
            elif word in _SINGLE_CHAR_ENTITIES:
                result.append(word)
        elif len(word) > 1:
            result.append(word)
    return list(dict.fromkeys(result))


def _build_synonym_lookup() -> tuple[
    tuple[str, ...],
    tuple[tuple[str, ...], ...],
    dict[str, tuple[int, ...]],
    tuple[tuple[str, ...], ...],
]:
    """预编译概念簇名称、同义词倒排映射与各簇词元表，检索零额外开销。"""
    cluster_names: list[str] = []
    cluster_terms: list[tuple[str, ...]] = []
    cluster_tokens: list[tuple[str, ...]] = []
    token_to_clusters: dict[str, list[int]] = {}
    for idx, (topic_name, cluster) in enumerate(CONCEPT_CLUSTERS):
        cluster_names.append(topic_name)
        norm_words = tuple(dict.fromkeys(w.strip().lower() for w in cluster if w and w.strip()))
        cluster_terms.append(norm_words)
        tok_acc: list[str] = []
        for word in norm_words:
            for tok in tokens(word):
                if tok not in STOP and (len(tok) >= 2 or tok == word):
                    tok_acc.append(tok)
        unique_toks = tuple(dict.fromkeys(tok_acc))
        cluster_tokens.append(unique_toks)
        for word in norm_words:
            # 仅将精确短词（1~3字中文或英文词）注册到倒排表，单字仅在簇中显式出现时绑定，避免碎片串扰
            if len(word) <= 3 or word.isascii():
                token_to_clusters.setdefault(word, []).append(idx)
            for tok in tokens(word):
                if (len(word) == 2 and len(tok) >= 2) or (len(word) == 1 and tok == word) or word.isascii():
                    token_to_clusters.setdefault(tok, []).append(idx)
    frozen_map = {k: tuple(dict.fromkeys(v)) for k, v in token_to_clusters.items()}
    return tuple(cluster_names), tuple(cluster_terms), frozen_map, tuple(cluster_tokens)


_SYN_CLUSTER_NAMES, _SYN_CLUSTER_WORDS, _SYN_TERM_TO_CLUSTERS, _SYN_CLUSTER_TOKENS = _build_synonym_lookup()


def match_concept_clusters(
    text: str,
    base_tokens: list[str] | None = None,
) -> list[tuple[str, tuple[str, ...]]]:
    """识别文本命中的概念簇，返回 [(主题名, 命中的簇内词元组), ...]（去重保序）。"""
    raw = str(text or "").strip().lower()
    if not raw:
        return []
    exact = set(base_tokens if base_tokens is not None else tokens(raw))
    matched_cids: list[int] = []
    seen: set[int] = set()
    for tok in exact:
        for cid in _SYN_TERM_TO_CLUSTERS.get(tok, ()):
            if cid not in seen:
                seen.add(cid)
                matched_cids.append(cid)
    for cid, words in enumerate(_SYN_CLUSTER_WORDS):
        if cid in seen:
            continue
        if any((len(w) >= 3 and w in raw) for w in words):
            seen.add(cid)
            matched_cids.append(cid)
    out: list[tuple[str, tuple[str, ...]]] = []
    for cid in matched_cids:
        hits = tuple(
            w
            for w in _SYN_CLUSTER_WORDS[cid]
            if (len(w) == 1 and w in exact) or (len(w) >= 2 and (w in raw or w in exact))
        )
        out.append((_SYN_CLUSTER_NAMES[cid], hits))
    return out


def expand_synonym_tokens(text: str, base_tokens: list[str] | None = None, *, limit: int = 48) -> list[str]:
    """根据 58 组日常中文概念同义词簇扩展查询关联词元（剔除原精确词元，去重保序）。"""
    raw = str(text or "").strip().lower()
    if not raw:
        return []
    exact = set(base_tokens if base_tokens is not None else tokens(raw))
    matched_clusters: list[int] = []
    seen_clusters: set[int] = set()

    for tok in exact:
        for cid in _SYN_TERM_TO_CLUSTERS.get(tok, ()):
            if cid not in seen_clusters:
                seen_clusters.add(cid)
                matched_clusters.append(cid)

    # 同时支持 3 字及以上短语（如“番茄钟”“酸梅汤”“不舒服”）在原文中直接命中
    for cid, words in enumerate(_SYN_CLUSTER_WORDS):
        if cid in seen_clusters:
            continue
        if any((len(w) >= 3 and w in raw) for w in words):
            seen_clusters.add(cid)
            matched_clusters.append(cid)

    if not matched_clusters:
        return []
    expanded: list[str] = []
    seen_toks = set(exact)
    cap = max(1, int(limit))
    for cid in matched_clusters:
        for tok in _SYN_CLUSTER_TOKENS[cid]:
            if tok not in seen_toks:
                seen_toks.add(tok)
                expanded.append(tok)
                if len(expanded) >= cap:
                    return expanded
    return expanded


def _escape_like(text: str) -> str:
    """转义 SQLite LIKE 通配符，配合 ESCAPE '\\' 使用。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class LocalMemoryIndex:
    """单命名空间隔离的本地记忆索引，支持 FTS5 + 触发器同步与 LIKE 兜底。"""

    def __init__(self, conn: sqlite3.Connection, space: str = "desktop_private", *, clock=time.time):
        if not isinstance(space, str) or not space.strip():
            raise ValueError("Invalid memory space")
        self.conn = conn
        self.space = space
        self.clock = clock
        conn.row_factory = sqlite3.Row
        cache_key = _db_cache_key(conn)
        if cache_key is not None:
            with _SCHEMA_LOCK:
                cached_fts = _SCHEMA_READY.get(cache_key)
            if cached_fts is not None and self._schema_present(conn, cached_fts):
                self.fts = cached_fts
                return
        with _SCHEMA_LOCK:
            if cache_key is not None:
                cached_fts = _SCHEMA_READY.get(cache_key)
                if cached_fts is not None and self._schema_present(conn, cached_fts):
                    self.fts = cached_fts
                    return
            self._init_schema(conn)
            if cache_key is not None:
                _SCHEMA_READY[cache_key] = self.fts

    @staticmethod
    def _schema_present(conn: sqlite3.Connection, fts_enabled: bool) -> bool:
        """纯只读校验核心表是否齐全，避免重复 DDL/commit 锁库并兼容测试删库重建。"""
        needed = (
            ("memory_cards", "memory_versions", "memory_tags", "memory_fts")
            if fts_enabled
            else ("memory_cards", "memory_versions", "memory_tags")
        )
        placeholders = ",".join("?" for _ in needed)
        try:
            count = conn.execute(
                f"SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ({placeholders})",
                needed,
            ).fetchone()[0]
        except sqlite3.Error:
            return False
        return count == len(needed)

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS memory_cards (
                id TEXT PRIMARY KEY,
                space TEXT NOT NULL,
                owner TEXT NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                source TEXT NOT NULL,
                evidence TEXT NOT NULL,
                created REAL NOT NULL,
                updated REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                pinned INTEGER NOT NULL DEFAULT 0,
                managed INTEGER NOT NULL DEFAULT 0,
                version INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS memory_owner
                ON memory_cards(space, owner, status, updated);
            CREATE TABLE IF NOT EXISTS memory_versions (
                id TEXT NOT NULL,
                version INTEGER NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY(id, version)
            );
            CREATE TABLE IF NOT EXISTS memory_tags (
                card_id TEXT NOT NULL,
                tag TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'topic',
                PRIMARY KEY (card_id, tag, kind)
            );
            CREATE INDEX IF NOT EXISTS idx_memory_tags_tag
                ON memory_tags(tag, kind);
            CREATE INDEX IF NOT EXISTS idx_memory_tags_card
                ON memory_tags(card_id);
            """
        )
        self.fts = True
        try:
            existed = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_fts'"
            ).fetchone()
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(id UNINDEXED, terms)")
            # 若老库存在旧版写原始文本的触发器，先卸载再重建，避免与 _snapshot()->_index() Bigram 写入发生双写错位。
            for trig_name in ("memory_cards_ai", "memory_cards_au"):
                trig_row = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?",
                    (trig_name,),
                ).fetchone()
                if trig_row and trig_row[0] and "INSERT INTO memory_fts" in trig_row[0].upper():
                    conn.execute(f"DROP TRIGGER IF EXISTS {trig_name}")
            # 触发器仅负责软删除/物理删除时清理孤儿 FTS 行；正常读写路径统一由 _snapshot()->_index() 维护 Bigram 索引。
            conn.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS memory_cards_ai
                AFTER INSERT ON memory_cards
                WHEN NEW.status = 'deleted'
                BEGIN
                    DELETE FROM memory_fts WHERE id = NEW.id;
                END;

                CREATE TRIGGER IF NOT EXISTS memory_cards_au
                AFTER UPDATE OF status ON memory_cards
                WHEN NEW.status = 'deleted'
                BEGIN
                    DELETE FROM memory_fts WHERE id = NEW.id;
                END;

                CREATE TRIGGER IF NOT EXISTS memory_cards_ad
                AFTER DELETE ON memory_cards
                BEGIN
                    DELETE FROM memory_fts WHERE id = OLD.id;
                END;
                """
            )
            if not existed:
                for row in conn.execute("SELECT * FROM memory_cards WHERE status!='deleted'").fetchall():
                    self._index(row)
            conn.commit()
        except sqlite3.OperationalError as exc:
            # 仅在当前 SQLite 编译未启用 FTS5 时退化为 LIKE 检索；磁盘/锁错误须暴露给上层。
            if "no such module: fts5" not in str(exc).lower():
                raise
            self.fts = False

    def _index(self, row) -> None:
        if not self.fts:
            return
        self.conn.execute("DELETE FROM memory_fts WHERE id=?", (row["id"],))
        if row["status"] != "deleted":
            raw = f"{row['title']} {row['content']}".strip()
            term_str = " ".join(tokens(raw)) or raw.lower()
            self.conn.execute("INSERT INTO memory_fts(id, terms) VALUES (?, ?)", (row["id"], term_str))

    def _snapshot(self, ident: str) -> None:
        row = self.conn.execute("SELECT * FROM memory_cards WHERE id=?", (ident,)).fetchone()
        if row is None:
            return
        self.conn.execute(
            "INSERT INTO memory_versions VALUES (?, ?, ?)",
            (ident, row["version"], json.dumps(dict(row), ensure_ascii=False)),
        )
        self._index(row)

    def put(
        self,
        owner,
        *,
        kind: str = "note",
        title: str = "",
        content: str = "",
        source: str | None = None,
        evidence: str = "",
        created: float | None = None,
    ) -> str | None:
        if not isinstance(content, str) or not content.strip():
            return None
        source_key = source if source is not None else f"manual/{uuid.uuid4().hex}"
        ident = hashlib.sha256(
            json.dumps([self.space, str(owner), source_key]).encode("utf-8")
        ).hexdigest()[:24]
        row = self.get(owner, ident)
        if row and (
            row["managed"]
            or row["status"] == "deleted"
            or (row["content"] == content and row["title"] == title)
        ):
            return ident
        now = self.clock()
        if row:
            self.conn.execute(
                "UPDATE memory_cards SET content=?, title=?, evidence=?, updated=?, version=version+1 WHERE id=?",
                (content, title[:240], evidence, now, ident),
            )
        else:
            self.conn.execute(
                "INSERT INTO memory_cards(id, space, owner, kind, title, content, source, evidence, created, updated) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ident,
                    self.space,
                    str(owner),
                    kind,
                    title[:240],
                    content,
                    source_key,
                    evidence,
                    now if created is None else created,
                    now,
                ),
            )
        self._snapshot(ident)
        return ident

    def get(self, owner, ident: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM memory_cards WHERE id=? AND space=? AND owner=?",
            (ident, self.space, str(owner)),
        ).fetchone()
        return dict(row) if row else None

    def list(self, owner, *, query: str = "", limit: int = 200, active_only: bool = False, kinds=None) -> list[dict]:
        status = "status='active'" if active_only else "status!='deleted'"
        sql = f"SELECT * FROM memory_cards WHERE space=? AND owner=? AND {status}"
        args: list = [self.space, str(owner)]
        if kinds is not None:
            kinds = tuple(kinds)
            if not kinds:
                return []
            sql += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            args.extend(kinds)
        sql += " ORDER BY pinned DESC, updated DESC, id ASC"
        count = operator.index(max(1, min(limit, 1000)))
        if not query:
            sql += " LIMIT ?"
            args.append(count)
        rows = self.conn.execute(sql, args).fetchall()
        if query:
            q_fold = query.casefold()
            wanted = set(tokens(query))
            rows = [
                r
                for r in rows
                if q_fold in (r["title"] + r["content"]).casefold()
                or (wanted and (wanted & set(tokens(r["title"] + " " + r["content"]))))
            ]
        return [dict(r) for r in rows[:count]]

    def recent(self, owner, *, limit: int = 20, active_only: bool = True, kinds=None) -> list[dict]:
        """按最近更新时间倒序返回记忆卡片。"""
        status = "status='active'" if active_only else "status!='deleted'"
        sql = f"SELECT * FROM memory_cards WHERE space=? AND owner=? AND {status}"
        args: list = [self.space, str(owner)]
        if kinds is not None:
            kinds = tuple(kinds)
            if not kinds:
                return []
            sql += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            args.extend(kinds)
        count = operator.index(max(1, min(limit, 1000)))
        sql += " ORDER BY updated DESC, created DESC, id ASC LIMIT ?"
        args.append(count)
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def _like_candidates(self, owner, patterns: list[str], *, kinds=None, limit: int = 120) -> dict[str, dict]:
        if not patterns:
            return {}
        unique = list(dict.fromkeys(p for p in patterns if p))[:24]
        if not unique:
            return {}
        conds = []
        args: list = [self.space, str(owner)]
        for pat in unique:
            esc = f"%{_escape_like(pat.lower())}%"
            conds.append("(lower(content) LIKE ? ESCAPE '\\' OR lower(title) LIKE ? ESCAPE '\\')")
            args.extend((esc, esc))
        kind_filter = ""
        if kinds is not None:
            kinds = tuple(kinds)
            if not kinds:
                return {}
            kind_filter = " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            args.extend(kinds)
        sql = (
            "SELECT * FROM memory_cards WHERE space=? AND owner=? AND status='active' "
            f"AND ({' OR '.join(conds)}){kind_filter} "
            "ORDER BY pinned DESC, updated DESC, id ASC LIMIT ?"
        )
        args.append(limit)
        return {row["id"]: dict(row) for row in self.conn.execute(sql, args).fetchall()}

    def _fts_candidates(self, owner, terms: list[str], *, kinds=None, limit: int = 80) -> dict[str, dict]:
        if not terms or not self.fts:
            return {}
        match = " OR ".join('"' + t.replace('"', "") + '"' for t in terms if t)
        if not match:
            return {}
        kind_filter = ""
        args: list = [match, self.space, str(owner)]
        if kinds is not None:
            kind_filter = " AND m.kind IN (" + ",".join("?" for _ in kinds) + ")"
            args.extend(kinds)
        args.append(max(1, int(limit)))
        out: dict[str, dict] = {}
        for row in self.conn.execute(
            "SELECT m.*, bm25(memory_fts) AS rank FROM memory_fts "
            "JOIN memory_cards m ON m.id=memory_fts.id "
            "WHERE memory_fts MATCH ? AND m.space=? AND m.owner=? AND m.status='active'"
            + kind_filter
            + " ORDER BY rank LIMIT ?",
            args,
        ):
            out[row["id"]] = dict(row)
        return out

    @staticmethod
    def _norm_tag(raw) -> str:
        text = " ".join(str(raw or "").split()).strip()
        if not text:
            return ""
        text = text.lower() if text.isascii() else text
        return text[:24]

    def set_card_tags(
        self,
        card_id: str,
        tags=(),
        *,
        entity: str = "",
        clues=(),
    ) -> list[tuple[str, str]]:
        """为指定记忆卡片幂等写入实体、主题标签与线索（落库 memory_tags）。"""
        cid = str(card_id or "").strip()
        if not cid:
            return []
        entries: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()

        def _add(val, kind_name: str) -> None:
            norm = self._norm_tag(val)
            if not norm:
                return
            pair = (norm, kind_name)
            if pair not in seen:
                seen.add(pair)
                entries.append(pair)

        if entity:
            _add(entity, "entity")
        if isinstance(tags, str):
            tags = (tags,)
        for item in tags or ():
            _add(item, "topic")
        if isinstance(clues, str):
            clues = (clues,)
        for item in clues or ():
            _add(item, "clue")

        try:
            self.conn.execute("DELETE FROM memory_tags WHERE card_id=?", (cid,))
            if entries:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO memory_tags(card_id, tag, kind) VALUES (?, ?, ?)",
                    ((cid, tag, kind_name) for tag, kind_name in entries),
                )
        except sqlite3.OperationalError:
            return []
        return entries

    def get_card_tags(self, card_id: str) -> dict[str, object]:
        """读取指定卡片的实体、主题标签与线索字典。"""
        cid = str(card_id or "").strip()
        empty: dict[str, object] = {"entity": "", "tags": [], "clues": []}
        if not cid:
            return empty
        try:
            rows = self.conn.execute(
                "SELECT tag, kind FROM memory_tags WHERE card_id=? ORDER BY kind ASC, tag ASC",
                (cid,),
            ).fetchall()
        except sqlite3.OperationalError:
            return empty
        entity = ""
        topics: list[str] = []
        clues: list[str] = []
        for row in rows:
            tag = str(row[0] or "").strip()
            kind_name = str(row[1] or "topic").strip()
            if not tag:
                continue
            if kind_name == "entity" and not entity:
                entity = tag
            elif kind_name == "clue":
                clues.append(tag)
            else:
                topics.append(tag)
        return {"entity": entity, "tags": topics, "clues": clues}

    def _tag_candidates(
        self,
        owner,
        query_tags: list[str],
        *,
        kinds=None,
        limit: int = 40,
    ) -> tuple[dict[str, dict], dict[str, set[tuple[str, str]]]]:
        """按 memory_tags 精确匹配候选卡片并返回命中标签映射。"""
        clean_tags = list(dict.fromkeys(self._norm_tag(t) for t in query_tags if self._norm_tag(t)))[:48]
        if not clean_tags:
            return {}, {}
        placeholders = ",".join("?" for _ in clean_tags)
        kind_filter = ""
        args: list = [*clean_tags, self.space, str(owner)]
        if kinds is not None:
            kinds = tuple(kinds)
            if not kinds:
                return {}, {}
            kind_filter = " AND m.kind IN (" + ",".join("?" for _ in kinds) + ")"
            args.extend(kinds)
        args.append(max(1, int(limit)))
        try:
            found = self.conn.execute(
                f"SELECT m.*, t.tag AS matched_tag, t.kind AS matched_kind "
                f"FROM memory_tags t "
                f"JOIN memory_cards m ON m.id = t.card_id "
                f"WHERE t.tag IN ({placeholders}) AND m.space=? AND m.owner=? AND m.status='active'"
                f"{kind_filter} "
                f"ORDER BY m.pinned DESC, m.updated DESC, m.id ASC LIMIT ?",
                args,
            ).fetchall()
        except sqlite3.OperationalError:
            return {}, {}
        cards: dict[str, dict] = {}
        tag_hits: dict[str, set[tuple[str, str]]] = {}
        for row in found:
            item = dict(row)
            m_tag = str(item.pop("matched_tag", "") or "")
            m_kind = str(item.pop("matched_kind", "topic") or "topic")
            cid = str(item["id"])
            cards.setdefault(cid, item)
            if m_tag:
                tag_hits.setdefault(cid, set()).add((m_tag, m_kind))
        return cards, tag_hits

    def _two_hop_tag_candidates(
        self,
        owner,
        seed_ids: list[str],
        existing_ids: set[str],
        *,
        kinds=None,
        limit: int = 2,
    ) -> tuple[dict[str, dict], dict[str, tuple[str, str]]]:
        """二跳实体/主题关联召回：经一跳命中卡片的 entity/topic 标签拉取 1–2 条同实体或同主题旧记忆。"""
        seeds = [str(cid) for cid in seed_ids if cid][:6]
        if not seeds or limit <= 0:
            return {}, {}
        seed_ph = ",".join("?" for _ in seeds)
        try:
            seed_rows = self.conn.execute(
                f"SELECT tag, kind FROM memory_tags "
                f"WHERE card_id IN ({seed_ph}) AND kind IN ('entity', 'topic')",
                seeds,
            ).fetchall()
        except sqlite3.OperationalError:
            return {}, {}
        entity_tags: list[str] = []
        topic_tags: list[str] = []
        for r in seed_rows:
            t = str(r[0] or "").strip()
            k = str(r[1] or "topic").strip()
            if not t:
                continue
            if k == "entity" and t not in entity_tags:
                entity_tags.append(t)
            elif k == "topic" and t not in topic_tags:
                topic_tags.append(t)
        hop_pairs: list[tuple[str, str]] = [
            *((t, "entity") for t in entity_tags[:8]),
            *((t, "topic") for t in topic_tags[:8]),
        ]
        if not hop_pairs:
            return {}, {}

        # 按实体优先、主题其次查找尚未在候选集中的活跃卡片
        hop_cards: dict[str, dict] = {}
        hop_meta: dict[str, tuple[str, str]] = {}
        for tag_val, tag_kind in hop_pairs:
            if len(hop_cards) >= limit:
                break
            kind_filter = ""
            args: list = [tag_val, tag_kind, self.space, str(owner)]
            if kinds is not None:
                kinds = tuple(kinds)
                if not kinds:
                    return {}, {}
                kind_filter = " AND m.kind IN (" + ",".join("?" for _ in kinds) + ")"
                args.extend(kinds)
            args.append(max(4, limit * 3))
            try:
                rows = self.conn.execute(
                    "SELECT m.* FROM memory_tags t "
                    "JOIN memory_cards m ON m.id = t.card_id "
                    "WHERE t.tag=? AND t.kind=? AND m.space=? AND m.owner=? AND m.status='active'"
                    + kind_filter
                    + " ORDER BY m.pinned DESC, m.updated DESC, m.id ASC LIMIT ?",
                    args,
                ).fetchall()
            except sqlite3.OperationalError:
                break
            cand_ids = [str(r["id"]) for r in rows if str(r["id"]) not in existing_ids and str(r["id"]) not in hop_cards]
            if not cand_ids:
                continue
            arch_map = self._load_archived_map(cand_ids)
            for r in rows:
                cid = str(r["id"])
                if cid in existing_ids or cid in hop_cards or arch_map.get(cid, 0):
                    continue
                hop_cards[cid] = dict(r)
                hop_meta[cid] = (tag_val, tag_kind)
                if len(hop_cards) >= limit:
                    break
        return hop_cards, hop_meta

    def search(
        self,
        owner,
        query: str,
        *,
        limit: int = 4,
        max_chars: int = 2200,
        pinned: bool = True,
        kinds=None,
    ) -> list[dict]:
        if kinds is not None:
            kinds = tuple(kinds)
            if not kinds:
                return []
        clean_q = str(query or "").strip()
        terms = tokens(clean_q)[:48]
        syn_terms = expand_synonym_tokens(clean_q, terms, limit=48) if clean_q else []
        matched_clusters = match_concept_clusters(clean_q, terms) if clean_q else []
        query_tags: list[str] = []
        if clean_q:
            for topic_name, hit_words in matched_clusters:
                query_tags.append(topic_name)
                query_tags.extend(hit_words)
            query_tags.extend(terms[:24])
        rows: dict[str, dict] = {}
        syn_ranks: dict[str, float] = {}
        tag_hits_map: dict[str, set[tuple[str, str]]] = {}

        if terms and self.fts:
            try:
                rows = self._fts_candidates(owner, terms, kinds=kinds, limit=80)
                if syn_terms:
                    for ident, item in self._fts_candidates(owner, syn_terms, kinds=kinds, limit=60).items():
                        syn_ranks[ident] = item.get("rank")
                        if ident not in rows:
                            copied = dict(item)
                            copied.pop("rank", None)
                            rows[ident] = copied
            except sqlite3.OperationalError:
                patterns = [clean_q] if clean_q else []
                patterns.extend(terms[:16])
                patterns.extend(syn_terms[:16])
                rows = self._like_candidates(owner, patterns, kinds=kinds, limit=120)
            else:
                # 若 FTS5 命中不足（例如直接 SQL 写入未经过 Bigram 分词，或含标点片段），用 LIKE 补充。
                if len(rows) < limit and clean_q:
                    like_pats = [clean_q, *terms[:8], *syn_terms[:10]]
                    for ident, item in self._like_candidates(owner, like_pats, kinds=kinds, limit=40).items():
                        rows.setdefault(ident, item)
        elif terms or syn_terms or clean_q:
            # 无 FTS5 退化模式，或单字/停用词查询走 SQLite LIKE 兜底。
            patterns = [clean_q] if clean_q else []
            patterns.extend(terms[:16])
            patterns.extend(syn_terms[:16])
            rows = self._like_candidates(owner, patterns, kinds=kinds, limit=120)

        # Tag 精确匹配候选补全（含概念簇主题名、实体与关键词标签）
        if query_tags:
            t_cards, tag_hits_map = self._tag_candidates(owner, query_tags, kinds=kinds, limit=40)
            for ident, item in t_cards.items():
                rows.setdefault(ident, item)

        # 二跳实体/主题关联召回：利用一跳命中卡片的 entity/topic 关联 1–2 条旧卡片（不引入归档旧账）
        two_hop_meta: dict[str, tuple[str, str]] = {}
        if clean_q and rows:
            first_hop_arch = self._load_archived_map(rows.keys())
            seed_ids = [cid for cid in rows.keys() if not first_hop_arch.get(cid, 0)][:6]
            if seed_ids:
                hop_cards, two_hop_meta = self._two_hop_tag_candidates(
                    owner,
                    seed_ids,
                    set(rows.keys()),
                    kinds=kinds,
                    limit=2,
                )
                for ident, item in hop_cards.items():
                    rows.setdefault(ident, item)

        if pinned:
            for row in self.conn.execute(
                "SELECT * FROM memory_cards WHERE space=? AND owner=? AND status='active' "
                "AND pinned=1 ORDER BY updated DESC LIMIT 8",
                (self.space, str(owner)),
            ):
                # 若已由 FTS5 命中则保留其 bm25 rank，不覆盖。
                rows.setdefault(row["id"], dict(row))
        promise_due = self._load_promise_due_days(rows.keys())
        archived_map = self._load_archived_map(rows.keys())
        now_ts = float(self.clock())
        try:
            today = datetime.fromtimestamp(now_ts).date()
        except (OSError, OverflowError, ValueError):
            today = datetime.now().date()
        wanted = set(terms)
        syn_wanted = set(syn_terms)
        q_fold = clean_q.casefold()
        scored: list[dict] = []
        for row in rows.values():
            if kinds is not None and row["kind"] not in kinds:
                continue
            cid = row["id"]
            is_archived = bool(archived_map.get(cid, 0))
            mine = set(tokens(row["title"] + " " + row["content"]))
            overlap = wanted & mine
            syn_overlap = syn_wanted & mine
            tag_hits = tag_hits_map.get(cid, set())
            hop_hit = two_hop_meta.get(cid)
            direct = bool(q_fold) and (
                q_fold in row["content"].casefold() or q_fold in row["title"].casefold()
            )
            if (
                not overlap
                and not syn_overlap
                and not tag_hits
                and not hop_hit
                and not direct
                and not (row["pinned"] and not is_archived)
            ):
                continue

            # 已归档记忆仅在用户主动高度匹配历史关键词时以 0.25x 强降权低频召回
            if is_archived:
                if not clean_q:
                    continue
                exact_ratio = (len(overlap) / max(1, len(wanted))) if wanted else 0.0
                if not direct and not (overlap and (exact_ratio >= 0.4 or len(overlap) >= 2)):
                    continue

            raw_rank = row.get("rank")
            if raw_rank is not None:
                try:
                    pos_bm25 = max(0.0, -float(raw_rank))
                    bm25_norm = pos_bm25 / (pos_bm25 + 2.0)
                except (TypeError, ValueError):
                    bm25_norm = 0.0
            else:
                bm25_norm = 0.0

            syn_raw_rank = syn_ranks.get(cid)
            if syn_raw_rank is not None:
                try:
                    pos_syn = max(0.0, -float(syn_raw_rank))
                    syn_bm25_norm = pos_syn / (pos_syn + 2.0)
                except (TypeError, ValueError):
                    syn_bm25_norm = 0.0
            else:
                syn_bm25_norm = 0.0

            exact_hits = len(overlap)
            syn_hits = min(len(syn_overlap), max(1, len(wanted)))
            denom = max(1, len(wanted))
            exact_lexical = (exact_hits * EXACT_TOKEN_WEIGHT) / denom if exact_hits else 0.0
            syn_lexical = (syn_hits * SYNONYM_TOKEN_WEIGHT) / denom if syn_hits else 0.0
            if overlap or direct:
                lexical = exact_lexical + (0.15 * syn_lexical if syn_hits else 0.0)
                bm25_component = 0.55 * bm25_norm
            else:
                lexical = min(SYNONYM_TOKEN_WEIGHT, syn_lexical)
                bm25_component = 0.55 * SYNONYM_TOKEN_WEIGHT * syn_bm25_norm

            # Tag 精确匹配加权（实体标签权重高于泛主题标签，且纯标签命中不越过精确词面 1.0）
            tag_boost = 0.0
            if tag_hits:
                has_entity = any(tk == "entity" for _, tk in tag_hits)
                topic_cnt = sum(1 for _, tk in tag_hits if tk != "entity")
                if has_entity:
                    tag_boost += TAG_ENTITY_WEIGHT
                if topic_cnt:
                    tag_boost += min(0.42, TAG_TOPIC_WEIGHT + 0.07 * max(0, topic_cnt - 1))
                tag_boost = min(0.65, tag_boost)
            elif hop_hit is not None:
                tag_boost = TWO_HOP_ENTITY_SCORE if hop_hit[1] == "entity" else TWO_HOP_TOPIC_SCORE

            relevance = lexical + bm25_component + tag_boost + (0.6 if direct else 0.0)
            mult, recency = self._category_weight(
                row,
                now_ts,
                today,
                "" if (is_archived or (not overlap and not direct)) else promise_due.get(cid, ""),
            )
            if not overlap and not direct:
                mult = min(mult, 1.0)
            score = relevance * mult + 2.0 * (0 if is_archived else row["pinned"]) + 0.05 * recency
            if kinds is not None and row["kind"] == "video_digest":
                score += 0.35
            if is_archived:
                score *= ARCHIVED_SCORE_MULTIPLIER
            row["archived"] = 1 if is_archived else 0
            row["score"] = round(score, 3)
            scored.append(row)
        scored.sort(key=lambda r: (r["score"], r["created"]), reverse=True)
        picked: list[dict] = []
        used = 0
        for row in scored:
            if len(picked) >= limit or used >= max_chars:
                break
            row["content"] = row["content"][: max_chars - used]
            picked.append(row)
            used += len(row["content"])
        return picked

    def recall(
        self,
        owner,
        query: str,
        *,
        limit: int = 4,
        max_chars: int = 2200,
        pinned: bool = True,
        kinds=None,
    ) -> list[dict]:
        """检索并按精确词、同义簇、Tag 加权与二跳实体关联打分召回记忆卡片。"""
        return self.search(
            owner,
            query,
            limit=limit,
            max_chars=max_chars,
            pinned=pinned,
            kinds=kinds,
        )

    def _load_archived_map(self, card_ids) -> dict[str, int]:
        """若当前连接含 journal_memory_meta 表，则批量读取候选卡片的归档标记。"""
        ids = [str(cid) for cid in card_ids if cid]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        try:
            found = self.conn.execute(
                f"SELECT card_id, archived FROM journal_memory_meta WHERE card_id IN ({placeholders})",
                ids,
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        return {str(r[0]): int(bool(r[1])) for r in found if r[0]}

    def _load_promise_due_days(self, card_ids) -> dict[str, str]:
        """若当前连接含 journal_promises 表，则批量读取候选卡片的到期日。"""
        ids = [str(cid) for cid in card_ids if cid]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        try:
            found = self.conn.execute(
                f"SELECT card_id, due_day FROM journal_promises WHERE card_id IN ({placeholders})",
                ids,
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        return {str(r[0]): str(r[1]) for r in found if r[0] and r[1]}

    @staticmethod
    def _category_weight(row: dict, now_ts: float, today: date, stored_due_day: str = "") -> tuple[float, float]:
        """按记忆分类计算差异化半衰期权重与新鲜度微调因子。"""
        kind = str(row.get("kind") or "note")
        created = float(row.get("created") or 0.0)
        updated = float(row.get("updated") or 0.0)
        ref_ts = created if created > 0 else updated
        age_days = max(0.0, (now_ts - ref_ts) / 86400.0) if ref_ts > 0 else 0.0

        due_str = stored_due_day
        if not due_str and kind == "promise":
            due_str = extract_due_day(str(row.get("content") or ""), ref_ts if ref_ts > 0 else now_ts)
        if due_str:
            try:
                due_date = date.fromisoformat(due_str[:10])
                delta = (due_date - today).days
                if -2 <= delta <= 2:
                    return 3.0, 1.0
                if kind == "promise":
                    if delta > 2:
                        decay = 0.5 ** (min(delta, 90) / 60.0)
                        return 0.55 + 0.45 * decay, decay
                    decay = 0.5 ** (abs(delta) / 14.0)
                    return 0.35 + 0.65 * decay, decay
            except ValueError:
                pass

        if kind == "preference":
            # 长期喜好/称呼/职业：极缓衰减，近乎长期保鲜。
            decay = 0.5 ** (age_days / 3650.0)
        elif kind == "news":
            # 近况：14 天半衰期，过时动态自然淡出。
            decay = 0.5 ** (age_days / 14.0)
        elif kind == "promise":
            # 未标明具体日期的泛约定：温和衰减。
            decay = 0.5 ** (age_days / 45.0)
        else:
            # 普通手记：90 天温和衰减。
            decay = 0.5 ** (age_days / 90.0)
        return 0.35 + 0.65 * decay, decay

    def edit(self, owner, ident: str, *, version, content=None, title=None, status=None, pinned=None) -> None:
        row = self.get(owner, ident)
        if row is None or row["status"] == "deleted":
            raise ValueError("记忆不存在或已删除")
        if row["version"] != int(version):
            raise ValueError("记忆已被其他窗口更新，请刷新后重试")
        if status is not None and status not in {"active", "suppressed"}:
            raise ValueError("状态无效")
        if content is not None and (not isinstance(content, str) or not content.strip() or len(content) > 20000):
            raise ValueError("内容不能为空且最多 20000 字")
        values = {
            "title": row["title"] if title is None else title[:240],
            "content": row["content"] if content is None else content,
            "status": status or row["status"],
            "pinned": row["pinned"] if pinned is None else int(bool(pinned)),
        }
        changed = self.conn.execute(
            "UPDATE memory_cards SET title=?, content=?, status=?, pinned=?, managed=1, "
            "version=version+1, updated=? WHERE id=? AND version=?",
            (*values.values(), self.clock(), ident, int(version)),
        ).rowcount
        if not changed:
            raise ValueError("记忆已更新，请刷新")
        self._snapshot(ident)

    def update(self, owner, ident: str, *, version=None, content=None, title=None, status=None, pinned=None) -> None:
        """更新指定记忆卡片；未传 version 时自动按当前版本提交。"""
        if version is None:
            row = self.get(owner, ident)
            if row is None or row["status"] == "deleted":
                raise ValueError("记忆不存在或已删除")
            version = row["version"]
        self.edit(owner, ident, version=version, content=content, title=title, status=status, pinned=pinned)

    def history(self, owner, ident: str) -> list[dict]:
        if not self.get(owner, ident):
            return []
        return [
            json.loads(r[0])
            for r in self.conn.execute(
                "SELECT payload FROM memory_versions WHERE id=? ORDER BY version DESC", (ident,)
            )
        ]

    def rollback(self, owner, ident: str, version: int, expected_version: int) -> None:
        old = next((r for r in self.history(owner, ident) if r["version"] == version), None)
        if old is None:
            raise ValueError("历史版本不存在")
        self.edit(
            owner,
            ident,
            version=expected_version,
            content=old["content"],
            title=old["title"],
            status=old["status"],
            pinned=old["pinned"],
        )

    def _remove(self, ident: str) -> None:
        self.conn.execute("DELETE FROM memory_versions WHERE id=?", (ident,))
        try:
            self.conn.execute("DELETE FROM memory_tags WHERE card_id=?", (ident,))
        except sqlite3.OperationalError:
            pass
        if self.fts:
            self.conn.execute("DELETE FROM memory_fts WHERE id=?", (ident,))
        self.conn.execute("DELETE FROM memory_cards WHERE id=?", (ident,))

    def delete(self, owner, ident: str) -> None:
        row = self.get(owner, ident)
        if row:
            self._remove(ident)
            # 保留来源墓碑，防止自动同步旧聊天归档时把用户删掉的记忆重新复活。
            self.conn.execute(
                "INSERT INTO memory_cards(id, space, owner, kind, title, content, source, evidence, created, updated, status, managed) "
                "VALUES (?, ?, ?, ?, '', '', ?, '', ?, ?, 'deleted', 1)",
                (ident, self.space, str(owner), row["kind"], row["source"], row["created"], self.clock()),
            )

    def forget(self, owner) -> None:
        for row in self.conn.execute(
            "SELECT id FROM memory_cards WHERE space=? AND owner=?", (self.space, str(owner))
        ).fetchall():
            self._remove(row["id"])

    @staticmethod
    def render(items) -> str:
        return "\n".join(
            json.dumps({k: r[k] for k in ("title", "content", "source", "evidence", "created")}, ensure_ascii=False)
            for r in items
        )
