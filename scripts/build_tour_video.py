"""
Genera un video 1920x1080@30 a partir de assets en subcarpetas ordenadas por nombre
o por el guion.md. Requiere ffmpeg y ffprobe en PATH. TTS opcional (edge-tts).
Opcional --subs karaoke quema subtítulos ASS (palabra a palabra) en el vídeo con
WordBoundary del mismo motor TTS antes del mux (re-codifica vídeo una vez más).
"""

from __future__ import annotations

import argparse
import random
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ffmpeg_util import FFmpegError, media_duration, require_ffmpeg, run_cmd, _which
from guion_parse import GuionSection, load_guion_sections
from tour_audio import (
    build_delayed_voice_track,
    mix_voice_music_mux,
    normalize_voice_to_wav,
    synthesize_tts,
    synthesize_tts_with_word_boundaries,
)
from tour_subtitles import burn_ass_subtitles, write_section_karaoke_ass
from tour_timeline import (
    base_transition_durations,
    build_xfade_chain,
    flatten_media_guion_order,
    partial_segment_total_duration,
    section_segment_index_ranges,
    section_time_windows,
    segment_output_starts,
    snap_transitions_to_bpm,
    total_output_duration,
)

IMAGE_EXT = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"})
VIDEO_EXT = frozenset({".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"})

W, H, FPS = 1920, 1080, 30

# Margen por sección al ajustar vídeo a narración natural (s)
SECTION_VOICE_TIMING_EPS = 0.06
# Cola de seguridad al igualar vídeo y pista de voz (s)
MASTER_TAIL_PAD_S = 0.12


@dataclass(frozen=True)
class BuildConfig:
    image_duration: float = 3.0
    video_full_through: float = 12.0
    video_long_ratio: float = 0.35
    conjunto_max_duration: float = 60.0


def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXT


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXT


def discover_media(assets_root: Path) -> list[Path]:
    if not assets_root.is_dir():
        raise FileNotFoundError(f"No existe la carpeta de assets: {assets_root}")
    out: list[Path] = []
    for sub in sorted(assets_root.iterdir(), key=lambda p: p.name.lower()):
        if not sub.is_dir():
            continue
        files = [p for p in sub.iterdir() if p.is_file()]
        media = [p for p in files if is_image(p) or is_video(p)]
        for p in sorted(media, key=lambda x: x.name.lower()):
            out.append(p)
    return out


def is_conjunto_finale(path: Path, assets_root: Path) -> bool:
    if not is_video(path):
        return False
    try:
        path.resolve().relative_to(assets_root.resolve())
    except ValueError:
        return False
    pname = path.parent.name.lower()
    if not (pname.startswith("10") and "conjunto" in pname):
        return False
    vids = sorted(
        [p for p in path.parent.iterdir() if p.is_file() and is_video(p)],
        key=lambda p: p.name.lower(),
    )
    if not vids:
        return False
    return path.resolve() == vids[-1].resolve()


def compute_target_output_duration(
    path: Path, source_duration: float, assets_root: Path, cfg: BuildConfig
) -> float:
    """Duracion objetivo del segmento de salida para un video (no imagen)."""
    d = source_duration
    if d <= cfg.video_full_through + 1e-6:
        t_out = d
    else:
        t_out = d * cfg.video_long_ratio
    if is_conjunto_finale(path, assets_root):
        t_out = min(t_out, cfg.conjunto_max_duration)
    return max(t_out, 0.05)


def expected_segment_duration(
    path: Path,
    source_duration: float | None,
    assets_root: Path,
    cfg: BuildConfig,
) -> float:
    if is_image(path):
        return cfg.image_duration
    if source_duration is None:
        raise ValueError("Video sin duración")
    return compute_target_output_duration(path, source_duration, assets_root, cfg)


def video_filter_complex(source_duration: float, target_out: float) -> tuple[str, float]:
    """Devuelve (filter_graph, duracion de salida)."""
    D = source_duration
    T = target_out
    eps = 1e-3
    if T + eps >= D:
        filt = (
            f"[0:v]trim=duration={D:.6f},setpts=PTS-STARTPTS[vpre];"
            f"[vpre]scale={W}:{H}:force_original_aspect_ratio=decrease,"
            f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,format=yuv420p,fps={FPS}[vout]"
        )
        return filt, D

    head_src = min(1.2, max(0.35, D * 0.15))
    tail_src = min(1.2, max(0.35, D * 0.15))
    if head_src + tail_src >= D - 1e-3:
        head_src = D * 0.25
        tail_src = D * 0.25
    mid_src = D - head_src - tail_src
    if mid_src <= 1e-3:
        scale = T / D
        filt = (
            f"[0:v]setpts={scale:.6f}*PTS,trim=duration={T:.6f},setpts=PTS-STARTPTS[vpre];"
            f"[vpre]scale={W}:{H}:force_original_aspect_ratio=decrease,"
            f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,format=yuv420p,fps={FPS}[vout]"
        )
        return filt, T

    head_out = head_src
    tail_out = tail_src
    budget = T - head_out - tail_out
    if budget <= 0.02:
        scale = T / D
        filt = (
            f"[0:v]setpts={scale:.6f}*PTS,trim=duration={T:.6f},setpts=PTS-STARTPTS[vpre];"
            f"[vpre]scale={W}:{H}:force_original_aspect_ratio=decrease,"
            f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,format=yuv420p,fps={FPS}[vout]"
        )
        return filt, T

    pts_mul = budget / mid_src
    tail_start = D - tail_src
    filt = (
        f"[0:v]trim=start=0:end={head_src:.6f},setpts=PTS-STARTPTS[v0];"
        f"[0:v]trim=start={head_src:.6f}:end={tail_start:.6f},setpts={pts_mul:.6f}*(PTS-STARTPTS)[v1];"
        f"[0:v]trim=start={tail_start:.6f}:end={D:.6f},setpts=PTS-STARTPTS[v2];"
        f"[v0][v1][v2]concat=n=3:v=1:a=0[vpre];"
        f"[vpre]scale={W}:{H}:force_original_aspect_ratio=decrease,"
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,format=yuv420p,fps={FPS}[vout]"
    )
    return filt, T


def render_image_segment(ffmpeg: str, src: Path, dst: Path, image_duration: float) -> None:
    vf = (
        f"format=yuv420p,scale={W}:{H}:force_original_aspect_ratio=decrease,"
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,fps={FPS}"
    )
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-loop",
        "1",
        "-t",
        f"{image_duration:.6f}",
        "-i",
        str(src),
        "-vf",
        vf,
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        str(dst),
    ]
    run_cmd(cmd)


def render_video_segment(
    ffmpeg: str,
    src: Path,
    dst: Path,
    source_duration: float,
    target_out: float,
) -> None:
    filt, _ = video_filter_complex(source_duration, target_out)
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-i",
        str(src),
        "-filter_complex",
        filt,
        "-map",
        "[vout]",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        str(dst),
    ]
    run_cmd(cmd)


def concatenate_segments_xfade(
    ffmpeg: str,
    segment_paths: list[Path],
    durs: list[float],
    transition_durs: list[float],
    out_path: Path,
    rng: random.Random,
    *,
    inherit_stdio: bool = False,
    crf: str = "18",
) -> None:
    if len(segment_paths) != len(durs):
        raise ValueError("segment_paths y durs deben tener la misma longitud")
    if len(segment_paths) == 1:
        shutil.copy2(segment_paths[0], out_path)
        return

    fc, final_tag = build_xfade_chain(len(segment_paths), durs, transition_durs, rng)
    inputs: list[str] = []
    for p in segment_paths:
        inputs.extend(["-i", str(p)])

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        *inputs,
        "-filter_complex",
        fc,
        "-map",
        final_tag,
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        crf,
        "-pix_fmt",
        "yuv420p",
        str(out_path),
    ]
    run_cmd(cmd, inherit_stdio=inherit_stdio)


def loop_mp4_to_duration(
    ffmpeg: str,
    src: Path,
    target_seconds: float,
    dst: Path,
    *,
    inherit_stdio: bool = False,
) -> None:
    if target_seconds <= 0.05:
        raise ValueError("target_seconds demasiado corto")
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-stream_loop",
        "-1",
        "-i",
        str(src),
        "-t",
        f"{target_seconds:.6f}",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        str(dst),
    ]
    run_cmd(cmd, inherit_stdio=inherit_stdio)


def extend_video_black_tail(
    ffmpeg: str,
    src: Path,
    extra_seconds: float,
    dst: Path,
    *,
    inherit_stdio: bool = False,
) -> None:
    if extra_seconds <= 1e-4:
        shutil.copy2(src, dst)
        return
    vf = f"tpad=stop_mode=add:stop_duration={extra_seconds:.6f}:color=black"
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-i",
        str(src),
        "-vf",
        vf,
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        str(dst),
    ]
    run_cmd(cmd, inherit_stdio=inherit_stdio)


def render_final(
    ffmpeg: str,
    segment_paths: list[Path],
    durs: list[float],
    out_path: Path,
    transition_durs: list[float],
    seed: int,
    *,
    inherit_stdio: bool = False,
) -> None:
    rng = random.Random(seed)
    concatenate_segments_xfade(
        ffmpeg,
        segment_paths,
        durs,
        transition_durs,
        out_path,
        rng,
        inherit_stdio=inherit_stdio,
        crf="18",
    )


def dry_run_print(
    files: list[Path],
    ffmpeg_bin: str | None,
    ffprobe_bin: str | None,
    assets_root: Path,
    cfg: BuildConfig,
) -> None:
    for p in files:
        kind = "imagen" if is_image(p) else "video"
        if is_image(p):
            exp = cfg.image_duration
            print(f"{p} | {kind} | duracion_fuente=n/a | segmento~{exp:.2f}s")
        else:
            if not ffmpeg_bin:
                print(f"{p} | {kind} | (necesita ffmpeg para duracion)")
                continue
            d = media_duration(ffmpeg_bin, ffprobe_bin, p)
            exp = expected_segment_duration(p, d, assets_root, cfg)
            conj = " conjunto_finale" if is_conjunto_finale(p, assets_root) else ""
            print(
                f"{p} | {kind} | duracion_fuente={d:.3f}s | segmento~{exp:.2f}s{conj}"
            )


def dry_run_gu_sections_timeline(
    files: list[Path],
    counts: list[int],
    sections: list[GuionSection],
    ffmpeg_bin: str,
    ffprobe_bin: str | None,
    assets_root: Path,
    cfg: BuildConfig,
    base_transition: float,
    music_bpm: float,
    music_sync_max_shift: float,
) -> None:
    dry_run_print(files, ffmpeg_bin, ffprobe_bin, assets_root, cfg)
    durs: list[float] = []
    for p in files:
        if is_image(p):
            durs.append(cfg.image_duration)
        else:
            sd = media_duration(ffmpeg_bin, ffprobe_bin, p)
            durs.append(compute_target_output_duration(p, sd, assets_root, cfg))
    tdurs = base_transition_durations(durs, base_transition)
    if music_bpm > 0:
        tdurs = snap_transitions_to_bpm(
            durs, tdurs, base_transition, music_bpm, music_sync_max_shift
        )
    starts = segment_output_starts(durs, tdurs)
    total = total_output_duration(durs, tdurs)
    ranges = section_segment_index_ranges(counts)
    print("\n--- Ventanas por sección (guion) ---", file=sys.stderr)
    for sec, (lo, hi) in zip(sections, ranges):
        t0, t1 = section_time_windows(starts, durs, tdurs, lo, hi)
        b_i = partial_segment_total_duration(lo, hi, durs, tdurs)
        print(
            f"## {sec.num:02d} {sec.title} | segmentos [{lo}..{hi}] | "
            f"línea antigua≈{t0:.2f}s–{t1:.2f}s (Δ{t1 - t0:.2f}s) | "
            f"B_i (solo segmentos esta sección)≈{b_i:.2f}s "
            "| con TTS activo la sección puede alargarse en bucle hasta V_i",
            file=sys.stderr,
        )
    print(f"Duración total estimada (vídeo, encadenado global segmentos): {total:.2f}s", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Monta un video publicitario desde assets ordenados por guion o por carpetas."
    )
    ap.add_argument(
        "--assets",
        type=Path,
        required=True,
        help="Carpeta raiz que contiene subcarpetas (00..., 01..., etc.)",
    )
    ap.add_argument(
        "--output",
        type=Path,
        default=Path("casa_tour.mp4"),
        help="Ruta del MP4 de salida",
    )
    ap.add_argument(
        "--guion",
        type=Path,
        default=Path("guion.md"),
        help="Ruta al guion.md (orden de escenas y narración).",
    )
    ap.add_argument(
        "--ignore-guion",
        action="store_true",
        help="Usar orden antiguo por carpetas (sin TTS según guion).",
    )
    ap.add_argument(
        "--transition-dur",
        type=float,
        default=0.5,
        help="Duracion base de transicion xfade (se acorta en clips muy cortos)",
    )
    ap.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Semilla para elegir tipos de transicion",
    )
    ap.add_argument(
        "--music",
        type=Path,
        default=None,
        help="Pista musical (mp3/wav); volumen 30%% respecto a voz en mezcla.",
    )
    ap.add_argument(
        "--music-volume",
        type=float,
        default=0.3,
        help="Ganancia de música en la mezcla (voz a 1.0). Por defecto 0.3",
    )
    ap.add_argument(
        "--music-trim-start",
        type=float,
        default=0.0,
        help="Segundos a recortar al inicio de la música antes del bucle/mezcla.",
    )
    ap.add_argument(
        "--music-bpm",
        type=float,
        default=0.0,
        help="Si >0, ajusta ligeramente transiciones hacia rejilla de pulsos.",
    )
    ap.add_argument(
        "--music-sync-max-shift",
        type=float,
        default=0.12,
        help="Tope de corrección (s) al alinear cortes con --music-bpm.",
    )
    ap.add_argument(
        "--tts-voice",
        type=str,
        default="es-CO-SalomeNeural",
        help="Voz edge-tts (por defecto femenina es-CO-SalomeNeural).",
    )
    ap.add_argument(
        "--tts-cache-dir",
        type=Path,
        default=Path(".cache/tts"),
        help="Carpeta para reusar MP3 de TTS entre ejecuciones.",
    )
    ap.add_argument(
        "--reuse-tts-cache",
        action="store_true",
        help="Reutilizar/guardar archivos TTS en --tts-cache-dir.",
    )
    ap.add_argument(
        "--voice-section-margin",
        type=float,
        default=0.2,
        help=(
            "Con guion + TTS: espacio mínimo (s) antes de que empiece "
            "la siguiente locución tras acabar la de la sección actual "
            "(se prolonga la sección con bucle si hace falta)."
        ),
    )
    ap.add_argument(
        "--no-tts",
        action="store_true",
        help="No generar narración; solo música si --music.",
    )
    ap.add_argument(
        "--video-only",
        action="store_true",
        help="Salida solo vídeo (sin pista de audio final).",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Solo lista archivos y duraciones previstas; no codifica",
    )
    ap.add_argument(
        "--keep-temp",
        action="store_true",
        help="No borrar segmentos temporales (útil para depurar)",
    )
    ap.add_argument(
        "--image-duration",
        type=float,
        default=3.0,
        help="Duración en pantalla de cada foto (segundos). Por defecto 3",
    )
    ap.add_argument(
        "--video-full-through",
        type=float,
        default=12.0,
        help=(
            "Si el video dura esto o menos, se muestra entero a 1x "
            "(sin compresion proporcional)"
        ),
    )
    ap.add_argument(
        "--video-long-ratio",
        type=float,
        default=0.35,
        help=(
            "Para videos mas largos que --video-full-through: "
            "duracion de salida = duracion_fuente * este factor"
        ),
    )
    ap.add_argument(
        "--conjunto-max-duration",
        type=float,
        default=60.0,
        help=(
            "Tope de segundos para el ultimo video de la carpeta "
            "10...Conjunto..."
        ),
    )
    ap.add_argument(
        "--verbose",
        action="store_true",
        help="Imprime en consola cada etapa y segmento (use con salida sin buffer).",
    )
    ap.add_argument(
        "--ffmpeg-progress",
        action="store_true",
        help="Muestra la salida de ffmpeg en unión xfade, mezcla de audio y mux (detallado).",
    )
    ap.add_argument(
        "--subs",
        choices=["none", "karaoke"],
        default="none",
        help=(
            "Subtítulos quemados en el vídeo: none | karaoke "
            "(guion + TTS alineados con WordBoundary de edge-tts; recodifica vídeo)."
        ),
    )
    args = ap.parse_args()

    if args.subs == "karaoke" and (
        args.ignore_guion or args.video_only or args.no_tts
    ):
        print(
            "--subs karaoke requiere guion (omitir --ignore-guion) "
            "y TTS activo (sin --video-only ni --no-tts).",
            file=sys.stderr,
        )
        return 1

    cfg = BuildConfig(
        image_duration=args.image_duration,
        video_full_through=args.video_full_through,
        video_long_ratio=args.video_long_ratio,
        conjunto_max_duration=args.conjunto_max_duration,
    )

    assets_resolved = args.assets.resolve()
    sections = None if args.ignore_guion else load_guion_sections(args.guion.resolve())

    try:
        if sections is not None:
            files, counts = flatten_media_guion_order(
                assets_resolved, sections, is_image, is_video
            )
        else:
            files = discover_media(args.assets)
            counts = []
    except (FileNotFoundError, OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1

    if not files:
        print("No se hallaron imagenes ni videos en subcarpetas.", file=sys.stderr)
        return 1

    if args.dry_run:
        try:
            ffmpeg_bin, ffprobe_bin = require_ffmpeg()
        except FFmpegError as e:
            print(e, file=sys.stderr)
            ffmpeg_bin, ffprobe_bin = None, None
        if sections is not None and ffmpeg_bin:
            dry_run_gu_sections_timeline(
                files,
                counts,
                sections,
                ffmpeg_bin,
                ffprobe_bin,
                assets_resolved,
                cfg,
                args.transition_dur,
                args.music_bpm,
                args.music_sync_max_shift,
            )
        elif sections is not None:
            dry_run_print(files, ffmpeg_bin, ffprobe_bin, assets_resolved, cfg)
            if not ffmpeg_bin:
                print(
                    "Instale ffmpeg y añadalo al PATH (o VIDEO_CASA_FFMPEG) "
                    "para ver duraciones y la línea de tiempo por sección.",
                    file=sys.stderr,
                )
        else:
            dry_run_print(files, ffmpeg_bin, ffprobe_bin, assets_resolved, cfg)
        return 0

    try:
        ffmpeg_bin, ffprobe_bin = require_ffmpeg()
    except FFmpegError as e:
        print(e, file=sys.stderr)
        return 1

    do_tts = (
        sections is not None
        and not args.video_only
        and not args.no_tts
    )
    do_music = args.music is not None and Path(args.music).is_file()
    do_mux = not args.video_only and (do_tts or do_music)

    if do_mux and not do_tts and not do_music:
        do_mux = False

    voice_led = sections is not None and do_tts
    want_karaoke_ass = args.subs == "karaoke"

    if args.verbose:
        print(
            f"[init] Medios a procesar: {len(files)} | salida: {args.output}",
            flush=True,
        )
        print(
            f"[init] Guion: {sections is not None} | TTS: {do_tts} | "
            f"musica en mezcla: {do_music} | mux audio final: {do_mux} | "
            f"subs: {args.subs}",
            flush=True,
        )

    tmp_root = Path(tempfile.mkdtemp(prefix="tour_video_"))
    segments: list[Path] = []
    silent_video_path = tmp_root / "silent_out.mp4" if do_mux else Path(args.output).resolve()
    try:
        for i, path in enumerate(files):
            if args.verbose:
                kind = "imagen" if is_image(path) else "video"
                print(
                    f"[{i + 1}/{len(files)}] Codificando ({kind}): {path.name}",
                    flush=True,
                )
            seg = tmp_root / f"seg_{i:04d}.mp4"
            if is_image(path):
                render_image_segment(ffmpeg_bin, path, seg, cfg.image_duration)
            elif is_video(path):
                dur = media_duration(ffmpeg_bin, ffprobe_bin, path)
                target = compute_target_output_duration(
                    path, dur, assets_resolved, cfg
                )
                render_video_segment(ffmpeg_bin, path, seg, dur, target)
            else:
                continue
            segments.append(seg)

        durs = [media_duration(ffmpeg_bin, ffprobe_bin, p) for p in segments]
        transition_durs = base_transition_durations(durs, args.transition_dur)
        if args.music_bpm > 0:
            transition_durs = snap_transitions_to_bpm(
                durs,
                transition_durs,
                args.transition_dur,
                args.music_bpm,
                args.music_sync_max_shift,
            )

        args.output.parent.mkdir(parents=True, exist_ok=True)

        clip_specs_voice: list[tuple[float, Path]] | None = None
        voice_latest_end_s: float | None = None
        starts_for_subs: list[float] | None = None
        section_words_lists: list[list[tuple[float, float, str]]] | None = (
            [] if want_karaoke_ass and voice_led else None
        )
        video_mux_path = silent_video_path

        if not voice_led:
            if args.verbose:
                est = total_output_duration(durs, transition_durs)
                print(
                    f"[xfade] Uniendo {len(segments)} clips "
                    f"(duración estimada {est:.1f}s)...",
                    flush=True,
                )
            render_final(
                ffmpeg_bin,
                segments,
                durs,
                silent_video_path,
                transition_durs,
                args.seed,
                inherit_stdio=args.ffmpeg_progress,
            )
            video_mux_path = silent_video_path
        else:
            ranges = section_segment_index_ranges(counts)
            nsec = len(ranges)
            voice_sec_durs: list[float] = []
            proc_wavs: list[Path] = []
            for idx, (sec, (_, _hi)) in enumerate(zip(sections, ranges)):
                if args.verbose:
                    print(
                        f"[tts {idx + 1}/{nsec}] Sección "
                        f"{sec.num:02d} — {sec.title}",
                        flush=True,
                    )
                raw_mp3 = tmp_root / f"tts_{sec.num:02d}.mp3"
                proc_wav = tmp_root / f"voice_{sec.num:02d}.wav"
                if section_words_lists is not None:
                    ws = synthesize_tts_with_word_boundaries(
                        sec.audio_text,
                        args.tts_voice,
                        raw_mp3,
                        cache_dir=args.tts_cache_dir.resolve(),
                        reuse_cache=args.reuse_tts_cache,
                    )
                    section_words_lists.append(ws)
                else:
                    synthesize_tts(
                        sec.audio_text,
                        args.tts_voice,
                        raw_mp3,
                        cache_dir=args.tts_cache_dir.resolve(),
                        reuse_cache=args.reuse_tts_cache,
                    )
                normalize_voice_to_wav(ffmpeg_bin, raw_mp3, proc_wav)
                voice_sec_durs.append(
                    media_duration(ffmpeg_bin, ffprobe_bin, proc_wav)
                )
                proc_wavs.append(proc_wav)

            bd_between: list[float] = []
            for sk in range(nsec - 1):
                bd_between.append(transition_durs[ranges[sk][1]])

            b_per_sec = [
                partial_segment_total_duration(lo, hi, durs, transition_durs)
                for (lo, hi) in ranges
            ]
            needs: list[float] = [
                max(b_per_sec[i], voice_sec_durs[i]) + SECTION_VOICE_TIMING_EPS
                for i in range(nsec)
            ]
            for _ in range(32):
                changed = False
                for i in range(nsec - 1):
                    gap = needs[i] - bd_between[i] - voice_sec_durs[i]
                    if gap + 1e-6 < args.voice_section_margin:
                        needs[i] += args.voice_section_margin - gap
                        changed = True
                if not changed:
                    break

            loop_paths: list[Path] = []
            needs_probe: list[float] = []
            if args.verbose:
                print(
                    "[secciones] Base + bucles por narración (voz sin compresión)...",
                    flush=True,
                )
            for i, (lo, hi) in enumerate(ranges):
                base_p = tmp_root / f"sec_{i:04d}_base.mp4"
                loop_p = tmp_root / f"sec_{i:04d}_loop.mp4"
                seg_paths_slice = segments[lo : hi + 1]
                durs_slice = durs[lo : hi + 1]
                if len(seg_paths_slice) == 1:
                    shutil.copy2(seg_paths_slice[0], base_p)
                else:
                    td_slice = transition_durs[lo:hi]
                    sec_rng = random.Random(
                        args.seed + i * 104729 + len(seg_paths_slice)
                    )
                    concatenate_segments_xfade(
                        ffmpeg_bin,
                        seg_paths_slice,
                        durs_slice,
                        td_slice,
                        base_p,
                        sec_rng,
                        inherit_stdio=args.ffmpeg_progress,
                        crf="20",
                    )
                loop_mp4_to_duration(
                    ffmpeg_bin,
                    base_p,
                    needs[i],
                    loop_p,
                    inherit_stdio=args.ffmpeg_progress,
                )
                needs_probe.append(
                    media_duration(ffmpeg_bin, ffprobe_bin, loop_p)
                )
                loop_paths.append(loop_p)

            silent_section_mp4 = tmp_root / "silent_sections.mp4"
            if args.verbose:
                tv_est_sec = total_output_duration(needs_probe, bd_between)
                print(
                    f"[xfade] Uniendo {nsec} bloques de guion "
                    f"(≈{tv_est_sec:.1f}s)...",
                    flush=True,
                )
            render_final(
                ffmpeg_bin,
                loop_paths,
                needs_probe,
                silent_section_mp4,
                bd_between,
                args.seed,
                inherit_stdio=args.ffmpeg_progress,
            )

            vid_base_dur = media_duration(
                ffmpeg_bin, ffprobe_bin, silent_section_mp4
            )
            starts_v = segment_output_starts(needs_probe, bd_between)
            natural_voice_end = max(
                starts_v[i] + voice_sec_durs[i] for i in range(nsec)
            )
            voice_latest_end_s = natural_voice_end
            master_dur = max(
                vid_base_dur, natural_voice_end + MASTER_TAIL_PAD_S
            )
            pad_vid = master_dur - vid_base_dur
            video_mux_path = silent_section_mp4
            if pad_vid > 1e-3:
                padded_mp4 = tmp_root / "silent_sections_padded.mp4"
                extend_video_black_tail(
                    ffmpeg_bin,
                    silent_section_mp4,
                    pad_vid,
                    padded_mp4,
                    inherit_stdio=args.ffmpeg_progress,
                )
                video_mux_path = padded_mp4

            clip_specs_voice = [
                (starts_v[i], proc_wavs[i]) for i in range(nsec)
            ]
            if want_karaoke_ass:
                starts_for_subs = list(starts_v)

        total_video_dur = media_duration(ffmpeg_bin, ffprobe_bin, video_mux_path)
        if args.verbose:
            print(
                f"[video] Duración del MP4 silencioso final: "
                f"{total_video_dur:.3f}s",
                flush=True,
            )

        voice_wav_path: Path | None = None

        if do_mux:
            if voice_led and clip_specs_voice is not None:
                if voice_latest_end_s is not None:
                    need_vid = voice_latest_end_s + MASTER_TAIL_PAD_S
                    if total_video_dur + 5e-3 < need_vid:
                        guard_extra = tmp_root / "silent_voice_guard.mp4"
                        extend_video_black_tail(
                            ffmpeg_bin,
                            video_mux_path,
                            need_vid - total_video_dur,
                            guard_extra,
                            inherit_stdio=args.ffmpeg_progress,
                        )
                        video_mux_path = guard_extra
                        total_video_dur = media_duration(
                            ffmpeg_bin, ffprobe_bin, video_mux_path
                        )
                        if args.verbose:
                            print(
                                f"[audio] Extensión de vídeo (cola técnica) "
                                f"→ duración≈{total_video_dur:.3f}s",
                                flush=True,
                            )
                voice_wav_path = tmp_root / "voice_mix.wav"
                if args.verbose:
                    print(
                        "[audio] Pista de voz (narración natural al largo vídeo)...",
                        flush=True,
                    )
                build_delayed_voice_track(
                    ffmpeg_bin,
                    clip_specs=clip_specs_voice,
                    pad_to_seconds=total_video_dur,
                    out_wav=voice_wav_path,
                    inherit_stdio=args.ffmpeg_progress,
                )

            music_path: Path | None = (
                Path(args.music).resolve() if do_music else None
            )

            mux_len = total_video_dur
            if voice_wav_path is not None and voice_wav_path.is_file():
                vwav = media_duration(ffmpeg_bin, ffprobe_bin, voice_wav_path)
                mux_len = max(mux_len, vwav + 2e-2)
            if mux_len > total_video_dur + 1e-3:
                ext_mux = tmp_root / "silent_for_mux_fit.mp4"
                extend_video_black_tail(
                    ffmpeg_bin,
                    video_mux_path,
                    mux_len - total_video_dur,
                    ext_mux,
                    inherit_stdio=args.ffmpeg_progress,
                )
                video_mux_path = ext_mux
                total_video_dur = media_duration(ffmpeg_bin, ffprobe_bin, video_mux_path)
                if args.verbose:
                    print(
                        "[mux] Ajuste extra de vídeo al largo de la pista de voz.",
                        flush=True,
                    )

            if (
                section_words_lists is not None
                and starts_for_subs is not None
                and want_karaoke_ass
            ):
                if len(section_words_lists) != len(starts_for_subs):
                    raise RuntimeError(
                        "Inconsistencia entre secciones de guion y "
                        "tiempos de subtítulos (karaoke)."
                    )
                ass_path = tmp_root / "karaoke.ass"
                write_section_karaoke_ass(
                    ass_path,
                    section_words_lists,
                    starts_for_subs,
                    play_res_x=W,
                    play_res_y=H,
                )
                burned_path = tmp_root / "silent_burnsubs.mp4"
                if args.verbose:
                    print(
                        "[subs] Quemando subtítulos karaoke (libx264, sin audio)...",
                        flush=True,
                    )
                burn_ass_subtitles(
                    ffmpeg_bin,
                    video_path=video_mux_path,
                    ass_path=ass_path,
                    output_path=burned_path,
                    crf="18",
                    inherit_stdio=args.ffmpeg_progress,
                )
                video_mux_path = burned_path
                total_video_dur = media_duration(
                    ffmpeg_bin, ffprobe_bin, video_mux_path
                )

            if voice_wav_path is not None or music_path is not None:
                if args.verbose:
                    print(
                        "[mux] Mezcla voz/música y acople temporal al vídeo "
                        "(vídeo: stream copy tras subtítulos quemados o sin ellos)...",
                        flush=True,
                    )
                mix_voice_music_mux(
                    ffmpeg_bin,
                    video_path=video_mux_path,
                    voice_wav=voice_wav_path,
                    music_path=music_path,
                    total_duration=total_video_dur,
                    music_volume=args.music_volume,
                    music_trim_start=max(0.0, args.music_trim_start),
                    output_path=args.output.resolve(),
                    inherit_stdio=args.ffmpeg_progress,
                )
            else:
                shutil.copy2(video_mux_path, args.output.resolve())
        elif video_mux_path.resolve() != Path(args.output).resolve():
            shutil.copy2(video_mux_path, Path(args.output).resolve())

    except FFmpegError as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        if not args.keep_temp:
            shutil.rmtree(tmp_root, ignore_errors=True)
        elif args.keep_temp:
            print(f"Temp conservada en: {tmp_root}", file=sys.stderr)

    if args.verbose:
        print("[fin] Generacion completada.", flush=True)
    print(f"Listo: {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
