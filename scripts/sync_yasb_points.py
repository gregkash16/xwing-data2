#!/usr/bin/env python3
"""Apply a YASB points release diff to this data repo.

Designed for Francespo/xwing-data2 (the XWA data source consumed by
xwing-unified-data). It does **not** mirror all current YASB values: the data
repo intentionally differs from YASB for some variants/loadouts. It fetches the
YASB file at a points-release commit and at its parent, diffs only the
points/loadout fields (plus newly added cards), and applies that release diff.

Release commits are detected from subjects such as ``2.1.1``, ``v2.2``,
``2.1 update`` or ``XWA points release 2.2``. The workflow commits with the
normalized subject consumed by xwing-unified-data::

    data: apply YASB 50P 2.2 points (2026-12-01)

Matching lives in ``scripts/yasb_cards.py``. Pilots are matched using the
enclosing ship file's ship/faction, not just the pilot name, so YASB variants
such as ``Anakin Skywalker (Delta-7b)`` reach the right card. Genuinely new
YASB pilots/upgrades are added automatically using YASB's canonical XWS id and
existing card conventions; additions that cannot be resolved are reported as
blocked with the exact reason instead of being silently dropped. Removals and
unmatched existing entries fail the run loudly.

Historical releases can be backfilled explicitly::

    python3 scripts/sync_yasb_points.py \
        --sha <release-sha> --parent-sha <parent-sha> \
        --version 2.1 --date 2026-08-16
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

from yasb_cards import (
    build_pilot_card,
    build_pilot_index,
    build_upgrade_card,
    build_upgrade_index,
    enrich_pilot_card,
    enrich_upgrade_card,
    entry_identity,
    lookup_pilot,
    lookup_upgrade,
    map_upgrade_slot,
    normalize,
    parse_cards_en,
    parse_ship_chassis,
    parse_yasb,
    release_diff,
    release_removals,
)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
YASB_RAW = (
    "https://raw.githubusercontent.com/raithos/xwing/{sha}/"
    "coffeescripts/content/cards-common.coffee"
)
CARDS_EN_RAW = (
    "https://raw.githubusercontent.com/raithos/xwing/{sha}/"
    "coffeescripts/content/cards-en.coffee"
)
YASB_COMMITS = (
    "https://api.github.com/repos/raithos/xwing/commits"
    "?path=coffeescripts/content/cards-common.coffee&per_page=100"
)
TOKEN = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")

DEFAULT_MAX_CHANGES = 500
_VERSION_TOKEN = re.compile(r"(?<![0-9A-Za-z.])[vV]?(\d+(?:\.\d+)+)(?![0-9A-Za-z.])")
_RELEASE_KEYWORDS = {
    "update",
    "updates",
    "updated",
    "points",
    "point",
    "release",
    "releases",
    "released",
    "hotfix",
    "balance",
}
_NON_RELEASE_WORDS = {"revert", "typo", "typos"}
_APPLIED_SUBJECT = re.compile(
    r"^data:\s+apply YASB 50P (\d+(?:\.\d+)+) points \((\d{4}-\d{2}-\d{2})\)$",
    re.IGNORECASE,
)


def fetch(url: str) -> str:
    headers = {"User-Agent": "xwing-data2-yasb-sync/1.0"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


def parse_version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in str(version).split("."))


def is_newer_version(candidate: str, current: str | None) -> bool:
    if not current:
        return True
    return parse_version_tuple(candidate) > parse_version_tuple(current)


def parse_release_version(subject: str) -> str | None:
    """Extract a dotted points version from a YASB commit subject.

    Accepts bare versions (``2.1.1``), v-prefixed versions (``v2.2``), and
    release subjects that include wording such as update/points/release
    alongside the dotted version (``2.1 update``, ``XWA points release 2.2``).
    """
    if not subject:
        return None
    text = subject.strip()
    words = re.findall(r"[a-z]+", text.lower())
    if any(word in _NON_RELEASE_WORDS for word in words):
        return None

    bare = re.fullmatch(r"(?:50P\s+)?[vV]?(\d+(?:\.\d+)+)", text, re.IGNORECASE)
    if bare:
        return bare.group(1)

    tokens = list(_VERSION_TOKEN.finditer(text))
    if not tokens:
        return None
    if not any(word in _RELEASE_KEYWORDS for word in words):
        return None
    return max((match.group(1) for match in tokens), key=parse_version_tuple)


def _release_candidates(commits: list[dict]) -> list[dict]:
    candidates: list[dict] = []
    for commit in commits:
        subject = commit.get("commit", {}).get("message", "").splitlines()[0].strip()
        version = parse_release_version(subject)
        if not version:
            continue
        parents = commit.get("parents") or []
        parent_sha = parents[0]["sha"] if parents else None
        if not parent_sha:
            continue
        candidates.append(
            {
                "version": version,
                "date": commit["commit"]["author"]["date"][:10],
                "sha": commit["sha"],
                "parent_sha": parent_sha,
                "subject": subject,
            }
        )
    return candidates


def fetch_release_candidates(preferred_version: str | None = None) -> list[dict]:
    """Return newest-first release-shaped YASB commit candidates.

    When ``preferred_version`` comes from workflow_dispatch overrides, put the
    newest commit mentioning that exact version first even if its subject was
    not shaped like a standard release announcement.
    """
    try:
        commits = json.loads(fetch(YASB_COMMITS))
    except Exception as exc:  # noqa: BLE001 - surfaced in the workflow log
        print(f"warning: cannot read YASB commit history: {exc}", file=sys.stderr)
        return []

    candidates = _release_candidates(commits)
    preferred = (preferred_version or "").lstrip("vV") or None
    if not preferred:
        return candidates

    primary = [c for c in candidates if c["version"] == preferred]
    recognized_shas = {c["sha"] for c in candidates}
    manual: list[dict] = []
    for commit in commits:
        if commit["sha"] in recognized_shas:
            continue
        subject = commit.get("commit", {}).get("message", "").splitlines()[0].strip()
        tokens = [m.group(1) for m in _VERSION_TOKEN.finditer(subject)]
        if preferred not in tokens:
            continue
        parents = commit.get("parents") or []
        parent_sha = parents[0]["sha"] if parents else None
        if not parent_sha:
            continue
        manual.append(
            {
                "version": preferred,
                "date": commit["commit"]["author"]["date"][:10],
                "sha": commit["sha"],
                "parent_sha": parent_sha,
                "subject": subject,
            }
        )
    if primary or manual:
        rest = [c for c in candidates if c["version"] != preferred]
        return primary + manual + rest
    return candidates


def latest_release(
    preferred_version: str | None = None,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Latest YASB points version, its date, commit SHA and parent SHA."""
    candidates = fetch_release_candidates(preferred_version)
    for candidate in candidates:
        if candidate["parent_sha"]:
            return (
                candidate["version"],
                candidate["date"],
                candidate["sha"],
                candidate["parent_sha"],
            )
    return None, None, None, None


def current_applied_version(root: Path | None = None) -> str | None:
    """Latest release version applied by a previous sync commit in this repo."""
    repo_root = root or ROOT
    try:
        result = subprocess.run(
            ["git", "log", "-n", "100", "--format=%s"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:  # noqa: BLE001 - git may be unavailable in unit tests
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        match = _APPLIED_SUBJECT.match(line.strip())
        if match:
            return match.group(1)
    return None


def write_json(path: Path, data) -> None:
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def apply_pilots(
    pilots: dict,
    dry_run: bool,
    allowed_identities: set[str] | None = None,
    enrich_identities: set[str] | None = None,
    translations: dict | None = None,
    ship_chassis: dict[str, str] | None = None,
) -> tuple[list[str], set[str]]:
    changes: list[str] = []
    matched: set[str] = set()
    for path in sorted((DATA / "pilots").rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        ship = data.get("name") or data.get("xws") or ""
        faction = data.get("faction") or ""
        dirty = False
        for pilot in data.get("pilots", []):
            match = lookup_pilot(pilots, pilot, ship, faction)
            if not match:
                continue
            identity = entry_identity(match)
            if allowed_identities is not None and identity not in allowed_identities:
                continue
            matched.add(identity)
            if (
                match["points"] is not None
                and pilot.get("cost") != match["points"]
            ):
                changes.append(
                    f"{pilot.get('xws') or pilot.get('name')}: cost "
                    f"{pilot.get('cost')} -> {match['points']}"
                )
                pilot["cost"] = match["points"]
                dirty = True
            if match["loadout"] is not None and pilot.get("loadout") != match["loadout"]:
                changes.append(
                    f"{pilot.get('xws') or pilot.get('name')}: loadout "
                    f"{pilot.get('loadout')} -> {match['loadout']}"
                )
                pilot["loadout"] = match["loadout"]
                dirty = True
            if translations is not None and (
                enrich_identities is None or identity in enrich_identities
            ):
                enriched = enrich_pilot_card(pilot, match, translations, ship_chassis)
                if enriched:
                    changes.append(
                        f"{pilot.get('xws') or pilot.get('name')}: enriched "
                        f"{', '.join(enriched)}"
                    )
                    dirty = True
        if dirty and not dry_run:
            write_json(path, data)
    return changes, matched


def apply_upgrades(
    upgrades: dict,
    dry_run: bool,
    allowed_identities: set[str] | None = None,
    enrich_identities: set[str] | None = None,
    translations: dict | None = None,
) -> tuple[list[str], set[str]]:
    changes: list[str] = []
    matched: set[str] = set()
    for path in sorted((DATA / "upgrades").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict) and isinstance(data.get("upgrades"), list):
            items = data["upgrades"]
        else:
            continue

        dirty = False
        for upgrade in items:
            match = lookup_upgrade(upgrades, upgrade)
            if not match:
                continue
            identity = entry_identity(match)
            if allowed_identities is not None and identity not in allowed_identities:
                continue
            matched.add(identity)
            if translations is not None and (
                enrich_identities is None or identity in enrich_identities
            ):
                enriched = enrich_upgrade_card(upgrade, match, translations)
                if enriched:
                    changes.append(
                        f"{upgrade.get('xws') or upgrade.get('name')}: enriched "
                        f"{', '.join(enriched)}"
                    )
                    dirty = True
            new_cost = match["points"]
            if new_cost is None:
                continue
            cost = upgrade.get("cost")
            if isinstance(cost, dict):
                if cost.get("value") != new_cost:
                    changes.append(
                        f"{upgrade.get('xws') or upgrade.get('name')}: cost "
                        f"{cost.get('value')} -> {new_cost}"
                    )
                    cost["value"] = new_cost
                    dirty = True
            elif isinstance(cost, (int, float)):
                if cost != new_cost:
                    changes.append(
                        f"{upgrade.get('xws') or upgrade.get('name')}: cost "
                        f"{cost} -> {new_cost}"
                    )
                    upgrade["cost"] = new_cost
                    dirty = True
            elif cost is None:
                changes.append(
                    f"{upgrade.get('xws') or upgrade.get('name')}: cost "
                    f"missing -> {new_cost}"
                )
                upgrade["cost"] = {"value": new_cost}
                dirty = True
        if dirty and not dry_run:
            write_json(path, data)
    return changes, matched


def _format_entry(entry: dict) -> str:
    suffix = f" ({entry['suffix']})" if entry.get("suffix") else ""
    return (
        f"{entry['kind']}: {entry['name']}{suffix} "
        f"[{entry.get('ship') or 'no ship'} / {entry.get('faction') or 'no faction'}] "
        f"{entry['points']}/{entry.get('loadout')}"
    )


def _manifest(data_dir: Path | None = None) -> dict:
    base = data_dir or DATA
    manifest_path = base / "manifest.json"
    if not manifest_path.exists():
        return {}
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _manifest_path(relative_path: str, data_dir: Path | None = None) -> Path:
    base = data_dir or DATA
    return base.parent / relative_path


def _pilot_files_from_manifest(data_dir: Path | None = None):
    manifest = _manifest(data_dir)
    for group in manifest.get("pilots", []):
        faction_key = group.get("faction", "")
        for relative_path in group.get("ships", []):
            yield faction_key, relative_path


def _upgrade_files_from_manifest(data_dir: Path | None = None) -> list[str]:
    return list(_manifest(data_dir).get("upgrades", []))


def _ship_tokens_match(left: str, right: str) -> bool:
    left_tokens = set(re.findall(r"[a-z0-9]+", (left or "").lower()))
    right_tokens = set(re.findall(r"[a-z0-9]+", (right or "").lower()))
    return bool(left_tokens) and bool(right_tokens) and (
        left_tokens <= right_tokens or right_tokens <= left_tokens
    )


def _resolve_pilot_target(
    entry: dict, data_dir: Path | None = None
) -> tuple[Path | None, dict | None, str | None]:
    faction_raw = entry.get("faction") or ""
    ship_raw = entry.get("ship") or ""
    if not faction_raw:
        return None, None, "missing faction"
    if not ship_raw:
        return None, None, "missing ship/chassis"
    faction_key = normalize(faction_raw)
    ship_key = normalize(ship_raw)

    exact: list[tuple[Path, dict]] = []
    loose: list[tuple[Path, dict]] = []
    for manifest_faction, relative_path in _pilot_files_from_manifest(data_dir):
        if normalize(manifest_faction) != faction_key:
            continue
        path = _manifest_path(relative_path, data_dir)
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        candidates = (
            normalize(data.get("name")),
            normalize(data.get("xws")),
        )
        if ship_key in candidates:
            exact.append((path, data))
        elif _ship_tokens_match(ship_raw, data.get("name") or data.get("xws") or ""):
            loose.append((path, data))
    if len(exact) == 1:
        return exact[0][0], exact[0][1], None
    if len(exact) > 1:
        return None, None, f"ambiguous ship {ship_raw!r} for faction {faction_raw!r}"
    if len(loose) == 1:
        return loose[0][0], loose[0][1], None
    if len(loose) > 1:
        return None, None, f"ambiguous ship {ship_raw!r} for faction {faction_raw!r}"
    return (
        None,
        None,
        f"ship {ship_raw!r} not found for faction {faction_raw!r} in data/manifest.json",
    )


def _resolve_upgrade_target(
    entry: dict, data_dir: Path | None = None
) -> tuple[Path | None, list | None, str | None, str | None]:
    raw_slot = entry.get("slot") or ""
    mapped_slot = map_upgrade_slot(raw_slot)
    if not mapped_slot:
        return None, None, None, f"unsupported upgrade slot {raw_slot!r}"
    relative_path = f"data/upgrades/{mapped_slot.lower().replace(' ', '-')}.json"
    if relative_path not in _upgrade_files_from_manifest(data_dir):
        return (
            None,
            None,
            mapped_slot,
            f"upgrade file {relative_path} not found in data/manifest.json for slot {mapped_slot!r}",
        )
    path = _manifest_path(relative_path, data_dir)
    if not path.exists():
        return None, None, mapped_slot, f"upgrade file {relative_path} is missing"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        return None, None, mapped_slot, f"upgrade file {relative_path} is not a JSON list"
    return path, data, mapped_slot, None


def collect_existing_pilot_state(
    data_dir: Path | None = None,
) -> tuple[set[str], dict[int, str]]:
    xws_ids: set[str] = set()
    numeric_ids: dict[int, str] = {}
    for _faction, relative_path in _pilot_files_from_manifest(data_dir):
        path = _manifest_path(relative_path, data_dir)
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for pilot in data.get("pilots", []):
            xws = pilot.get("xws")
            if xws:
                xws_ids.add(xws)
            pilot_id = pilot.get("id")
            if type(pilot_id) is int:
                numeric_ids.setdefault(pilot_id, xws or pilot.get("name") or "?")
    return xws_ids, numeric_ids


def collect_existing_upgrade_state(data_dir: Path | None = None) -> set[str]:
    xws_ids: set[str] = set()
    for relative_path in _upgrade_files_from_manifest(data_dir):
        path = _manifest_path(relative_path, data_dir)
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            continue
        for upgrade in data:
            xws = upgrade.get("xws")
            if xws:
                xws_ids.add(xws)
    return xws_ids


def add_new_pilot(
    entry: dict,
    existing_xws: set[str],
    existing_ids: dict[int, str],
    dry_run: bool,
    data_dir: Path | None = None,
    translations: dict | None = None,
    ship_chassis: dict[str, str] | None = None,
) -> tuple[str | None, str | None, dict | None]:
    path, ship_data, error = _resolve_pilot_target(entry, data_dir)
    if error:
        return None, error, None
    card, error = build_pilot_card(
        entry, ship_data, translations=translations, ship_chassis=ship_chassis
    )
    if error:
        return None, error, None
    assert path is not None and ship_data is not None and card is not None
    if card["xws"] in existing_xws:
        return (
            None,
            f"xws {card['xws']!r} already exists in data/pilots; possible rename/mismatch",
            None,
        )
    if card["id"] in existing_ids:
        return (
            None,
            f"pilot id {card['id']} already used by {existing_ids[card['id']]!r}",
            None,
        )
    if not dry_run:
        ship_data.setdefault("pilots", []).append(card)
        write_json(path, ship_data)
    existing_xws.add(card["xws"])
    existing_ids[card["id"]] = card["xws"]
    description = (
        f"{card['xws']}: added pilot ({card['name']}) "
        f"cost {card['cost']} loadout {card['loadout']}"
    )
    return description, None, card


def add_new_upgrade(
    entry: dict,
    existing_xws: set[str],
    dry_run: bool,
    data_dir: Path | None = None,
    translations: dict | None = None,
) -> tuple[str | None, str | None, dict | None]:
    path, upgrades, _slot, error = _resolve_upgrade_target(entry, data_dir)
    if error:
        return None, error, None
    assert path is not None and upgrades is not None
    card, error = build_upgrade_card(entry, upgrades, translations=translations)
    if error:
        return None, error, None
    assert card is not None
    if card["xws"] in existing_xws:
        return (
            None,
            f"xws {card['xws']!r} already exists in data/upgrades; possible rename/mismatch",
            None,
        )
    if not dry_run:
        upgrades.append(card)
        write_json(path, upgrades)
    existing_xws.add(card["xws"])
    cost = card.get("cost", {}).get("value")
    description = (
        f"{card['xws']}: added upgrade ({card['name']}) "
        f"slot {card['sides'][0]['type']} cost {cost}"
    )
    return description, None, card


def release_sanity_errors(
    entries: list[dict], removals: list[dict], max_changes: int
) -> list[str]:
    errors: list[str] = []
    if removals:
        errors.append(
            f"release removes {len(removals)} YASB card(s); removals/renames "
            "must be reviewed manually"
        )
        for entry in removals[:20]:
            errors.append(f"  - removed {_format_entry(entry)}")
    if len(entries) > max_changes:
        errors.append(
            f"release diff has {len(entries)} entries; exceeds --max-changes "
            f"{max_changes} (refusing a non-release/whole-dataset rewrite)"
        )
    seen: set[str] = set()
    for entry in entries:
        identity = entry_identity(entry)
        if identity in seen:
            errors.append(f"duplicate release entry: {_format_entry(entry)}")
        seen.add(identity)
        points = entry.get("points")
        loadout = entry.get("loadout")
        if points is not None and (type(points) is not int or points < 0):
            errors.append(f"invalid parsed points in {_format_entry(entry)}")
        if loadout is not None and (type(loadout) is not int or loadout < 0):
            errors.append(f"invalid parsed loadout in {_format_entry(entry)}")
        if entry.get("change_type") == "updated" and type(points) is not int:
            errors.append(f"updated entry has no parsed points: {_format_entry(entry)}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", help="YASB points version override, e.g. 2.2")
    parser.add_argument("--date", help="release date override (YYYY-MM-DD)")
    parser.add_argument("--sha", help="YASB release commit SHA (history backfill)")
    parser.add_argument("--parent-sha", help="parent SHA for --sha")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--meta", type=Path, help="write JSON metadata for the workflow")
    parser.add_argument(
        "--max-changes",
        type=int,
        default=DEFAULT_MAX_CHANGES,
        help=(
            "maximum points/loadout changes plus new cards allowed in one "
            f"release (default {DEFAULT_MAX_CHANGES})"
        ),
    )
    parser.add_argument(
        "--allow-unmatched",
        action="store_true",
        help="warn instead of failing when a changed release entry has no data card",
    )
    args = parser.parse_args()

    if args.max_changes <= 0:
        print("error: --max-changes must be positive", file=sys.stderr)
        return 1
    if args.version:
        args.version = args.version.strip().lstrip("vV")

    backfill = bool(args.sha)
    if backfill:
        if not args.parent_sha:
            print("error: --sha requires --parent-sha", file=sys.stderr)
            return 1
        sha, parent_sha = args.sha, args.parent_sha
    else:
        candidates = fetch_release_candidates(args.version)
        if not candidates:
            print(
                "error: cannot resolve the YASB points release commit/parent",
                file=sys.stderr,
            )
            return 1

    if backfill and (not args.version or not args.date):
        print(
            "error: historical backfill requires --version and --date",
            file=sys.stderr,
        )
        return 1

    applied_version = None if backfill else current_applied_version()
    release_entries: list[dict] = []
    removals: list[dict] = []
    snapshot_text: str | None = None
    if not backfill:
        selected = None
        for candidate in candidates:
            if (
                applied_version
                and not is_newer_version(candidate["version"], applied_version)
            ):
                continue
            candidate_old = fetch(YASB_RAW.format(sha=candidate["parent_sha"]))
            candidate_new = fetch(YASB_RAW.format(sha=candidate["sha"]))
            candidate_entries = release_diff(candidate_old, candidate_new)
            candidate_removals = release_removals(candidate_old, candidate_new)
            sanity_errors = release_sanity_errors(
                candidate_entries, candidate_removals, args.max_changes
            )
            if sanity_errors:
                print(
                    "error: refined YASB release sanity checks failed:",
                    file=sys.stderr,
                )
                for error in sanity_errors:
                    print(f"  - {error}", file=sys.stderr)
                return 1
            if candidate_entries or candidate_removals:
                selected = candidate
                release_entries = candidate_entries
                removals = candidate_removals
                snapshot_text = candidate_new
                break
            # A release-shaped subject with no points/loadout diff (e.g. a
            # card-text follow-up) is not a release; keep looking older.

        if selected is None:
            fallback = candidates[0]
            version = args.version or fallback["version"]
            date = args.date or fallback["date"]
            meta = {
                "changed": False,
                "version": version,
                "date": date,
                "release_sha": fallback["sha"],
                "parent_sha": fallback["parent_sha"],
                "current_version": applied_version,
                "release_entries": 0,
                "unmatched_entries": 0,
                "pilot_changes": 0,
                "upgrade_changes": 0,
                "added_pilots": [],
                "added_upgrades": [],
                "blocked_entries": [],
                "removed_entries": [],
                "changes": [],
                "message": "",
                "dry_run": args.dry_run,
                "max_changes": args.max_changes,
                "skipped_reason": (
                    f"release version {version} is not newer than already applied "
                    f"version {applied_version}"
                    if applied_version
                    and not is_newer_version(version, applied_version)
                    else "no newer YASB release with points/loadout changes"
                ),
            }
            print(json.dumps(meta, indent=2))
            if args.meta:
                args.meta.write_text(
                    json.dumps(meta, indent=2) + "\n", encoding="utf-8"
                )
            return 0

        sha = selected["sha"]
        parent_sha = selected["parent_sha"]
        args.version = args.version or selected["version"]
        args.date = args.date or selected["date"]
    else:
        old_text = fetch(YASB_RAW.format(sha=parent_sha))
        new_text = fetch(YASB_RAW.format(sha=sha))
        release_entries = release_diff(old_text, new_text)
        removals = release_removals(old_text, new_text)
        snapshot_text = new_text
        sanity_errors = release_sanity_errors(
            release_entries, removals, args.max_changes
        )
        if sanity_errors:
            print("error: refined YASB release sanity checks failed:", file=sys.stderr)
            for error in sanity_errors:
                print(f"  - {error}", file=sys.stderr)
            return 1

    if not sha or not parent_sha:
        print(
            "error: cannot resolve the YASB points release commit/parent",
            file=sys.stderr,
        )
        return 1

    cards_en_text = fetch(CARDS_EN_RAW.format(sha=sha))
    translations = parse_cards_en(cards_en_text)
    ship_chassis = parse_ship_chassis(snapshot_text or "")
    snapshot_entries = (
        parse_yasb(snapshot_text) if snapshot_text is not None else release_entries
    )
    release_identities = {entry_identity(entry) for entry in release_entries}
    added_identities = {
        entry_identity(entry)
        for entry in release_entries
        if entry.get("change_type") == "added"
    }
    pilot_changes, matched_pilots = apply_pilots(
        build_pilot_index(snapshot_entries),
        args.dry_run,
        allowed_identities=release_identities,
        enrich_identities=added_identities,
        translations=translations,
        ship_chassis=ship_chassis,
    )
    upgrade_changes, matched_upgrades = apply_upgrades(
        build_upgrade_index(snapshot_entries),
        args.dry_run,
        allowed_identities=release_identities,
        enrich_identities=added_identities,
        translations=translations,
    )
    changes = pilot_changes + upgrade_changes
    matched = matched_pilots | matched_upgrades

    unmatched_old = [
        entry
        for entry in release_entries
        if entry_identity(entry) not in matched
        and entry.get("change_type") != "added"
    ]
    unmatched_added = [
        entry
        for entry in release_entries
        if entry_identity(entry) not in matched
        and entry.get("change_type") == "added"
    ]

    if unmatched_old:
        print(
            f"warning: {len(unmatched_old)} YASB release entr"
            f"{'y' if len(unmatched_old) == 1 else 'ies'} did not match any data card:",
            file=sys.stderr,
        )
        for entry in unmatched_old:
            print(f"  - {_format_entry(entry)}", file=sys.stderr)
        if not args.allow_unmatched:
            print(
                "error: refusing a silent skip; fix the matcher or rerun with "
                "--allow-unmatched after reviewing the list",
                file=sys.stderr,
            )
            return 1

    existing_pilot_xws, existing_pilot_ids = collect_existing_pilot_state()
    existing_upgrade_xws = collect_existing_upgrade_state()
    added_pilots: list[dict] = []
    added_upgrades: list[dict] = []
    blocked: list[dict] = []

    for entry in unmatched_added:
        if entry["kind"] == "pilot":
            description, error, card = add_new_pilot(
                entry,
                existing_pilot_xws,
                existing_pilot_ids,
                args.dry_run,
                translations=translations,
                ship_chassis=ship_chassis,
            )
            if error or card is None:
                blocked.append({"entry": entry, "reason": error or "unknown error"})
                continue
            changes.append(description)
            added_pilots.append(
                {
                    "xws": card["xws"],
                    "name": card["name"],
                    "id": card["id"],
                    "cost": card["cost"],
                    "loadout": card["loadout"],
                }
            )
        else:
            description, error, card = add_new_upgrade(
                entry,
                existing_upgrade_xws,
                args.dry_run,
                translations=translations,
            )
            if error or card is None:
                blocked.append({"entry": entry, "reason": error or "unknown error"})
                continue
            changes.append(description)
            added_upgrades.append(
                {
                    "xws": card["xws"],
                    "name": card["name"],
                    "type": card["sides"][0]["type"],
                    "cost": card.get("cost", {}).get("value"),
                }
            )

    if blocked:
        print(
            f"error: {len(blocked)} new YASB card(s) could not be added automatically:",
            file=sys.stderr,
        )
        for item in blocked:
            print(
                f"  - blocked {_format_entry(item['entry'])}: {item['reason']}",
                file=sys.stderr,
            )

    if changes and (not args.version or not args.date):
        print(
            "error: points changed but no YASB release version/date was found; "
            "pass --version and --date explicitly",
            file=sys.stderr,
        )
        return 1

    message = (
        f"data: apply YASB 50P {args.version} points ({args.date})" if changes else ""
    )
    meta = {
        "changed": bool(changes) and not blocked,
        "version": args.version,
        "date": args.date,
        "release_sha": sha,
        "parent_sha": parent_sha,
        "current_version": applied_version,
        "release_entries": len(release_entries),
        "unmatched_entries": len(unmatched_old) + len(blocked),
        "pilot_changes": len(pilot_changes),
        "upgrade_changes": len(upgrade_changes),
        "added_pilots": added_pilots,
        "added_upgrades": added_upgrades,
        "blocked_entries": [
            {
                "kind": item["entry"]["kind"],
                "name": item["entry"]["name"],
                "reason": item["reason"],
            }
            for item in blocked
        ],
        "removed_entries": [
            {
                "kind": entry["kind"],
                "name": entry["name"],
                "ship": entry.get("ship") or "",
                "slot": entry.get("slot") or "",
            }
            for entry in removals
        ],
        "changes": changes[:50],
        "message": message,
        "dry_run": args.dry_run,
        "max_changes": args.max_changes,
    }

    print(json.dumps(meta, indent=2))
    if args.meta:
        args.meta.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    if blocked:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
