"""本地私有《Miku 翻唱歌单》持久化存储（纯标准库、零 PySide6 依赖）。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import difflib
import json
import math
import os
from pathlib import Path
import re
import threading
import uuid

from miku_core.music_title import clean_music_title
from settings_store import atomic_write_text


_MIN_PITCH = -12
_MAX_PITCH = 12
_MIN_GAIN_DB = -6.0
_MAX_GAIN_DB = 6.0
_MIN_REVERB_WET = 0.0
_MAX_REVERB_WET = 0.30
DEFAULT_REVERB_WET = 0.12
_MANAGED_AUDIO_EXTS = frozenset({".wav", ".mp3", ".m4a", ".flac", ".ogg"})
_NORM_STRIP_RE = re.compile(r"[\s《》<>〈〉「」『』【】\[\]（）()\"'“”‘’·•,，.。!！?？:：;；/\\\-_~～♪♫]+")


def _clamp_pitch(value) -> int:
    try:
        if isinstance(value, bool):
            return 0
        iv = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(_MIN_PITCH, min(_MAX_PITCH, iv))


def _clamp_duration(value) -> float:
    try:
        if isinstance(value, bool):
            return 0.0
        fv = float(value)
        if not math.isfinite(fv) or fv < 0.0:
            return 0.0
        return round(fv, 3)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _clamp_f0(value) -> float:
    try:
        if isinstance(value, bool):
            return 0.0
        fv = float(value)
        if not math.isfinite(fv) or fv < 0.0:
            return 0.0
        return round(fv, 2)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _clamp_optional_pitch(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        fv = float(value)
        if not math.isfinite(fv):
            return None
        return max(_MIN_PITCH, min(_MAX_PITCH, int(round(fv))))
    except (TypeError, ValueError, OverflowError):
        return None


def _clamp_gain_db(value) -> float:
    try:
        if isinstance(value, bool):
            return 0.0
        fv = float(value)
        if not math.isfinite(fv):
            return 0.0
        return round(max(_MIN_GAIN_DB, min(_MAX_GAIN_DB, fv)), 2)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _clamp_reverb_wet(value) -> float:
    try:
        if value is None or isinstance(value, bool):
            return DEFAULT_REVERB_WET
        fv = float(value)
        if not math.isfinite(fv):
            return DEFAULT_REVERB_WET
        return round(max(_MIN_REVERB_WET, min(_MAX_REVERB_WET, fv)), 4)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_REVERB_WET


def _clamp_mix_rev(value) -> int:
    try:
        if isinstance(value, bool):
            return 0
        iv = int(value or 0)
        return max(0, iv)
    except (TypeError, ValueError, OverflowError):
        return 0


def _clean_label(value, *, limit: int = 120) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in value)
    return " ".join(cleaned.split())[:limit].strip()


def _normalize_query(text: str) -> str:
    if not isinstance(text, str):
        return ""
    return _NORM_STRIP_RE.sub("", text.strip().casefold())


@dataclass
class CoverTrack:
    """单首已学会的初音本地翻唱曲目元数据。"""

    id: str
    title: str
    artist: str = ""
    audio_path: str = ""
    source_path: str = ""
    pitch_shift: int = 0
    duration_sec: float = 0.0
    favorite: bool = False
    created_at: str = ""
    play_count: int = 0
    f0_median_hz: float = 0.0
    recommended_pitch: int | None = None
    pitch_hint: str = ""
    vocal_gain_db: float = 0.0
    inst_gain_db: float = 0.0
    reverb_wet: float = DEFAULT_REVERB_WET
    can_remix: bool = False
    mix_rev: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "artist": self.artist,
            "audio_path": self.audio_path,
            "source_path": self.source_path,
            "pitch_shift": _clamp_pitch(self.pitch_shift),
            "duration_sec": _clamp_duration(self.duration_sec),
            "favorite": bool(self.favorite),
            "created_at": self.created_at,
            "play_count": max(0, int(self.play_count or 0)),
            "f0_median_hz": _clamp_f0(self.f0_median_hz),
            "recommended_pitch": _clamp_optional_pitch(self.recommended_pitch),
            "pitch_hint": _clean_label(self.pitch_hint, limit=160),
            "vocal_gain_db": _clamp_gain_db(self.vocal_gain_db),
            "inst_gain_db": _clamp_gain_db(self.inst_gain_db),
            "reverb_wet": _clamp_reverb_wet(self.reverb_wet),
            "can_remix": bool(self.can_remix),
            "mix_rev": _clamp_mix_rev(self.mix_rev),
        }

    @classmethod
    def from_dict(cls, raw: dict) -> CoverTrack | None:
        if not isinstance(raw, dict):
            return None
        tid = _clean_label(str(raw.get("id") or ""), limit=64)
        title = _clean_label(str(raw.get("title") or ""), limit=120)
        audio_path = str(raw.get("audio_path") or "").strip()
        if not tid or not title or not audio_path:
            return None
        artist = _clean_label(str(raw.get("artist") or ""), limit=80)
        source_path = str(raw.get("source_path") or "").strip()
        created_at = str(raw.get("created_at") or "").strip()
        try:
            play_count = max(0, int(raw.get("play_count", 0) or 0))
        except (TypeError, ValueError):
            play_count = 0
        return cls(
            id=tid,
            title=title,
            artist=artist,
            audio_path=audio_path,
            source_path=source_path,
            pitch_shift=_clamp_pitch(raw.get("pitch_shift", 0)),
            duration_sec=_clamp_duration(raw.get("duration_sec", 0.0)),
            favorite=bool(raw.get("favorite", False)),
            created_at=created_at,
            play_count=play_count,
            f0_median_hz=_clamp_f0(raw.get("f0_median_hz", 0.0)),
            recommended_pitch=_clamp_optional_pitch(raw.get("recommended_pitch")),
            pitch_hint=_clean_label(str(raw.get("pitch_hint") or ""), limit=160),
            vocal_gain_db=_clamp_gain_db(raw.get("vocal_gain_db", 0.0)),
            inst_gain_db=_clamp_gain_db(raw.get("inst_gain_db", 0.0)),
            reverb_wet=_clamp_reverb_wet(raw.get("reverb_wet", DEFAULT_REVERB_WET)),
            can_remix=bool(raw.get("can_remix", False)),
            mix_rev=_clamp_mix_rev(raw.get("mix_rev", 0)),
        )

    def audio_exists(self) -> bool:
        return bool(self.audio_path) and Path(self.audio_path).is_file()

    def source_exists(self) -> bool:
        return bool(self.source_path) and Path(self.source_path).is_file()


class SingCoverStore:
    """管理 data/sing_covers/covers.json 的增删改查、收藏排序、原子落盘与点唱模糊匹配。"""

    def __init__(self, data_dir: str | os.PathLike[str]):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "sing_covers"
        self.meta_path = self.root / "covers.json"
        self._lock = threading.RLock()
        self._tracks: dict[str, CoverTrack] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            self._tracks.clear()
            if not self.meta_path.is_file():
                return
            try:
                raw = json.loads(self.meta_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError, TypeError):
                return
            items = raw.get("tracks") if isinstance(raw, dict) else raw
            if not isinstance(items, list):
                return
            for entry in items:
                track = CoverTrack.from_dict(entry)
                if track is not None:
                    self._tracks[track.id] = track

    def reload(self) -> list[CoverTrack]:
        self._load()
        return self.list_tracks()

    def _save_locked(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        ordered = [t.to_dict() for t in self._sorted_tracks_locked(favorites_first=False)]
        payload = json.dumps({"version": 1, "tracks": ordered}, ensure_ascii=False, indent=2)
        atomic_write_text(self.meta_path, payload, encoding="utf-8")

    def _sorted_tracks_locked(self, *, favorites_first: bool = True) -> list[CoverTrack]:
        tracks = list(self._tracks.values())
        # 最新创建的排在前面；favorites_first=True 时收藏曲目优先置顶
        tracks.sort(key=lambda t: (t.created_at or "", t.id), reverse=True)
        if favorites_first:
            tracks.sort(key=lambda t: (0 if t.favorite else 1))
        return tracks

    def list_tracks(self, *, favorites_first: bool = True) -> list[CoverTrack]:
        with self._lock:
            return [CoverTrack(**t.to_dict()) for t in self._sorted_tracks_locked(favorites_first=favorites_first)]

    def get_track(self, track_id: str) -> CoverTrack | None:
        tid = str(track_id or "").strip()
        if not tid:
            return None
        with self._lock:
            found = self._tracks.get(tid)
            return CoverTrack(**found.to_dict()) if found is not None else None

    def add_track(
        self,
        *,
        title: str,
        audio_path: str | os.PathLike[str],
        artist: str = "",
        source_path: str | os.PathLike[str] = "",
        pitch_shift: int = 0,
        duration_sec: float = 0.0,
        favorite: bool = False,
        track_id: str | None = None,
        created_at: str | None = None,
        play_count: int = 0,
        f0_median_hz: float = 0.0,
        recommended_pitch: int | None = None,
        pitch_hint: str = "",
        vocal_gain_db: float = 0.0,
        inst_gain_db: float = 0.0,
        reverb_wet: float = DEFAULT_REVERB_WET,
        can_remix: bool = False,
        mix_rev: int = 0,
    ) -> CoverTrack:
        clean_artist = _clean_label(artist, limit=80)
        cleaned_raw_title = clean_music_title(title, artist=clean_artist) if isinstance(title, str) else ""
        clean_title = _clean_label(cleaned_raw_title, limit=120) or _clean_label(title, limit=120) or "未命名翻唱"
        clean_audio = str(audio_path or "").strip()
        if not clean_audio:
            raise ValueError("翻唱音频路径不能为空")
        clean_source = str(source_path or "").strip()
        tid = _clean_label(track_id or "", limit=64) or uuid.uuid4().hex[:12]
        stamp = (created_at or "").strip() or datetime.now().isoformat(timespec="seconds")
        track = CoverTrack(
            id=tid,
            title=clean_title,
            artist=clean_artist,
            audio_path=clean_audio,
            source_path=clean_source,
            pitch_shift=_clamp_pitch(pitch_shift),
            duration_sec=_clamp_duration(duration_sec),
            favorite=bool(favorite),
            created_at=stamp,
            play_count=max(0, int(play_count or 0)),
            f0_median_hz=_clamp_f0(f0_median_hz),
            recommended_pitch=_clamp_optional_pitch(recommended_pitch),
            pitch_hint=_clean_label(str(pitch_hint or ""), limit=160),
            vocal_gain_db=_clamp_gain_db(vocal_gain_db),
            inst_gain_db=_clamp_gain_db(inst_gain_db),
            reverb_wet=_clamp_reverb_wet(reverb_wet),
            can_remix=bool(can_remix),
            mix_rev=_clamp_mix_rev(mix_rev),
        )
        with self._lock:
            self._tracks[track.id] = track
            self._save_locked()
            return CoverTrack(**track.to_dict())

    def update_track_mix(
        self,
        track_id: str,
        *,
        audio_path: str | os.PathLike[str] | None = None,
        vocal_gain_db: float | None = None,
        inst_gain_db: float | None = None,
        reverb_wet: float | None = None,
        mix_rev: int | None = None,
        can_remix: bool | None = None,
        duration_sec: float | None = None,
    ) -> CoverTrack | None:
        """原子更新曲目实时混音结果路径与参数并安全落盘。"""
        tid = str(track_id or "").strip()
        if not tid:
            return None
        with self._lock:
            track = self._tracks.get(tid)
            if track is None:
                return None
            if audio_path is not None:
                clean_audio = str(audio_path).strip()
                if clean_audio:
                    track.audio_path = clean_audio
            if vocal_gain_db is not None:
                track.vocal_gain_db = _clamp_gain_db(vocal_gain_db)
            if inst_gain_db is not None:
                track.inst_gain_db = _clamp_gain_db(inst_gain_db)
            if reverb_wet is not None:
                track.reverb_wet = _clamp_reverb_wet(reverb_wet)
            if mix_rev is not None:
                track.mix_rev = _clamp_mix_rev(mix_rev)
            if can_remix is not None:
                track.can_remix = bool(can_remix)
            if duration_sec is not None:
                dur = _clamp_duration(duration_sec)
                if dur > 0.0:
                    track.duration_sec = dur
            self._save_locked()
            return CoverTrack(**track.to_dict())

    def rename_track(self, track_id: str, title: str, artist: str | None = None) -> CoverTrack | None:
        cleaned_raw = clean_music_title(title, artist=artist or "") if isinstance(title, str) else ""
        clean_title = _clean_label(cleaned_raw, limit=120) or _clean_label(title, limit=120)
        if not clean_title:
            return None
        with self._lock:
            track = self._tracks.get(str(track_id or "").strip())
            if track is None:
                return None
            track.title = clean_title
            if artist is not None:
                track.artist = _clean_label(artist, limit=80)
            self._save_locked()
            return CoverTrack(**track.to_dict())

    def toggle_favorite(self, track_id: str) -> CoverTrack | None:
        with self._lock:
            track = self._tracks.get(str(track_id or "").strip())
            if track is None:
                return None
            track.favorite = not track.favorite
            self._save_locked()
            return CoverTrack(**track.to_dict())

    def record_play(self, track_id: str) -> CoverTrack | None:
        with self._lock:
            track = self._tracks.get(str(track_id or "").strip())
            if track is None:
                return None
            track.play_count = max(0, int(track.play_count)) + 1
            self._save_locked()
            return CoverTrack(**track.to_dict())

    @staticmethod
    def _norm_path_key(raw: str) -> str:
        text = str(raw or "").strip()
        if not text:
            return ""
        try:
            resolved = str(Path(text).resolve())
        except OSError:
            resolved = text
        return os.path.normcase(resolved)

    def _is_managed_path(self, candidate: Path) -> bool:
        """仅允许删除 sing_covers 或 sing_capture_tmp 托管目录内的音频文件，绝不删 covers.json、目录或外部文件。"""
        raw_str = str(candidate or "").strip()
        if not raw_str or raw_str.startswith(("\\\\", "//")) or "\x00" in raw_str:
            return False
        try:
            resolved = candidate.resolve()
            meta_resolved = self.meta_path.resolve()
        except OSError:
            return False
        if os.path.normcase(str(resolved)) == os.path.normcase(str(meta_resolved)):
            return False
        if resolved.is_dir():
            return False
        if resolved.suffix.lower() not in _MANAGED_AUDIO_EXTS:
            return False
        managed_roots = (self.root, self.data_dir / "sing_capture_tmp")
        for base in managed_roots:
            try:
                base_resolved = base.resolve()
                if os.path.normcase(str(resolved)) == os.path.normcase(str(base_resolved)):
                    continue
                resolved.relative_to(base_resolved)
                return True
            except (ValueError, OSError):
                continue
        return False

    def delete_track(self, track_id: str, *, delete_files: bool = True) -> bool:
        tid = str(track_id or "").strip()
        with self._lock:
            removed = self._tracks.pop(tid, None)
            if removed is None:
                return False
            # 按归一化路径比对（防 Windows 大小写/分隔符差异误删共用重练原音）
            remaining_audio = {
                self._norm_path_key(t.audio_path)
                for t in self._tracks.values()
                if t.audio_path
            }
            remaining_sources = {
                self._norm_path_key(t.source_path)
                for t in self._tracks.values()
                if t.source_path
            }
            remaining_all = remaining_audio | remaining_sources
            self._save_locked()

        if delete_files:
            removed_audio_key = self._norm_path_key(removed.audio_path)
            if removed_audio_key and removed_audio_key not in remaining_all:
                audio_p = Path(removed.audio_path)
                if self._is_managed_path(audio_p):
                    try:
                        audio_p.unlink(missing_ok=True)
                    except OSError:
                        pass
            removed_src_key = self._norm_path_key(removed.source_path)
            if removed_src_key and removed_src_key not in remaining_all:
                src_p = Path(removed.source_path)
                if self._is_managed_path(src_p):
                    try:
                        src_p.unlink(missing_ok=True)
                    except OSError:
                        pass
        return True

    def find_by_query(self, query: str) -> CoverTrack | None:
        """按歌名/歌手模糊匹配本地已学会翻唱（自动剥离平台噪词并忽略《》书名号、大小写与空白），供聊天点唱使用。"""
        cleaned_query = clean_music_title(query) if isinstance(query, str) else ""
        norm_q = _normalize_query(cleaned_query or query)
        if not norm_q:
            return None

        with self._lock:
            candidates = self._sorted_tracks_locked(favorites_first=True)
            if not candidates:
                return None

            best_track: CoverTrack | None = None
            best_score: tuple[float, int, int, str] = (-1.0, 0, 0, "")

            for track in candidates:
                norm_title = _normalize_query(track.title)
                norm_artist = _normalize_query(track.artist)
                norm_combo = norm_title + norm_artist
                norm_rev = norm_artist + norm_title
                score = 0.0

                if norm_q == norm_title:
                    score = 100.0
                elif norm_artist and norm_q in (norm_combo, norm_rev):
                    score = 96.0
                elif norm_title and norm_q in norm_title:
                    # 越接近完整歌名得分越高
                    score = 84.0 + 10.0 * (len(norm_q) / float(max(1, len(norm_title))))
                elif norm_title and len(norm_title) >= 2 and norm_title in norm_q:
                    score = 80.0 + 10.0 * (len(norm_title) / float(max(1, len(norm_q))))
                elif norm_combo and norm_q in norm_combo:
                    score = 72.0 + 8.0 * (len(norm_q) / float(max(1, len(norm_combo))))
                elif norm_artist and len(norm_q) >= 2 and norm_q in norm_artist:
                    score = 64.0 + 6.0 * (len(norm_q) / float(max(1, len(norm_artist))))
                else:
                    ratio_title = difflib.SequenceMatcher(None, norm_q, norm_title).ratio() if norm_title else 0.0
                    ratio_combo = difflib.SequenceMatcher(None, norm_q, norm_combo).ratio() if norm_combo else 0.0
                    ratio = max(ratio_title, ratio_combo)
                    if ratio >= 0.60:
                        score = 40.0 + ratio * 25.0

                if score <= 0.0:
                    continue
                rank = (score, 1 if track.favorite else 0, int(track.play_count), track.created_at or "")
                if rank > best_score:
                    best_score = rank
                    best_track = track

            return CoverTrack(**best_track.to_dict()) if best_track is not None else None
