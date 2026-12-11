"""本机离线 TTS 子进程托管层：Windows JobObject、2MB 日志轮转、退避熔断与 TOCTOU 安全启停。"""
from __future__ import annotations

import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import app_paths
from miku_core.local_service_utils import (
    CREATE_NO_WINDOW as _CREATE_NO_WINDOW,
    LOCAL_LOG_MAX_BYTES,
    WinJobObject as _WinJobObject,
    build_clean_subprocess_env as _build_clean_subprocess_env,
    is_unsafe_local_path,
    rotate_local_log as _rotate_local_log,
)
from miku_core.runtime_log import log_exception_throttled
from miku_services.voice_text_and_pack import DEFAULT_LOCAL_TTS_URL, _sanitize_error
from miku_services.voice_tts_http import (
    _parse_loopback_host_port,
    _try_shutdown_loopback_tts,
    check_local_tts_health,
    normalize_local_tts_url,
)


_LOCAL_LOG_MAX_BYTES = LOCAL_LOG_MAX_BYTES


_SPAWN_BACKOFF_STEPS = (3.0, 8.0, 20.0, 45.0)


def _is_unsafe_local_path(raw: str | Path | None) -> bool:
    """拒绝 UNC 网络路径（\\\\server\\share、//server/share）、Windows 设备路径、空字节及保留设备名。"""
    return is_unsafe_local_path(raw, allow_empty=True)


def _resolve_local_tts_launch(
    service_dir: str | Path | None = None,
    *,
    app_dir: Path | None = None,
    data_dir: Path | None = None,
) -> tuple[Path, Path, Path] | None:
    """按优先级定位本机离线 TTS 服务目录，返回 (python_exe, server_py, work_dir)。"""
    raw_candidates: list[str | Path] = []
    if service_dir and str(service_dir).strip():
        raw_candidates.append(str(service_dir).strip())
    if data_dir is not None:
        hint_file = Path(data_dir) / "local_tts_dir.txt"
        if hint_file.is_file():
            try:
                hint_val = hint_file.read_text(encoding="utf-8-sig").strip()
                if hint_val:
                    raw_candidates.append(hint_val)
            except OSError as exc:
                log_exception_throttled("voice_supervisor", "hint_read", exc, context="读取 local_tts_dir.txt 失败")
    env_dir = (os.environ.get("MIKU_LOCAL_TTS_DIR") or "").strip()
    if env_dir:
        raw_candidates.append(env_dir)
    base_app = Path(app_dir) if app_dir is not None else app_paths.app_root()
    raw_candidates.append(base_app / "local_tts")

    for raw_cand in raw_candidates:
        if _is_unsafe_local_path(raw_cand):
            continue
        try:
            cand = Path(raw_cand)
            if not cand.is_dir():
                continue
            work_dir = cand.resolve()
            if _is_unsafe_local_path(work_dir):
                continue
            server_py = work_dir / "local_tts_server.py"
            if not server_py.is_file():
                continue
            venv_py = work_dir / ".venv" / "Scripts" / "python.exe"
            if venv_py.is_file():
                py_exe = venv_py
            else:
                venv_py_posix = work_dir / ".venv" / "bin" / "python"
                if venv_py_posix.is_file():
                    py_exe = venv_py_posix
                elif not getattr(sys, "frozen", False) and sys.executable:
                    py_exe = Path(sys.executable)
                else:
                    continue
            return py_exe, server_py, work_dir
        except OSError as exc:
            log_exception_throttled("voice_supervisor", "resolve_dir", exc, context="解析本机 TTS 目录失败")
            continue
    return None


def _ve_hook(name: str, fallback):
    """经由 voice_engine 门面解析可被单测 patch 的钩子函数。"""
    ve_mod = sys.modules.get("voice_engine") or sys.modules.get("miku_services.voice_engine")
    if ve_mod is not None:
        return getattr(ve_mod, name, fallback)
    return fallback


def _ve_popen():
    """解析 subprocess.Popen（兼容 patch.object(voice_engine.subprocess, 'Popen')）。"""
    ve_mod = sys.modules.get("voice_engine") or sys.modules.get("miku_services.voice_engine")
    subproc = getattr(ve_mod, "subprocess", subprocess) if ve_mod is not None else subprocess
    return getattr(subproc, "Popen", subprocess.Popen)


def record_spawn_failure_locked(manager) -> float:
    idx = min(manager._spawn_fail_count, len(_SPAWN_BACKOFF_STEPS) - 1)
    delay = _SPAWN_BACKOFF_STEPS[idx]
    manager._spawn_fail_count += 1
    manager._spawn_backoff_until = time.monotonic() + delay
    return delay


def reset_spawn_backoff_locked(manager) -> None:
    manager._spawn_fail_count = 0
    manager._spawn_backoff_until = 0.0


def cleanup_exited_proc_locked(manager) -> None:
    """若先前拉起的本机 TTS 子进程已自行退出，及时关闭日志句柄与 Job Object 防止句柄泄漏。"""
    proc = manager._local_proc
    if proc is not None and proc.poll() is None:
        return
    log_fp = manager._local_proc_log
    job = manager._local_job
    manager._local_proc = None
    manager._local_proc_url = ""
    manager._local_proc_log = None
    manager._local_job = None
    if log_fp is not None:
        try:
            log_fp.close()
        except OSError:
            pass
    if job is not None:
        job.close()


def terminate_owned_proc_locked(manager) -> None:
    proc = manager._local_proc
    url = manager._local_proc_url
    log_fp = manager._local_proc_log
    job = manager._local_job
    manager._local_proc = None
    manager._local_proc_url = ""
    manager._local_proc_log = None
    manager._local_job = None
    if proc is not None and proc.poll() is None:
        if url:
            _ve_hook("_try_shutdown_loopback_tts", _try_shutdown_loopback_tts)(url, timeout=1.0)
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception as exc:
                    log_exception_throttled("voice_supervisor", "kill_proc", exc, context="强制终止本机 TTS 子进程失败")
    if job is not None:
        job.close()
    if log_fp is not None:
        try:
            log_fp.close()
        except OSError:
            pass


def _is_controller_closing(manager) -> bool:
    return bool(getattr(manager.controller, "closing", False))


def spawn_local_service_if_needed(
    manager,
    *,
    base_url: str = "",
    service_dir: str = "",
    expected_gen: int | None = None,
    require_local_mode: bool = True,
    ignore_backoff: bool = False,
) -> tuple[bool, str]:
    """若本机服务尚未运行且配置了有效服务目录，则静默无黑框拉起 local_tts_server.py。"""
    with manager._lock:
        if manager._closed:
            return False, "语音管理器已关闭"
    if _is_controller_closing(manager):
        return False, "程序正在退出"

    settings = manager._settings()
    if require_local_mode and str(settings.get("tts_mode", "off") or "off").strip().lower() != "local":
        return False, "已切离本机 TTS 模式"

    url = normalize_local_tts_url(base_url or str(settings.get("tts_local_url") or DEFAULT_LOCAL_TTS_URL))
    hp = _parse_loopback_host_port(url)
    if hp is None:
        return False, "仅支持自动启停本机回环地址（127.0.0.1 / localhost）的 TTS 服务"

    with manager._local_service_lock:
        cleanup_exited_proc_locked(manager)
        gen = manager._service_gen if expected_gen is None else int(expected_gen)
        if gen != manager._service_gen:
            return False, "本机 TTS 启动请求已过期"

    # 1) 先无锁快速探测是否已在线（含外部手动启动或我们已拉起的进程）；若已在线立刻恢复并清零退避
    health_fn = _ve_hook("check_local_tts_health", check_local_tts_health)
    ok_now, msg_now, _ = health_fn(url, timeout=1.0)
    if ok_now:
        with manager._local_service_lock:
            reset_spawn_backoff_locked(manager)
        return True, msg_now

    sdir = (service_dir or str(settings.get("tts_local_service_dir") or "")).strip()
    launch = _resolve_local_tts_launch(sdir, app_dir=manager._app_dir, data_dir=manager._data_dir())
    if launch is None:
        return False, "未配置有效的本机 TTS 服务目录（需包含 local_tts_server.py 与 .venv）"

    py_exe, server_py, work_dir = launch
    host, port = hp

    with manager._local_service_lock:
        # 2) 无锁 HTTP 探测后重新加锁并二次核验关闭态 / tts_mode / _service_gen，根除 TOCTOU 竞态
        with manager._lock:
            if manager._closed:
                return False, "语音管理器已关闭"
        if _is_controller_closing(manager):
            return False, "程序正在退出"
        if gen != manager._service_gen:
            return False, "本机 TTS 服务状态已变更，取消启动"
        latest_settings = manager._settings()
        if require_local_mode and str(latest_settings.get("tts_mode", "off") or "off").strip().lower() != "local":
            return False, "已切离本机 TTS 模式，取消启动"
        if not ignore_backoff:
            remain = manager._spawn_backoff_until - time.monotonic()
            if remain > 0.0:
                return False, f"本机 TTS 连续启动失败，冷却 {max(1, math.ceil(remain))} 秒后再试"

        cleanup_exited_proc_locked(manager)

        # 双重检查：若我们拉起的同端口进程仍存活，直接复用等待它加载完成，绝不重复起第二个吃爆显存
        proc = manager._local_proc
        if proc is not None and proc.poll() is None and manager._local_proc_url == url:
            return True, "本机初音 TTS 服务正在后台启动中…"
        if proc is not None and proc.poll() is None and manager._local_proc_url != url:
            terminate_owned_proc_locked(manager)

        ok_recheck, msg_recheck, _ = _ve_hook("check_local_tts_health", check_local_tts_health)(url, timeout=0.8)
        if ok_recheck:
            reset_spawn_backoff_locked(manager)
            return True, msg_recheck

        log_fp = None
        job = None
        try:
            log_path = manager._local_log_path()
            log_path.parent.mkdir(parents=True, exist_ok=True)
            _rotate_local_log(log_path)
            log_fp = open(log_path, "ab")
            kwargs: dict = {
                "cwd": str(work_dir),
                "env": _build_clean_subprocess_env(),
                "stdin": subprocess.DEVNULL,
                "stdout": log_fp,
                "stderr": subprocess.STDOUT,
            }
            if os.name == "nt":
                kwargs["creationflags"] = _CREATE_NO_WINDOW
            proc = _ve_popen()(
                [str(py_exe), str(server_py), "--host", host, "--port", str(port)],
                **kwargs,
            )
            if os.name == "nt":
                candidate_job = _WinJobObject()
                if candidate_job.active and candidate_job.assign_process(proc):
                    job = candidate_job
                else:
                    candidate_job.close()
            manager._local_proc = proc
            manager._local_proc_url = url
            manager._local_proc_log = log_fp
            manager._local_job = job
            return True, "已静默拉起本机初音 TTS 服务，正在加载模型…"
        except OSError as exc:
            log_exception_throttled("voice_supervisor", "spawn_tts", exc, context="拉起本机 TTS 子进程失败")
            if job is not None:
                job.close()
            if log_fp is not None:
                try:
                    log_fp.close()
                except OSError:
                    pass
            record_spawn_failure_locked(manager)
            return False, f"自动启动本机初音 TTS 服务失败：{_sanitize_error(str(exc))}"


def ensure_local_service_ready(
    manager,
    *,
    base_url: str = "",
    service_dir: str = "",
    wait_timeout: float = 25.0,
    stop_check=None,
    require_local_mode: bool = True,
    ignore_backoff: bool = False,
) -> tuple[bool, str]:
    """确保本机离线初音 TTS 服务已启动并响应 /health；若已配置服务目录则自动静默拉起并等待就绪。"""
    settings = manager._settings()
    url = normalize_local_tts_url(base_url or str(settings.get("tts_local_url") or DEFAULT_LOCAL_TTS_URL))

    ok, msg, _ = _ve_hook("check_local_tts_health", check_local_tts_health)(url, timeout=1.0)
    if ok:
        with manager._local_service_lock:
            reset_spawn_backoff_locked(manager)
        return True, msg

    started, start_msg = spawn_local_service_if_needed(
        manager,
        base_url=url,
        service_dir=service_dir,
        require_local_mode=require_local_mode,
        ignore_backoff=ignore_backoff,
    )
    if not started:
        return False, start_msg

    if wait_timeout <= 0:
        return True, start_msg

    deadline = time.monotonic() + float(wait_timeout)
    while time.monotonic() < deadline:
        with manager._lock:
            if manager._closed:
                return False, "语音管理器已关闭"
        if callable(stop_check) and stop_check():
            return False, "已取消等待本机 TTS 启动"
        ok_poll, msg_poll, _ = _ve_hook("check_local_tts_health", check_local_tts_health)(url, timeout=1.2)
        if ok_poll:
            with manager._local_service_lock:
                reset_spawn_backoff_locked(manager)
            return True, msg_poll
        with manager._local_service_lock:
            proc = manager._local_proc
            exited = proc is not None and proc.poll() is not None
            code = proc.returncode if (proc is not None and exited) else None
            if exited:
                cleanup_exited_proc_locked(manager)
                record_spawn_failure_locked(manager)
        if exited:
            return False, f"本机初音 TTS 服务异常退出（退出码 {code}），请查看 data/local_tts_server.log"
        time.sleep(0.4)
    with manager._local_service_lock:
        record_spawn_failure_locked(manager)
    return False, "本机初音 TTS 服务启动超时，模型可能仍在加载中，请稍后再试"


def stop_owned_local_service(manager, *, expected_gen: int | None = None) -> None:
    """仅停止由本桌宠自动拉起的本机 TTS 子进程以释放显存，不影响用户外部手动打开的窗口。"""
    with manager._local_service_lock:
        if expected_gen is not None and manager._service_gen != expected_gen:
            return
        if expected_gen is None:
            manager._service_gen += 1
        terminate_owned_proc_locked(manager)


def sync_local_service(manager, *, auto_start: bool = True) -> bool:
    """根据当前 tts_mode 自动启停本机离线 TTS 服务：切入 local 静默拉起，切离 local 自动停服释显存。"""
    with manager._lock:
        if manager._closed:
            return False
    if _is_controller_closing(manager) or manager._is_smoke_test():
        return False

    settings = manager._settings()
    tts_mode = str(settings.get("tts_mode", "off") or "off").strip().lower()
    with manager._local_service_lock:
        manager._service_gen += 1
        gen = manager._service_gen

    if tts_mode == "local":
        if not auto_start:
            return False
        url = str(settings.get("tts_local_url") or DEFAULT_LOCAL_TTS_URL)
        sdir = str(settings.get("tts_local_service_dir") or "").strip()
        if _parse_loopback_host_port(url) is None:
            return False
        if _resolve_local_tts_launch(sdir, app_dir=manager._app_dir, data_dir=manager._data_dir()) is None:
            return False

        def _bg_start():
            spawn_local_service_if_needed(
                manager,
                base_url=url,
                service_dir=sdir,
                expected_gen=gen,
                require_local_mode=True,
            )

        threading.Thread(target=_bg_start, name="MikuLocalTTSAutoStart", daemon=True).start()
        return True

    def _bg_stop():
        stop_target = getattr(manager, "stop_owned_local_service", None)
        if callable(stop_target):
            try:
                stop_target(expected_gen=gen)
                return
            except TypeError:
                with manager._local_service_lock:
                    if manager._service_gen != gen:
                        return
                stop_target()
                return
        stop_owned_local_service(manager, expected_gen=gen)

    threading.Thread(target=_bg_stop, name="MikuLocalTTSAutoStop", daemon=True).start()
    return False
