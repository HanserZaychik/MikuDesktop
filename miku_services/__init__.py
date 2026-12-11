# -*- coding: utf-8 -*-
"""MikuDesktop 外部服务与协议子包（保持零导入以守住冷启动与零 Qt 门禁）。

归位服务模块：
- 语音与事件缓存：voice_engine, voice_text_and_pack, voice_tts_http, voice_local_supervisor, event_tts_cache
- 语音识别：asr_engine
- 本机翻唱：sing_cover_engine, sing_cover_store, sing_cover_capture
- 音乐联动：qq_music_monitor, qq_music_controls, qq_playlist
- 对话与协议：desktop_connection, api_protocol, api_http_sse
"""
