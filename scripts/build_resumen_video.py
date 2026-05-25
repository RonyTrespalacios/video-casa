"""
Slideshow 1920x1080@30 solo con imágenes de una carpeta y música de fondo.
Requiere ffmpeg en PATH. Sin TTS ni guion.
"""

from __future__ import annotations

import argparse
import random
import sys
import tempfile
from pathlib import Path

from build_tour_video import (
    IMAGE_EXT,
    concatenate_segments_xfade,
    render_image_segment,
)
from ffmpeg_util import FFmpegError, media_duration, require_ffmpeg
from tour_audio import mix_voice_music_mux
from tour_timeline import base_transition_durations, total_output_duration


def discover_images(images_dir: Path) -> list[Path]:
    if not images_dir.is_dir():
        raise FileNotFoundError(f"No existe la carpeta de imagenes: {images_dir}")
    files = [
        p
        for p in images_dir.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXT
    ]
    return sorted(files, key=lambda p: p.name.lower())


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Video resumen: slideshow de imagenes con musica de fondo."
    )
    ap.add_argument(
        "--images-dir",
        type=Path,
        required=True,
        help="Carpeta con imagenes (p. ej. assets/SS Seleccionadas).",
    )
    ap.add_argument(
        "--output",
        type=Path,
        default=Path("resumen_seleccionadas.mp4"),
        help="Archivo MP4 de salida.",
    )
    ap.add_argument(
        "--image-duration",
        type=float,
        default=3.0,
        help="Segundos por imagen en pantalla.",
    )
    ap.add_argument(
        "--music",
        type=Path,
        required=True,
        help="Pista musical (mp3/wav).",
    )
    ap.add_argument(
        "--music-volume",
        type=float,
        default=1.0,
        help="Ganancia de la musica (sin voz; por defecto 1.0).",
    )
    ap.add_argument(
        "--music-trim-start",
        type=float,
        default=0.0,
        help="Segundos a recortar al inicio de la musica.",
    )
    ap.add_argument(
        "--transition",
        type=float,
        default=0.4,
        help="Duracion base de transiciones xfade entre imagenes.",
    )
    ap.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Semilla para tipos de transicion xfade.",
    )
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument(
        "--ffmpeg-progress",
        action="store_true",
        help="Muestra salida de ffmpeg en consola.",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Lista imagenes y duracion prevista; no codifica.",
    )
    return ap.parse_args()


def main() -> int:
    args = parse_args()

    if args.image_duration <= 0 or args.image_duration > 60:
        print(
            "image-duration debe estar entre 0 y 60 segundos (exclusivo 0).",
            file=sys.stderr,
        )
        return 1

    music_path = args.music.resolve()
    if not music_path.is_file():
        print(f"No existe la musica: {music_path}", file=sys.stderr)
        return 1

    images_dir = args.images_dir.resolve()
    try:
        images = discover_images(images_dir)
    except FileNotFoundError as e:
        print(e, file=sys.stderr)
        return 1

    if not images:
        print(
            f"No hay imagenes en {images_dir} "
            f"(extensiones: {', '.join(sorted(IMAGE_EXT))}).",
            file=sys.stderr,
        )
        return 1

    durs = [args.image_duration] * len(images)
    transition_durs = base_transition_durations(durs, args.transition)
    total_dur = total_output_duration(durs, transition_durs)

    if args.verbose or args.dry_run:
        print(f"Imagenes: {len(images)} en {images_dir}")
        print(f"Duracion por imagen: {args.image_duration:.2f} s")
        print(f"Duracion estimada del video: {total_dur:.2f} s")
        for i, p in enumerate(images, 1):
            print(f"  {i:3d}. {p.name}")

    if args.dry_run:
        return 0

    try:
        ffmpeg_bin, ffprobe_bin = require_ffmpeg()
    except FFmpegError as e:
        print(e, file=sys.stderr)
        return 1

    rng = random.Random(args.seed)
    inherit = args.ffmpeg_progress
    output_path = args.output.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="resumen_video_") as tmp:
        tmp_root = Path(tmp)
        segments: list[Path] = []

        for i, img in enumerate(images):
            seg = tmp_root / f"seg_{i:04d}.mp4"
            if args.verbose:
                print(f"[render] {img.name} ({args.image_duration:.2f}s)", flush=True)
            render_image_segment(
                ffmpeg_bin, img, seg, args.image_duration
            )
            segments.append(seg)

        silent_video = tmp_root / "video_silent.mp4"
        if args.verbose:
            print(
                f"[xfade] Uniendo {len(segments)} clips "
                f"(transicion ~{args.transition:.2f}s)...",
                flush=True,
            )
        concatenate_segments_xfade(
            ffmpeg_bin,
            segments,
            durs,
            transition_durs,
            silent_video,
            rng,
            inherit_stdio=inherit,
        )

        total_video_dur = media_duration(ffmpeg_bin, ffprobe_bin, silent_video)
        if args.verbose:
            print(
                f"[mux] Musica: {music_path.name} "
                f"(duracion video {total_video_dur:.2f}s)",
                flush=True,
            )
        mix_voice_music_mux(
            ffmpeg_bin,
            video_path=silent_video,
            voice_wav=None,
            music_path=music_path,
            total_duration=total_video_dur,
            music_volume=args.music_volume,
            music_trim_start=max(0.0, args.music_trim_start),
            output_path=output_path,
            inherit_stdio=inherit,
        )

    print(f"Listo: {output_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except FFmpegError as e:
        print(e, file=sys.stderr)
        raise SystemExit(1) from e
