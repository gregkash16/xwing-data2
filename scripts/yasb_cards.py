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
        force_match = re.search(r"^\s*force:\s*(\d+)", block, re.MULTILINE)
        charge_match = re.search(r"^\s*charge:\s*(\d+)", block, re.MULTILINE)
        recurring_match = re.search(
            r"^\s*recurring:\s*(true|\d+)\b", block, re.MULTILINE
        )
        entries.append(
            {
                "name": name,
                "base_name": base_name,
                "root_name": strip_parentheticals(name),
                "suffix": suffix,
                "ship": ship_match.group(1) if ship_match else "",
                "faction": faction_match.group(1) if faction_match else "",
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


def build_pilot_card(entry: dict, ship_data: dict) -> tuple[dict | None, str | None]:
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

    return card, None


def build_upgrade_card(
    entry: dict, sibling_upgrades: list[dict]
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
