"""高性能本地表情包检索引擎：目录 mtime 缓存 + 中文 Bigram BM25 + 情绪簇倒排 + 短 ID 协议。

纯 Python 标准库实现（零 Qt 依赖），供通用 OpenAI API 对话通道与单元测试共用。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import random
import re
import threading
import time
import unicodedata
from typing import Callable, Mapping

from chat_stickers import STICKER_EXTS


_STICKER_TAG_FULL_RE = re.compile(r"<miku_sticker\b[^>]*>(.*?)</miku_sticker\s*>", re.I | re.S)
_STICKER_TAG_ANY_RE = re.compile(
    r"<miku_sticker\b[^>]*>.*?(?:</miku_sticker\s*>|$)|</?miku_sticker\b[^>]*(?:>|$)",
    re.I | re.S,
)
_OPTION_RE = re.compile(r"^(p|cd)([0-9]+)$", re.I)
_TAG_SEP_RE = re.compile(r"[,，、;；/]+")
_SHORT_ID_EXACT_RE = re.compile(r"^(?:id\s*[:：]?\s*|编号\s*[:：]?\s*)?#?(\d{1,3})$", re.I)
_SHORT_ID_PREFIX_RE = re.compile(r"^(?:id\s*[:：]?\s*|编号\s*[:：]?\s*)?#?(\d{1,3})(?:[\s:：·\-—、，,]+.+)$", re.I)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ALNUM_RUN_RE = re.compile(r"[a-z0-9]+")

_NO_STICKER_OBJECT = r"(?:表情(?:包|图)?|动图|贴[图纸]|gif)"
_NO_STICKER_RE = re.compile(
    r"(?:纯文字(?:回复|回答|聊天)?|(?:只|光)(?:要|用|发)文字|"
    r"(?:别|不要|不用|不必|无需|不想)(?:再)?"
    r"(?:给我|给咱|给我配)?(?:发|带|看|配|贴|用)?[^，。！？、\n]{0,6}?"
    + _NO_STICKER_OBJECT
    + r"|(?:别|不要|不用|不必|无需)(?:再)?(?:给我)?(?:发图|配图))",
    re.I,
)
_QUOTED_RE = re.compile(r"""“[^”]*”|「[^」]*」|『[^』]*』|‘[^’]*’|"[^"]*"|'[^']*'""")

# 内置中文对话情绪与场景簇词表（用于倒排召回与同义语境泛化）
EMOTION_CLUSTERS: dict[str, tuple[str, ...]] = {
    "happy": (
        "开心", "高兴", "快乐", "好耶", "哈哈", "乐", "笑", "耶", "太好了", "棒", "真棒",
        "厉害", "优秀", "夸奖", "夸夸", "成功", "恭喜", "祝贺", "庆祝", "撒花", "干杯",
        "考过", "上岸", "录取", "获奖", "offer", "赢了", "胜利", "漂亮", "击掌", "好消息",
        "兴奋", "激动", "蹦蹦", "爽", "顺心", "奖章", "通关", "周末", "放假",
    ),
    "comfort": (
        "累", "疲惫", "辛苦", "劳累", "加班", "熬夜", "休息", "歇", "没电", "电量",
        "心累", "摆烂", "躺平", "困", "瞌睡", "难过", "伤心", "委屈", "哭", "呜呜",
        "孤单", "孤独", "没人陪", "抱抱", "拥抱", "抱一下", "摸头", "摸摸", "陪伴", "陪着",
        "安慰", "安抚", "不开心", "不高兴", "心情不好", "压力", "崩溃", "焦虑", "沮丧",
        "失落", "难受", "叹气", "慢慢来", "不着急", "别急", "灰心", "好起来", "保重",
        "留灯", "晚归", "担心", "平安", "放空", "充电", "恢复元气",
    ),
    "encourage": (
        "加油", "鼓励", "打气", "冲鸭", "坚持", "考试", "面试", "答辩", "顺利", "好运",
        "学习", "工作", "上班", "开工", "下班", "收工", "放学", "专注", "写代码", "码字",
        "论文", "报告", "搞定", "完成", "做完", "灵感", "点子", "想法", "卡住", "瓶颈",
        "毕业", "交给我", "没问题", "包在我身上", "可以", "同意", "赞同", "收到", "明白",
        "懂了", "检查", "排查", "看看", "稍等", "马上来", "赶来",
    ),
    "greeting": (
        "早安", "早上好", "早呀", "早哇", "起床", "睡醒", "醒啦", "晚安", "好梦", "睡觉",
        "睡了", "睡啦", "你好", "嗨", "哈喽", "打招呼", "在吗", "回家", "到家", "回来",
        "迎接", "好久不见", "久违", "再见", "明天见", "下次见", "拜拜", "出门", "出发",
        "路上", "一路顺风", "等你", "稍等", "我来啦", "报到", "探头", "冒泡", "偷看",
    ),
    "affection": (
        "喜欢", "爱你", "表白", "告白", "心动", "比心", "想你", "想念", "思念", "贴贴",
        "亲近", "蹭蹭", "撒娇", "飞吻", "亲亲", "害羞", "脸红", "被夸", "害臊", "谢谢",
        "感谢", "多谢", "不用谢", "不客气", "送花", "小花", "心意", "拉钩", "约定",
        "说好了", "期待", "盼望", "回信", "来信",
    ),
    "surprise_think": (
        "惊讶", "震惊", "吃惊", "吓一跳", "吓到", "惊吓", "真的吗", "真的假的", "意想不到",
        "没想到", "难以置信", "疑惑", "困惑", "不懂", "没懂", "没听懂", "什么意思",
        "怎么回事", "晕", "头晕", "蒙圈", "思考", "想想", "琢磨", "考虑", "分析", "理一下",
    ),
    "playful_apology": (
        "对不起", "抱歉", "道歉", "错了", "认错", "原谅", "反省", "失误", "没关系", "没事",
        "自责", "尴尬", "社死", "不好意思", "哼", "傲娇", "生气", "恼火", "气鼓鼓", "闹别扭",
        "吐槽", "无语", "离谱", "吃瓜", "围观", "八卦", "玩笑", "打趣", "臭美", "自恋",
        "手滑", "点错", "误触", "催促", "快点", "溜了", "先撤", "无奈", "摊手", "摇头",
        "拒绝", "不行", "先不了", "冷静", "缓一缓",
    ),
    "daily_weather_food": (
        "吃饭", "开饭", "干饭", "午饭", "晚饭", "饭点", "饿", "肚子饿", "想吃", "美食",
        "好吃", "美味", "真香", "零食", "投喂", "喝水", "补水", "喝茶", "热茶", "口渴",
        "奶茶", "快乐水", "下雨", "雨天", "带伞", "撑伞", "淋雨", "雨伞", "变天", "冷",
        "降温", "保暖", "冻", "热", "暑热", "闷热", "生病", "感冒", "发烧", "不舒服", "康复",
    ),
    "music_game": (
        "唱歌", "听歌", "点歌", "哼歌", "音乐", "歌单", "分享音乐", "节奏", "打拍子", "节拍",
        "荧光棒", "打call", "应援", "演出", "舞台", "偶像", "甩葱", "葱歌", "初音", "miku",
        "歌姬", "摇摆", "游戏", "打游戏", "开黑", "开一局", "来一局", "组队", "再来", "重试",
        "救命", "求助", "网卡", "掉线", "断网", "加载", "缓冲",
    ),
    "festival": (
        "生日", "生贺", "蛋糕", "蜡烛", "许愿", "庆生", "新年", "春节", "过年", "元旦",
        "中秋", "月饼", "团圆", "端午", "粽子", "安康", "元宵", "汤圆", "灯会", "圣诞",
        "平安夜", "礼物", "烟花", "夏日祭", "花开", "赏花", "春天",
    ),
}

DEFAULT_COOLDOWN_MINUTES = 15
DEFAULT_PROBABILITY = 100
DEFAULT_MAX_CANDIDATES = 40
BM25_K1 = 1.5
BM25_B = 0.75


def _normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip().casefold()


def tokenize_zh_en(text: str) -> tuple[list[str], list[str]]:
    """提取中文字符 Unigram + Bigram 以及英文/数字词元。

    返回 ``(bigrams_and_words, unigrams)`` 便于按粒度差异化加权。
    """
    norm = _normalize_text(text)
    if not norm:
        return [], []
    strong_tokens: list[str] = []
    unigrams: list[str] = []
    for run in _CJK_RUN_RE.findall(norm):
        for ch in run:
            unigrams.append("u:" + ch)
        if len(run) >= 2:
            for i in range(len(run) - 1):
                strong_tokens.append("b:" + run[i : i + 2])
    for word in _ALNUM_RUN_RE.findall(norm):
        if len(word) >= 2:
            strong_tokens.append("w:" + word)
        else:
            unigrams.append("w:" + word)
    return strong_tokens, unigrams


def should_offer_sticker(user_text: str, *, proactive: bool = False) -> bool:
    """用户明确要求纯文字或不要表情包时抑制发图，其余场景正常供给候选。"""
    if proactive:
        return True
    direct = _QUOTED_RE.sub("…", user_text or "")
    return not _NO_STICKER_RE.search(direct)


def _detect_emotions(text: str, custom_clusters: Mapping[str, tuple[str, ...]] | None = None) -> set[str]:
    """根据文本中命中的情绪关键词返回匹配的情绪簇集合。"""
    norm = _normalize_text(text)
    if not norm:
        return set()
    matched: set[str] = set()
    clusters = custom_clusters if custom_clusters is not None else EMOTION_CLUSTERS
    for cluster_name, seeds in clusters.items():
        for seed in seeds:
            if seed and seed in norm:
                matched.add(cluster_name)
                break
    return matched


@dataclass(frozen=True)
class StickerEntry:
    name: str
    stem: str
    path: Path
    keywords: tuple[str, ...]
    description: str
    emotions: tuple[str, ...]
    probability: int
    cooldown_seconds: float
    alias_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class StickerCandidate:
    short_id: str
    entry: StickerEntry
    score: float


@dataclass(frozen=True)
class StickerOffer:
    candidates: tuple[StickerCandidate, ...] = ()
    folder: Path | None = None
    empty_reason: str = ""

    def __bool__(self) -> bool:
        return bool(self.candidates)

    def build_prompt(self, max_chars: int = 2400) -> str:
        """生成超省 Token 的短 ID 候选列表提示词。"""
        if not self.candidates:
            return ""
        header = (
            "如果当前氛围很适合配一张初音表情包（不必每轮都发，契合语气再发），"
            "请在回复最后另起一行附上 <miku_sticker>#编号</miku_sticker>（例如 <miku_sticker>#01</miku_sticker>），"
            "不要编造目录外的编号或文件名，也不要在正文中提及选图过程。候选：\n"
        )
        lines: list[str] = []
        used = len(header)
        for cand in self.candidates:
            entry = cand.entry
            hint = entry.description.strip()
            if hint:
                hint = hint[:26]
                line = f"{cand.short_id} {entry.stem}：{hint}"
            else:
                kw_part = "、".join(entry.keywords[:4])
                line = f"{cand.short_id} {entry.stem}" + (f"（{kw_part}）" if kw_part and kw_part != entry.stem.casefold() else "")
            if used + len(line) + 1 > max_chars and lines:
                break
            lines.append(line)
            used += len(line) + 1
        return header + "\n".join(lines) if lines else ""

    def resolve(self, raw_token: str, *, allow_fuzzy: bool = True) -> StickerEntry | None:
        """多级兼容解析：1) 短 ID (#01 / 01)；2) 精确文件名/主名/别名；3) 描述模糊兜底。"""
        if not self.candidates or not isinstance(raw_token, str):
            return None
        token = raw_token.strip().strip("'\"`[]【】()（）<> ")
        if not token:
            return None

        by_short: dict[str, StickerEntry] = {}
        by_num: dict[int, StickerEntry] = {}
        by_name: dict[str, StickerEntry] = {}
        by_stem: dict[str, StickerEntry] = {}
        for cand in self.candidates:
            entry = cand.entry
            sid = cand.short_id.casefold()
            by_short[sid] = entry
            num_str = sid.lstrip("#")
            if num_str.isdigit():
                by_num[int(num_str)] = entry
            by_name[_normalize_text(entry.name)] = entry
            by_stem[_normalize_text(entry.stem)] = entry
            for alias in entry.alias_names:
                norm_alias = _normalize_text(alias)
                if norm_alias:
                    by_name.setdefault(norm_alias, entry)
                    by_stem.setdefault(_normalize_text(Path(alias).stem.split("__")[0]), entry)

        # Tier 1: 短 ID 精确匹配（#01 / 01 / #1 / id:01 / 编号01）
        m_exact = _SHORT_ID_EXACT_RE.match(token)
        if m_exact:
            return by_num.get(int(m_exact.group(1)))

        # Tier 1b: 模型输出了 "#01 开心比心" 或 "01 早呀" 等带后缀短 ID
        m_prefix = _SHORT_ID_PREFIX_RE.match(token)
        if m_prefix:
            found = by_num.get(int(m_prefix.group(1)))
            if found is not None:
                return found

        # Tier 2: 精确文件名 / 去扩展名 stem / 别名匹配
        norm_tok = _normalize_text(token)
        if norm_tok in by_name:
            return by_name[norm_tok]
        if norm_tok in by_stem:
            return by_stem[norm_tok]
        # 若模型多写了扩展名或少了扩展名
        tok_stem = _normalize_text(Path(token).stem.split("__")[0])
        if tok_stem and tok_stem in by_stem:
            return by_stem[tok_stem]

        if not allow_fuzzy:
            return None

        # Tier 3: 描述 / 关键词 / 名称模糊兜底匹配（带阈值防止乱码误命中）
        q_strong, q_uni = tokenize_zh_en(norm_tok)
        q_set = set(q_strong) | set(q_uni)
        if not q_set:
            return None
        best_entry: StickerEntry | None = None
        best_score = 0.0
        for cand in self.candidates:
            entry = cand.entry
            stem_norm = _normalize_text(entry.stem)
            score = 0.0
            if stem_norm and len(stem_norm) >= 2 and (stem_norm in norm_tok or norm_tok in stem_norm):
                score += 2.0
            for kw in entry.keywords:
                if kw and len(kw) >= 2 and (kw in norm_tok or norm_tok in kw):
                    score += 1.5
                    break
            doc_text = f"{entry.stem} {' '.join(entry.keywords)} {entry.description}"
            d_strong, d_uni = tokenize_zh_en(doc_text)
            strong_hit = len(set(q_strong) & set(d_strong))
            uni_hit = len(set(q_uni) & set(d_uni))
            if strong_hit > 0:
                score += 1.2 * strong_hit / max(1, len(set(q_strong)))
            if uni_hit > 0:
                score += 0.6 * uni_hit / max(1, len(set(q_uni)))
            if score > best_score:
                best_score = score
                best_entry = entry

        # 至少达到明确语义相似度才接受模糊兜底，避免无意义字符串误发随机图
        return best_entry if best_score >= 0.75 else None


@dataclass(frozen=True)
class _StickerIndex:
    folder: Path
    fingerprint: tuple
    enabled: bool
    default_probability: int
    default_cooldown_seconds: float
    min_interval_seconds: float
    max_candidates: int
    custom_clusters: dict[str, tuple[str, ...]]
    entries: tuple[StickerEntry, ...]
    doc_tfs: tuple[dict[str, float], ...]
    doc_lens: tuple[float, ...]
    avgdl: float
    idf: dict[str, float]
    inverted_index: dict[str, tuple[int, ...]]
    emotion_inverted: dict[str, tuple[int, ...]]


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())
    except OSError:
        return True


def _parse_rules_file(rules_path: Path) -> dict:
    """解析 规则.json，兼容 UTF-8 BOM 及扩展禁用/情绪配置，格式损坏时安全降级。"""
    defaults: dict = {
        "enabled": True,
        "default_probability": DEFAULT_PROBABILITY,
        "default_cooldown_minutes": DEFAULT_COOLDOWN_MINUTES,
        "min_interval_seconds": 0.0,
        "max_candidates": DEFAULT_MAX_CANDIDATES,
        "disabled": [],
        "emotions": {},
        "files": {},
    }
    if not rules_path.is_file() or _is_link(rules_path):
        return defaults
    try:
        if rules_path.stat().st_size > 512 * 1024:
            return defaults
        raw = json.loads(rules_path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            return defaults
    except (OSError, ValueError, TypeError):
        return defaults

    if isinstance(raw.get("enabled"), bool):
        defaults["enabled"] = raw["enabled"]
    for key, low, high in (
        ("default_probability", 0, 100),
        ("default_cooldown_minutes", 0, 1440),
        ("min_interval_seconds", 0, 86400),
        ("max_candidates", 1, 128),
    ):
        val = raw.get(key)
        if not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val):
            clamped = max(low, min(high, val))
            defaults[key] = int(clamped) if key in ("default_probability", "max_candidates") else float(clamped)
    if isinstance(raw.get("disabled"), list):
        defaults["disabled"] = [str(x).strip() for x in raw["disabled"] if isinstance(x, str) and x.strip()]
    for cluster_key in ("emotions", "clusters"):
        if isinstance(raw.get(cluster_key), dict):
            parsed_clusters: dict[str, tuple[str, ...]] = {}
            for cname, words in raw[cluster_key].items():
                if isinstance(cname, str) and cname.strip() and isinstance(words, list):
                    clean_words = tuple(_normalize_text(w) for w in words if isinstance(w, str) and _normalize_text(w))
                    if clean_words:
                        parsed_clusters[cname.strip().casefold()] = clean_words
            if parsed_clusters:
                defaults["emotions"] = parsed_clusters
                break
    if isinstance(raw.get("files"), dict):
        defaults["files"] = raw["files"]
    return defaults


def _folder_fingerprint(folder: Path) -> tuple | None:
    """用极低开销的 stat 指纹检测目录与规则文件变更，避免每轮遍历 150 个文件。"""
    try:
        dir_st = os.stat(folder)
    except OSError:
        return None
    rules_path = folder / "规则.json"
    try:
        rules_st = os.stat(rules_path)
        rules_fp = (True, rules_st.st_mtime_ns, rules_st.st_size, rules_st.st_ctime_ns)
    except OSError:
        rules_fp = (False, 0, 0, 0)
    return (dir_st.st_mtime_ns, dir_st.st_ctime_ns, rules_fp)


def _build_index(folder: Path, fingerprint: tuple) -> _StickerIndex:
    """扫描目录一次，解析规则并构建中文 Bigram BM25 与情绪簇倒排索引。"""
    rules_path = folder / "规则.json"
    cfg = _parse_rules_file(rules_path)

    merged_clusters: dict[str, tuple[str, ...]] = dict(EMOTION_CLUSTERS)
    for cname, words in cfg["emotions"].items():
        if cname in merged_clusters:
            merged_clusters[cname] = tuple(dict.fromkeys((*merged_clusters[cname], *words)))
        else:
            merged_clusters[cname] = words

    if not cfg["enabled"]:
        return _StickerIndex(
            folder=folder,
            fingerprint=fingerprint,
            enabled=False,
            default_probability=cfg["default_probability"],
            default_cooldown_seconds=float(cfg["default_cooldown_minutes"]) * 60.0,
            min_interval_seconds=float(cfg["min_interval_seconds"]),
            max_candidates=int(cfg["max_candidates"]),
            custom_clusters=merged_clusters,
            entries=(),
            doc_tfs=(),
            doc_lens=(),
            avgdl=1.0,
            idf={},
            inverted_index={},
            emotion_inverted={},
        )

    disabled_set = {_normalize_text(x) for x in cfg["disabled"]}
    files_cfg: dict = cfg["files"]
    files_cfg_norm: dict[str, dict] = {}
    for fname, meta in files_cfg.items():
        if isinstance(fname, str) and isinstance(meta, dict):
            files_cfg_norm[_normalize_text(fname)] = meta

    entries: list[StickerEntry] = []
    try:
        with os.scandir(folder) as it:
            dir_entries = sorted(it, key=lambda d: d.name)
    except OSError:
        dir_entries = []

    for dirent in dir_entries:
        name = dirent.name
        if name.startswith("."):
            continue
        suffix = os.path.splitext(name)[1].lower()
        if suffix not in STICKER_EXTS:
            continue
        try:
            if dirent.is_symlink() or not dirent.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue

        path = Path(dirent.path)
        norm_name = _normalize_text(name)
        raw_stem = unicodedata.normalize("NFKC", path.stem)
        parts = raw_stem.split("__")
        if not parts[0].strip():
            continue
        if len(parts) == 1 or _OPTION_RE.match(parts[1]):
            label, option_parts = parts[0].strip(), parts[1:]
            display_stem = parts[0].strip()
        else:
            display_stem = parts[0].strip()
            label, option_parts = parts[1].strip(), parts[2:]

        norm_stem = _normalize_text(display_stem)
        if norm_name in disabled_set or norm_stem in disabled_set:
            continue

        meta = files_cfg.get(name)
        if not isinstance(meta, dict):
            meta = files_cfg_norm.get(norm_name) or files_cfg_norm.get(norm_stem) or {}
        if meta.get("enabled") is False or meta.get("disabled") is True:
            continue

        prob = cfg["default_probability"]
        cd_minutes = float(cfg["default_cooldown_minutes"])
        if "probability" in meta:
            v = meta["probability"]
            if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v):
                prob = max(0, min(100, int(v)))
        if "cooldown_minutes" in meta:
            v = meta["cooldown_minutes"]
            if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v):
                cd_minutes = max(0.0, min(1440.0, float(v)))

        # 文件名内联参数 __p70__cd15 优先级与 Miku_bot 一致
        for opt in option_parts:
            m_opt = _OPTION_RE.match(opt)
            if not m_opt:
                continue
            flag, num_s = m_opt.group(1).lower(), m_opt.group(2)
            num = int(num_s)
            if flag == "p":
                prob = max(0, min(100, num))
            elif flag == "cd":
                cd_minutes = max(0.0, min(1440.0, float(num)))

        if prob <= 0:
            continue

        kw_list: list[str] = []
        for token in _TAG_SEP_RE.split(label):
            t = _normalize_text(token)
            if t and t not in kw_list:
                kw_list.append(t)
        if norm_stem and norm_stem not in kw_list:
            kw_list.insert(0, norm_stem)
        raw_kws = meta.get("keywords")
        if isinstance(raw_kws, list):
            for kw in raw_kws:
                if isinstance(kw, str):
                    t = _normalize_text(kw)
                    if t and t not in kw_list:
                        kw_list.append(t)

        desc = str(meta.get("description") or "").strip()

        # 显式情绪标签 + 基于词表的自动情绪簇归类
        explicit_emotions: set[str] = set()
        for ekey in ("emotion", "emotions", "tags", "category"):
            eval_ = meta.get(ekey)
            if isinstance(eval_, str) and eval_.strip():
                explicit_emotions.add(_normalize_text(eval_))
            elif isinstance(eval_, list):
                for item in eval_:
                    if isinstance(item, str) and item.strip():
                        explicit_emotions.add(_normalize_text(item))
        inferred_emotions = _detect_emotions(f"{display_stem} {' '.join(kw_list)} {desc}", merged_clusters)
        all_emotions = tuple(sorted(explicit_emotions | inferred_emotions))

        aliases: list[str] = []
        raw_prev = meta.get("previous_names")
        if isinstance(raw_prev, list):
            for p_name in raw_prev:
                if isinstance(p_name, str) and p_name.strip():
                    aliases.append(p_name.strip())

        entries.append(
            StickerEntry(
                name=name,
                stem=display_stem,
                path=path.resolve(),
                keywords=tuple(kw_list),
                description=desc,
                emotions=all_emotions,
                probability=prob,
                cooldown_seconds=cd_minutes * 60.0,
                alias_names=tuple(aliases),
            )
        )

    # 构建 BM25 字段加权倒排索引 + 情绪簇倒排索引
    n_docs = len(entries)
    doc_tfs: list[dict[str, float]] = []
    doc_lens: list[float] = []
    postings: dict[str, list[int]] = {}
    emotion_postings: dict[str, list[int]] = {}

    for doc_id, entry in enumerate(entries):
        tf: dict[str, float] = {}

        def _add_weighted(text_val: str, strong_w: float, uni_w: float) -> None:
            strong, uni = tokenize_zh_en(text_val)
            for tok in strong:
                tf[tok] = tf.get(tok, 0.0) + strong_w
            for tok in uni:
                tf[tok] = tf.get(tok, 0.0) + uni_w

        _add_weighted(entry.stem, 3.2, 1.4)
        for kw in entry.keywords:
            _add_weighted(kw, 2.6, 1.1)
        if entry.description:
            _add_weighted(entry.description, 1.5, 0.55)
        for emo in entry.emotions:
            emo_tok = "e:" + emo
            tf[emo_tok] = tf.get(emo_tok, 0.0) + 2.4
            emotion_postings.setdefault(emo, []).append(doc_id)

        doc_tfs.append(tf)
        doc_lens.append(sum(tf.values()) or 1.0)
        for tok in tf:
            postings.setdefault(tok, []).append(doc_id)

    avgdl = (sum(doc_lens) / n_docs) if n_docs > 0 else 1.0
    idf: dict[str, float] = {}
    inverted_index: dict[str, tuple[int, ...]] = {}
    for tok, doc_ids in postings.items():
        df = len(doc_ids)
        idf[tok] = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
        inverted_index[tok] = tuple(doc_ids)
    emotion_inverted = {emo: tuple(ids) for emo, ids in emotion_postings.items()}

    return _StickerIndex(
        folder=folder,
        fingerprint=fingerprint,
        enabled=True,
        default_probability=cfg["default_probability"],
        default_cooldown_seconds=float(cfg["default_cooldown_minutes"]) * 60.0,
        min_interval_seconds=float(cfg["min_interval_seconds"]),
        max_candidates=int(cfg["max_candidates"]),
        custom_clusters=merged_clusters,
        entries=tuple(entries),
        doc_tfs=tuple(doc_tfs),
        doc_lens=tuple(doc_lens),
        avgdl=avgdl,
        idf=idf,
        inverted_index=inverted_index,
        emotion_inverted=emotion_inverted,
    )


class StickerEngine:
    """线程安全的本地表情包检索引擎：mtime 缓存 + BM25 + 情绪簇倒排 + 冷却控制 + 短 ID 解析。"""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ):
        self._clock = clock
        self._rng = rng if rng is not None else random.Random()
        self._lock = threading.RLock()
        self._cache: dict[Path, _StickerIndex] = {}
        self._recent_used: dict[str, float] = {}
        self._last_any_sent: float | None = None
        self._rebuild_count: int = 0

    @property
    def rebuild_count(self) -> int:
        with self._lock:
            return self._rebuild_count

    def recent_snapshot(self) -> dict[str, float]:
        with self._lock:
            return dict(self._recent_used)

    def clear_cache(self, folder: Path | None = None) -> None:
        with self._lock:
            if folder is None:
                self._cache.clear()
            else:
                self._cache.pop(Path(folder).resolve(), None)

    def reset_cooldowns(self) -> None:
        with self._lock:
            self._recent_used.clear()
            self._last_any_sent = None

    def get_index(self, folder: Path) -> _StickerIndex | None:
        """获取或按 mtime 增量刷新目录索引。"""
        try:
            resolved = Path(folder).resolve()
        except OSError:
            return None
        fp = _folder_fingerprint(resolved)
        if fp is None:
            with self._lock:
                self._cache.pop(resolved, None)
            return None
        with self._lock:
            cached = self._cache.get(resolved)
            if cached is not None and cached.fingerprint == fp:
                return cached
        rebuilt = _build_index(resolved, fp)
        with self._lock:
            self._cache[resolved] = rebuilt
            self._rebuild_count += 1
        return rebuilt

    def _is_cooling(self, entry: StickerEntry, now: float, recent_map: Mapping[str, float]) -> bool:
        if entry.cooldown_seconds <= 0:
            return False
        keys = (_normalize_text(entry.name), *(_normalize_text(a) for a in entry.alias_names))
        for key in keys:
            last = recent_map.get(key)
            if last is not None and (now - last) < entry.cooldown_seconds:
                return True
        return False

    def mark_used(self, entry: StickerEntry | str, *, now: float | None = None) -> None:
        """线程安全地记录表情包使用时间，用于单图与全局冷却。"""
        ts = self._clock() if now is None else float(now)
        with self._lock:
            if isinstance(entry, StickerEntry):
                self._recent_used[_normalize_text(entry.name)] = ts
                for alias in entry.alias_names:
                    norm_a = _normalize_text(alias)
                    if norm_a:
                        self._recent_used[norm_a] = ts
            elif isinstance(entry, str) and entry.strip():
                self._recent_used[_normalize_text(entry)] = ts
            self._last_any_sent = ts

    def search_candidates(
        self,
        folder: Path,
        query: str,
        *,
        context_hint: str = "",
        limit: int = 18,
        proactive: bool = False,
        external_recent: Mapping[str, float] | None = None,
    ) -> StickerOffer:
        """结合 BM25 相关性、情绪簇倒排与冷却窗口，召回 Top-K 候选并分配短 ID。"""
        if not should_offer_sticker(query, proactive=proactive):
            return StickerOffer(folder=folder, empty_reason="用户要求纯文字回复")

        index = self.get_index(folder)
        if index is None:
            return StickerOffer(folder=folder, empty_reason="表情包目录不可用")
        if not index.enabled:
            return StickerOffer(folder=index.folder, empty_reason="规则已禁用表情包")
        if not index.entries:
            return StickerOffer(folder=index.folder, empty_reason="没有可用表情包")

        now = self._clock()
        with self._lock:
            if (
                index.min_interval_seconds > 0
                and self._last_any_sent is not None
                and (now - self._last_any_sent) < index.min_interval_seconds
            ):
                return StickerOffer(folder=index.folder, empty_reason="全局发图间隔冷却中")
            merged_recent = dict(self._recent_used)
        if external_recent:
            for k, ts in external_recent.items():
                nk = _normalize_text(str(k))
                prev = merged_recent.get(nk)
                if prev is None or ts > prev:
                    merged_recent[nk] = ts

        available_ids: list[int] = []
        for doc_id, entry in enumerate(index.entries):
            if not self._is_cooling(entry, now, merged_recent):
                available_ids.append(doc_id)

        if not available_ids:
            return StickerOffer(folder=index.folder, empty_reason="全部候选均在冷却窗口内")

        available_set = set(available_ids)
        combined_query = f"{query or ''} {context_hint or ''}".strip()
        norm_query = _normalize_text(combined_query)
        q_strong, q_uni = tokenize_zh_en(combined_query)
        q_emotions = _detect_emotions(combined_query, index.custom_clusters)

        # 计算每个可用文档的 BM25 + 情绪簇 + 精确关键词加分
        scores: dict[int, float] = {doc_id: 0.0 for doc_id in available_ids}

        # 1) BM25 词项打分（仅遍历倒排表命中文档，复杂度 O(hits)）
        query_term_weights: dict[str, float] = {}
        for tok in q_strong:
            query_term_weights[tok] = query_term_weights.get(tok, 0.0) + 1.0
        for tok in q_uni:
            query_term_weights[tok] = query_term_weights.get(tok, 0.0) + 0.35
        for emo in q_emotions:
            etok = "e:" + emo
            query_term_weights[etok] = query_term_weights.get(etok, 0.0) + 1.35

        for tok, q_weight in query_term_weights.items():
            postings = index.inverted_index.get(tok)
            if not postings:
                continue
            idf_val = index.idf.get(tok, 0.0)
            if idf_val <= 0.0:
                continue
            for doc_id in postings:
                if doc_id not in available_set:
                    continue
                tf = index.doc_tfs[doc_id].get(tok, 0.0)
                if tf <= 0.0:
                    continue
                dl = index.doc_lens[doc_id]
                denom = tf + BM25_K1 * (1.0 - BM25_B + BM25_B * (dl / index.avgdl))
                scores[doc_id] += q_weight * idf_val * (tf * (BM25_K1 + 1.0) / denom)

        # 2) 情绪簇倒排直接召回加分（解决用户说同义口语词但未命中原字面的情况）
        for emo in q_emotions:
            for doc_id in index.emotion_inverted.get(emo, ()):
                if doc_id in available_set:
                    scores[doc_id] += 1.6

        # 3) 精确关键词/文件名短语命中奖励
        if norm_query:
            for doc_id in available_ids:
                entry = index.entries[doc_id]
                best_kw_bonus = 0.0
                for kw in entry.keywords:
                    if kw and len(kw) >= 2 and kw in norm_query:
                        best_kw_bonus = max(best_kw_bonus, 2.5 + 0.4 * len(kw))
                if best_kw_bonus > 0.0:
                    scores[doc_id] += best_kw_bonus

        effective_limit = max(1, min(int(limit), index.max_candidates, len(available_ids)))
        ranked_all = sorted(
            available_ids,
            key=lambda i: (-scores[i], index.entries[i].name),
        )
        matched = [i for i in ranked_all if scores[i] > 0.0]
        unmatched = [i for i in ranked_all if scores[i] <= 0.0]

        # 高相关召回优先占大头，留少量多样性探索位（避免把整个 150 图库塞进 Prompt）
        if matched:
            relevance_cap = min(len(matched), max(effective_limit - 3, int(effective_limit * 0.8)))
            selected_ids = list(matched[:relevance_cap])
            remainder_pool = list(matched[relevance_cap:]) + list(unmatched)
            if len(selected_ids) < effective_limit and remainder_pool:
                self._rng.shuffle(remainder_pool)
                selected_ids.extend(remainder_pool[: effective_limit - len(selected_ids)])
        else:
            pool = list(unmatched)
            self._rng.shuffle(pool)
            selected_ids = pool[:effective_limit]

        # 按分数降序（保持 Top 相关在最前面，方便模型快速聚焦）并赋予紧凑短 ID #01..#K
        selected_ids.sort(key=lambda i: (-scores[i], index.entries[i].name))
        candidates = tuple(
            StickerCandidate(
                short_id=f"#{rank:02d}",
                entry=index.entries[doc_id],
                score=round(scores[doc_id], 4),
            )
            for rank, doc_id in enumerate(selected_ids, start=1)
        )
        return StickerOffer(candidates=candidates, folder=index.folder)

    def extract_and_resolve(
        self,
        raw_text: str,
        offer: StickerOffer | None,
        *,
        check_probability: bool = True,
        mark_used: bool = True,
    ) -> tuple[str, StickerEntry | None]:
        """剥离模型输出中的 <miku_sticker> 控制标签，并按短 ID/原文件名/模糊描述解析真实表情。"""
        text = raw_text or ""
        tokens = _STICKER_TAG_FULL_RE.findall(text)
        clean = _STICKER_TAG_ANY_RE.sub("", text).strip()
        if not tokens or offer is None or not offer.candidates:
            return clean, None

        chosen: StickerEntry | None = None
        for token in tokens:
            entry = offer.resolve(token)
            if entry is not None:
                chosen = entry
                break

        if chosen is None:
            return clean, None

        if check_probability and chosen.probability < 100:
            if self._rng.random() * 100.0 >= chosen.probability:
                return clean, None

        if mark_used:
            self.mark_used(chosen)
        return clean, chosen


def strip_sticker_tags(text: str) -> str:
    """无状态剥离所有闭合或未闭合的 <miku_sticker> 标签。"""
    return _STICKER_TAG_ANY_RE.sub("", text or "").strip()
