"""FFprobe & FFmpeg full-decode video, audio, VTT, and TXT integrity checker."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class VideoProbeResult:
    """Detailed result of inspecting and decoding a video file."""

    is_valid: bool
    status: str  # Verified, Corrupted, Incomplete, Missing
    resolution: str
    width: int = 0
    height: int = 0
    duration_seconds: float = 0.0
    video_codec: str = ""
    audio_codec: str = ""
    has_video: bool = False
    has_audio: bool = False
    decode_ok: bool = False
    error: str | None = None


def map_height_to_label(height: int) -> str:
    """Map actual video height in pixels to a standard quality label."""
    if height >= 2160:
        return "2160p"
    if height >= 1440:
        return "1440p"
    if height >= 1080:
        return "1080p"
    if height >= 720:
        return "720p"
    if height >= 480:
        return "480p"
    if height >= 360:
        return "360p"
    if height >= 240:
        return "240p"
    if height > 0:
        return f"{height}p"
    return "Unknown"


def verify_vtt(vtt_path: Path | str) -> bool:
    """Verify a VTT subtitle file is readable and contains WEBVTT + timestamps."""
    path = Path(vtt_path)
    try:
        if not path.exists() or not path.is_file() or path.stat().st_size == 0:
            return False
        text = path.read_text(encoding="utf-8", errors="ignore")
        return "WEBVTT" in text.upper() and "-->" in text
    except OSError:
        return False


def verify_txt(txt_path: Path | str) -> bool:
    """Verify a transcript TXT file is readable and non-empty."""
    path = Path(txt_path)
    try:
        if not path.exists() or not path.is_file() or path.stat().st_size == 0:
            return False
        return bool(path.read_text(encoding="utf-8", errors="ignore").strip())
    except OSError:
        return False


def _run_ffmpeg_decode_test(path: Path, duration_seconds: float = 0.0) -> tuple[bool, str | None]:
    """Run a full FFmpeg decode test (`ffmpeg -v error -i <file> -f null -`)."""
    cmd = ["ffmpeg", "-threads", "0", "-v", "error", "-i", str(path), "-f", "null", "-"]
    decode_timeout = max(90.0, min(600.0, duration_seconds * 0.5)) if duration_seconds > 0 else 120.0
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=decode_timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        stderr_lines = [
            line.strip()
            for line in (proc.stderr or "").splitlines()
            if line.strip()
            and "non monotonically increasing dts to muxer" not in line.lower()
        ]
        if proc.returncode != 0 or stderr_lines:
            return False, "\n".join(stderr_lines) or "FFmpeg decode error."
        return True, None
    except FileNotFoundError:
        return False, "ffmpeg executable not found on PATH."
    except subprocess.TimeoutExpired:
        return False, "FFmpeg decode test timed out."
    except OSError as exc:
        return False, f"FFmpeg execution failed: {exc}"


def probe_video(video_path: Path | str, full_decode: bool = True) -> VideoProbeResult:
    """Inspect an MP4 file with FFprobe and optionally run a full FFmpeg decode test."""
    path = Path(video_path)
    try:
        if not path.exists() or not path.is_file():
            return VideoProbeResult(
                is_valid=False, status="Missing", resolution="Missing", error="File does not exist."
            )

        if path.stat().st_size == 0:
            return VideoProbeResult(
                is_valid=False, status="Corrupted", resolution="Corrupted", error="File is 0 bytes."
            )
    except OSError as exc:
        return VideoProbeResult(
            is_valid=False,
            status="Missing",
            resolution="Missing",
            error=f"Cannot access file: {exc}",
        )

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height:format=duration",
        "-of",
        "json",
        str(path),
    ]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        return VideoProbeResult(
            is_valid=False, status="Corrupted", resolution="Unknown", error="ffprobe not found on PATH."
        )
    except subprocess.TimeoutExpired:
        return VideoProbeResult(
            is_valid=False, status="Corrupted", resolution="Corrupted", error="ffprobe timed out."
        )
    except OSError as exc:
        return VideoProbeResult(
            is_valid=False, status="Corrupted", resolution="Unknown", error=f"ffprobe failed: {exc}"
        )

    if proc.returncode != 0:
        return VideoProbeResult(
            is_valid=False,
            status="Corrupted",
            resolution="Corrupted",
            error=proc.stderr.strip() or "ffprobe failed.",
        )

    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return VideoProbeResult(
            is_valid=False, status="Corrupted", resolution="Corrupted", error="Invalid ffprobe JSON."
        )

    streams = data.get("streams") or []
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    has_video = v_stream is not None
    has_audio = a_stream is not None
    video_codec = str(v_stream.get("codec_name") or "") if v_stream else ""
    audio_codec = str(a_stream.get("codec_name") or "") if a_stream else ""
    try:
        width = int(v_stream.get("width") or 0) if v_stream else 0
    except (TypeError, ValueError):
        width = 0
    try:
        height = int(v_stream.get("height") or 0) if v_stream else 0
    except (TypeError, ValueError):
        height = 0
    try:
        duration = float((data.get("format") or {}).get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0

    if not has_video or width <= 0 or height <= 0 or duration <= 0.0:
        return VideoProbeResult(
            is_valid=False,
            status="Corrupted",
            resolution="Corrupted",
            width=width,
            height=height,
            duration_seconds=duration,
            video_codec=video_codec,
            audio_codec=audio_codec,
            has_video=has_video,
            has_audio=has_audio,
            error="Missing or invalid video stream / duration.",
        )

    decode_ok = True
    decode_err = None
    if full_decode:
        decode_ok, decode_err = _run_ffmpeg_decode_test(path, duration_seconds=duration)

    if not decode_ok:
        return VideoProbeResult(
            is_valid=False,
            status="Corrupted",
            resolution=map_height_to_label(height),
            width=width,
            height=height,
            duration_seconds=duration,
            video_codec=video_codec,
            audio_codec=audio_codec,
            has_video=has_video,
            has_audio=has_audio,
            decode_ok=False,
            error=decode_err,
        )

    return VideoProbeResult(
        is_valid=True,
        status="Verified",
        resolution=map_height_to_label(height),
        width=width,
        height=height,
        duration_seconds=duration,
        video_codec=video_codec,
        audio_codec=audio_codec,
        has_video=has_video,
        has_audio=has_audio,
        decode_ok=True,
    )
