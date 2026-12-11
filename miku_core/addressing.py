# -*- coding: utf-8 -*-
"""统一用户称呼规范化与台词称呼温和替换（纯标准库，严禁导入 PySide6）。"""
from __future__ import annotations

import re
import threading
import unicodedata


DEFAULT_USER_ADDRESS = "你"
PRESET_USER_ADDRESSES: tuple[str, ...] = ("你", "Master")
MAX_USER_ADDRESS_LENGTH = 8

_TOKEN = "\x00ADDR\x00"
_RE_PLACEHOLDER = re.compile(r"\{(?:address|user)\}")
_RE_MASTER_WORD = re.compile(r"(?<![A-Za-z0-9_])Master(?![A-Za-z0-9_])")
_RE_MULTI_SPACE = re.compile(r"[ \t]+")

# 针对默认称呼「你」的温和呼语消解正则（消除「你，早上好」「早呀，你」等生硬病句）
_RE_START_VOCATIVE = re.compile(rf"^{re.escape(_TOKEN)}[，,、]+[ \t]*")
_RE_AFTER_STOP_VOCATIVE = re.compile(rf"(?<=[。？！?!～~…\n])[ \t]*{re.escape(_TOKEN)}[，,、]+[ \t]*")
_RE_MIDDLE_VOCATIVE = re.compile(rf"[，,][ \t]*{re.escape(_TOKEN)}[ \t]*[，,][ \t]*")
_RE_END_VOCATIVE = re.compile(rf"[，,、][ \t]*{re.escape(_TOKEN)}(?=[ \t]*(?:[。？！?!～~…♪♫♬\n]|$))")
_RE_PARTICLE_VOCATIVE = re.compile(
    rf"(?<=[呀啦呢哦哈啊吧嘛])[ \t]+{re.escape(_TOKEN)}(?=[ \t]*(?:[，,。？！?!～~…♪♫♬\n]|$))"
)
_RE_TOKEN_WITH_SPACES = re.compile(rf"([ \t]*){re.escape(_TOKEN)}([ \t]*)")

_LOCK = threading.RLock()
_CURRENT_ADDRESS = DEFAULT_USER_ADDRESS


def _is_cjk(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
    )


def _is_ascii_alnum(ch: str) -> bool:
    return bool(ch) and ch.isascii() and ch.isalnum()


def normalize_user_address(raw) -> str:
    """清洗控制字符与多余空白、截断至 1–8 字；空值或非法输入统一回退为「你」。"""
    if not isinstance(raw, str):
        return DEFAULT_USER_ADDRESS
    kept: list[str] = []
    for ch in raw:
        if ch in ("\r", "\n", "\t"):
            kept.append(" ")
            continue
        cat = unicodedata.category(ch)
        if cat.startswith("C") or not ch.isprintable():
            continue
        kept.append(ch)
    cleaned = _RE_MULTI_SPACE.sub(" ", "".join(kept)).strip()
    if not cleaned:
        return DEFAULT_USER_ADDRESS
    trimmed = cleaned[:MAX_USER_ADDRESS_LENGTH].strip()
    return trimmed if trimmed else DEFAULT_USER_ADDRESS


def current_user_address() -> str:
    """读取当前进程级生效的用户称呼（默认「你」）。"""
    with _LOCK:
        return _CURRENT_ADDRESS


def set_current_user_address(name) -> str:
    """设置当前进程级生效的用户称呼并返回规范化后的结果。"""
    global _CURRENT_ADDRESS
    normalized = normalize_user_address(name)
    with _LOCK:
        _CURRENT_ADDRESS = normalized
    return normalized


def _replace_tokens_preserving_spacing(text: str, replacement: str) -> str:
    """按中英文排版规则替换占位令牌：中文紧贴、英文词与汉字间保留单空格。"""
    left_ascii = _is_ascii_alnum(replacement[0])
    right_ascii = _is_ascii_alnum(replacement[-1])
    out: list[str] = []
    last_end = 0
    for match in _RE_TOKEN_WITH_SPACES.finditer(text):
        start, end = match.span()
        out.append(text[last_end:start])
        prev_ch = text[start - 1] if start > 0 else ""
        next_ch = text[end] if end < len(text) else ""

        need_left_space = (
            (left_ascii and _is_cjk(prev_ch))
            or (_is_ascii_alnum(prev_ch) and (left_ascii or bool(match.group(1))))
        )
        need_right_space = (
            (right_ascii and _is_cjk(next_ch))
            or (_is_ascii_alnum(next_ch) and (right_ascii or bool(match.group(2))))
        )
        if need_left_space:
            out.append(" ")
        out.append(replacement)
        if need_right_space:
            out.append(" ")
        last_end = end
    out.append(text[last_end:])
    return "".join(out)


def apply_user_address(text: str, address: str | None = None) -> str:
    """将台词中的称呼占位符或历史「Master」温和替换为目标称呼，避免生硬病句。"""
    if not isinstance(text, str) or not text:
        return "" if text is None else text

    has_placeholder = "{address}" in text or "{user}" in text
    has_master = "Master" in text
    if not has_placeholder and not has_master:
        return text

    target = current_user_address() if address is None else normalize_user_address(address)

    work = text
    if has_placeholder:
        work = _RE_PLACEHOLDER.sub(_TOKEN, work)
    if has_master:
        work = _RE_MASTER_WORD.sub(_TOKEN, work)
    if _TOKEN not in work:
        return text

    if target == DEFAULT_USER_ADDRESS:
        work = _RE_START_VOCATIVE.sub("", work)
        work = _RE_AFTER_STOP_VOCATIVE.sub("", work)
        work = _RE_MIDDLE_VOCATIVE.sub("，", work)
        work = _RE_END_VOCATIVE.sub("", work)
        work = _RE_PARTICLE_VOCATIVE.sub("", work)
        work = _replace_tokens_preserving_spacing(work, DEFAULT_USER_ADDRESS)
        work = work.replace("，，", "，").replace("，。", "。").replace("，！", "！").replace("，？", "？")
        return work.strip()

    work = _replace_tokens_preserving_spacing(work, target)
    return work.strip()


def address_prompt_guidance(address: str | None = None) -> str:
    """生成用于对话系统提示词的自然称呼说明（不鼓励每句机械重复）。"""
    target = current_user_address() if address is None else normalize_user_address(address)
    if target == DEFAULT_USER_ADDRESS:
        return "交谈时自然用「你」称呼对方即可，不刻意冠以头衔或生硬呼唤。"
    return f"平时可以称呼对方为「{target}」，在问候、安慰或特别时刻轻声唤出即可，不要每句话都机械重复。"
