# -*- coding: utf-8 -*-
"""Windows WinMM / Kernel32 / Media Foundation 纯 ctypes ABI 结构体、常量与惰性 DLL 加载器（零 PySide6）。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
import threading
from typing import Any

from miku_core.win_com_utils import (
    COINIT_MULTITHREADED as _COINIT_MULTITHREADED,
    GUID as _GUID,
    RPC_E_CHANGED_MODE as _RPC_E_CHANGED_MODE,
    WAVEFORMATEX as _WAVEFORMATEX,
    com_method as _com_method,
    com_release as _com_release,
    load_ole32,
    make_guid as _make_guid,
)

IS_WINDOWS = os.name == "nt"

# ---- Win32 / WinMM 常量 ----
_WAVE_MAPPER = 0xFFFFFFFF
_WAVE_FORMAT_PCM = 1
_CALLBACK_EVENT = 0x00050000
_WHDR_DONE = 0x00000001
_TIME_MS = 0x0001
_TIME_SAMPLES = 0x0002
_TIME_BYTES = 0x0004
_WAIT_OBJECT_0 = 0x00000000

# ---- Media Foundation 常量与 GUID ----
_MF_VERSION = 0x00020070
_MFSTARTUP_LITE = 0x1
_MF_SOURCE_READER_ALL_STREAMS = 0xFFFFFFFE
_MF_SOURCE_READER_FIRST_AUDIO_STREAM = 0xFFFFFFFD
_MF_SOURCE_READERF_ENDOFSTREAM = 0x00000002
_MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED = 0x00000020

_MF_MT_MAJOR_TYPE = _make_guid("{48eba18e-f8c9-4687-bf11-0a74c9f96a8f}")
_MF_MT_SUBTYPE = _make_guid("{f7e34c9a-42e8-4714-b74b-cb29d72c35e5}")
_MFMediaType_Audio = _make_guid("{73647561-0000-0010-8000-00AA00389B71}")
_MFAudioFormat_PCM = _make_guid("{00000001-0000-0010-8000-00AA00389B71}")
_MF_MT_AUDIO_NUM_CHANNELS = _make_guid("{37e48bf5-645e-4c5b-89de-ada9e29b696a}")
_MF_MT_AUDIO_SAMPLES_PER_SECOND = _make_guid("{5faeeae7-0290-4c31-9e8a-c534f68d9dba}")
_MF_MT_AUDIO_BITS_PER_SAMPLE = _make_guid("{f2deb57f-40fa-4764-aa33-ed4f2d1ff669}")


class _WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


class _MMTIME_U(ctypes.Union):
    _fields_ = [
        ("ms", wintypes.DWORD),
        ("sample", wintypes.DWORD),
        ("cb", wintypes.DWORD),
        ("ticks", wintypes.DWORD),
        ("smpte", ctypes.c_ubyte * 8),
        ("midi", wintypes.DWORD),
    ]


class _MMTIME(ctypes.Structure):
    _fields_ = [
        ("wType", wintypes.UINT),
        ("u", _MMTIME_U),
    ]


_DLL_LOCK = threading.Lock()
_DLLS: dict[str, Any] = {}


def resolve_facade_attr(name: str, default):
    """优先从根目录兼容门面 native_audio 解析符号，确保单元测试 patch.object(native_audio, ...) 穿透生效。"""
    facade = sys.modules.get("native_audio")
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)
    return default


def _get_win32_apis() -> tuple[Any, Any] | None:
    """惰性加载并缓存 winmm / kernel32 API 原型，非 Windows 安全返回 None。"""
    if not resolve_facade_attr("IS_WINDOWS", IS_WINDOWS):
        return None
    cached = _DLLS.get("winmm_bundle")
    if cached is not None:
        return cached
    with _DLL_LOCK:
        cached = _DLLS.get("winmm_bundle")
        if cached is not None:
            return cached
        try:
            winmm = ctypes.WinDLL("winmm")
            kernel32 = ctypes.WinDLL("kernel32")
        except OSError:
            return None

        # waveOut
        winmm.waveOutGetNumDevs.argtypes = []
        winmm.waveOutGetNumDevs.restype = wintypes.UINT
        winmm.waveOutOpen.argtypes = [
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.UINT,
            ctypes.POINTER(_WAVEFORMATEX),
            ctypes.c_size_t,
            ctypes.c_size_t,
            wintypes.DWORD,
        ]
        winmm.waveOutOpen.restype = wintypes.UINT
        winmm.waveOutPrepareHeader.argtypes = [wintypes.HANDLE, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveOutPrepareHeader.restype = wintypes.UINT
        winmm.waveOutWrite.argtypes = [wintypes.HANDLE, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveOutWrite.restype = wintypes.UINT
        winmm.waveOutUnprepareHeader.argtypes = [wintypes.HANDLE, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveOutUnprepareHeader.restype = wintypes.UINT
        winmm.waveOutReset.argtypes = [wintypes.HANDLE]
        winmm.waveOutReset.restype = wintypes.UINT
        winmm.waveOutClose.argtypes = [wintypes.HANDLE]
        winmm.waveOutClose.restype = wintypes.UINT
        winmm.waveOutGetPosition.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MMTIME), wintypes.UINT]
        winmm.waveOutGetPosition.restype = wintypes.UINT

        # waveIn
        winmm.waveInGetNumDevs.argtypes = []
        winmm.waveInGetNumDevs.restype = wintypes.UINT
        winmm.waveInOpen.argtypes = [
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.UINT,
            ctypes.POINTER(_WAVEFORMATEX),
            ctypes.c_size_t,
            ctypes.c_size_t,
            wintypes.DWORD,
        ]
        winmm.waveInOpen.restype = wintypes.UINT
        winmm.waveInPrepareHeader.argtypes = [wintypes.HANDLE, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveInPrepareHeader.restype = wintypes.UINT
        winmm.waveInAddBuffer.argtypes = [wintypes.HANDLE, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveInAddBuffer.restype = wintypes.UINT
        winmm.waveInUnprepareHeader.argtypes = [wintypes.HANDLE, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveInUnprepareHeader.restype = wintypes.UINT
        winmm.waveInStart.argtypes = [wintypes.HANDLE]
        winmm.waveInStart.restype = wintypes.UINT
        winmm.waveInStop.argtypes = [wintypes.HANDLE]
        winmm.waveInStop.restype = wintypes.UINT
        winmm.waveInReset.argtypes = [wintypes.HANDLE]
        winmm.waveInReset.restype = wintypes.UINT
        winmm.waveInClose.argtypes = [wintypes.HANDLE]
        winmm.waveInClose.restype = wintypes.UINT

        # kernel32 events
        kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateEventW.restype = wintypes.HANDLE
        kernel32.SetEvent.argtypes = [wintypes.HANDLE]
        kernel32.SetEvent.restype = wintypes.BOOL
        kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
        kernel32.ResetEvent.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.WaitForMultipleObjects.argtypes = [
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.WaitForMultipleObjects.restype = wintypes.DWORD

        bundle = (winmm, kernel32)
        _DLLS["winmm_bundle"] = bundle
        return bundle


def _get_mf_apis() -> tuple[Any, Any, Any] | None:
    """惰性加载并缓存 ole32 / mfplat / mfreadwrite API 原型。"""
    if not resolve_facade_attr("IS_WINDOWS", IS_WINDOWS):
        return None
    cached = _DLLS.get("mf_bundle")
    if cached is not None:
        return cached
    with _DLL_LOCK:
        cached = _DLLS.get("mf_bundle")
        if cached is not None:
            return cached
        ole32 = load_ole32()
        if ole32 is None:
            return None
        try:
            mfplat = ctypes.WinDLL("mfplat")
            mfreadwrite = ctypes.WinDLL("mfreadwrite")
        except OSError:
            return None

        mfplat.MFStartup.argtypes = [wintypes.ULONG, wintypes.DWORD]
        mfplat.MFStartup.restype = ctypes.c_long
        mfplat.MFShutdown.argtypes = []
        mfplat.MFShutdown.restype = ctypes.c_long
        mfplat.MFCreateMediaType.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        mfplat.MFCreateMediaType.restype = ctypes.c_long

        mfreadwrite.MFCreateSourceReaderFromURL.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        mfreadwrite.MFCreateSourceReaderFromURL.restype = ctypes.c_long

        bundle = (ole32, mfplat, mfreadwrite)
        _DLLS["mf_bundle"] = bundle
        return bundle


__all__ = (
    "IS_WINDOWS",
    "wintypes",
    "_WAVE_MAPPER",
    "_WAVE_FORMAT_PCM",
    "_CALLBACK_EVENT",
    "_WHDR_DONE",
    "_TIME_MS",
    "_TIME_SAMPLES",
    "_TIME_BYTES",
    "_WAIT_OBJECT_0",
    "_COINIT_MULTITHREADED",
    "_RPC_E_CHANGED_MODE",
    "_MF_VERSION",
    "_MFSTARTUP_LITE",
    "_MF_SOURCE_READER_ALL_STREAMS",
    "_MF_SOURCE_READER_FIRST_AUDIO_STREAM",
    "_MF_SOURCE_READERF_ENDOFSTREAM",
    "_MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED",
    "_GUID",
    "_make_guid",
    "_MF_MT_MAJOR_TYPE",
    "_MF_MT_SUBTYPE",
    "_MFMediaType_Audio",
    "_MFAudioFormat_PCM",
    "_MF_MT_AUDIO_NUM_CHANNELS",
    "_MF_MT_AUDIO_SAMPLES_PER_SECOND",
    "_MF_MT_AUDIO_BITS_PER_SAMPLE",
    "_WAVEFORMATEX",
    "_WAVEHDR",
    "_MMTIME_U",
    "_MMTIME",
    "_DLL_LOCK",
    "_DLLS",
    "resolve_facade_attr",
    "_get_win32_apis",
    "_get_mf_apis",
    "_com_method",
    "_com_release",
)
