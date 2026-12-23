#!/usr/bin/env python3
"""Parse YASB card data and match it to xwing-data2 pilots/upgrades.

YASB disambiguates repeated pilot names with a parenthetical suffix and/or an
``xwsaddon`` field, e.g.::

    name: "Anakin Skywalker (Delta-7b)"
    ship: "Delta-7b Aethersprite"
    faction: "Galactic Republic"

xwing-data2 stores the same pilot as ``name: "Anakin Skywalker"`` inside
``data/pilots/galactic-republic/delta-7b-aethersprite.json``: the ship and
faction live on the file, not on the pilot object. Matching only by pilot
name therefore silently skips every variant (Anakin and Adi Gallia on the
Delta-7B are the cases that exposed this).

The helpers below match on the pilot name **plus the file-level ship/faction**
and use ``xwsaddon`` / the YASB name suffix to disambiguate entries that share
a name and chassis. Ambiguous matches return ``None`` instead of guessing.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict

# YASB uses a few slot names that differ from the xwing-data2 schema.
PILOT_SLOT_ALIASES = {
    "Force": "Force Power",
    "Device": "Payload",
}
# YASB pseudo-slots that are not represented in xwing-data2 pilot cards; the
# existing data repo omits them for the affected ships (e.g. M3-A, Clone Z-95).
IGNORED_PILOT_SLOTS = {"HardpointShip", "VersatileShip"}
UPGRADE_SLOT_ALIASES = {"Force": "Force Power"}

ALLOWED_PILOT_SLOTS = {
    "Astromech",
    "Cannon",
    "Cargo",
    "Command",
    "Configuration",
    "Crew",
    "Device",
    "Force Power",
    "Gunner",
    "Hardpoint",
    "Hyperdrive",
    "Illicit",
    "Missile",
    "Modification",
    "Payload",
    "Sensor",
    "Tactical Relay",
    "Talent",
    "Team",
    "Tech",
    "Title",
    "Torpedo",
    "Turret",
}
ALLOWED_UPGRADE_SLOTS = {
    "Astromech",
    "Cannon",
    "Cargo",
    "Command",
    "Configuration",
    "Crew",
    "Device",
    "Force Power",
    "Gunner",
    "Hardpoint",
    "Hyperdrive",
    "Illicit",
    "Missile",
    "Modification",
    "Sensor",
    "Tactical Relay",
    "Talent",
    "Team",
    "Tech",
    "Title",
    "Torpedo",
    "Turret",
}
ALLOWED_KEYWORDS = {
    "A-wing",
    "Bad Batch",
    "B-wing",
    "Bounty Hunter",
    "Clone",
    "Dark Side",
    "Droid",
    "Freighter",
    "Jedi",
    "Light Side",
    "Mandalorian",
    "Partisan",
    "Sith",
    "Spectre",
    "TIE",
    "X-wing",
    "Y-wing",
    "YT-1300",
}
# YASB marks card text with %TOKEN% placeholders and HTML emphasis tags;
# xwing-data2 uses bracketed tokens like [Front Arc], [Charge], [Critical Hit].
YASB_TOKEN_REPLACEMENTS = {
    "AGILITY": "[Agility]",
    "ASTROMECH": "[Astromech]",
    "BANKLEFT": "[Bank Left]",
    "BANKRIGHT": "[Bank Right]",
    "BARRELROLL": "[Barrel Roll]",
    "BOOST": "[Boost]",
    "BULLSEYEARC": "[Bullseye Arc]",
    "CALCULATE": "[Calculate]",
    "CANNON": "[Cannon]",
    "CARGO": "[Cargo]",
    "CHARGE": "[Charge]",
    "CLOAK": "[Cloak]",
    "COMMAND": "[Command]",
    "CONFIGURATION": "[Configuration]",
    "COORDINATE": "[Coordinate]",
    "CREW": "[Crew]",
    "CRIT": "[Critical Hit]",
    "DEVICE": "[Device]",
    "DOUBLETURRETARC": "[Double Turret Arc]",
    "ENERGY": "[Energy]",
    "EVADE": "[Evade]",
    "FOCUS": "[Focus]",
    "FORCE": "[Force]",
    "FRONTARC": "[Front Arc]",
    "FULLFRONTARC": "[Full Front Arc]",
    "FULLREARARC": "[Full Rear Arc]",
    "HARDPOINT": "[Hardpoint]",
    "HIT": "[Hit]",
    "HULL": "[Hull]",
    "HYPERDRIVE": "[Hyperdrive]",
    "ILLICIT": "[Illicit]",
    "JAM": "[Jam]",
    "KTURN": "[Koiogran Turn]",
    "LEFTARC": "[Left Arc]",
    "LINEBREAK": "<br>",
    "LOCK": "[Lock]",
    "MISSILE": "[Missile]",
    "MISSIONPOINT": "[Mission Point]",
    "MODIFICATION": "[Modification]",
    "RANGEBONUS": "[Range Bonus]",
    "REARARC": "[Rear Arc]",
    "REINFORCE": "[Reinforce]",
    "RELOAD": "[Reload]",
    "RIGHTARC": "[Right Arc]",
    "ROTATEARC": "[Rotate Arc]",
    "SENSOR": "[Sensor]",
    "SHIELD": "[Shield]",
    "SINGLETURRETARC": "[Single Turret Arc]",
    "SLAM": "[SLAM]",
    "SLOOPLEFT": "[Segnor's Loop Left]",
    "SLOOPRIGHT": "[Segnor's Loop Right]",
    "STOP": "[Stationary]",
    "STRAIGHT": "[Straight]",
    "TALENT": "[Talent]",
    "TEAM": "[Team]",
    "TECH": "[Tech]",
    "TORPEDO": "[Torpedo]",
    "TROLLLEFT": "[Tallon Roll Left]",
    "TROLLRIGHT": "[Tallon Roll Right]",
    "TURNLEFT": "[Turn Left]",
    "TURRET": "[Turret]",
    "TURNRIGHT": "[Turn Right]",
}
# ``name: "..."`` or ``name: '...'``; nicknames are written as '"Klick"' in
# cards-common.coffee, so a split on ``name: "`` alone drops those cards.
_NAME_LINE = re.compile(r"\n\s*name:\s*(?:\"([^\"]*)\"|'([^']*)')")


def normalize(value: str | None) -> str:
    text = (
        unicodedata.normalize("NFKD", str(value or ""))
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    # YASB writes some cards with a digit zero where the data repo uses the
    # letter O (Aut-0 / Aut-O, G4R-G0R / G4R-GOR).
    text = text.replace("0", "o")
    return re.sub(r"[^a-z0-9]", "", text)


def split_variant(name: str) -> tuple[str, str]:
    """Return ``(base_name, last_parenthetical)`` for a YASB card name."""
    match = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", name or "")
    if match:
        return match.group(1), match.group(2)
    return name or "", ""


def strip_parentheticals(name: str) -> str:
    """Return the name with every trailing ``(...)`` group removed."""
    base, suffix = split_variant(name)
    while suffix:
        base, suffix = split_variant(base)
    return base


def _iter_name_blocks(text: str):
    matches = list(_NAME_LINE.finditer(text))
    for index, match in enumerate(matches):
        name = match.group(1) if match.group(1) is not None else match.group(2)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        yield name, text[match.end():end]


def _extract_quoted_list(block: str, field: str) -> list[str]:
    match = re.search(
        rf"^\s*{field}:\s*\[(.*?)\]", block, re.MULTILINE | re.DOTALL
    )
    if not match:
        return []
    return [
        double or single
        for double, single in re.findall(
            r'"([^"]*)"|\'([^\']*)\'', match.group(1)
        )
    ]


def canonicalize(value: str | None) -> str:
    """Mirror YASB's ``String::canonicalize`` for XWS id generation."""
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _skip_literal_separators(text: str, pos: int) -> int:
    while pos < len(text) and (text[pos].isspace() or text[pos] == ","):
        pos += 1
    return pos


def _parse_coffee_string(text: str, pos: int) -> tuple[str, int]:
    quote = text[pos]
    if text.startswith(quote * 3, pos):
        end = text.find(quote * 3, pos + 3)
        if end == -1:
            return text[pos + 3 :], len(text)
        return text[pos + 3 : end], end + 3
    i = pos + 1
    out: list[str] = []
    escapes = {
        "n": "\n",
        "r": "\r",
        "t": "\t",
        '"': '"',
        "'": "'",
        "\\": "\\",
    }
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            out.append(escapes.get(text[i + 1], text[i + 1]))
            i += 2
            continue
        if ch == quote:
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    return "".join(out), i


def _parse_coffee_literal(text: str, pos: int = 0):
    pos = _skip_literal_separators(text, pos)
    if pos >= len(text):
        return None, pos
    ch = text[pos]
    if ch == "[":
        values = []
        pos += 1
        while True:
            pos = _skip_literal_separators(text, pos)
            if pos >= len(text):
                break
            if text[pos] == "]":
                pos += 1
                break
            value, pos = _parse_coffee_literal(text, pos)
            values.append(value)
        return values, pos
    if ch in ('"', "'"):
        return _parse_coffee_string(text, pos)
    for word, value in (("true", True), ("false", False)):
        if text.startswith(word, pos):
            return value, pos + len(word)
    match = re.match(r"-?\d+(?:\.\d+)?", text[pos:])
    if match:
        raw = match.group(0)
        value = float(raw) if "." in raw else int(raw)
        return value, pos + len(raw)
    # Bare identifier / symbol fallback.
    match = re.match(r"[A-Za-z_][A-Za-z0-9_ ]*", text[pos:])
    if match:
        value = match.group(0).strip()
        return value, pos + len(match.group(0))
    return None, pos + 1


def _extract_array_literal(block: str, field: str):
    match = re.search(rf"^\s*{field}:\s*\[", block, re.MULTILINE)
    if not match:
        return None
    start = match.end() - 1
    depth = 0
    i = start
    quote: str | None = None
    while i < len(block):
        ch = block[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            if block.startswith(ch * 3, i):
                end = block.find(ch * 3, i + 3)
                if end == -1:
                    return None
                i = end + 3
                continue
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                raw = block[start : i + 1]
                value, _ = _parse_coffee_literal(raw, 0)
                return value
        i += 1
    return None


def _extract_string_values(block: str, field: str) -> list[str]:
    match = re.search(rf"^\s*{field}:\s*(.+)$", block, re.MULTILINE)
    if not match:
        return []
    raw = match.group(1).strip()
    if raw.startswith("["):
        value, _ = _parse_coffee_literal(raw, 0)
        if isinstance(value, list):
            return [str(item) for item in value if isinstance(item, str)]
    if raw and raw[0] in ('"', "'"):
        value, _ = _parse_coffee_string(raw, 0)
        return [value]
    return []


def _extract_single_string(block: str, field: str) -> str:
    match = re.search(
        rf"^\s*{field}:\s*(?:\"([^\"]*)\"|'([^']*)')",
        block,
        re.MULTILINE,
    )
    if not match:
        return ""
    return match.group(1) if match.group(1) is not None else match.group(2)


def _unescape_coffee_text(text: str) -> str:
    escapes = {
        "n": "\n",
        "r": "\r",
        "t": "\t",
        '"': '"',
        "'": "'",
        "\\": "\\",
    }
    out: list[str] = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            out.append(escapes.get(text[i + 1], text[i + 1]))
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _translation_section(text: str, name: str, next_names: list[str]) -> str:
    header = re.search(rf"^[ \t]*{re.escape(name)}\s*=\s*$", text, re.M)
    if not header:
        return ""
    start = header.end()
    end = len(text)
    for next_name in next_names:
        match = re.search(
            rf"^[ \t]*{re.escape(next_name)}\s*=\s*$", text[start:], re.M
        )
        if match:
            end = min(end, start + match.start())
    return text[start:end]


def _parse_translation_map(body: str) -> dict[str, dict]:
    entries: dict[str, dict] = {}
    key_re = re.compile(
        r"""^(?P<indent>[ \t]+)(?:"(?P<dq>(?:\\.|[^"\\])*)"|'(?P<sq>(?:\\.|[^'\\])*)'):\s*$""",
        re.M,
    )
    raw_matches = list(key_re.finditer(body))
    if not raw_matches:
        return {}
    key_indent = len(raw_matches[0].group("indent"))
    matches = [
        match for match in raw_matches if len(match.group("indent")) == key_indent
    ]
    for index, match in enumerate(matches):
        raw_key = match.group("dq")
        if raw_key is None:
            raw_key = match.group("sq")
        key = _unescape_coffee_text(raw_key or "")
        block_end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        block = body[match.end() : block_end]
        fields: dict[str, str] = {}
        for field in ("display_name", "text"):
            field_match = re.search(rf"^\s+{field}:\s*", block, re.M)
            if not field_match:
                continue
            pos = field_match.end()
            rest = block[pos:]
            if rest.startswith(('"""', "'''", '"', "'")):
                value, _ = _parse_coffee_string(block, pos)
            else:
                lines = rest.splitlines()
                value = lines[0].strip() if lines else ""
            fields[field] = value
        entries[key] = {
            "name": key,
            "display_name": fields.get("display_name") or key,
            "text": fields.get("text") or "",
        }
    return entries


def parse_cards_en(text: str) -> dict[str, dict[str, dict]]:
    """Parse ``cards-en.coffee`` pilot/upgrade/chassis translations."""
    pilots = _translation_section(
        text, "pilot_translations", ["upgrade_translations", "condition_translations"]
    )
    upgrades = _translation_section(
        text, "upgrade_translations", ["condition_translations", "chassis_translations"]
    )
    chassis = _translation_section(
        text, "chassis_translations", ["damage_translations", "condition_translations"]
    )
    return {
        "pilots": _parse_translation_map(pilots),
        "upgrades": _parse_translation_map(upgrades),
        "chassis": _parse_translation_map(chassis),
    }


def parse_ship_chassis(text: str) -> dict[str, str]:
    """Return the default ``chassis`` ship ability for each YASB ship."""
    start = text.find("basicCardData")
    if start == -1:
        start = 0
    ships_header = re.search(r"^([ \t]*)ships:\s*$", text[start:], re.M)
    if not ships_header:
        return {}
    parent_indent = len(ships_header.group(1))
    region_start = start + ships_header.end()
    region_end = re.search(
        rf"^[ \t]{{0,{parent_indent}}}(?:pilotsById|[A-Za-z_][A-Za-z0-9_]*)\s*:",
        text[region_start:],
        re.M,
    )
    region = (
        text[region_start : region_start + region_end.start()]
        if region_end
        else text[region_start:]
    )
    raw_headers = list(
        re.finditer(
            r"""^(?P<indent>[ \t]+)(?:"(?P<dq>[^"]+)"|'(?P<sq>[^']+)'):\s*$""",
            region,
            re.M,
        )
    )
    if not raw_headers:
        return {}
    header_indent = len(raw_headers[0].group("indent"))
    headers = [
        header
        for header in raw_headers
        if len(header.group("indent")) == header_indent
    ]
    result: dict[str, str] = {}
    for index, header in enumerate(headers):
        name = header.group("dq") or header.group("sq")
        block_end = (
            headers[index + 1].start() if index + 1 < len(headers) else len(region)
        )
        block = region[header.end() : block_end]
        chassis = re.search(r'^\s+chassis:\s*"([^"]+)"', block, re.M)
        if chassis:
            result[name] = chassis.group(1)
    return result


_FLAVOR_TEXT_RE = re.compile(
    r"""<i\s+class\s*=\s*["']?\s*flavor_text\s*["']?\s*>(.*?)</i>""",
    re.I | re.S,
)
_TOKEN_RE = re.compile(r"%([A-Z0-9_]+)%")
_BR_RE = re.compile(r"<br\s*/?>", re.I)
_HTML_TAG_RE = re.compile(r"</?(?!br\b)[A-Za-z][^>]*>", re.I)


def _convert_markup_fragment(fragment: str) -> str:
    def token_replacement(match: re.Match) -> str:
        key = match.group(1)
        return YASB_TOKEN_REPLACEMENTS.get(key, match.group(0))

    text = _TOKEN_RE.sub(token_replacement, fragment or "")
    text = _BR_RE.sub("<br>", text)
    text = _HTML_TAG_RE.sub("", text)
    parts: list[str] = []
    for part in text.split("<br>"):
        part = re.sub(r"\s+", " ", part).strip()
        if part:
            parts.append(part)
    return "<br>".join(parts)


def convert_yasb_card_text(text: str) -> tuple[str, str]:
    """Return ``(ability, flavor_text)`` from raw YASB card HTML."""
    if not text or not text.strip():
        return "", ""
    flavors: list[str] = []

    def take_flavor(match: re.Match) -> str:
        cleaned = _convert_markup_fragment(match.group(1))
        if cleaned:
            flavors.append(cleaned)
        return " "

    remaining = _FLAVOR_TEXT_RE.sub(take_flavor, text)
    ability = _convert_markup_fragment(remaining)
    favor = " ".join(flavors).strip()
    return ability, favor


def convert_yasb_text(text: str) -> str:
    """Convert YASB card markup to the xwing-data2 ability convention."""
    return convert_yasb_card_text(text)[0]


def _lookup_translation_by_name(table: dict[str, dict], name: str) -> dict | None:
    if not table or not name:
        return None
    if name in table:
        return table[name]
    stripped = name.strip()
    if stripped in table:
        return table[stripped]
    key = normalize(name)
    if not key:
        return None
    for raw_key, value in reversed(list(table.items())):
        if normalize(raw_key) == key:
            return value
    return None


def lookup_translation(
    translations: dict | None, section: str, entry: dict
) -> dict | None:
    table = (translations or {}).get(section) or {}
    if not table:
        return None
    for field in ("name", "root_name", "base_name"):
        name = entry.get(field)
        if not name:
            continue
        found = _lookup_translation_by_name(table, name)
        if found:
            return found
    return None


def _entry_string_values(entry: dict, plural: str, singular: str) -> list[str]:
    values: list[str] = []
    for key in (plural, singular):
        raw = entry.get(key)
        items = raw if isinstance(raw, list) else [raw]
        for item in items:
            if isinstance(item, str) and item.strip() and item not in values:
                values.append(item)
    return values


def ship_chassis_for_entry(entry: dict, ship_chassis: dict[str, str] | None) -> str:
    explicit = (entry.get("chassis") or "").strip()
    if explicit:
        return explicit
    if not ship_chassis:
        return ""
    ships = _entry_string_values(entry, "ships", "ship")
    for ship in ships:
        if not ship:
            continue
        if ship in ship_chassis:
            return ship_chassis[ship]
        key = normalize(ship)
        for raw_ship, chassis in ship_chassis.items():
            if normalize(raw_ship) == key:
                return chassis
    return ""


def build_ship_ability(
    chassis: str, translations: dict | None
) -> dict[str, str] | None:
    if not chassis or not translations:
        return None
    table = translations.get("chassis") or {}
    translated = _lookup_translation_by_name(table, chassis)
    if not translated:
        return None
    ability, _flavor = convert_yasb_card_text(translated.get("text") or "")
    if not ability:
        return None
    name = (translated.get("name") or chassis).strip()
    return {"name": name, "text": ability}


_FORCE_SIDE_KEYWORDS = {
    "dark side": "dark",
    "light side": "light",
}
_ACTION_DISPLAY_NAMES = {
    "barrel roll": "Barrel Roll",
    "boost": "Boost",
    "calculate": "Calculate",
    "cloak": "Cloak",
    "coordinate": "Coordinate",
    "evade": "Evade",
    "focus": "Focus",
    "jam": "Jam",
    "lock": "Lock",
    "reinforce": "Reinforce",
    "reload": "Reload",
    "rotate arc": "Rotate Arc",
    "slam": "SLAM",
}


def _map_yasb_action(raw) -> dict | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    difficulty = None
    prefix = re.match(r"^([RWP])-(.+)$", text)
    if prefix:
        difficulty = {"R": "Red", "W": "White", "P": "Purple"}[prefix.group(1)]
        text = prefix.group(2).strip()
    action_type = _ACTION_DISPLAY_NAMES.get(text.casefold(), text)
    action = {"type": action_type}
    if difficulty:
        action["difficulty"] = difficulty
    return action


def _map_restriction_item(
    item, chassis_keys: set[str]
) -> tuple[dict | None, bool]:
    if not isinstance(item, list) or not item or not isinstance(item[0], str):
        return None, False
    kind = item[0]
    if kind == "Slot":
        # Side ``slots`` already encode also_occupies_upgrades; the schema has
        # no slot restriction key.
        return None, False
    if kind == "Base":
        sizes: list[str] = []
        for value in item[1:]:
            if value == "Non-Small":
                expanded = ["Medium", "Large", "Huge"]
            elif value == "Standard":
                expanded = ["Small", "Medium", "Large"]
            else:
                expanded = [value] if isinstance(value, str) else []
            for size in expanded:
                if size in ("Small", "Medium", "Large", "Huge") and size not in sizes:
                    sizes.append(size)
        return ({"sizes": sizes} if sizes else None), False
    if kind == "Action":
        action = _map_yasb_action(item[1] if len(item) > 1 else "")
        return ({"action": action} if action else None), False
    if kind == "AttackArc":
        arc = item[1] if len(item) > 1 else ""
        return ({"arcs": [arc]} if arc else None), False
    if kind == "Keyword":
        keyword = item[1] if len(item) > 1 else ""
        if not isinstance(keyword, str) or not keyword.strip():
            return None, False
        side = _FORCE_SIDE_KEYWORDS.get(keyword.casefold())
        if side:
            return {"force_side": [side]}, False
        if normalize(keyword) in chassis_keys:
            return {"shipAbility": [keyword]}, False
        return {"keywords": [keyword]}, False
    if kind == "Equipped":
        raw_slot = item[1] if len(item) > 1 else ""
        mapped_slot = map_upgrade_slot(raw_slot) or ""
        return ({"equipped": [mapped_slot]} if mapped_slot else None), False
    if kind == "ShieldsGreaterThan":
        value = item[1] if len(item) > 1 else None
        if type(value) is int:
            return {"shields": [f"{value + 1} OR MORE"]}, False
        return None, False
    if kind == "InitiativeGreaterThan":
        value = item[1] if len(item) > 1 else None
        if type(value) is int:
            return {"initiative": [f"{value + 1} OR HIGHER"]}, False
        return None, False
    if kind == "InitiativeLessThan":
        value = item[1] if len(item) > 1 else None
        if type(value) is int:
            return {"initiative": [f"{value - 1} OR LOWER"]}, False
        return None, False
    if kind in ("EnergyGreatterThan", "EnergyGreaterThan"):
        value = item[1] if len(item) > 1 else None
        if type(value) is int:
            return {"energy": [f"{value + 1} OR HIGHER"]}, False
        return None, False
    if kind == "FactionOrUnique":
        name = item[1] if len(item) > 1 else ""
        faction = item[2] if len(item) > 2 else ""
        restriction: dict = {}
        if isinstance(faction, str) and faction.strip():
            restriction["factions"] = [normalize(faction)]
        if isinstance(name, str) and name.strip():
            restriction["names"] = [name]
        return (restriction or None), True
    if kind == "FactionOrKeyword":
        keyword = item[1] if len(item) > 1 else ""
        faction = item[2] if len(item) > 2 else ""
        restriction = {}
        if isinstance(faction, str) and faction.strip():
            restriction["factions"] = [normalize(faction)]
        if isinstance(keyword, str) and keyword.strip():
            restriction["keywords"] = [keyword]
        return (restriction or None), True
    if kind == "IsPilot":
        raw_names = item[1] if len(item) > 1 else []
        if not isinstance(raw_names, list):
            raw_names = item[1:]
        names = [name for name in raw_names if isinstance(name, str) and name.strip()]
        return ({"names": names} if names else None), False
    # isUnique/Unique and AgilityEquals have no schema-supported field.
    return None, False


def build_upgrade_restrictions(
    entry: dict, translations: dict | None = None
) -> list[dict]:
    chassis_keys = {
        normalize(name)
        for name in ((translations or {}).get("chassis") or {})
        if normalize(name)
    }
    restrictions: list[dict] = []
    faction_override = False
    for item in entry.get("restrictions") or []:
        restriction, overrides_faction = _map_restriction_item(item, chassis_keys)
        if overrides_faction:
            faction_override = True
        if restriction and restriction not in restrictions:
            restrictions.append(restriction)

    if not faction_override:
        factions = _entry_string_values(entry, "factions", "faction")
        slugs: list[str] = []
        for faction in factions:
            if isinstance(faction, str) and faction.strip():
                slug = normalize(faction)
                if slug and slug not in slugs:
                    slugs.append(slug)
        if slugs:
            restrictions.insert(0, {"factions": slugs})

    ships = _entry_string_values(entry, "ships", "ship")
    ship_xws: list[str] = []
    for ship in ships:
        if isinstance(ship, str) and ship.strip():
            xws = canonicalize(ship)
            if xws and xws not in ship_xws:
                ship_xws.append(xws)
    if ship_xws:
        restriction = {"ships": ship_xws}
        if restriction not in restrictions:
            restrictions.append(restriction)

    if entry.get("standardized") is True:
        if {"standardized": True} not in restrictions:
            restrictions.append({"standardized": True})
    if entry.get("solitary") is True:
        if {"solitary": True} not in restrictions:
            restrictions.append({"solitary": True})
    return restrictions


_SIDE_HEADING_RE = re.compile(r"<strong>\s*(.*?)\s*</strong>", re.I | re.S)
_SIDE_HEADING_BOUNDARY_RE = re.compile(
    r"(?:\A|%LINEBREAK%|<br\s*/?>)\s*$", re.I
)
_NON_SIDE_HEADINGS = {
    "action",
    "activation phase",
    "attack",
    "bonus attack",
    "end phase",
    "engagement phase",
    "errata",
    "other rules",
    "setup",
    "system phase",
    "types",
}


def _split_upgrade_side_text(
    card_name: str, raw_text: str
) -> list[tuple[str, str]] | None:
    if not raw_text:
        return None
    matches: list[tuple[re.Match, str]] = []
    for match in _SIDE_HEADING_RE.finditer(raw_text):
        if not _SIDE_HEADING_BOUNDARY_RE.search(raw_text[: match.start()]):
            continue
        label_raw = re.sub(r"<[^>]+>", "", match.group(1)).strip()
        label = label_raw.rstrip(": ").strip()
        if not label:
            continue
        low = label.casefold()
        if low in _NON_SIDE_HEADINGS or low.startswith("attack") or low.startswith(
            "bonus "
        ):
            continue
        explains_card_name = card_name.casefold() in low
        if not (label_raw.rstrip().endswith(":") or explains_card_name):
            continue
        matches.append((match, label))
    if len(matches) < 2:
        return None
    prefix = raw_text[: matches[0][0].start()]
    if re.sub(r"%LINEBREAK%|<br\s*/?>|\s+", "", prefix, flags=re.I):
        return None

    sides: list[tuple[str, str]] = []
    for index, (match, label) in enumerate(matches):
        end = matches[index + 1][0].start() if index + 1 < len(matches) else len(raw_text)
        ability, _flavor = convert_yasb_card_text(raw_text[match.end() : end])
        if label.casefold() == card_name.casefold():
            title = card_name
        elif label.casefold().startswith(card_name.casefold() + " ("):
            title = label
        else:
            title = f"{card_name} ({label})"
        sides.append((title, ability))
    return sides


def _upgrade_side_specs(
    card_name: str, translation: dict | None
) -> list[tuple[str, str]]:
    raw = (translation or {}).get("text") or ""
    if not raw.strip():
        return []
    split = _split_upgrade_side_text(card_name, raw)
    if split:
        return split
    ability, _flavor = convert_yasb_card_text(raw)
    return [(card_name, ability)]


def enrich_pilot_card(
    card: dict,
    entry: dict,
    translations: dict | None = None,
    ship_chassis: dict[str, str] | None = None,
) -> list[str]:
    """Fill missing pilot metadata from YASB translations; never overwrite."""
    added: list[str] = []
    translation = lookup_translation(translations, "pilots", entry)
    ability, flavor = convert_yasb_card_text(
        (translation or {}).get("text") or ""
    )
    if ability and not card.get("ability"):
        card["ability"] = ability
        added.append("ability")
    if flavor and not card.get("text"):
        card["text"] = flavor
        added.append("text")

    if not card.get("shipAbility"):
        chassis = ship_chassis_for_entry(entry, ship_chassis)
        ship_ability = build_ship_ability(chassis, translations)
        if ship_ability:
            card["shipAbility"] = ship_ability
            added.append("shipAbility")

    keywords = [
        keyword
        for keyword in entry.get("keywords") or []
        if keyword in ALLOWED_KEYWORDS
    ]
    if keywords:
        existing = card.get("keywords")
        if not isinstance(existing, list):
            existing = []
        missing = [keyword for keyword in keywords if keyword not in existing]
        if missing:
            card["keywords"] = existing + missing
            added.append("keywords")
    return added


def enrich_upgrade_card(
    card: dict,
    entry: dict,
    translations: dict | None = None,
) -> list[str]:
    """Fill missing upgrade ability/restrictions from YASB; never overwrite."""
    added: list[str] = []
    card_name = card.get("name") or entry.get("root_name") or entry.get("name") or ""
    translation = lookup_translation(translations, "upgrades", entry)
    specs = _upgrade_side_specs(card_name, translation)
    sides = card.get("sides") or []
    if len(specs) > 1:
        if len(sides) == 1:
            base = sides[0]
            if not base.get("ability"):
                new_sides: list[dict] = []
                for title, ability in specs:
                    side = dict(base)
                    side["title"] = title
                    if ability:
                        side["ability"] = ability
                    else:
                        side.pop("ability", None)
                    new_sides.append(side)
                card["sides"] = new_sides
                added.append("sides")
        elif len(sides) == len(specs):
            for side, (_title, ability) in zip(sides, specs):
                if ability and not side.get("ability"):
                    side["ability"] = ability
                    if "ability" not in added:
                        added.append("ability")
    elif specs:
        ability = specs[0][1]
        if ability:
            for side in sides:
                if isinstance(side, dict) and not side.get("ability"):
                    side["ability"] = ability
                    if "ability" not in added:
                        added.append("ability")
                    break

    restrictions = build_upgrade_restrictions(entry, translations)
    if restrictions and not card.get("restrictions"):
        card["restrictions"] = restrictions
        added.append("restrictions")
    return added


def parse_yasb(text: str) -> list[dict]:
    """Parse every pilot/upgrade card block from ``cards-common.coffee``."""
    entries: list[dict] = []
    for name, block in _iter_name_blocks(text):
        # _iter_name_blocks spans until the next named card, so trim at this
        # card's own closing brace before checking skip:true (unnamed removed
        # placeholders follow named cards and would otherwise hide them).
        block = block.split("}", 1)[0]
        if re.search(r"^\s*skip:\s*true\b", block, re.MULTILINE):
            continue

        points_match = re.search(r"^\s*points:\s*(\d+)", block, re.MULTILINE)
        loadout_match = re.search(r"^\s*loadout:\s*(\d+)", block, re.MULTILINE)
        ship_match = re.search(r'^\s*ship:\s*"([^"]+)"', block, re.MULTILINE)
        faction_match = re.search(r'^\s*faction:\s*"([^"]+)"', block, re.MULTILINE)
        slot_match = re.search(r'^\s*slot:\s*"([^"]+)"', block, re.MULTILINE)
        addon_match = re.search(
            r"^\s*xwsaddon:\s*(?:\"([^\"]+)\"|'([^']+)')",
            block,
            re.MULTILINE,
        )
        skill_match = re.search(r"^\s*skill:\s*(\d+)", block, re.MULTILINE)

        # Condition/other blocks carry only a name and id. Real card blocks
        # have points or, for standardized upgrades, at least a slot.
        if not (points_match or slot_match or ship_match or skill_match):
            continue

        kind = "upgrade" if slot_match and not skill_match else "pilot"
        base_name, suffix = split_variant(name)
        id_match = re.search(r"^\s*id:\s*(\d+)", block, re.MULTILINE)
        unique_match = re.search(r"^\s*unique:\s*true\b", block, re.MULTILINE)
        standard_match = re.search(r"^\s*standard:\s*true\b", block, re.MULTILINE)
        standardized_match = re.search(
            r"^\s*standardized:\s*true\b", block, re.MULTILINE
        )
        solitary_match = re.search(r"^\s*solitary:\s*true\b", block, re.MULTILINE)
        force_match = re.search(r"^\s*force:\s*(\d+)", block, re.MULTILINE)
        charge_match = re.search(r"^\s*charge:\s*(\d+)", block, re.MULTILINE)
        recurring_match = re.search(
            r"^\s*recurring:\s*(true|\d+)\b", block, re.MULTILINE
        )
        ships = _extract_string_values(block, "ship")
        factions = _extract_string_values(block, "faction")
        restrictions = _extract_array_literal(block, "restrictions") or []
        entries.append(
            {
                "name": name,
                "base_name": base_name,
                "root_name": strip_parentheticals(name).strip(),
                "suffix": suffix,
                "ship": ships[0] if len(ships) == 1 else (ship_match.group(1) if ship_match else ""),
                "ships": ships,
                "faction": (
                    factions[0]
                    if len(factions) == 1
                    else (faction_match.group(1) if faction_match else "")
                ),
                "factions": factions,
                "slot": slot_match.group(1) if slot_match else "",
                "xwsaddon": (
                    addon_match.group(1) or addon_match.group(2)
                    if addon_match
                    else ""
                ),
                "kind": kind,
                "points": int(points_match.group(1)) if points_match else None,
                "loadout": int(loadout_match.group(1)) if loadout_match else None,
                "id": int(id_match.group(1)) if id_match else None,
                "unique": bool(unique_match),
                "standard": bool(standard_match),
                "standardized": bool(standardized_match),
                "solitary": bool(solitary_match),
                "chassis": _extract_single_string(block, "chassis"),
                "restrictions": restrictions,
                "skill": int(skill_match.group(1)) if skill_match else None,
                "slots": _extract_quoted_list(block, "slots"),
                "keywords": _extract_quoted_list(block, "keyword"),
                "also_occupies_upgrades": _extract_quoted_list(
                    block, "also_occupies_upgrades"
                ),
                "force": int(force_match.group(1)) if force_match else None,
                "charge": int(charge_match.group(1)) if charge_match else None,
                "recurring": bool(
                    recurring_match
                    and (
                        recurring_match.group(1) == "true"
                        or int(recurring_match.group(1)) != 0
                    )
                ),
                "standard_loadout": bool(
                    re.search(r"^\s*(?:upgrades|chassis):", block, re.MULTILINE)
                ),
            }
        )
    return entries


def entry_identity(entry: dict) -> str:
    return "|".join(
        [
            entry["kind"],
            normalize(entry["name"]),
            normalize(entry["ship"]),
            normalize(entry["faction"]),
            normalize(entry["slot"]),
        ]
    )


def _base_identity(entry: dict) -> str:
    """Identity without faction, for cards whose new entry drops the field."""
    return "|".join(
        [
            entry["kind"],
            normalize(entry["name"]),
            normalize(entry["ship"]),
            normalize(entry["slot"]),
        ]
    )


def _pair_entries(
    old_entries: list[dict], new_entries: list[dict]
) -> tuple[list[int | None], set[int]]:
    """Pair each new entry with its old counterpart.

    YASB 2.2 omitted ``faction`` on some existing ship-specific upgrades while
    keeping the same kind/name/ship/slot. Match those updates only when the
    factionless base identity is unique on both sides, so genuinely different
    cards are never collapsed together.
    """
    old_by_identity: dict[str, list[int]] = defaultdict(list)
    old_by_base: dict[str, list[int]] = defaultdict(list)
    new_base_counts = Counter(_base_identity(entry) for entry in new_entries)
    for index, entry in enumerate(old_entries):
        old_by_identity[entry_identity(entry)].append(index)
        old_by_base[_base_identity(entry)].append(index)

    pairs: list[int | None] = [None] * len(new_entries)
    used: set[int] = set()
    for index, entry in enumerate(new_entries):
        candidates = old_by_identity.get(entry_identity(entry), [])
        if len(candidates) == 1 and candidates[0] not in used:
            pairs[index] = candidates[0]
            used.add(candidates[0])

    for index, entry in enumerate(new_entries):
        if pairs[index] is not None or normalize(entry.get("faction")):
            continue
        base = _base_identity(entry)
        candidates = old_by_base.get(base, [])
        if (
            new_base_counts[base] == 1
            and len(candidates) == 1
            and candidates[0] not in used
        ):
            pairs[index] = candidates[0]
            used.add(candidates[0])
    return pairs, used


def release_diff(old_text: str, new_text: str) -> list[dict]:
    """Points/loadout changes and brand-new cards between two YASB commits.

    Each returned entry has ``change_type`` set to ``"updated"`` or
    ``"added"`` so callers can update existing cards and add genuinely new
    ones without silently dropping additions.
    """
    old_entries = parse_yasb(old_text)
    new_entries = parse_yasb(new_text)
    pairs, _used = _pair_entries(old_entries, new_entries)
    changes: list[dict] = []
    for entry, old_index in zip(new_entries, pairs):
        previous = old_entries[old_index] if old_index is not None else None
        if not previous:
            item = dict(entry)
            item["change_type"] = "added"
            changes.append(item)
            continue
        if previous["points"] != entry["points"] or previous["loadout"] != entry["loadout"]:
            item = dict(entry)
            item["change_type"] = "updated"
            item["previous_points"] = previous["points"]
            item["previous_loadout"] = previous["loadout"]
            changes.append(item)
    return changes


def release_removals(old_text: str, new_text: str) -> list[dict]:
    """Entries present in the old YASB snapshot but missing from the new one."""
    old_entries = parse_yasb(old_text)
    new_entries = parse_yasb(new_text)
    _pairs, used = _pair_entries(old_entries, new_entries)
    return [
        dict(entry)
        for index, entry in enumerate(old_entries)
        if index not in used
    ]


def canonical_xws(entry: dict) -> str:
    """Derive the stable canonical XWS id YASB itself would serialize."""
    name = entry.get("name") or ""
    base = canonicalize(name.split("(")[0])
    addon = re.sub(r"[^a-z0-9-]", "", (entry.get("xwsaddon") or "").lower())
    if addon:
        return f"{base}-{addon}"
    if entry.get("suffix"):
        suffix_source = (
            entry.get("ship") if entry.get("kind") == "pilot" else entry.get("slot")
        )
        suffix = canonicalize(suffix_source or "")
        if suffix:
            return f"{base}-{suffix}"
    return base


def map_pilot_slot(slot: str) -> str | None:
    if slot in IGNORED_PILOT_SLOTS:
        return ""
    mapped = PILOT_SLOT_ALIASES.get(slot, slot)
    return mapped if mapped in ALLOWED_PILOT_SLOTS else None


def map_upgrade_slot(slot: str) -> str | None:
    mapped = UPGRADE_SLOT_ALIASES.get(slot, slot)
    return mapped if mapped in ALLOWED_UPGRADE_SLOTS else None


def _convention_flags(existing_cards: list[dict], fallback: tuple[bool, bool, bool]):
    counts = Counter(
        (
            bool(card.get("standard")),
            bool(card.get("extended")),
            bool(card.get("epic")),
        )
        for card in existing_cards
        if isinstance(card, dict)
    )
    if not counts:
        return fallback
    max_count = max(counts.values())
    tied = [flags for flags, count in counts.items() if count == max_count]
    if fallback in tied:
        return fallback
    return sorted(tied)[0]


def build_pilot_card(
    entry: dict,
    ship_data: dict,
    translations: dict | None = None,
    ship_chassis: dict[str, str] | None = None,
) -> tuple[dict | None, str | None]:
    """Build a schema-valid xwing-data2 pilot from a new YASB entry."""
    name = entry.get("root_name") or entry.get("base_name") or entry.get("name") or ""
    if not name:
        return None, "missing name"
    xws = canonical_xws(entry)
    if not re.fullmatch(r"[a-z0-9-]+", xws or ""):
        return None, f"cannot derive a valid xws id (got {xws!r})"

    pilot_id = entry.get("id")
    if type(pilot_id) is not int or pilot_id < 0:
        return None, "missing or invalid pilot id"
    points = entry.get("points")
    if type(points) is not int or points < 0:
        return None, "missing or invalid points"
    skill = entry.get("skill")
    if type(skill) is not int or not 0 <= skill <= 8:
        return None, "missing or invalid skill/initiative"

    raw_slots = entry.get("slots") or []
    if not raw_slots:
        if entry.get("standard_loadout"):
            return (
                None,
                "standard-loadout pilot requires manual standardLoadout upgrade mapping (no slots)",
            )
        return None, "missing slots"
    loadout = entry.get("loadout")
    if type(loadout) is not int or loadout < 0:
        return None, "missing or invalid loadout"

    slots: list[str] = []
    for raw_slot in raw_slots:
        mapped = map_pilot_slot(raw_slot)
        if mapped is None:
            return None, f"unsupported pilot slot {raw_slot!r}"
        if mapped:
            slots.append(mapped)
    if not slots:
        return None, "no usable pilot slots after mapping"

    default_flags = (False, False, True) if ship_data.get("size") == "Huge" else (True, True, True)
    if entry.get("standard") is True:
        standard, extended, epic = True, True, True
    else:
        standard, extended, epic = _convention_flags(
            ship_data.get("pilots") or [], default_flags
        )

    keywords: list[str] = []
    for keyword in entry.get("keywords") or []:
        if keyword in ALLOWED_KEYWORDS and keyword not in keywords:
            keywords.append(keyword)

    card: dict = {
        "id": pilot_id,
        "name": name,
        "initiative": skill,
        "limited": 1 if entry.get("unique") else 0,
        "cost": points,
        "loadout": loadout,
        "xws": xws,
        "slots": slots,
        "standard": standard,
        "extended": extended,
        "epic": epic,
        "restricted": 0,
    }
    if keywords:
        card["keywords"] = keywords

    force = entry.get("force")
    if force is not None:
        if type(force) is not int or force < 0:
            return None, "invalid force value"
        force_data: dict = {"value": force, "recovers": 1}
        sides: list[str] = []
        if "Light Side" in keywords:
            sides.append("light")
        if "Dark Side" in keywords:
            sides.append("dark")
        if sides:
            force_data["side"] = sides
        card["force"] = force_data

    charge = entry.get("charge")
    if charge is not None:
        if type(charge) is not int or charge < 0:
            return None, "invalid charge value"
        card["charges"] = {
            "value": charge,
            "recovers": 1 if entry.get("recurring") else 0,
        }

    enrich_pilot_card(card, entry, translations, ship_chassis)
    return card, None


def build_upgrade_card(
    entry: dict,
    sibling_upgrades: list[dict],
    translations: dict | None = None,
) -> tuple[dict | None, str | None]:
    """Build a schema-valid xwing-data2 upgrade from a new YASB entry."""
    name = entry.get("root_name") or entry.get("base_name") or entry.get("name") or ""
    if not name:
        return None, "missing name"
    raw_slot = entry.get("slot") or ""
    mapped_slot = map_upgrade_slot(raw_slot)
    if not mapped_slot:
        return None, f"unsupported upgrade slot {raw_slot!r}"
    xws = canonical_xws(entry)
    if not re.fullmatch(r"[a-z0-9-]+", xws or ""):
        return None, f"cannot derive a valid xws id (got {xws!r})"

    points = entry.get("points")
    standard_loadout_only = False
    if points is None:
        if entry.get("standard") is True:
            standard_loadout_only = True
        else:
            return None, "missing or invalid points"
    elif type(points) is not int or points < 0:
        return None, "missing or invalid points"

    slots = [mapped_slot]
    for extra in entry.get("also_occupies_upgrades") or []:
        mapped_extra = map_upgrade_slot(extra)
        if not mapped_extra:
            return None, f"unsupported additional slot {extra!r}"
        slots.append(mapped_extra)

    if entry.get("standard") is True:
        standard, extended, epic = True, True, True
    else:
        standard, extended, epic = _convention_flags(
            sibling_upgrades, (True, True, True)
        )

    side: dict = {
        "title": name,
        "type": mapped_slot,
        "slots": slots,
    }
    charge = entry.get("charge")
    if charge is not None:
        if type(charge) is not int or charge < 0:
            return None, "invalid charge value"
        side["charges"] = {
            "value": charge,
            "recovers": 1 if entry.get("recurring") else 0,
        }

    card: dict = {
        "name": name,
        "limited": 1 if entry.get("unique") else 0,
        "xws": xws,
        "sides": [side],
        "standard": standard,
        "extended": extended,
        "epic": epic,
        "restricted": 0,
    }
    if points is not None:
        card["cost"] = {"value": points}
    if standard_loadout_only:
        card["standardLoadoutOnly"] = True
    enrich_upgrade_card(card, entry, translations)
    return card, None


def _dedupe(entries: list[dict]) -> list[dict]:
    seen: set[str] = set()
    unique: list[dict] = []
    for entry in entries:
        identity = entry_identity(entry)
        if identity in seen:
            continue
        seen.add(identity)
        unique.append(entry)
    return unique


def _xws_suffix(xws: str) -> str:
    return normalize(xws.split("-", 1)[1]) if "-" in (xws or "") else ""


def _is_faction_label(suffix: str, faction: str) -> bool:
    """True when a parenthetical is just a faction tag, not a variant tag."""
    suffix_key = normalize(suffix)
    faction_key = normalize(faction)
    if not suffix_key or not faction_key:
        return False
    return suffix_key in faction_key or faction_key in suffix_key


def _suffix_matches_ship(suffix: str, ship: str) -> bool:
    """True when the parenthetical only describes the chassis.

    ``TIE Defender`` vs ``TIE/d Defender`` differs by the slash, so compare
    word tokens instead of raw substrings.
    """
    suffix_tokens = set(re.findall(r"[a-z0-9]+", suffix.lower()))
    ship_tokens = set(re.findall(r"[a-z0-9]+", ship.lower()))
    return bool(suffix_tokens) and suffix_tokens <= ship_tokens


def _ships_match(card_ship: str, entry_ship: str) -> bool:
    """Loose chassis equality for the no-exact-ship fallback.

    ``BTA-NR2 Y-Wing`` and YASB's ``BTA-NR2-W Y-wing`` are the same chassis;
    ``T-65 X-wing`` and ``RZ-1 A-wing`` are not. Compare word tokens instead
    of accepting any entry with the same pilot name.
    """
    card_key = normalize(card_ship)
    entry_key = normalize(entry_ship)
    if not card_key or not entry_key:
        return True
    if card_key == entry_key:
        return True
    card_tokens = set(re.findall(r"[a-z0-9]+", str(card_ship).lower()))
    entry_tokens = set(re.findall(r"[a-z0-9]+", str(entry_ship).lower()))
    return card_tokens <= entry_tokens or entry_tokens <= card_tokens


def _compatible(entry: dict, xws: str, faction: str) -> bool:
    """Can this YASB entry describe the card with this XWS id?"""
    xws_norm = normalize(xws)
    xws_suffix = _xws_suffix(xws)
    addon = normalize(entry["xwsaddon"])
    suffix = normalize(entry["suffix"])

    if addon:
        return xws_norm.endswith(addon)
    if suffix:
        if suffix in xws_suffix:
            return True
        if _suffix_matches_ship(entry["suffix"], entry["ship"]):
            return True
        # "Han Solo (Scum)" or "Bo-Katan Kryze (Republic)" just repeat the
        # faction; they are the plain version of a card that also has a
        # source-specific variant (AaD, SoC, ...).
        return _is_faction_label(entry["suffix"], faction)
    return not xws_suffix


def _choose(candidates: list[dict], xws: str, faction: str = "") -> dict | None:
    unique = _dedupe(candidates)
    compatible = [entry for entry in unique if _compatible(entry, xws, faction)]
    if not compatible:
        return None
    if len(compatible) == 1:
        return compatible[0]

    xws_norm = normalize(xws)
    xws_suffix = _xws_suffix(xws)

    # Strongest signal: YASB's xwsaddon is the suffix of our XWS id.
    addon_matches = [
        entry
        for entry in compatible
        if normalize(entry["xwsaddon"])
        and xws_norm.endswith(normalize(entry["xwsaddon"]))
    ]
    if len(addon_matches) == 1:
        return addon_matches[0]

    # Next: the YASB parenthetical variant is contained in our XWS suffix
    # (Delta-7b in anakinskywalker-delta7baethersprite, A-Wing in ...-rz1awing).
    variant_matches = [
        entry
        for entry in compatible
        if normalize(entry["suffix"]) and normalize(entry["suffix"]) in xws_suffix
    ]
    if len(variant_matches) == 1:
        return variant_matches[0]

    if not xws_suffix:
        plain = [entry for entry in compatible if not entry["suffix"]]
        if len(plain) == 1:
            return plain[0]

    return None


def build_pilot_index(entries: list[dict]) -> dict[tuple[str, str, str], list[dict]]:
    index: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for entry in entries:
        if entry["kind"] != "pilot":
            continue
        ship = normalize(entry["ship"])
        faction = normalize(entry["faction"])
        names = {
            normalize(entry["name"]),
            normalize(entry["base_name"]),
            normalize(entry["root_name"]),
        }
        for name in names:
            if not name:
                continue
            index[(name, ship, faction)].append(entry)
            if faction:
                index[(name, ship, "")].append(entry)
            # Fallback used only when the exact chassis does not match: YASB
            # sometimes spells the same chassis differently (BTA-NR2-W vs
            # BTA-NR2). ``_choose`` still requires an xwsaddon/variant hit, so
            # this cannot turn into a blind name match.
            index[(name, "", faction)].append(entry)
            index[(name, "", "")].append(entry)
    return index


def lookup_pilot(
    index: dict[tuple[str, str, str], list[dict]],
    pilot: dict,
    ship: str,
    faction: str,
) -> dict | None:
    """Match a pilot object using the enclosing file's ship and faction."""
    pilot_name = pilot.get("name") or ""
    names = [
        normalize(pilot_name),
        normalize(split_variant(pilot_name)[0]),
        normalize(strip_parentheticals(pilot_name)),
    ]
    ship_key = normalize(ship)
    faction_key = normalize(faction)

    for name in names:
        if not name:
            continue
        exact_keys = [(name, ship_key, faction_key)]
        if faction_key:
            exact_keys.append((name, ship_key, ""))
        broad_keys = [(name, "", faction_key)]
        if faction_key:
            broad_keys.append((name, "", ""))
        for keys in (exact_keys, broad_keys):
            for key in keys:
                candidates = index.get(key, [])
                if keys is broad_keys:
                    candidates = [
                        entry
                        for entry in candidates
                        if _ships_match(ship, entry["ship"])
                    ]
                if not candidates:
                    continue
                match = _choose(candidates, pilot.get("xws") or "", faction)
                if match:
                    return match
    return None


def build_upgrade_index(entries: list[dict]) -> dict[tuple[str, str], list[dict]]:
    index: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for entry in entries:
        if entry["kind"] != "upgrade":
            continue
        slot = normalize(entry["slot"])
        names = {
            normalize(entry["name"]),
            normalize(entry["base_name"]),
            normalize(entry["root_name"]),
        }
        for name in names:
            if not name:
                continue
            index[(name, slot)].append(entry)
            index[(name, "")].append(entry)
    return index


def lookup_upgrade(
    index: dict[tuple[str, str], list[dict]], upgrade: dict
) -> dict | None:
    name = upgrade.get("name") or upgrade.get("xws") or ""
    sides = upgrade.get("sides") or []
    slot = ""
    if sides and isinstance(sides[0], dict):
        slot = normalize(sides[0].get("type"))

    names = [
        normalize(name),
        normalize(split_variant(name)[0]),
        normalize(strip_parentheticals(name)),
    ]
    for candidate_name in names:
        if not candidate_name:
            continue
        candidates = index.get((candidate_name, slot), [])
        if not candidates:
            candidates = index.get((candidate_name, ""), [])
        if not candidates:
            continue
        match = _choose(candidates, upgrade.get("xws") or "")
        if match:
            return match
    return None
