# -*- coding: utf-8 -*-
"""Windows COM / WASAPI / Media Foundation 共用纯 ctypes 底层封装（零 PySide6 依赖）。"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import os
import uuid

from miku_core.runtime_log import log_exception_throttled

S_OK = 0
S_FALSE = 1
COINIT_MULTITHREADED = 0x0
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
CLSCTX_ALL = 23


class GUID(ctypes.Structure):
    """标准 16 字节 Windows GUID 结构体。"""

    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class WAVEFORMATEX(ctypes.Structure):
    """18 字节紧凑对齐的 Windows WAVEFORMATEX 结构体。"""

    _pack_ = 1
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    """40 字节紧凑对齐的 Windows WAVEFORMATEXTENSIBLE 结构体。"""

    _pack_ = 1
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", ctypes.c_uint16),
        ("dwChannelMask", ctypes.c_uint32),
        ("SubFormat", GUID),
    ]


def make_guid(text: str) -> GUID:
    """将标准 UUID / 花括号 GUID 字符串转为 Windows 小端 GUID 实例。"""
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


def com_method(ptr, index: int, restype, *argtypes):
    """按 vtable 槽位索引绑定 COM 接口方法调用原型。"""
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])


def com_release(ptr) -> None:
    """安全调用 IUnknown::Release（vtable 槽位 2）并将指针清零。"""
    if ptr is not None and getattr(ptr, "value", None):
        try:
            com_method(ptr, 2, ctypes.c_ulong)(ptr)
        except Exception as exc:
            log_exception_throttled(
                "win_com",
                "com_release",
                exc,
                context="释放 COM 接口指针 IUnknown::Release 失败",
                interval=60.0,
            )
        ptr.value = None


def com_query(ptr, iid: GUID):
    """调用 IUnknown::QueryInterface（vtable 槽位 0）；成功返回新接口指针，否则返回 None。"""
    out = ctypes.c_void_p()
    hr = com_method(
        ptr, 0, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
    )(ptr, ctypes.byref(iid), ctypes.byref(out))
    if hr == S_OK and out.value:
        return out
    return None


def load_ole32():
    """加载并配置 ole32.dll 常用 COM 原型；非 Windows 或加载失败返回 None。"""
    if os.name != "nt":
        return None
    try:
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long
        return ole32
    except OSError:
        return None


@contextmanager
def com_mta_scope(ole32):
    """进入多线程套间（MTA）COM 作用域，yield (ok, hr) 并在退出时配对反初始化。

    - ole32 为 None：yield (False, -1)，不调用 CoUninitialize；
    - S_OK(0) / S_FALSE(1)（任意 hr >= 0）：ok=True，退出时必定配对调用 CoUninitialize；
    - RPC_E_CHANGED_MODE(-2147417850)：线程已按其他套间初始化，仍允许后续 COM 调用，
      ok=True，退出时不调用 CoUninitialize；
    - 其他负 HRESULT：ok=False，退出时不调用 CoUninitialize。
    """
    if ole32 is None:
        yield False, -1
        return
    hr = int(ole32.CoInitializeEx(None, COINIT_MULTITHREADED))
    need_uninit = hr >= 0
    ok = need_uninit or (hr == RPC_E_CHANGED_MODE)
    try:
        yield ok, hr
    finally:
        if need_uninit:
            try:
                ole32.CoUninitialize()
            except Exception as exc:
                log_exception_throttled(
                    "win_com",
                    "co_uninitialize",
                    exc,
                    context="COM MTA 作用域 CoUninitialize 失败",
                    interval=60.0,
                )


__all__ = (
    "S_OK",
    "S_FALSE",
    "COINIT_MULTITHREADED",
    "RPC_E_CHANGED_MODE",
    "CLSCTX_ALL",
    "GUID",
    "WAVEFORMATEX",
    "WAVEFORMATEXTENSIBLE",
    "make_guid",
    "com_method",
    "com_release",
    "com_query",
    "load_ole32",
    "com_mta_scope",
)
