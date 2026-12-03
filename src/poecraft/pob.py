"""Read Path of Building builds: share codes, pobb.in / pastebin links, and saved XML files.

A PoB share code is the build XML, zlib-compressed, then URL-safe base64.
"""

from __future__ import annotations

import base64
import re
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from pathlib import Path

USER_AGENT = "poecraft/0.1 (personal crafting planner)"


def decode_code(code: str) -> str:
    """Share code -> build XML text."""
    code = code.strip().replace("-", "+").replace("_", "/")
    code += "=" * (-len(code) % 4)
    return zlib.decompress(base64.b64decode(code)).decode("utf-8")


def encode_code(xml: str) -> str:
    """Build XML -> share code (the inverse of decode_code)."""
    return base64.b64encode(zlib.compress(xml.encode("utf-8"))).decode().replace("+", "-").replace("/", "_")


def raw_url(link: str) -> str | None:
    """Where a share site serves the raw code."""
    m = re.match(r"https?://(?:www\.)?pobb\.in/(?:u/[^/]+/)?([\w-]+)/?$", link)
    if m:
        return f"https://pobb.in/{m.group(1)}/raw"
    m = re.match(r"https?://(?:www\.)?pastebin\.com/(?:raw/)?(\w+)/?$", link)
    if m:
        return f"https://pastebin.com/raw/{m.group(1)}"
    return None


def load_build_xml(source: str) -> str:
    """Accept a share code, a pobb.in/pastebin link, or a path to a saved build .xml."""
    src = source.strip()
    if src.startswith("<"):
        return src
    path = Path(src).expanduser()
    if len(src) < 4096 and path.exists():
        text = path.read_text(encoding="utf-8")
        return text if text.lstrip().startswith("<") else decode_code(text)
    url = raw_url(src)
    if url:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return decode_code(resp.read().decode())
    return decode_code(src)


@dataclass
class BuildItem:
    id: str
    text: str
    slots: list[str] = field(default_factory=list)  # e.g. ["Weapon 1"], or ["Jewel socket 61419"]

    @property
    def rarity(self) -> str:
        m = re.search(r"^Rarity: (\w+)", self.text, re.MULTILINE)
        return m.group(1).upper() if m else ""

    @property
    def title(self) -> str:
        lines = [ln for ln in self.text.splitlines() if ln.strip()]
        return " / ".join(lines[1:3]) if len(lines) > 2 else (lines[1] if len(lines) > 1 else self.id)


@dataclass
class Build:
    xml: ET.Element
    items: dict[str, BuildItem]
    equipped: list[BuildItem]  # items in the active item set and active tree's jewel sockets

    @property
    def summary(self) -> str:
        b = self.xml.find("Build")
        if b is None:
            return ""
        return f"Level {b.get('level')} {b.get('ascendClassName') or b.get('className')}"


def parse_build(xml_text: str) -> Build:
    root = ET.fromstring(xml_text)
    items: dict[str, BuildItem] = {}
    items_el = root.find("Items")
    if items_el is not None:
        for it in items_el.findall("Item"):
            items[it.get("id")] = BuildItem(it.get("id"), (it.text or "").strip())
    equipped: list[BuildItem] = []
    if items_el is not None:
        active = items_el.get("activeItemSet", "1")
        sets = items_el.findall("ItemSet")
        item_set = next((s for s in sets if s.get("id") == active), sets[0] if sets else None)
        if item_set is not None:
            for slot in item_set.findall("Slot"):
                iid = slot.get("itemId", "0")
                if iid != "0" and iid in items:
                    items[iid].slots.append(slot.get("name"))
                    if items[iid] not in equipped:
                        equipped.append(items[iid])
    tree = root.find("Tree")
    if tree is not None:
        specs = tree.findall("Spec")
        try:
            spec = specs[int(tree.get("activeSpec", "1")) - 1]
        except (ValueError, IndexError):
            spec = specs[0] if specs else None
        if spec is not None:
            for sock in spec.iter("Socket"):
                iid = sock.get("itemId", "0")
                if iid != "0" and iid in items:
                    items[iid].slots.append(f"Jewel socket {sock.get('nodeId')}")
                    if items[iid] not in equipped:
                        equipped.append(items[iid])
    return Build(root, items, equipped)
