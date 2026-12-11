"""LLM 流式分句切分器、保序并发 TTS 流水线调度器与真实声波口型同步辅助。

本模块仅依赖 Python 标准库，确保极速冷启动且可在无 Qt / 无硬件音频环境下独立测试。
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import dataclasses
import inspect
import math
from pathlib import Path
import re
import threading
from typing import Callable, Iterable

from miku_core.runtime_log import log_exception_throttled

# 强句界：遇到立即切出完整可朗读句
_STRONG_BREAK_CHARS = frozenset("。！？!?♪\n")
# 句末附着闭合符号（与上一句粘合，避免被孤立到下一句开头）
_TRAILING_CLOSERS = frozenset("。！？!?♪♫♬”’」』）】》\"')")
# 软句界：首句抢跑与超长句优雅断句优先切分点
_FIRST_EARLY_BREAK_CHARS = frozenset("，；,;")
_LONG_SOFT_BREAK_CHARS = frozenset("，；,;:：、")

_RE_READABLE_CHAR = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_RE_SPEECH_CHAR = re.compile(r"[\u4e00-\u9fffA-Za-z]")
_RE_MIKU_PAIRED_TAG = re.compile(r"<(miku_[a-zA-Z0-9_-]+)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_RE_MIKU_SELF_OR_ATTR_TAG = re.compile(
    r"<miku_[a-zA-Z0-9_-]+(?:\b|:)[^>]*/>"
    r"|<miku_emotion(?::[^>\s/]+|\s+[^>]*(?:name|value|emotion)\s*=\s*['\"]?[^'\">\s/]+['\"]?[^>]*)>",
    re.IGNORECASE,
)
_RE_MIKU_SINGLE_TAG = re.compile(r"</?miku_[a-zA-Z0-9_-]+(?:\b|:)[^>]*/?>", re.IGNORECASE)
_RE_MIKU_UNCLOSED_OPEN = re.compile(
    r"<miku_[a-zA-Z0-9_-]+(?:\s[^>]*)?>.*$",
    re.IGNORECASE | re.DOTALL,
)
_RE_MIKU_PARTIAL_HEAD = re.compile(
    r"</?(?:m(?:i(?:k(?:u(?:_[a-zA-Z0-9_-]*(?:[:\s][^>]*)?)?)?)?)?)?$",
    re.IGNORECASE,
)
_RE_CQ_CODE = re.compile(r"\[CQ:[^\]]*\]", re.IGNORECASE)
_RE_CQ_UNCLOSED = re.compile(r"\[CQ:[^\]]*$", re.IGNORECASE)
_RE_PAREN_URL = re.compile(r"\(\s*(?:https?://|www\.)[^)\s]+\s*\)", re.IGNORECASE)
_RE_PAREN_URL_PARTIAL = re.compile(
    r"\(\s*(?:(?:h(?:t(?:t(?:p(?:s?(?::(?:/(?:/[^\s)]*)?)?)?)?)?)?)?)|(?:w(?:w(?:w(?:\.[^\s)]*)?)?)?))?$",
    re.IGNORECASE,
)
_RE_BARE_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"'，。！？；：）】》]+", re.IGNORECASE)
_RE_URL_PARTIAL_TAIL = re.compile(
    r"(?:https?(?::(?:/(?:/[^\s<>\"'，。！？；：）】》]*)?)?)?|www(?:\.[^\s<>\"'，。！？；：）】》]*)?)$",
    re.IGNORECASE,
)
_RE_MD_MARKERS = re.compile(r"\*\*|__|~~|#+|`")
_RE_MUSIC_NOTES = re.compile(r"[♪♫♬]+")
_RE_MULTI_SPACE = re.compile(r"[ \t\r\f\v]+")
_RE_SPACE_BEFORE_CJK_PUNCT = re.compile(r"\s+([，。！？；：、])")
_RE_ASCII_WORD = re.compile(r"[A-Za-z0-9]")


def has_real_method(obj, name: str) -> bool:
    """安全判断对象是否真实实现了某方法，排除裸 unittest.mock.Mock 自动伪造的任意属性。"""
    if obj is None:
        return False
    if callable(getattr(type(obj), name, None)):
        return True
    inst_dict = getattr(obj, "__dict__", None)
    if isinstance(inst_dict, dict) and callable(inst_dict.get(name)):
        return True
    mock_methods = getattr(obj, "_mock_methods", None)
    if mock_methods is not None and name in mock_methods:
        return True
    mock_children = getattr(obj, "_mock_children", None)
    if isinstance(mock_children, dict) and name in mock_children:
        child = mock_children[name]
        if getattr(child, "side_effect", None) is not None:
            return True
        rv = getattr(child, "_mock_return_value", None)
        # unittest.mock._DEFAULT 的 repr 为 sentinel.DEFAULT；仅在测试显式配置了 return_value 时视为真实方法
        if rv is not None and repr(rv) != "sentinel.DEFAULT":
            return True
    return False


def _readable_len(text: str) -> int:
    return len(_RE_READABLE_CHAR.findall(text))


def _has_speech_char(text: str) -> bool:
    return bool(_RE_SPEECH_CHAR.search(text))


def _is_digit_comma(text: str, idx: int) -> bool:
    return (
        text[idx] == ","
        and 0 < idx < len(text) - 1
        and text[idx - 1].isdigit()
        and text[idx + 1].isdigit()
    )


def _strip_code_fences(raw: str, *, final: bool) -> str:
    """按游标剔除完整围栏代码块，流式未闭合代码块提前截断防代码正文泄入 TTS。"""
    out: list[str] = []
    pos = 0
    n = len(raw)
    while pos < n:
        fence = raw.find("```", pos)
        if fence < 0:
            tail = raw[pos:]
            if not final:
                # 扣留尾部 1-2 个反引号，防止刚好被拆成 `` + ` 时提前释放
                if tail.endswith("``"):
                    tail = tail[:-2]
                elif tail.endswith("`"):
                    tail = tail[:-1]
            out.append(tail)
            break
        out.append(raw[pos:fence])
        close = raw.find("```", fence + 3)
        if close < 0:
            # 未闭合代码块：无论流式还是结束态，都不朗读围栏内部代码
            break
        out.append("\n")
        pos = close + 3
    return "".join(out)


def _sanitize_stream(raw: str, *, final: bool) -> str:
    """将流式可见文本净化为单调增长的安全文本流，剔除代码块、URL、miku 标签与 Markdown 噪声。"""
    if not raw:
        return ""
    text = _strip_code_fences(raw, final=final)

    # 1) 剥离 <miku_*> 标签（含自闭合/冒号单标签与流式未闭合标签扣留）
    text = _RE_MIKU_PAIRED_TAG.sub(" ", text)
    text = _RE_MIKU_SELF_OR_ATTR_TAG.sub(" ", text)
    m_open = _RE_MIKU_UNCLOSED_OPEN.search(text)
    if m_open is not None:
        text = text[: m_open.start()]
    text = _RE_MIKU_SINGLE_TAG.sub(" ", text)
    if not final:
        m_head = _RE_MIKU_PARTIAL_HEAD.search(text)
        if m_head is not None:
            text = text[: m_head.start()]

    # 2) 剥离 [CQ:...] 码
    text = _RE_CQ_CODE.sub(" ", text)
    if not final:
        m_cq = _RE_CQ_UNCLOSED.search(text)
        if m_cq is not None:
            text = text[: m_cq.start()]

    # 3) 剥离 Markdown 链接目标 (https://...) 与裸 URL（保持方括号前缀单调无回退）
    text = _RE_PAREN_URL.sub(" ", text)
    if not final:
        m_pu = _RE_PAREN_URL_PARTIAL.search(text)
        if m_pu is not None:
            text = text[: m_pu.start()]
        m_url = _RE_URL_PARTIAL_TAIL.search(text)
        if m_url is not None:
            text = text[: m_url.start()]
    text = _RE_BARE_URL.sub(" ", text)

    # 4) 剥离 Markdown 行内标记；流式模式下扣留尾部单个可能成对的 */_/~/#
    text = _RE_MD_MARKERS.sub("", text)
    if not final and text and text[-1] in "*_~#":
        text = text[:-1]

    return text


def _clean_sentence(text: str) -> str:
    """对切出的单个候选句做最终朗读清洗：去除音符/孤立括号、折叠空白，无可读语义时返回空串。"""
    s = _RE_MUSIC_NOTES.sub("", text)
    s = s.replace("[", "").replace("]", "")
    s = s.replace("\n", " ")
    s = _RE_MULTI_SPACE.sub(" ", s).strip()
    s = _RE_SPACE_BEFORE_CJK_PUNCT.sub(r"\1", s)
    if not s or not _has_speech_char(s):
        return ""
    return s


def _join_clauses(prev: str, curr: str) -> str:
    """将合并后的短句自然拼接，避免中文字词硬粘连或产生多余空格。"""
    if not prev:
        return curr
    if not curr:
        return prev
    last_ch = prev[-1]
    if last_ch in "。！？!?，；,;:：、":
        return prev + curr
    if _RE_ASCII_WORD.match(last_ch) and _RE_ASCII_WORD.match(curr[0]):
        return f"{prev} {curr}"
    return f"{prev}，{curr}"


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i] == b[i]:
        i += 1
    return i


class SentenceStreamSplitter:
    """面向 LLM 流式输出的低延迟分句器。

    特性：
    - 自动剥离 Markdown 代码块、URL、`<miku_*>` 标签与纯符号；
    - 遇到 `。！？!?♪\\n` 立即切出完整可朗读句；
    - 首句抢跑优化：首句尚未遇到句末标点、但已累积 >= `first_early_chars`（默认 18）个可读字符
      且出现 `，；,` 时，立即提前切出首句开播，压低 TTFA；
    - 后续句合批控制：极短碎句（< `min_subsequent_chars`，默认 10 字）自动与下一句合并；
      过长无标点句（> `max_sentence_chars`，默认 68 字）按逗号/空格优雅断句。
    """

    def __init__(
        self,
        *,
        first_early_chars: int = 18,
        first_early_min_clause: int = 8,
        min_subsequent_chars: int = 10,
        max_sentence_chars: int = 68,
    ):
        self.first_early_chars = max(6, int(first_early_chars))
        self.first_early_min_clause = max(4, min(self.first_early_chars, int(first_early_min_clause)))
        self.min_subsequent_chars = max(1, int(min_subsequent_chars))
        self.max_sentence_chars = max(24, int(max_sentence_chars))
        self._last_raw = ""
        self._last_clean = ""
        self._buffer = ""
        self._short_buf = ""
        self._emitted_count = 0

    def reset(self) -> None:
        """重置全部分句游标与合批缓冲。"""
        self._last_raw = ""
        self._last_clean = ""
        self._buffer = ""
        self._short_buf = ""
        self._emitted_count = 0

    def _append_clean_delta(self, clean_stream: str) -> None:
        if not clean_stream:
            return
        if not self._last_clean:
            self._buffer += clean_stream
            self._last_clean = clean_stream
            return
        if clean_stream.startswith(self._last_clean):
            delta = clean_stream[len(self._last_clean) :]
            if delta:
                self._buffer += delta
            self._last_clean = clean_stream
            return
        # 上游极少数情况重写了尾部（例如后处理移除已剥离标签或空白）：仅追加超出已消费长度的增量，防重复朗读
        lcp = _common_prefix_len(self._last_clean, clean_stream)
        if len(clean_stream) > len(self._last_clean) and lcp >= min(len(self._last_clean), 4):
            self._buffer += clean_stream[len(self._last_clean) :]
            self._last_clean = clean_stream
        elif lcp == 0 and len(clean_stream) > len(self._last_clean):
            self._buffer += clean_stream[len(self._last_clean) :]
            self._last_clean = clean_stream

    def _split_overlong_text(self, text: str) -> list[str]:
        """将超过 max_sentence_chars 的完整文本按逗号/空格优雅拆分为多段可读句。"""
        rem = text
        pieces: list[str] = []
        while _readable_len(rem) > self.max_sentence_chars:
            head, tail = self._cut_overlong_once(rem)
            cleaned = _clean_sentence(head)
            if cleaned:
                pieces.append(cleaned)
            rem = tail
        tail_clean = _clean_sentence(rem)
        if tail_clean:
            pieces.append(tail_clean)
        return pieces

    def _cut_overlong_once(self, text: str) -> tuple[str, str]:
        """在不超过 max_sentence_chars 个可读字符范围内寻找最佳逗号/空格断点。"""
        readable = 0
        max_idx = len(text)
        best_punct = -1
        best_space = -1
        min_break_readable = max(12, self.max_sentence_chars // 3)
        for i, ch in enumerate(text):
            if _RE_READABLE_CHAR.match(ch):
                readable += 1
            if ch in _LONG_SOFT_BREAK_CHARS and not _is_digit_comma(text, i):
                if readable >= min_break_readable:
                    best_punct = i + 1
            elif ch.isspace() and readable >= min_break_readable:
                best_space = i + 1
            if readable >= self.max_sentence_chars:
                max_idx = i + 1
                break
        if best_punct > 0:
            cut = best_punct
        elif best_space > 0:
            cut = best_space
        else:
            cut = max_idx
        return text[:cut], text[cut:]

    def _accept_sentence(self, raw_piece: str, out: list[str], *, force_emit: bool = False) -> None:
        cleaned = _clean_sentence(raw_piece)
        if not cleaned:
            return

        # 首句优先压低 TTFA：一旦有合法句界或抢跑句，立即发出不等待合批
        if self._emitted_count == 0:
            if _readable_len(cleaned) > self.max_sentence_chars:
                chunks = self._split_overlong_text(cleaned)
            else:
                chunks = [cleaned]
            for ch in chunks:
                out.append(ch)
                self._emitted_count += 1
            return

        # 后续句合批控制：极短碎句（< min_subsequent_chars）先暂存并与下一句合并
        if self._short_buf:
            merged = _join_clauses(self._short_buf, cleaned)
            if _readable_len(merged) <= self.max_sentence_chars:
                self._short_buf = ""
                candidate = merged
            else:
                out.append(self._short_buf)
                self._emitted_count += 1
                self._short_buf = ""
                candidate = cleaned
        else:
            candidate = cleaned

        cand_len = _readable_len(candidate)
        if not force_emit and cand_len < self.min_subsequent_chars:
            self._short_buf = candidate
            return

        if cand_len > self.max_sentence_chars:
            for ch in self._split_overlong_text(candidate):
                out.append(ch)
                self._emitted_count += 1
        else:
            out.append(candidate)
            self._emitted_count += 1

    def _extract_strong_sentences(self, out: list[str]) -> None:
        while self._buffer:
            cut = -1
            for i, ch in enumerate(self._buffer):
                if ch in _STRONG_BREAK_CHARS:
                    end = i + 1
                    while end < len(self._buffer) and self._buffer[end] in _TRAILING_CLOSERS:
                        end += 1
                    cut = end
                    break
            if cut < 0:
                break
            piece = self._buffer[:cut]
            self._buffer = self._buffer[cut:]
            self._accept_sentence(piece, out, force_emit=False)

    def _try_first_early_split(self, out: list[str]) -> None:
        if self._emitted_count != 0 or not self._buffer:
            return
        if _readable_len(self._buffer) < self.first_early_chars:
            return
        readable = 0
        best_cut = -1
        for i, ch in enumerate(self._buffer):
            if _RE_READABLE_CHAR.match(ch):
                readable += 1
            if ch in _FIRST_EARLY_BREAK_CHARS and not _is_digit_comma(self._buffer, i):
                if readable >= self.first_early_min_clause:
                    best_cut = i + 1
        if best_cut > 0:
            piece = self._buffer[:best_cut]
            self._buffer = self._buffer[best_cut:]
            self._accept_sentence(piece, out, force_emit=True)

    def _extract_overlong_buffer(self, out: list[str]) -> None:
        while _readable_len(self._buffer) > self.max_sentence_chars:
            head, tail = self._cut_overlong_once(self._buffer)
            self._buffer = tail
            self._accept_sentence(head, out, force_emit=True)

    def feed(self, full_visible_text: str) -> list[str]:
        """喂入当前累积可见文本，返回本次新切出的可朗读句子列表。"""
        if not isinstance(full_visible_text, str) or not full_visible_text:
            return []
        self._last_raw = full_visible_text
        clean_stream = _sanitize_stream(full_visible_text, final=False)
        self._append_clean_delta(clean_stream)

        emitted: list[str] = []
        self._extract_strong_sentences(emitted)
        self._try_first_early_split(emitted)
        self._extract_overlong_buffer(emitted)
        return emitted

    def flush(self, final_text: str | None = None) -> list[str]:
        """结束冲刷：结算尾部挂起字符、未满合批短句与剩余文本。"""
        raw = self._last_raw if final_text is None else str(final_text or "")
        if raw:
            self._last_raw = raw
            clean_stream = _sanitize_stream(raw, final=True)
            self._append_clean_delta(clean_stream)

        emitted: list[str] = []
        self._extract_strong_sentences(emitted)

        tail_raw = self._buffer
        self._buffer = ""
        tail_clean = _clean_sentence(tail_raw)
        if tail_clean:
            self._accept_sentence(tail_clean, emitted, force_emit=True)

        if self._short_buf:
            leftover = self._short_buf
            self._short_buf = ""
            if _readable_len(leftover) > self.max_sentence_chars:
                for ch in self._split_overlong_text(leftover):
                    emitted.append(ch)
                    self._emitted_count += 1
            else:
                emitted.append(leftover)
                self._emitted_count += 1
        return emitted


class StreamingTtsSession:
    """带单调代数锁、并发限流（本机=1 / API=2）与严格保序交付的流式 TTS 调度器。"""

    def __init__(
        self,
        *,
        synthesize_fn: Callable,
        on_sentence_audio: Callable[[int, int, str, str], None],
        on_interrupt: Callable[[str], None] | None = None,
        mode_provider: Callable[[], str] | None = None,
        local_max_workers: int = 1,
        api_max_workers: int = 2,
    ):
        self._synthesize_fn = synthesize_fn
        self._on_sentence_audio = on_sentence_audio
        self._on_interrupt = on_interrupt
        self._mode_provider = mode_provider
        self._local_max_workers = max(1, int(local_max_workers))
        self._api_max_workers = max(1, int(api_max_workers))
        self._synth_accepts_ctx = self._detect_synth_arity(synthesize_fn)

        self._lock = threading.Lock()
        self._deliver_lock = threading.Lock()
        self._closed = False
        self._turn_gen = 0
        self._active_turn_id = None
        self._active_turn_open = False
        self._active_source = "chat"
        self._active_mode = "local"
        self._active_meta: dict = {}
        self._next_seq = 0
        self._next_deliver_seq = 0
        self._ready: dict[int, tuple[str, str] | None] = {}
        self._pending_futures: list[Future] = []
        self._local_executor: ThreadPoolExecutor | None = None
        self._api_executor: ThreadPoolExecutor | None = None

    @staticmethod
    def _detect_synth_arity(fn: Callable) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return True
        pos = [
            p for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        return has_varargs or len(pos) >= 2

    @property
    def current_gen(self) -> int:
        with self._lock:
            return self._turn_gen

    @property
    def active_turn_id(self):
        with self._lock:
            return self._active_turn_id

    @property
    def active_mode(self) -> str:
        with self._lock:
            return self._active_mode

    def max_workers_for_mode(self, mode: str | None = None) -> int:
        eff = (mode or self._active_mode or "local").strip().lower()
        return self._api_max_workers if eff == "api" else self._local_max_workers

    def is_gen_active(self, turn_gen: int) -> bool:
        with self._lock:
            return (not self._closed) and int(turn_gen) == self._turn_gen and self._turn_gen > 0

    def _resolve_mode(self, mode: str | None) -> str:
        raw = mode
        if raw is None and callable(self._mode_provider):
            try:
                raw = self._mode_provider()
            except Exception:
                raw = "local"
        val = str(raw or "local").strip().lower()
        return "api" if val == "api" else "local"

    def _get_executor_locked(self, mode: str) -> ThreadPoolExecutor:
        if mode == "api":
            if self._api_executor is None:
                self._api_executor = ThreadPoolExecutor(
                    max_workers=self._api_max_workers,
                    thread_name_prefix="MikuStreamTTS-Api",
                )
            return self._api_executor
        if self._local_executor is None:
            self._local_executor = ThreadPoolExecutor(
                max_workers=self._local_max_workers,
                thread_name_prefix="MikuStreamTTS-Local",
            )
        return self._local_executor

    @staticmethod
    def _cancel_futures(futures: list[Future]) -> None:
        for fut in futures:
            try:
                fut.cancel()
            except Exception as exc:
                log_exception_throttled("speech_pipeline", "cancel_future", exc, context="取消语音合成任务失败")

    def start_turn(
        self,
        turn_id,
        *,
        source: str = "chat",
        mode: str | None = None,
        meta: dict | None = None,
    ) -> int:
        """立即打断上一回合，开启全新单调 turn_gen。"""
        eff_mode = self._resolve_mode(mode)
        stale_futures: list[Future] = []
        had_prev = False
        with self._lock:
            if self._closed:
                return 0
            had_prev = self._active_turn_open or bool(self._pending_futures) or bool(self._ready)
            self._turn_gen += 1
            gen = self._turn_gen
            self._active_turn_id = turn_id
            self._active_turn_open = True
            self._active_source = str(source or "chat")
            self._active_mode = eff_mode
            self._active_meta = dict(meta or {})
            self._next_seq = 0
            self._next_deliver_seq = 0
            self._ready.clear()
            stale_futures, self._pending_futures = self._pending_futures, []

        self._cancel_futures(stale_futures)
        if had_prev and callable(self._on_interrupt):
            try:
                self._on_interrupt("new_turn")
            except Exception as exc:
                log_exception_throttled("speech_pipeline", "on_interrupt_new_turn", exc, context="新轮次语音打断回调异常")
        return gen

    def update_turn_meta(self, turn_gen: int, **updates) -> bool:
        """在不打断当前回合的前提下增量补充本轮元数据（如流式首块刚解析到的 emotion）。"""
        if not updates:
            return False
        with self._lock:
            if self._closed or int(turn_gen) != self._turn_gen or self._turn_gen <= 0:
                return False
            self._active_meta.update(updates)
            return True

    def push_sentences(self, turn_gen: int, sentences: Iterable[str] | str) -> int:
        """向当前回合投入新切出的句子，按 local=1 / api=2 并发合成并严格按 seq 保序交付。"""
        if isinstance(sentences, str):
            items = [sentences]
        else:
            items = list(sentences or ())
        cleaned_items = [str(s).strip() for s in items if isinstance(s, str) and s.strip()]
        if not cleaned_items:
            return 0

        submitted = 0
        with self._lock:
            if self._closed or int(turn_gen) != self._turn_gen or self._turn_gen <= 0:
                return 0
            executor = self._get_executor_locked(self._active_mode)
            turn_id = self._active_turn_id
            source = self._active_source
            mode = self._active_mode
            meta = dict(self._active_meta)
            for text in cleaned_items:
                seq = self._next_seq
                self._next_seq += 1
                ctx = {
                    "turn_id": turn_id,
                    "turn_gen": int(turn_gen),
                    "seq": seq,
                    "source": source,
                    "mode": mode,
                    "meta": meta,
                }
                try:
                    fut = executor.submit(self._run_sentence, int(turn_gen), seq, text, ctx)
                except RuntimeError:
                    break
                self._pending_futures.append(fut)
                submitted += 1
        return submitted

    def _run_sentence(self, turn_gen: int, seq: int, text: str, ctx: dict) -> None:
        if not self.is_gen_active(turn_gen):
            return
        audio_path = ""
        try:
            res = self._synthesize_fn(text, ctx) if self._synth_accepts_ctx else self._synthesize_fn(text)
            if isinstance(res, Path):
                audio_path = str(res)
            elif isinstance(res, str):
                audio_path = res.strip()
        except Exception:
            audio_path = ""

        with self._lock:
            if self._closed or turn_gen != self._turn_gen:
                return
            self._ready[seq] = (audio_path, text) if audio_path else None

        self._drain_ready(turn_gen)

    def _drain_ready(self, turn_gen: int) -> None:
        with self._deliver_lock:
            while True:
                with self._lock:
                    if self._closed or turn_gen != self._turn_gen:
                        return
                    if self._next_deliver_seq not in self._ready:
                        return
                    seq = self._next_deliver_seq
                    item = self._ready.pop(seq)
                    self._next_deliver_seq += 1
                if item is not None:
                    audio_path, text = item
                    try:
                        self._on_sentence_audio(turn_gen, seq, audio_path, text)
                    except Exception as exc:
                        log_exception_throttled("speech_pipeline", "on_sentence_audio", exc, context="逐句语音就绪回调异常")

    def interrupt(self, reason: str = "", *, notify: bool = True) -> int:
        """Barge-in 随时打断：递增代数、取消待合成任务、清空保序缓存并立即通知中断播放器。"""
        stale_futures: list[Future] = []
        with self._lock:
            self._turn_gen += 1
            gen = self._turn_gen
            self._active_turn_id = None
            self._active_turn_open = False
            self._active_meta.clear()
            self._next_seq = 0
            self._next_deliver_seq = 0
            self._ready.clear()
            stale_futures, self._pending_futures = self._pending_futures, []

        self._cancel_futures(stale_futures)
        if notify and callable(self._on_interrupt):
            try:
                self._on_interrupt(str(reason or ""))
            except Exception as exc:
                log_exception_throttled("speech_pipeline", "on_interrupt", exc, context="语音打断回调异常")
        return gen

    def close(self) -> None:
        """优雅停止后台合成线程池并作废一切在途与排队任务。"""
        stale_futures: list[Future] = []
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._turn_gen += 1
            self._active_turn_id = None
            self._active_turn_open = False
            self._active_meta.clear()
            self._next_seq = 0
            self._next_deliver_seq = 0
            self._ready.clear()
            stale_futures, self._pending_futures = self._pending_futures, []
            executors = (self._local_executor, self._api_executor)
            self._local_executor = None
            self._api_executor = None

        self._cancel_futures(stale_futures)
        for ex in executors:
            if ex is not None:
                try:
                    ex.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    ex.shutdown(wait=False)
                except Exception as exc:
                    log_exception_throttled("speech_pipeline", "executor_shutdown", exc, context="关闭语音合成线程池失败")


def _set_pose_audio_mouth(pet, *, mouth_open: float | None, mouth_from_audio: bool) -> None:
    pose = getattr(pet, "pose", None)
    if pose is None:
        return
    if dataclasses.is_dataclass(pose):
        fields = getattr(pose, "__dataclass_fields__", {})
        if "mouth_from_audio" in fields:
            if mouth_open is None:
                if getattr(pose, "mouth_from_audio", False) is not False:
                    pet.pose = dataclasses.replace(pose, mouth_from_audio=False)
            else:
                pet.pose = dataclasses.replace(
                    pose,
                    mouth_open=mouth_open,
                    mouth_from_audio=bool(mouth_from_audio),
                )
            return
        if mouth_open is not None:
            new_pose = dataclasses.replace(pose, mouth_open=mouth_open)
            object.__setattr__(new_pose, "mouth_from_audio", bool(mouth_from_audio))
            pet.pose = new_pose
        elif getattr(pose, "mouth_from_audio", None) is not False:
            object.__setattr__(pose, "mouth_from_audio", False)
        return
    if mouth_open is not None:
        pose.mouth_open = mouth_open
    pose.mouth_from_audio = bool(mouth_from_audio)


def sync_pet_audio_mouth(pet, now: float) -> bool:
    """将播放器的真实声波口型包络实时同步至 Pet.pose 与 controller.voice_until。

    - 播放中且存在有效 `current_mouth_level()`：写入 `pose.mouth_open`、`pose.mouth_from_audio = True`，
      并保活 `controller.voice_until`；
    - 播放结束且无活跃音频：置 `pose.mouth_from_audio = False`，并及时结束已由真实声波托管的 `voice_until`；
    - 旧版 MCI 播放器或单元测试裸 Mock 自动无损降级，不破坏原有定时口型逻辑。
    """
    controller = getattr(pet, "controller", None)
    player = getattr(controller, "player", None) if controller is not None else None

    level: float | None = None
    if has_real_method(player, "current_mouth_level"):
        try:
            raw = player.current_mouth_level()
        except Exception:
            raw = None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw):
            level = max(0.0, min(1.0, float(raw)))

    if level is not None:
        _set_pose_audio_mouth(pet, mouth_open=level, mouth_from_audio=True)
        if controller is not None:
            cur_until = float(getattr(controller, "voice_until", 0.0) or 0.0)
            controller.voice_until = max(cur_until, float(now) + 0.35)
            setattr(pet, "_audio_mouth_live", True)
        return True

    _set_pose_audio_mouth(pet, mouth_open=None, mouth_from_audio=False)
    if controller is not None and player is not None and has_real_method(player, "is_playing"):
        try:
            playing = bool(player.is_playing())
        except Exception:
            playing = False
        if playing:
            cur_until = float(getattr(controller, "voice_until", 0.0) or 0.0)
            controller.voice_until = max(cur_until, float(now) + 0.25)
            setattr(pet, "_audio_mouth_live", True)
        elif getattr(pet, "_audio_mouth_live", False):
            setattr(pet, "_audio_mouth_live", False)
            controller.voice_until = 0.0
    elif getattr(pet, "_audio_mouth_live", False):
        setattr(pet, "_audio_mouth_live", False)
        if controller is not None:
            controller.voice_until = 0.0
    return False
