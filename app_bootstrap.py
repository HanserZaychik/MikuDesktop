"""Miku Desktop 应用启动引导、非首帧模块惰性导出表与生命周期停机收口。

注意：本模块会被 `main.py` 在顶层导入，顶层严禁引入 `argparse`/`json`/`traceback`/PySide6
或任何业务子模块，确保 `import main` 冷启动速度与 sys.modules 干净度满足门禁要求。
"""
import importlib
from pathlib import Path
import sys

# 非首帧与重型业务模块按需惰性导出表，确保 `import main` 极速冷导入且 100% 兼容既有符号与 patch
LAZY_EXPORTS = {
    "wintypes": ("ctypes", "wintypes"),
    "native": ("native", None),
    "screen_edge": ("screen_edge", None),
    "AgendaWindows": ("agenda_ui", "AgendaWindows"),
    "AmbientSoundController": ("ambient_sound", "AmbientSoundController"),
    "AdaptiveFrameScheduler": ("autonomy_scheduler", "AdaptiveFrameScheduler"),
    "AutonomyScheduler": ("autonomy_scheduler", "AutonomyScheduler"),
    "local_now": ("autonomy_scheduler", "local_now"),
    "step_pet_daily_frame": ("autonomy_scheduler", "step_pet_daily_frame"),
    "wall_now": ("autonomy_scheduler", "wall_now"),
    "BehaviorEngine": ("behavior", "BehaviorEngine"),
    "TouchMood": ("behavior", "TouchMood"),
    "behavior_settings": ("behavior", "behavior_settings"),
    "ReplyDelivery": ("chat_delivery", "ReplyDelivery"),
    "_dispatch_stream_preview": ("chat_delivery", "dispatch_stream_preview"),
    "handle_bridge_reply": ("chat_delivery", "handle_bridge_reply"),
    "handle_stream_delta": ("chat_delivery", "handle_stream_delta"),
    "normalize_vision_images": ("chat_delivery", "normalize_vision_images"),
    "save_controller_chat_message": ("chat_delivery", "save_controller_chat_message"),
    "Panel": ("chat_panel", "Panel"),
    "STYLE": ("miku_ui.app_qss", "STYLE"),
    "resolve_deferred_panel": ("miku_ui.lazy_panel", "resolve_deferred_panel"),
    "ensure_controller_panel": ("miku_ui.lazy_panel", "ensure_controller_panel"),
    "call_with_deferred_panel": ("miku_ui.lazy_panel", "call_with_deferred_panel"),
    "peek_panel": ("miku_ui.lazy_panel", "peek_panel"),
    "is_panel_visible": ("miku_ui.lazy_panel", "is_panel_visible"),
    "panel_window_icon": ("miku_ui.lazy_panel", "panel_window_icon"),
    "on_bridge_busy_changed": ("miku_ui.lazy_panel", "on_bridge_busy_changed"),
    "attach_first_frame_probe": ("miku_ui.lazy_panel", "attach_first_frame_probe"),
    "normalize_archive_quote": ("chat_quote", "normalize_archive_quote"),
    "ComfortReaction": ("comfort", "ComfortReaction"),
    "CodexDialog": ("codex_ui", "CodexDialog"),
    "sync_codex_backfill": ("codex", "sync_codex_backfill"),
    "GIFTS": ("comfort", "GIFTS"),
    "GIFT_NAMES": ("comfort", "GIFT_NAMES"),
    "follow_stroke": ("comfort", "follow_stroke"),
    "ACTION_LABELS": ("companion", "ACTION_LABELS"),
    "IDLE_CHOREOGRAPHY": ("companion", "IDLE_CHOREOGRAPHY"),
    "ActionDirector": ("companion", "ActionDirector"),
    "startup_message": ("companion", "startup_message"),
    "DailyLotStore": ("daily_lot", "DailyLotStore"),
    "Bridge": ("desktop_connection", "Bridge"),
    "DesktopShell": ("desktop_shell", "DesktopShell"),
    "FALLBACK_SCREEN_RECT": ("desktop_shell", "FALLBACK_SCREEN_RECT"),
    "_FALLBACK_SCREEN_RECT": ("desktop_shell", "FALLBACK_SCREEN_RECT"),
    "acquire_single_instance": ("desktop_shell", "acquire_single_instance"),
    "bind_single_instance_handler": ("desktop_shell", "bind_single_instance_handler"),
    "instance_socket_name": ("desktop_shell", "instance_socket_name"),
    "_instance_socket_name": ("desktop_shell", "instance_socket_name"),
    "resolve_data_dir": ("desktop_shell", "resolve_data_dir"),
    "_resolve_data_dir": ("desktop_shell", "resolve_data_dir"),
    "write_startup_error_log": ("desktop_shell", "write_startup_error_log"),
    "_write_startup_error_log": ("desktop_shell", "write_startup_error_log"),
    "DesktopState": ("desktop_state", "DesktopState"),
    "EdgeAutonomySchedule": ("edge_autonomy", "EdgeAutonomySchedule"),
    "festival_on": ("festival_calendar", "festival_on"),
    "costume_rig": ("festival_costume", "costume_rig"),
    "FestivalInteractions": ("festival_interactions", "FestivalInteractions"),
    "FestivalScene": ("festival_scene", "FestivalScene"),
    "FocusMiniBar": ("focus_mini_bar", "FocusMiniBar"),
    "Pomodoro": ("focus_timer", "Pomodoro"),
    "FufuEventSchedule": ("fufu_event", "FufuEventSchedule"),
    "FanMotion": ("hand_fan", "FanMotion"),
    "HotkeyFilter": ("hotkeys", "HotkeyFilter"),
    "IdleGestureSchedule": ("idle_events", "IdleGestureSchedule"),
    "install_app_ui_font": ("miku_fonts", "install_app_ui_font"),
    "MotionEngine": ("motion", "MotionEngine"),
    "MusicCoordinator": ("music_coordinator", "MusicCoordinator"),
    "PAJAMA_ACTIONS": ("pajama_skin", "PAJAMA_ACTIONS"),
    "PAJAMA_ACTION_LABELS": ("pajama_skin", "PAJAMA_ACTION_LABELS"),
    "is_pajama_skin_available": ("pajama_skin", "is_pajama_skin_available"),
    "PetEdgeManager": ("pet_edge_state", "PetEdgeManager"),
    "PetInputHandler": ("pet_input_handler", "PetInputHandler"),
    "PetSkinPipeline": ("pet_skin_pipeline", "PetSkinPipeline"),
    "apply_resolved_skin": ("pet_skin_pipeline", "apply_resolved_skin"),
    "release_skin_resources": ("pet_skin_pipeline", "release_skin_resources"),
    "set_controller_skin": ("pet_skin_pipeline", "set_controller_skin"),
    "sync_action_picker_for_skin": ("pet_skin_pipeline", "sync_action_picker_for_skin"),
    "sync_skin_schedule": ("pet_skin_pipeline", "sync_skin_schedule"),
    "QQMusicControls": ("qq_music_controls", "QQMusicControls"),
    "QQMusicMonitor": ("qq_music_monitor", "QQMusicMonitor"),
    "QQPlaylistLauncher": ("qq_playlist", "QQPlaylistLauncher"),
    "PuppetRenderer": ("rig", "PuppetRenderer"),
    "SceneModeManager": ("scene_mode_manager", "SceneModeManager"),
    "SHELTER_WEATHER": ("seasonal", "SHELTER_WEATHER"),
    "SeasonalAmbience": ("seasonal", "SeasonalAmbience"),
    "paint_weather_frame": ("seasonal_art", "paint_weather_frame"),
    "shelter_pose": ("seasonal_art", "shelter_pose"),
    "release_weather_art": ("shelter_arm", "release_weather_art"),
    "SleepDecision": ("sleep_schedule", "SleepDecision"),
    "BEDTIME_SECONDS": ("sleep_transition", "BEDTIME_SECONDS"),
    "WAKE_SECONDS": ("sleep_transition", "WAKE_SECONDS"),
    "TermInscription": ("solar_inscription", "TermInscription"),
    "TERM_NAMES": ("solar_terms", "TERM_NAMES"),
    "Bubble": ("speech_bubble", "Bubble"),
    "AsrManager": ("asr_engine", "AsrManager"),
    "WasapiLoopbackBeatMeter": ("audio_beat_meter", "WasapiLoopbackBeatMeter"),
    "StreamingTtsSession": ("speech_pipeline", "StreamingTtsSession"),
    "sync_pet_audio_mouth": ("speech_pipeline", "sync_pet_audio_mouth"),
    "VoiceManager": ("voice_engine", "VoiceManager"),
    "enqueue_controller_voice_stream": ("voice_engine", "enqueue_controller_voice_stream"),
    "play_controller_voice": ("voice_engine", "play_controller_voice"),
    "greeting_category_for_hour": ("voice_engine", "greeting_category_for_hour"),
    "SingingAudio": ("sing_audio", "SingingAudio"),
    "SystemSensorMonitor": ("system_sensors", "SystemSensorMonitor"),
    "poll_controller_system_sensors": ("system_sensors", "poll_controller_system_sensors"),
    "ContextAwarenessMonitor": ("context_awareness", "ContextAwarenessMonitor"),
    "FocusTypingRhythmTracker": ("context_awareness", "FocusTypingRhythmTracker"),
    "poll_controller_context_and_companion": ("context_awareness", "poll_controller_context_and_companion"),
    "WindowSitTarget": ("window_sitting", "WindowSitTarget"),
    "ThrowArcState": ("pet_physics", "ThrowArcState"),
    "skin_manifest": ("skin_manifest", None),
    "load_skin_manifest": ("skin_manifest", "load_skin_manifest"),
    "get_skin_spec": ("skin_manifest", "get_skin_spec"),
    "get_skin_capabilities": ("skin_manifest", "get_skin_capabilities"),
    "pet_skin_key": ("skin_manifest", "pet_skin_key"),
    "pet_capabilities": ("skin_manifest", "pet_capabilities"),
    "normalize_skin_pref": ("skin_manifest", "normalize_skin_pref"),
    "resolve_skin_for_hour": ("skin_manifest", "resolve_skin_for_hour"),
    "skin_gift_catalog": ("skin_manifest", "skin_gift_catalog"),
    "is_gift_allowed_for_skin": ("skin_manifest", "is_gift_allowed_for_skin"),
    "skin_ui_theme_key": ("skin_manifest", "skin_ui_theme_key"),
}


def resolve_lazy_symbol(module_globals, module_name: str, name: str, lazy_exports=None):
    """按需加载惰性导出符号并缓存至目标模块全局表，完整兼容外部访问与 mock patch。"""
    if name in module_globals:
        return module_globals[name]
    exports = LAZY_EXPORTS if lazy_exports is None else lazy_exports
    spec = exports.get(name)
    if spec is None:
        raise AttributeError(f"module {module_name!r} has no attribute {name!r}")
    mod_name, attr = spec
    mod = importlib.import_module(mod_name)
    value = mod if attr is None else getattr(mod, attr)
    module_globals[name] = value
    return value


def shutdown_controller(controller, sym_loader, deferred_delete_event=None):
    """有序回收控制器挂载的全部计时器、弹窗、音频、渲染缓存、热键与后台进程。"""
    if controller.closing:
        return
    controller.closing = True
    controller.pomodoro.stop()
    controller.ambient_sound.close()
    if getattr(controller, "ui_sfx", None) is not None:
        close_sfx = getattr(controller.ui_sfx, "close", None)
        if callable(close_sfx):
            close_sfx()
        controller.ui_sfx = None
    controller.shell.close_overlays()
    controller._clear_stream_preview()
    for attr in ("focus_mini_bar", "focus_dialog", "daily_lot_dialog", "onboarding_dialog"):
        dlg = getattr(controller, attr, None)
        if dlg is not None:
            dlg.hide()
            dlg.deleteLater()
            setattr(controller, attr, None)
    controller.festival_play.halloween.cancel()
    controller.festival_scene.set_festival("")
    controller.term_inscription.set_term("")
    # 先停止 Bridge 后台线程（含记忆召回连接），再刷盘关闭 JournalTracker，避免退出瞬间争抢 SQLite 写锁
    controller.bridge.stop()
    controller.journal_tracker.stop()
    sym_loader("release_skin_resources")(controller.pet, release_all=True)
    controller.ambience.close()
    raw_panel = (
        controller.__dict__.get("_panel")
        if "_panel" in getattr(controller, "__dict__", {})
        else getattr(controller, "panel", None)
    )
    if raw_panel is not None and getattr(raw_panel, "season_demo", None) is not None:
        raw_panel.season_demo.hide()
    controller.shell.disconnect_screens()
    controller.app.removeEventFilter(controller)
    controller.delivery.cancel()
    controller.music.shutdown()
    controller.agenda_windows.shutdown()
    controller.mode_epoch += 1
    controller.suspend_activity()
    controller.tick_timer.stop()
    if hasattr(controller, "_zorder_timer"):
        controller._zorder_timer.stop()
    if hasattr(controller, "_taskbar_watcher"):
        controller._taskbar_watcher.stop()
    controller.pet.head_tap_timer.stop()
    if hasattr(controller.pet, "bubble") and getattr(controller.pet.bubble, "timer", None) is not None:
        controller.pet.bubble.timer.stop()
        controller.pet.bubble.hide()
    controller.action_feedback_timer.stop()
    controller.pet.frame_scheduler.pause(controller.pet.timer)
    if controller.motion_preview is not None:
        controller.motion_preview.hide()
    if controller.action_picker is not None:
        controller.action_picker.hide()
    try:
        controller.app.removeNativeEventFilter(controller.hotkey)
    except Exception as exc:
        from miku_core.runtime_log import log_exception_throttled
        log_exception_throttled(
            "app_bootstrap",
            "remove_native_event_filter",
            exc,
            context="注销原生热键事件过滤器失败",
        )
    controller.hotkey.close()
    controller.stop_voice()
    if getattr(controller, "voice_manager", None) is not None:
        controller.voice_manager.close()
    if getattr(controller, "singing_audio", None) is not None:
        controller.scene_manager.stop_singing_audio()
        controller.singing_audio = None
    if controller.player is not None:
        controller.player.close()
        controller.player = None
    controller.tray.hide()
    controller.store.settings["position"] = controller.pet.saved_position()
    controller.save_settings_safe()
    if deferred_delete_event is None:
        from PySide6.QtCore import QEvent
        deferred_delete_event = QEvent.DeferredDelete
    controller.app.sendPostedEvents(None, deferred_delete_event)


def run_app(
    root: Path,
    controller_cls,
    sym_loader,
    *,
    qapp_cls=None,
    qfont_cls=None,
    qtimer_cls=None,
    argv=None,
):
    """解析 CLI 参数、初始化 Qt 应用与单实例锁、运行主循环（含 --smoke-test 截图预览与 --bench-first-frame 首帧埋点闭环）。"""
    import argparse
    import json
    import time

    t_run_start = time.perf_counter()

    if qapp_cls is None:
        from PySide6.QtWidgets import QApplication as qapp_cls
    if qfont_cls is None:
        from PySide6.QtGui import QFont as qfont_cls
    if qtimer_cls is None:
        from PySide6.QtCore import QTimer as qtimer_cls

    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--show-panel", action="store_true")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--bench-first-frame", action="store_true")
    parser.add_argument("--data-dir", type=Path, default=root / "data")
    args = parser.parse_args(argv)
    args.data_dir, fell_back = sym_loader("_resolve_data_dir")(args.data_dir)
    app = qapp_cls(sys.argv[:1])
    try:
        from miku_core.runtime_log import install_runtime_logging
        install_runtime_logging(args.data_dir, install_qt=True)
    except Exception as exc:
        import logging
        logging.getLogger("miku.bootstrap").debug(
            "初始化运行期日志失败: %s", type(exc).__name__
        )
    app.setApplicationName("MikuDesktop")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")

    defer_ui_theme = not args.show_panel and not args.smoke_test
    theme_state = {"applied": False}

    def ensure_app_ui_theme():
        if theme_state["applied"]:
            return
        theme_state["applied"] = True
        app.setStyleSheet(sym_loader("STYLE"))
        sym_loader("install_app_ui_font")(app)

    setattr(app, "_miku_ensure_ui_theme", ensure_app_ui_theme)
    setattr(app, "_miku_ui_theme_applied", lambda: theme_state["applied"])
    if not defer_ui_theme:
        ensure_app_ui_theme()

    server, already_running = sym_loader("acquire_single_instance")(
        app, args.data_dir, smoke_test=bool(args.smoke_test or args.bench_first_frame)
    )
    if already_running:
        return 0
    controller = controller_cls(app, args)
    controller.data_dir_fallback = fell_back
    if server is not None:
        app.aboutToQuit.connect(server.close)
        sym_loader("bind_single_instance_handler")(server, controller)

    first_frame_state = {"ms": None}

    def _deferred_apply_theme():
        if not getattr(controller, "closing", False):
            ensure_app_ui_theme()

    def _on_first_frame(ms: float):
        first_frame_state["ms"] = ms
        controller.first_frame_ms = ms
        if args.bench_first_frame:
            panel_ready = sym_loader("peek_panel")(controller) is not None
            rendered = getattr(getattr(controller, "pet", None), "rendered", None)
            frame_rendered = bool(rendered is not None and callable(getattr(rendered, "isNull", None)) and not rendered.isNull())
            print(f"[METRIC] first_frame_ms={ms:.2f}", flush=True)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "bench": "first_frame",
                        "first_frame_ms": ms,
                        "first_frame_rendered": frame_rendered,
                        "panel_materialized": panel_ready,
                        "ui_theme_deferred": bool(defer_ui_theme and not theme_state["applied"]),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            controller.quit()
            return
        if defer_ui_theme and not theme_state["applied"] and not getattr(controller, "closing", False):
            qtimer_cls.singleShot(80, _deferred_apply_theme)

    probe = sym_loader("attach_first_frame_probe")(controller, t_run_start, _on_first_frame, qtimer_cls)
    if args.bench_first_frame:
        qtimer_cls.singleShot(0, probe.ensure_painted_and_finish)
    elif defer_ui_theme:
        qtimer_cls.singleShot(120, _deferred_apply_theme)

    if args.smoke_test:
        def smoke():
            if controller.active_mode != "normal":
                controller.set_mode("normal")
            controller.open_chat()
            controller.store.append("user", "今天也一起加油吧。")
            controller.store.append("assistant", "当然啦，Master！你负责认真，我负责陪你。偶尔分一点注意力给我就更好了♪")
            controller.panel.redraw()
            controller.panel.status.setText("预览模式 · 界面与动画已就绪")
            controller.pet.set_pose("happy", 10)
            controller.pet.bubble.say("Master，今天也让我陪着你吧♪")
            controller.open_motion_preview()
            qtimer_cls.singleShot(500, capture)

        def capture():
            preview = args.data_dir / "preview"
            preview.mkdir(exist_ok=True)
            controller.panel.grab().save(str(preview / "panel.png"))
            controller.pet.grab().save(str(preview / "pet.png"))
            controller.panel.tabs.setCurrentIndex(1)
            controller.panel.grab().save(str(preview / "settings.png"))
            if controller.motion_preview is not None:
                controller.motion_preview.grab().save(str(preview / "motion-preview.png"))
            ff_ms = first_frame_state["ms"]
            if ff_ms is None:
                ff_ms = round((time.perf_counter() - t_run_start) * 1000.0, 2)
            summary = {
                "ok": True,
                "rig_parts": len(controller.pet.renderer.parts),
                "preview": str(preview),
                "first_frame_ms": ff_ms,
            }
            try:
                (preview / "smoke_summary.json").write_text(
                    json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
            print(f"[METRIC] first_frame_ms={ff_ms:.2f}", flush=True)
            print(json.dumps(summary), flush=True)
            controller.quit()

        qtimer_cls.singleShot(200, smoke)
    return app.exec()


def run_cli_main(root: Path, main_fn, sym_loader):
    """CLI 顶层启动包装：未捕获异常时自动将堆栈写入回退安全的启动错误日志。"""
    try:
        raise SystemExit(main_fn())
    except Exception:
        import traceback
        sym_loader("_write_startup_error_log")(root, traceback.format_exc())
        raise
