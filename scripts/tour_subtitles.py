"""Subtítulos ASS tipo karaoke (edge-tts WordBoundary) y quemado con ffmpeg."""

from __future__ import annotations

import re
from pathlib import Path

from ffmpeg_util import run_cmd


def escape_ass_text(s: str) -> str:
    return (
        s.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\n", r"\N")
    )


def format_ass_time(seconds: float) -> str:
    """H:MM:SS.cc (centésimas) para ASS."""
    cs_total = max(0, int(round(seconds * 100)))
    h = cs_total // 360_000
    cs_total %= 360_000
    m = cs_total // 6_000
    cs_total %= 6_000
    sec = cs_total // 100
    cs = cs_total % 100
    return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"


def _subtitles_vf_path_token(path: Path) -> str:
    """Ruta segura para el filtro vf subtitles en Windows/ffmpeg."""
    s = path.resolve().as_posix()
    if re.match(r"^[A-Za-z]:/", s):
        return re.sub(r"^([A-Za-z]):/", r"\1\\\:/", s, count=1)
    return s.replace(":", r"\:")


def write_section_karaoke_ass(
    out_ass: Path,
    words_per_section: list[list[tuple[float, float, str]]],
    section_starts_global: list[float],
    *,
    play_res_x: int = 1920,
    play_res_y: int = 1080,
    alignment: int = 5,
    font_size: int = 62,
    margin_l: int = 80,
    margin_r: int = 80,
    margin_v: int = 96,
    font_name: str = "Arial",
) -> None:
    """Escribe ASS con una línea Dialogue por sección (karaoke \\kf por palabra)."""
    if len(words_per_section) != len(section_starts_global):
        raise ValueError("words_per_section y section_starts_global deben alinearse")

    secondary = "&H00606060"
    primary = "&H0000FFF0"

    header = (
        "[Script Info]\n"
        "Title: video-casa karaoke\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {play_res_x}\n"
        f"PlayResY: {play_res_y}\n"
        "ScaledBorderAndShadow: yes\n"
        "WrapStyle: 2\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Karaoke,{font_name},{font_size},{primary},{secondary},"
        f"&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,4,2,{alignment},"
        f"{margin_l},{margin_r},{margin_v},1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n"
    )

    events: list[str] = []
    for i, words in enumerate(words_per_section):
        if not words:
            continue
        base = section_starts_global[i]
        t_start = base + words[0][0]
        t_end = base + words[-1][1]
        if t_end <= t_start + 1e-4:
            t_end = t_start + 0.05
        parts: list[str] = []
        for t0, t1, txt in words:
            if not txt:
                continue
            span = max(1, int(round((t1 - t0) * 100)))
            parts.append(f"{{\\kf{span}}}{escape_ass_text(txt)} ")
        body = "".join(parts).rstrip()
        if not body:
            continue
        events.append(
            f"Dialogue: 0,{format_ass_time(t_start)},{format_ass_time(t_end)},"
            f"Karaoke,,0,0,0,,{body}\n"
        )

    out_ass.parent.mkdir(parents=True, exist_ok=True)
    out_ass.write_text(header + "".join(events), encoding="utf-8-sig")


def burn_ass_subtitles(
    ffmpeg: str,
    *,
    video_path: Path,
    ass_path: Path,
    output_path: Path,
    crf: str = "18",
    preset: str = "medium",
    inherit_stdio: bool = False,
) -> None:
    """Re-codifica vídeo con subtítulos ASS quemados (libx264 + yuv420p)."""
    token = _subtitles_vf_path_token(ass_path)
    vf = f"subtitles={token}:charenc=UTF-8"
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        crf,
        "-pix_fmt",
        "yuv420p",
        str(output_path),
    ]
    run_cmd(cmd, inherit_stdio=inherit_stdio)
