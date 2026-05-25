"""TTS (edge-tts) y mezcla de voz + música con ffmpeg."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from ffmpeg_util import media_duration, run_cmd

# Offset y duration de WordBoundary están en unidades de 100 ns (edge-tts).
_NS_100 = 1.0 / 10_000_000.0


async def _tts_save(text: str, voice: str, out_mp3: Path) -> None:
    import edge_tts

    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(out_mp3))


def tts_cache_path(cache_dir: Path, voice: str, text: str) -> Path:
    h = hashlib.sha256(f"{voice}\n{text}".encode("utf-8")).hexdigest()
    return cache_dir / f"{h}.mp3"


def tts_words_cache_path(cache_dir: Path, voice: str, text: str) -> Path:
    h = hashlib.sha256(f"{voice}\n{text}".encode("utf-8")).hexdigest()
    return cache_dir / f"{h}.words.json"


def _load_words_json(path: Path) -> list[tuple[float, float, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    words_raw: list[Any] = data.get("words") or []
    out: list[tuple[float, float, str]] = []
    for row in words_raw:
        if isinstance(row, dict):
            t0 = float(row["t0"])
            t1 = float(row["t1"])
            txt = str(row["text"])
        else:
            if len(row) < 3:
                continue
            t0, t1, txt = float(row[0]), float(row[1]), str(row[2])
        out.append((t0, t1, txt))
    return out


def _save_words_json(path: Path, words: list[tuple[float, float, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "words": [{"t0": t0, "t1": t1, "text": txt} for (t0, t1, txt) in words],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


async def _tts_save_with_word_boundaries(
    text: str, voice: str, out_mp3: Path
) -> list[tuple[float, float, str]]:
    import edge_tts

    communicate = edge_tts.Communicate(text, voice, boundary="WordBoundary")
    words: list[tuple[float, float, str]] = []
    chunks: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio" and chunk.get("data"):
            chunks.append(chunk["data"])
        elif chunk["type"] == "WordBoundary":
            offset = float(chunk["offset"])
            dur = float(chunk["duration"])
            t0 = offset * _NS_100
            t1 = (offset + dur) * _NS_100
            txt = str(chunk.get("text") or "")
            if txt:
                words.append((t0, t1, txt))
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    out_mp3.write_bytes(b"".join(chunks))
    return words


def synthesize_tts_with_word_boundaries(
    text: str,
    voice: str,
    out_mp3: Path,
    *,
    cache_dir: Path | None,
    reuse_cache: bool,
) -> list[tuple[float, float, str]]:
    """Genera MP3 y devuelve marcas de tiempo por palabra (s, locales al audio)."""
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    if reuse_cache and cache_dir is not None:
        cached_mp3 = tts_cache_path(cache_dir, voice, text)
        cached_words = tts_words_cache_path(cache_dir, voice, text)
        if cached_mp3.is_file() and cached_words.is_file():
            import shutil

            shutil.copy2(cached_mp3, out_mp3)
            return _load_words_json(cached_words)
    words = asyncio.run(_tts_save_with_word_boundaries(text, voice, out_mp3))
    if reuse_cache and cache_dir is not None:
        import shutil

        cache_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_mp3, tts_cache_path(cache_dir, voice, text))
        _save_words_json(tts_words_cache_path(cache_dir, voice, text), words)
    return words


def synthesize_tts(
    text: str,
    voice: str,
    out_mp3: Path,
    *,
    cache_dir: Path | None,
    reuse_cache: bool,
) -> None:
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    if reuse_cache and cache_dir is not None:
        cached = tts_cache_path(cache_dir, voice, text)
        if cached.is_file():
            import shutil

            shutil.copy2(cached, out_mp3)
            return
    asyncio.run(_tts_save(text, voice, out_mp3))
    if reuse_cache and cache_dir is not None:
        import shutil

        cache_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_mp3, tts_cache_path(cache_dir, voice, text))


def build_atempo_chain(ratio: float) -> str:
    """
    ratio > 1 acelera el audio (reduce duración de salida).
    edge/atempo admite entre 0.5 y 2.0 por etapa.
    """
    if ratio <= 0:
        raise ValueError("ratio debe ser > 0")
    filters: list[str] = []
    r = ratio
    while r > 2.0:
        filters.append("atempo=2.0")
        r /= 2.0
    while r < 0.5:
        filters.append("atempo=0.5")
        r /= 0.5
    filters.append(f"atempo={r:.6f}")
    return ",".join(filters)


def normalize_voice_to_wav(
    ffmpeg: str,
    src: Path,
    dst_wav: Path,
) -> None:
    """Convierte a WAV estéreo 48 kHz sin cambiar velocidad ni tono."""
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-i",
        str(src),
        "-ac",
        "2",
        "-ar",
        "48000",
        str(dst_wav),
    ]
    run_cmd(cmd)


def preprocess_voice_clip(
    ffmpeg: str,
    ffprobe: str,
    src: Path,
    dst_wav: Path,
    max_duration: float,
) -> None:
    """
    Opcional (“modo viejo”): recorta o acelera para no superar max_duration.

    Preferir normalize_voice_to_wav cuando la duración debe ser natural.
    """
    if max_duration <= 0.05:
        raise ValueError("max_duration demasiado corta para voz")
    dur = media_duration(ffmpeg, ffprobe, src)
    if dur <= max_duration + 1e-3:
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-y",
            "-i",
            str(src),
            "-af",
            f"atrim=0:{max_duration:.6f},asetpts=PTS-STARTPTS",
            "-ac",
            "2",
            "-ar",
            "48000",
            str(dst_wav),
        ]
        run_cmd(cmd)
        return
    ratio = dur / max_duration
    chain = build_atempo_chain(ratio)
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-i",
        str(src),
        "-af",
        f"{chain},atrim=0:{max_duration:.6f},asetpts=PTS-STARTPTS",
        "-ac",
        "2",
        "-ar",
        "48000",
        str(dst_wav),
    ]
    run_cmd(cmd)


def mix_voice_music_mux(
    ffmpeg: str,
    *,
    video_path: Path,
    voice_wav: Path | None,
    music_path: Path | None,
    total_duration: float,
    music_volume: float,
    music_trim_start: float,
    output_path: Path,
    inherit_stdio: bool = False,
) -> None:
    """
    Mezcla solo AUDIO (voz + música). El vídeo ya existe y define la duración de
    referencia ``total_duration`` (segundos del MP4 silencioso).

    En ``filter_complex``, ``[0:a]`` es la voz y ``[1:a]`` la música solo por el
    orden de ``-i`` en este paso; ``amix`` las suma en **paralelo** en la misma línea
    de tiempo, no “encima” en serie. Ambas ramas van acotadas con ``apad=whole_dur``
    a ``total_duration`` para igualar la longitud referida (música en bucle si hace
    falta). El mux ``-i video -i audio`` usa ``-t total_duration`` para que vídeo
    y audio empasten en ese largo.
    """
    if music_path is None and voice_wav is None:
        raise ValueError("Se necesita voz y/o música")
    tmp_audio = output_path.parent / f"{output_path.stem}_audio.m4a"

    if music_path is not None and music_path.is_file():
        if voice_wav is not None and voice_wav.is_file():
            cmd_audio = [
                ffmpeg,
                "-hide_banner",
                "-y",
                "-i",
                str(voice_wav),
                "-stream_loop",
                "-1",
                "-i",
                str(music_path),
                "-filter_complex",
                (
                    f"[1:a]atrim=start={music_trim_start:.6f},asetpts=PTS-STARTPTS,"
                    f"apad=whole_dur={total_duration:.6f},volume={music_volume:.6f}[m];"
                    f"[0:a]apad=whole_dur={total_duration:.6f}[v];"
                    f"[v][m]amix=inputs=2:normalize=0:duration=longest[a]"
                ),
                "-map",
                "[a]",
                "-t",
                f"{total_duration:.6f}",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(tmp_audio),
            ]
        else:
            cmd_audio = [
                ffmpeg,
                "-hide_banner",
                "-y",
                "-stream_loop",
                "-1",
                "-i",
                str(music_path),
                "-af",
                (
                    f"atrim=start={music_trim_start:.6f},asetpts=PTS-STARTPTS,"
                    f"apad=whole_dur={total_duration:.6f},volume={music_volume:.6f}"
                ),
                "-t",
                f"{total_duration:.6f}",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(tmp_audio),
            ]
    else:
        cmd_audio = [
            ffmpeg,
            "-hide_banner",
            "-y",
            "-i",
            str(voice_wav),
            "-af",
            f"apad=whole_dur={total_duration:.6f}",
            "-t",
            f"{total_duration:.6f}",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(tmp_audio),
        ]
    run_cmd(cmd_audio, inherit_stdio=inherit_stdio)

    cmd_mux = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(tmp_audio),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "copy",
        "-t",
        f"{total_duration:.6f}",
        str(output_path),
    ]
    run_cmd(cmd_mux, inherit_stdio=inherit_stdio)
    try:
        tmp_audio.unlink(missing_ok=True)
    except OSError:
        pass


def build_delayed_voice_track(
    ffmpeg: str,
    *,
    clip_specs: list[tuple[float, Path]],
    pad_to_seconds: float | None,
    out_wav: Path,
    inherit_stdio: bool = False,
) -> None:
    """
    clip_specs: lista (t0_segundos, wav). Mezcla con ``amix`` tras ``adelay``.

    - ``pad_to_seconds`` ``None``: longitud salida = mezcla pura ``duration=longest``
      (no se recorta).
    - Valor positivo: añade silencio al final con ``apad=whole_dur`` hasta ese
      tiempo (solo si la mezcla es más corta; no corta narraciones largas).
    """
    if not clip_specs:
        raise ValueError("Sin clips de voz")
    n = len(clip_specs)
    inputs: list[str] = []
    for _, p in clip_specs:
        inputs.extend(["-i", str(p)])
    delay_parts: list[str] = []
    labels: list[str] = []
    for i, (t0, _) in enumerate(clip_specs):
        ms = max(0, int(round(t0 * 1000)))
        lab = f"la{i}"
        delay_parts.append(f"[{i}:a]adelay={ms}|{ms}[{lab}]")
        labels.append(f"[{lab}]")
    mix_in = "".join(labels)
    seg = (
        ";".join(delay_parts)
        + f";{mix_in}amix=inputs={n}:normalize=0:duration=longest[vmix];"
    )
    if pad_to_seconds is None:
        fc = seg + "[vmix]volume=1.0[outa]"
    else:
        if pad_to_seconds <= 0.05:
            raise ValueError("pad_to_seconds demasiado corto")
        fc = (
            seg + f"[vmix]apad=whole_dur={pad_to_seconds:.6f},asetpts=PTS-STARTPTS[outa]"
        )
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        *inputs,
        "-filter_complex",
        fc,
        "-map",
        "[outa]",
        "-ac",
        "2",
        "-ar",
        "48000",
        str(out_wav),
    ]
    run_cmd(cmd, inherit_stdio=inherit_stdio)
