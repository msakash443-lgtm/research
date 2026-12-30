"""Journal figure presets (plan M8.18, spec 5.13.3): the widths, font, resolution and colour mode a journal asks for.

A preset is a file in `app/figure_presets/` (TOML). Every one names the guideline it was copied from; a file without a
`source_url`, or with a colour mode the SVG export cannot produce, does not load.
"""

from __future__ import annotations

import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

PRESET_DIR = Path(__file__).resolve().parent / "figure_presets"

Column = Literal["single", "double"]


class PresetError(RuntimeError):
    """The preset does not exist or its file is invalid."""


class ColumnWidths(BaseModel):
    model_config = ConfigDict(extra="forbid")

    single: float = Field(gt=0)
    double: float = Field(gt=0)


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    label: str = Field(min_length=1)
    width_mm: ColumnWidths
    font_family: str = Field(pattern=r"^[A-Za-z][A-Za-z ]*$")
    min_font_pt: float = Field(gt=0)
    dpi: int = Field(gt=0)
    color_mode: Literal["rgb"]
    source_url: str = Field(pattern=r"^https://\S+$")


def available_presets() -> list[str]:
    return sorted(path.stem for path in PRESET_DIR.glob("*.toml"))


@lru_cache(maxsize=None)
def _load(directory: str, name: str) -> Preset:
    path = Path(directory) / f"{name}.toml"
    try:
        preset = Preset(**tomllib.loads(path.read_text(encoding="utf-8")))
    except (tomllib.TOMLDecodeError, ValidationError) as exc:
        raise PresetError(f"Figure preset {path.name} is invalid: {exc}") from exc
    if preset.name != name:
        raise PresetError(f"Figure preset {path.name} declares name {preset.name!r}")
    return preset


def load_preset(name: str) -> Preset:
    if name not in available_presets():
        raise PresetError(f"Unknown figure preset {name!r}; known: {', '.join(available_presets())}")
    return _load(str(PRESET_DIR), name)
