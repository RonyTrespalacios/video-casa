"""Parsea guion.md (secciones ## NN, **Escena:**, **Audio:**)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GuionSection:
    num: int
    title: str
    escena_raw: str
    audio_text: str


_SECTION_HEADER_RE = re.compile(r"^## (\d+)\.\s+(.+?)\s*$", re.MULTILINE)
_ESCENA_BT_RE = re.compile(r"\*\*Escena:\*\*\s*`([^`]+)`", re.IGNORECASE)
# fallback: Escena sin backticks
_ESCENA_PLAIN_RE = re.compile(r"\*\*Escena:\*\*\s*([^\n]+)", re.IGNORECASE)
_AUDIO_RE = re.compile(r"\*\*Audio:\*\*\s*\"([^\"]*)\"", re.IGNORECASE)


def parse_guion(md_text: str) -> list[GuionSection]:
    blocks = re.split(r"\n---\s*\n", md_text.strip())
    sections: list[GuionSection] = []
    for block in blocks:
        block = block.strip()
        if not block or not block.lstrip().startswith("##"):
            continue
        hm = _SECTION_HEADER_RE.search(block)
        if not hm:
            continue
        num = int(hm.group(1))
        title = hm.group(2).strip()
        em = _ESCENA_BT_RE.search(block)
        if not em:
            em = _ESCENA_PLAIN_RE.search(block)
        if not em:
            raise ValueError(
                f"Sección {num:02d} «{title}» sin **Escena:** con ruta en guion."
            )
        escena_raw = em.group(1).strip()
        am = _AUDIO_RE.search(block)
        if not am:
            raise ValueError(f"Sección {num:02d} «{title}» sin **Audio:** citado.")
        audio = am.group(1).strip()
        sections.append(
            GuionSection(num=num, title=title, escena_raw=escena_raw, audio_text=audio)
        )
    sections.sort(key=lambda s: s.num)
    return sections


def parse_guion_file(path: Path) -> list[GuionSection]:
    return parse_guion(path.read_text(encoding="utf-8"))


def escena_to_subfolder(escena_raw: str) -> str:
    """Devuelve la ruta relativa a la raíz de assets (p. ej. '00 Intro')."""
    s = escena_raw.strip().strip("`").strip()
    s = s.rstrip("/\\")
    s_norm = s.replace("\\", "/")
    low = s_norm.lower()
    if low.startswith("assets/"):
        s_norm = s_norm[7:]
    return s_norm.strip("/\\")


def resolve_section_folder(assets_root: Path, escena_raw: str) -> Path:
    rel = escena_to_subfolder(escena_raw)
    if not rel:
        raise ValueError(f"Escena vacía: {escena_raw!r}")
    return (assets_root / rel).resolve()


def load_guion_sections(path: Path | None) -> list[GuionSection] | None:
    if path is None or not path.is_file():
        return None
    return parse_guion_file(path)
