"""Akaysha chart style: brand colours and the Baikal typeface (Brand Guidelines, Nov 2024, in ``brand/``).

* Colours (guidelines 4.1-4.9): white chart background; the greens are the base of every chart, with the
  infographic colours (Amaranth, Amber, Aqua, Azure) added sparingly. Neutrals carry text, axes and grid.
* Type (5.1-5.4): Baikal VAR at weight 300, width 85 for text, heavier weights only for emphasis. Inter is the
  fallback. matplotlib can't set a variable font's axes, so static instances are generated once with fontTools
  into ``data/fonts`` (gitignored) and registered under their own family names.

Palette pairs used together were checked with the dataviz validator (OKLab CVD and normal-vision separation):
Spring/Moss (PD runs), Azure/Amaranth (charge/discharge), Moss/Spring (WSB/Orana). Spring and Azure sit below
3:1 contrast on white, so every series drawn in them is direct-labelled or in a legend.
"""

from __future__ import annotations

from pathlib import Path

import matplotlib as mpl
from matplotlib import font_manager

REPO_ROOT = Path(__file__).resolve().parents[2]
BRAND_FONT = REPO_ROOT / "brand" / "Baikal VAR-VF.ttf"
FONT_CACHE = REPO_ROOT / "data" / "fonts"

# Greens
PINE = "#003723"
MOSS = "#00743C"
JADE = "#007864"
SPRING = "#46C86E"
LIME = "#C7F77A"
# Infographic colours
AMARANTH = "#E75751"
AMBER = "#F69B4E"
AQUA = "#99D9E7"
AZURE = "#509EE3"
# Neutrals
INK = "#000000"
INK_2 = "#5A655F"  # secondary text
INK_3 = "#828D87"  # tertiary text, reference lines
AXIS = "#C8D0CD"
GRID = "#E6EAE7"
OFF_WHITE = "#F2F3F0"

# Roles
DISCHARGE, CHARGE = AMARANTH, AZURE
ASSET_COLOURS = {"WSB": MOSS, "Orana": SPRING}
PD_DAY_BEFORE, PD_ON_DAY = SPRING, MOSS
ACTUAL = INK

TEXT_FAMILY = "Baikal Akaysha Light"   # weight 300, width 85
TITLE_FAMILY = "Baikal Akaysha Medium"  # weight 500, width 85
FALLBACKS = ["Inter", "Segoe UI", "DejaVu Sans"]

_INSTANCES = {TEXT_FAMILY: 300, TITLE_FAMILY: 500}
_registered = False


def _instance_path(family: str) -> Path:
    return FONT_CACHE / (family.replace(" ", "") + ".ttf")


def _build_instance(family: str, weight: int, width: float = 85.0) -> Path:
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import instantiateVariableFont

    out = _instance_path(family)
    if out.exists():
        return out
    font = instantiateVariableFont(TTFont(BRAND_FONT), {"wght": weight, "wdth": width, "ital": 0})
    name = font["name"]
    for rec_id, value in ((1, family), (2, "Regular"), (4, family), (6, family.replace(" ", "")),
                          (16, family), (17, "Regular")):
        name.setName(value, rec_id, 3, 1, 0x409)
    font["OS/2"].usWeightClass = 400  # each instance is its own family; keep matplotlib's matching simple
    out.parent.mkdir(parents=True, exist_ok=True)
    font.save(out)
    return out


def register_fonts() -> list[str]:
    """Families to use, best first. Falls back silently to Inter / Segoe UI if the brand font is missing."""
    global _registered
    if not _registered:
        if BRAND_FONT.exists():
            for fam, w in _INSTANCES.items():
                try:
                    font_manager.fontManager.addfont(str(_build_instance(fam, w)))
                except Exception:  # a font problem must never stop the analysis
                    pass
        _registered = True
    have = {f.name for f in font_manager.fontManager.ttflist}
    return [f for f in [TEXT_FAMILY, *FALLBACKS] if f in have] or ["DejaVu Sans"]


def title_family() -> str:
    have = {f.name for f in font_manager.fontManager.ttflist}
    return TITLE_FAMILY if TITLE_FAMILY in have else register_fonts()[0]


TEMPLATE = REPO_ROOT / "brand" / "Akaysha Powerpoint Template.potx"
# Official logo files inside the PowerPoint template, used unaltered: the black Brandmark (Acacia flower, for
# white backgrounds) and the white Linear logo (for Pine #003723 backgrounds), per guidelines 3.1-3.4.
_LOGOS = {"brandmark_black": "ppt/media/image6.png", "linear_white": "ppt/media/image2.png"}


def logo(kind: str) -> Path | None:
    """Path to a logo PNG extracted from the brand template (cached in ``data/brand``), or None if unavailable."""
    import zipfile

    out = REPO_ROOT / "data" / "brand" / f"{kind}.png"
    if out.exists():
        return out
    try:
        with zipfile.ZipFile(TEMPLATE) as z:
            data = z.read(_LOGOS[kind])
    except (FileNotFoundError, KeyError, zipfile.BadZipFile):
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


def apply_style() -> None:
    families = register_fonts()
    mpl.rcParams.update({
        "font.family": families,
        "font.size": 10,
        "text.parse_math": False,  # labels are full of $ amounts; never read them as maths
        "xtick.minor.size": 0,
        "ytick.minor.size": 0,
        "axes.unicode_minus": True,  # Baikal, Inter and Segoe UI all have U+2212
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "savefig.facecolor": "white",
        "axes.edgecolor": AXIS,
        "axes.linewidth": 0.8,
        "axes.labelcolor": INK_2,
        "axes.titlecolor": INK,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "axes.axisbelow": True,
        "grid.color": GRID,
        "grid.linewidth": 0.8,
        "xtick.color": INK_2,
        "ytick.color": INK_2,
        "xtick.labelcolor": INK_2,
        "ytick.labelcolor": INK_2,
        "xtick.major.size": 0,
        "ytick.major.size": 0,
        "text.color": INK,
        "legend.frameon": False,
        "lines.linewidth": 2,
        "lines.solid_capstyle": "round",
        "lines.solid_joinstyle": "round",
    })
