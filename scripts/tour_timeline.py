"""Tiempos de salida por segmento (xfade) y utilidades de transiciones."""

from __future__ import annotations

import random
from pathlib import Path

from guion_parse import GuionSection, resolve_section_folder

# Re-export / mirror from build script: keep in sync with XFADE_TRANSITIONS in build_tour_video
XFADE_TRANSITIONS = [
    "fade",
    "wipeleft",
    "wiperight",
    "slideleft",
    "slideright",
    "circleopen",
    "circleclose",
    "radial",
    "smoothleft",
    "smoothright",
    "diagtl",
    "squeezeh",
    "zoomin",
]


def effective_transition(d_prev: float, d_next: float, base: float) -> float:
    return max(0.05, min(base, 0.45 * min(d_prev, d_next)))


def base_transition_durations(
    durs: list[float], base_transition: float
) -> list[float]:
    if len(durs) < 2:
        return []
    return [
        effective_transition(durs[i], durs[i + 1], base_transition)
        for i in range(len(durs) - 1)
    ]


def segment_output_starts(durs: list[float], transition_durs: list[float]) -> list[float]:
    """Inicio de cada segmento en la línea de tiempo final (mismo criterio que xfade encadenado)."""
    if len(transition_durs) != max(0, len(durs) - 1):
        raise ValueError("transition_durs debe tener len(durs)-1 elementos")
    starts: list[float] = [0.0] * len(durs)
    for i in range(1, len(durs)):
        starts[i] = starts[i - 1] + durs[i - 1] - transition_durs[i - 1]
    return starts


def total_output_duration(durs: list[float], transition_durs: list[float]) -> float:
    if not durs:
        return 0.0
    if not transition_durs:
        return float(durs[0])
    return float(sum(durs) - sum(transition_durs))


def snap_transitions_to_bpm(
    durs: list[float],
    transition_durs: list[float],
    base_transition: float,
    bpm: float,
    max_shift: float,
) -> list[float]:
    """Ajusta ligeramente cada transición para acercar inicios de segmento a la rejilla BPM."""
    if bpm <= 0 or len(durs) < 2:
        return transition_durs
    beat = 60.0 / bpm
    tdurs = list(transition_durs)
    for _ in range(len(durs)):  # repasar varias veces por si el clamp mueve starts
        starts = segment_output_starts(durs, tdurs)
        changed = False
        for k in range(1, len(durs)):
            start_k = starts[k]
            target = round(start_k / beat) * beat
            delta = target - start_k
            if abs(delta) > max_shift:
                continue
            tidx = k - 1
            t_new = tdurs[tidx] - delta
            dprev, dnext = durs[k - 1], durs[k]
            t_min = 0.05
            t_max = max(t_min, min(base_transition, 0.45 * min(dprev, dnext)))
            t_clamped = max(t_min, min(t_max, t_new))
            if abs(t_clamped - tdurs[tidx]) > 1e-6:
                tdurs[tidx] = t_clamped
                changed = True
        if not changed:
            break
    return tdurs


def build_xfade_chain(
    num_segments: int,
    durs: list[float],
    transition_durs: list[float],
    rng: random.Random,
) -> tuple[str, str]:
    if num_segments <= 0:
        raise ValueError("Sin segmentos")
    if len(durs) != num_segments:
        raise ValueError("durs debe tener longitud num_segments")
    if len(transition_durs) != max(0, num_segments - 1):
        raise ValueError("transition_durs debe tener num_segments-1 elementos")
    if num_segments == 1:
        return "", "[0:v]"

    parts: list[str] = []
    cum = durs[0]
    label_in = "[0:v]"
    out_label = ""
    for i in range(1, num_segments):
        tdur = transition_durs[i - 1]
        trans = rng.choice(XFADE_TRANSITIONS)
        offset = cum - tdur
        out_label = f"[xv{i}]"
        parts.append(
            f"{label_in}[{i}:v]xfade=transition={trans}:duration={tdur:.6f}:offset={offset:.6f}{out_label}"
        )
        cum += durs[i] - tdur
        label_in = out_label
    return ";".join(parts), out_label


def media_in_folder(folder: Path, is_image, is_video) -> list[Path]:
    files = [p for p in folder.iterdir() if p.is_file()]
    media = [p for p in files if is_image(p) or is_video(p)]
    return sorted(media, key=lambda x: x.name.lower())


def flatten_media_guion_order(
    assets_root: Path,
    sections: list[GuionSection],
    is_image,
    is_video,
) -> tuple[list[Path], list[int]]:
    """
    Devuelve (archivos en orden del guion, recuento de archivos por sección).
    """
    assets_root = assets_root.resolve()
    files: list[Path] = []
    counts: list[int] = []
    for sec in sections:
        folder = resolve_section_folder(assets_root, sec.escena_raw)
        if not folder.is_dir():
            raise FileNotFoundError(
                f"Carpeta de escena no encontrada para sección {sec.num:02d}: {folder}"
            )
        batch = media_in_folder(folder, is_image, is_video)
        if not batch:
            raise ValueError(
                f"Sin imágenes ni videos en {folder} (sección {sec.num:02d})."
            )
        files.extend(batch)
        counts.append(len(batch))
    return files, counts


def section_time_windows(
    starts: list[float],
    durs: list[float],
    transition_durs: list[float],
    segment_index_begin: int,
    segment_index_end: int,
) -> tuple[float, float]:
    """Ventana [t0, t1) para el grupo de segmentos [begin..end] inclusive."""
    n = len(starts)
    t0 = starts[segment_index_begin]
    next_i = segment_index_end + 1
    if next_i < n:
        t1 = starts[next_i]
    else:
        t1 = total_output_duration(durs, transition_durs)
    return t0, t1


def section_segment_index_ranges(counts: list[int]) -> list[tuple[int, int]]:
    """Índices inclusivos (desde, hasta) de segmentos por sección del guion."""
    ranges: list[tuple[int, int]] = []
    cur = 0
    for c in counts:
        ranges.append((cur, cur + c - 1))
        cur += c
    return ranges


def partial_segment_total_duration(
    lo: int,
    hi: int,
    durs: list[float],
    transition_durs: list[float],
) -> float:
    """
    Duración de salida (xfade) del subrango inclusivo lo..hi de segmentos
    en la línea temporal global.
    ``transition_durs[k]`` une el segmento k con k+1.
    """
    if lo < 0 or hi >= len(durs) or lo > hi:
        raise ValueError("Rango inválido para segmentos parciales")
    sub_d = durs[lo : hi + 1]
    if len(sub_d) == 1:
        return float(sub_d[0])
    sub_t = transition_durs[lo:hi]
    if len(sub_t) != len(sub_d) - 1:
        raise ValueError("transition_durs no alinea con segmentos parciales")
    return total_output_duration(sub_d, sub_t)
