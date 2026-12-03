"""Parse item text, as Path of Building stores it or as the game copies it (Ctrl+C).

Both formats start with ``Rarity: X`` then the name and base lines. PoB lists
``Implicits: N`` followed by N implicit lines and then the explicit lines, with
markers such as ``{crafted}``. The game separates sections with ``--------``
and marks lines with suffixes such as ``(implicit)`` or ``(crafted)``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .gamedata import INFLUENCES, GameData

_PREFIX_TAG = re.compile(r"^\{([a-zA-Z]+)(?::[^}]*)?\}")
_SUFFIX_TAG = re.compile(r"\s*\((implicit|crafted|fractured|enchant|scourge|crucible)\)$")
_INFLUENCE_LINE = re.compile(r"^(Shaper|Elder|Crusader|Redeemer|Hunter|Warlord|Searing Exarch|Eater of Worlds) Item$")

# Header lines PoB and the game write that are not mods.
_HEADER_KEYS = (
    "Item Level", "Quality", "Sockets", "LevelReq", "Implicits", "Armour", "Evasion", "Evasion Rating",
    "Energy Shield", "Ward", "ArmourBasePercentile", "EvasionBasePercentile", "EnergyShieldBasePercentile",
    "WardBasePercentile", "Unique ID", "Item Class", "Requirements", "Level", "Str", "Dex", "Int",
    "Cluster Jewel Skill", "Cluster Jewel Node Count", "Radius", "Limited to", "Variant", "Selected Variant",
    "Has Alt Variant", "Selected Alt Variant", "Prefix", "Suffix", "Catalyst", "CatalystQuality", "Talisman Tier",
    "Chance to Block", "Physical Damage", "Elemental Damage", "Critical Strike Chance", "Attacks per Second",
    "Weapon Range", "Stack Size", "Note", "Corrupted", "Mirrored", "Split", "Unidentified", "Synthesised Item",
    "Fractured Item", "League",
)
# A cluster jewel's enchantments come with the base (passive count, sockets, what the small passives grant).
_CLUSTER_ENCHANT = re.compile(r"^(Adds \d+ Passive Skills|\d+ Added Passive Skills? (are|is a) Jewel Sockets?|"
                              r"Added Small Passive Skills grant: )")
_HEADER = re.compile(rf"^(?:{'|'.join(re.escape(k) for k in _HEADER_KEYS)})\s*:")


@dataclass
class ModLine:
    text: str
    kind: str = "explicit"  # explicit | implicit | crafted | fractured | enchant


@dataclass
class ParsedItem:
    rarity: str
    name: str
    base_name: str
    item_level: int
    influences: tuple[str, ...]
    lines: list[ModLine] = field(default_factory=list)
    corrupted: bool = False
    cluster_skill: str | None = None  # PoB's "Cluster Jewel Skill" key, e.g. affliction_minion_damage

    @property
    def explicits(self) -> list[ModLine]:
        return [ln for ln in self.lines if ln.kind in ("explicit", "crafted", "fractured")]

    @property
    def implicits(self) -> list[ModLine]:
        return [ln for ln in self.lines if ln.kind == "implicit"]


def _clean(line: str) -> tuple[str, str | None]:
    """Strip PoB {tags} and game (suffix) markers; return the text and its marker."""
    marker = None
    while True:
        m = _PREFIX_TAG.match(line)
        if not m:
            break
        tag = m.group(1).lower()
        if tag in ("crafted", "fractured", "enchant", "implicit"):
            marker = tag
        line = line[m.end():]
    m = _SUFFIX_TAG.search(line)
    if m:
        marker = m.group(1)
        line = line[: m.start()]
    return line.strip(), marker


def parse_item_text(text: str, data: GameData | None = None) -> ParsedItem:
    raw = [ln.rstrip() for ln in text.strip().splitlines()]
    lines = [ln for ln in raw if ln.strip()]
    if not lines or not lines[0].startswith("Rarity:"):
        # The game puts "Item Class: X" first.
        idx = next((i for i, ln in enumerate(lines) if ln.startswith("Rarity:")), None)
        if idx is None:
            raise ValueError("item text has no 'Rarity:' line")
        lines = lines[idx:]
        raw = raw[raw.index(lines[0]):]
    rarity = lines[0].split(":", 1)[1].strip().upper()

    # Name and base: the lines after Rarity until a header, separator or mod.
    names: list[str] = []
    i = 1
    while i < len(lines) and len(names) < 2:
        ln = lines[i]
        if ln.startswith("--------") or _HEADER.match(ln) or _INFLUENCE_LINE.match(ln):
            break
        if data is not None and names and data.find_base(names[-1]) is not None and names[-1] in data.bases:
            break
        names.append(ln)
        i += 1
    if rarity in ("RARE", "UNIQUE") and len(names) >= 2:
        name, base_text = names[0], names[1]
    else:
        name = base_text = names[0] if names else ""
    base_name = base_text
    if data is not None:
        base = data.find_base(base_text) or (data.find_base(name) if name != base_text else None)
        if base is not None:
            base_name = base.name

    ilvl = 0
    influences: list[str] = []
    out: list[ModLine] = []
    implicit_count: int | None = None
    game_format = any(ln.startswith("--------") for ln in lines)
    corrupted = False
    section_has_implicit = False
    cluster_skill = None

    rest = lines[i:]
    for ln in rest:
        if ln.startswith("--------"):
            section_has_implicit = False
            continue
        m = _INFLUENCE_LINE.match(ln)
        if m:
            infl = m.group(1).lower().replace(" ", "_")
            if infl in INFLUENCES or infl in ("searing_exarch", "eater_of_worlds"):
                influences.append(infl)
            continue
        if ln.startswith("Item Level:"):
            ilvl = int(re.sub(r"\D", "", ln.split(":", 1)[1]) or 0)
            continue
        if ln.startswith("Implicits:"):
            implicit_count = int(ln.split(":", 1)[1].strip() or 0)
            continue
        if ln.startswith("Cluster Jewel Skill:"):
            cluster_skill = ln.split(":", 1)[1].strip()
            continue
        if ln == "Corrupted":
            corrupted = True
            continue
        if _HEADER.match(ln) or ln.endswith(" Item") or ln.startswith("Requires "):
            continue
        text_, marker = _clean(ln)
        if not text_:
            continue
        if game_format:
            kind = marker or "explicit"
            if kind == "implicit":
                section_has_implicit = True
        else:
            if implicit_count is not None and implicit_count > 0:
                kind = "implicit"
                implicit_count -= 1
            else:
                kind = marker if marker in ("crafted", "fractured", "enchant") else "explicit"
        if "Cluster Jewel" in base_name and _CLUSTER_ENCHANT.match(text_):
            kind = "enchant"
        out.append(ModLine(text_, kind))

    return ParsedItem(rarity, name, base_name, ilvl, tuple(influences), out, corrupted, cluster_skill)
