"""Utilidades comunes para ffmpeg/ffprobe."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path


class FFmpegError(RuntimeError):
    pass


def _which(name: str) -> str | None:
    return shutil.which(name)


def _resolve_ffmpeg() -> str | None:
    exe = os.environ.get("VIDEO_CASA_FFMPEG") or os.environ.get("FFMPEG_EXECUTABLE")
    if exe and Path(exe).is_file():
        return str(Path(exe).resolve())
    w = _which("ffmpeg")
    if w:
        return w
    # Respaldos típicos (Windows) si no está en PATH
    guess_roots = [
        Path(r"C:\Program Files\Prezi"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages",
        Path(r"C:\ffmpeg\bin"),
    ]
    for root in guess_roots:
        if not root.is_dir():
            continue
        try:
            for p in root.rglob("ffmpeg.exe"):
                if p.is_file():
                    return str(p.resolve())
        except OSError:
            continue
    return None


def require_ffmpeg() -> tuple[str, str | None]:
    """ffmpeg obligatorio; ffprobe opcional (se usa fallback con ffmpeg -i)."""
    ffmpeg = _resolve_ffmpeg()
    ffprobe = _which("ffprobe")
    if not ffmpeg:
        raise FFmpegError(
            "No se encontro ffmpeg. Añadelo al PATH, o define VIDEO_CASA_FFMPEG "
            "con la ruta completa a ffmpeg.exe (p. ej. instalación completa desde https://ffmpeg.org)."
        )
    return ffmpeg, ffprobe


def run_cmd(
    argv: list[str],
    *,
    cwd: Path | None = None,
    inherit_stdio: bool = False,
) -> None:
    """
    Si inherit_stdio=True, no se captura salida (ver progreso de ffmpeg en consola).
    """
    if inherit_stdio:
        p = subprocess.run(argv, cwd=cwd)
        if p.returncode != 0:
            raise FFmpegError(
                f"Comando falló ({p.returncode}): {' '.join(argv)}"
            )
        return
    p = subprocess.run(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if p.returncode != 0:
        err = (p.stderr or p.stdout or "").strip()
        raise FFmpegError(f"Comando falló ({p.returncode}): {' '.join(argv)}\n{err}")


def _ffprobe_duration(ffprobe: str, path: Path) -> float:
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        str(path),
    ]
    p = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if p.returncode != 0:
        raise FFmpegError(f"ffprobe no pudo leer {path}:\n{(p.stderr or '').strip()}")
    data = json.loads(p.stdout)
    dur_s = data.get("format", {}).get("duration")
    if dur_s is None:
        raise FFmpegError(f"Sin duración en {path}")
    return float(dur_s)


def _ffmpeg_i_duration(ffmpeg: str, path: Path) -> float:
    """Parsea Duration en stderr de ffmpeg -i (útil sin ffprobe)."""
    p = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    err = (p.stderr or p.stdout or "").replace("\r", "")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", err)
    if not m:
        raise FFmpegError(
            f"No se pudo leer duración de {path} con ffmpeg -i (¿archivo corrupto o sin audio/vídeo?)."
        )
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def media_duration(ffmpeg: str, ffprobe: str | None, path: Path) -> float:
    if ffprobe:
        try:
            return _ffprobe_duration(ffprobe, path)
        except (FFmpegError, json.JSONDecodeError):
            pass
    return _ffmpeg_i_duration(ffmpeg, path)
