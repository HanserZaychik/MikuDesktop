# -*- coding: utf-8 -*-
"""零第三方依赖的纯 ctypes Windows 原生音频底座（根目录兼容门面）。

内部实现已按职责拆解至 ``miku_audio/`` 子包（零 PySide6 依赖）：
1. ``miku_audio.win_audio_abi``：WinMM / Kernel32 / Media Foundation ABI 结构体与惰性加载器；
2. ``miku_audio.audio_decoder``：WAV 纯标准库极速通道 + Windows Media Foundation 通用解码器；
3. ``miku_audio.wave_player``：winmm.waveOut 50ms 环形流式队列播放器与硬件时钟口型同步；
4. ``miku_audio.wave_recorder``：winmm.waveIn 16kHz/16-bit/单声道内存录音器。

本门面完整重导出全部公开契约与既有测试引用符号，确保历史导入路径与 monkeypatch 100% 兼容。
"""
from __future__ import annotations

from lip_sync import EnvelopeCache, RMS_FPS, extract_rms_envelope, sample_envelope
from miku_audio.audio_decoder import (
    PcmClip,
    _decode_wav_stream,
    _decode_with_media_foundation,
    _is_riff_wav_file,
    _normalize_pcm_to_16bit,
    _read_mf_audio_format,
    decode_audio_to_pcm,
)
from miku_audio.wave_player import (
    NativeAudioPlayer,
    _ActiveSegment,
    _CHUNK_MS,
    _NUM_PLAY_BUFFERS,
    _PlayBufferSlot,
    _QueueItem,
    _scale_pcm16_bytes,
)
from miku_audio.wave_recorder import (
    RecordedAudio,
    WaveInRecorder,
    _REC_CHANNELS,
    _REC_CHUNK_MS,
    _REC_MAX_SECONDS,
    _REC_MIN_DURATION_SEC,
    _REC_MIN_PEAK_RMS,
    _REC_NUM_BUFFERS,
    _REC_SAMPLE_RATE,
    _REC_SAMPWIDTH,
    _pcm16_rms_normalized,
    build_recorded_audio,
)
from miku_audio.win_audio_abi import (
    IS_WINDOWS,
    _CALLBACK_EVENT,
    _COINIT_MULTITHREADED,
    _DLLS,
    _DLL_LOCK,
    _GUID,
    _MFAudioFormat_PCM,
    _MFMediaType_Audio,
    _MFSTARTUP_LITE,
    _MF_MT_AUDIO_BITS_PER_SAMPLE,
    _MF_MT_AUDIO_NUM_CHANNELS,
    _MF_MT_AUDIO_SAMPLES_PER_SECOND,
    _MF_MT_MAJOR_TYPE,
    _MF_MT_SUBTYPE,
    _MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED,
    _MF_SOURCE_READERF_ENDOFSTREAM,
    _MF_SOURCE_READER_ALL_STREAMS,
    _MF_SOURCE_READER_FIRST_AUDIO_STREAM,
    _MF_VERSION,
    _MMTIME,
    _MMTIME_U,
    _RPC_E_CHANGED_MODE,
    _TIME_BYTES,
    _TIME_MS,
    _TIME_SAMPLES,
    _WAIT_OBJECT_0,
    _WAVEFORMATEX,
    _WAVEHDR,
    _WAVE_FORMAT_PCM,
    _WAVE_MAPPER,
    _WHDR_DONE,
    _com_method,
    _com_release,
    _get_mf_apis,
    _get_win32_apis,
    _make_guid,
    wintypes,
)

__all__ = (
    "IS_WINDOWS",
    "wintypes",
    "EnvelopeCache",
    "RMS_FPS",
    "extract_rms_envelope",
    "sample_envelope",
    "PcmClip",
    "RecordedAudio",
    "decode_audio_to_pcm",
    "NativeAudioPlayer",
    "build_recorded_audio",
    "WaveInRecorder",
)
