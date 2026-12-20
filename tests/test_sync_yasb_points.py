import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sync_yasb_points as sync  # noqa: E402
import yasb_cards as yasb  # noqa: E402


def pilot_block(
    name,
    *,
    pilot_id,
    ship="T-65 X-wing",
    faction="Rebel Alliance",
    skill=4,
    points=12,
    loadout=10,
    unique=True,
    slots=("Talent", "Torpedo", "Astromech", "Modification", "Configuration"),
    keywords=None,
):
    lines = [
        "{",
        f'    name: "{name}"',
        f"    id: {pilot_id}",
    ]
    if unique:
        lines.append("    unique: true")
    lines.extend(
        [
            f'    faction: "{faction}"',
            f'    ship: "{ship}"',
            f"    skill: {skill}",
            f"    points: {points}",
            f"    loadout: {loadout}",
        ]
    )
    if keywords:
        joined = ", ".join(f'"{keyword}"' for keyword in keywords)
        lines.append(f"    keyword: [{joined}]")
    lines.append("    slots: [")
    lines.extend(f'        "{slot}"' for slot in slots)
    lines.append("    ]")
    lines.append("}")
    return "\n".join(lines)


def upgrade_block(
    name,
    *,
    upgrade_id,
    slot="Talent",
    points=4,
    unique=True,
    charge=None,
    recurring=False,
    also_occupies=None,
    ship=None,
    faction=None,
):
    lines = [
        "{",
        f'    name: "{name}"',
        f"    id: {upgrade_id}",
        f'    slot: "{slot}"',
    ]
    if unique:
        lines.append("    unique: true")
    if faction:
        lines.append(f'    faction: "{faction}"')
    if ship:
        lines.append(f'    ship: "{ship}"')
    if points is not None:
        lines.append(f"    points: {points}")
    if charge is not None:
        lines.append(f"    charge: {charge}")
    if recurring:
        lines.append("    recurring: 1")
    if also_occupies:
        joined = ", ".join(f'"{slot_name}"' for slot_name in also_occupies)
        lines.append(f"    also_occupies_upgrades: [{joined}]")
    lines.append("}")
    return "\n".join(lines)


class ReleaseSubjectTest(unittest.TestCase):
    def test_parse_release_version_table(self):
        accepted = {
            "2.1.1": "2.1.1",
            "2.1 update": "2.1",
            "v2.2": "2.2",
            "XWA points release 2.2": "2.2",
            "Update points to v2.3.0": "2.3.0",
            "data: apply YASB 50P 2.1.1 points (2026-10-11)": "2.1.1",
        }
        rejected = [
            "",
            "extra slot",
            "missing restriction",
            "Update cards-pt.coffee",
            "wrong version number on xws import",
            "Fix typo in 2.1",
            'Revert "2.1 update"',
            "Merge pull request #1602 from Thunderpombo/master",
        ]
        for subject, expected in accepted.items():
            with self.subTest(subject=subject):
                self.assertEqual(sync.parse_release_version(subject), expected)
        for subject in rejected:
            with self.subTest(subject=subject):
                self.assertIsNone(sync.parse_release_version(subject))

    def test_latest_release_detects_worded_subject_with_override_fallback(self):
        commits = [
            {
                "sha": "newsha",
                "commit": {
                    "author": {"date": "2026-12-20T04:30:00Z"},
                    "message": "2.2 update\n\nsome body",
                },
                "parents": [{"sha": "oldsha"}],
            },
            {
                "sha": "oldrelease",
                "commit": {
                    "author": {"date": "2026-10-11T04:30:00Z"},
                    "message": "2.1.1",
                },
                "parents": [{"sha": "older"}],
            },
        ]
        with mock.patch.object(sync, "fetch", return_value=json.dumps(commits)):
            version, date, sha, parent = sync.latest_release()
        self.assertEqual((version, date, sha, parent), ("2.2", "2026-12-20", "newsha", "oldsha"))

        # Manual workflow_dispatch override can select a subject that lacks
        # release wording as long as it names the requested dotted version.
        manual_commits = [
            {
                "sha": "manualsha",
                "commit": {
                    "author": {"date": "2026-12-21T04:30:00Z"},
                    "message": "bring in 2.3 data",
                },
                "parents": [{"sha": "prevsha"}],
            }
        ]
        with mock.patch.object(sync, "fetch", return_value=json.dumps(manual_commits)):
            version, date, sha, parent = sync.latest_release("v2.3")
        self.assertEqual((version, date, sha, parent), ("2.3", "2026-12-21", "manualsha", "prevsha"))


class ReleaseDiffTest(unittest.TestCase):
    def test_release_diff_marks_additions_and_removals(self):
        old = "\n".join(
            [
                pilot_block("Old Pilot", pilot_id=1, points=10),
                upgrade_block("Old Talent", upgrade_id=2, points=3),
                upgrade_block("Removed Talent", upgrade_id=3, points=5),
            ]
        )
        new = "\n".join(
            [
                pilot_block("Old Pilot", pilot_id=1, points=11),
                upgrade_block("Old Talent", upgrade_id=2, points=4),
                pilot_block("Brand New Pilot", pilot_id=4, points=12),
                upgrade_block("Brand New Talent", upgrade_id=5, points=6),
            ]
        )
        changes = yasb.release_diff(old, new)
        by_name = {entry["name"]: entry for entry in changes}
        self.assertEqual(by_name["Old Pilot"]["change_type"], "updated")
        self.assertEqual(by_name["Old Pilot"]["previous_points"], 10)
        self.assertEqual(by_name["Old Talent"]["change_type"], "updated")
        self.assertEqual(by_name["Brand New Pilot"]["change_type"], "added")
        self.assertEqual(by_name["Brand New Talent"]["change_type"], "added")
        removals = yasb.release_removals(old, new)
        self.assertEqual([entry["name"] for entry in removals], ["Removed Talent"])


class BuildNewCardsTest(unittest.TestCase):
    def test_build_new_pilot_card(self):
        text = pilot_block(
            "Test New Pilot",
            pilot_id=9001,
            slots=("Talent", "Force", "HardpointShip", "Astromech"),
            keywords=["X-wing", "Jedi", "Light Side"],
        ).replace(
            "    loadout: 10",
            "    loadout: 10\n    force: 2",
        )
        entry = yasb.parse_yasb(text)[0]
        ship_data = {
            "name": "T-65 X-wing",
            "xws": "t65xwing",
            "faction": "rebelalliance",
            "size": "Small",
            "pilots": [{"standard": True, "extended": True, "epic": True}],
        }
        card, error = yasb.build_pilot_card(entry, ship_data)
        self.assertIsNone(error)
        self.assertIsNotNone(card)
        self.assertEqual(card["xws"], "testnewpilot")
        self.assertEqual(card["name"], "Test New Pilot")
        self.assertEqual(card["id"], 9001)
        self.assertEqual(card["initiative"], 4)
        self.assertEqual(card["limited"], 1)
        self.assertEqual(card["cost"], 12)
        self.assertEqual(card["loadout"], 10)
        self.assertEqual(card["slots"], ["Talent", "Force Power", "Astromech"])
        self.assertEqual(card["keywords"], ["X-wing", "Jedi", "Light Side"])
        self.assertEqual(card["force"], {"value": 2, "recovers": 1, "side": ["light"]})
        self.assertTrue(card["standard"])
        self.assertTrue(card["extended"])
        self.assertTrue(card["epic"])

    def test_build_new_upgrade_card(self):
        text = upgrade_block(
            "Test New Upgrade",
            upgrade_id=9002,
            slot="Force",
            points=7,
            charge=2,
            recurring=True,
            also_occupies=["Talent"],
        )
        entry = yasb.parse_yasb(text)[0]
        sibling = [{"standard": True, "extended": True, "epic": True}]
        card, error = yasb.build_upgrade_card(entry, sibling)
        self.assertIsNone(error)
        self.assertIsNotNone(card)
        self.assertEqual(card["xws"], "testnewupgrade")
        self.assertEqual(card["name"], "Test New Upgrade")
        self.assertEqual(card["limited"], 1)
        self.assertEqual(card["cost"], {"value": 7})
        self.assertEqual(card["sides"][0]["type"], "Force Power")
        self.assertEqual(card["sides"][0]["slots"], ["Force Power", "Talent"])
        self.assertEqual(card["sides"][0]["charges"], {"value": 2, "recovers": 1})

    def test_standard_loadout_pilot_is_blocked_with_reason(self):
        text = """
        {
            name: "Standard Loadout Pilot"
            id: 9003
            unique: true
            faction: "Rebel Alliance"
            ship: "T-65 X-wing"
            skill: 3
            points: 10
            chassis: "Hope"
            upgrades: [
                "Attack Speed (BoY)"
            ]
        }
        """
        entry = yasb.parse_yasb(text)[0]
        card, error = yasb.build_pilot_card(
            entry,
            {
                "name": "T-65 X-wing",
                "size": "Small",
                "pilots": [{"standard": True, "extended": True, "epic": True}],
            },
        )
        self.assertIsNone(card)
        self.assertIn("standard-loadout pilot", error)
        self.assertIn("no slots", error)


class EndToEndSyncTest(unittest.TestCase):
    def _write_fixture_tree(self, base: Path):
        data_dir = base / "data"
        (data_dir / "pilots" / "rebel-alliance").mkdir(parents=True)
        (data_dir / "upgrades").mkdir(parents=True)
        manifest = {
            "version": "4.0",
            "pilots": [
                {
                    "faction": "rebelalliance",
                    "ships": ["data/pilots/rebel-alliance/t-65-x-wing.json"],
                }
            ],
            "upgrades": ["data/upgrades/talent.json"],
        }
        (data_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        ship = {
            "name": "T-65 X-wing",
            "xws": "t65xwing",
            "size": "Small",
            "faction": "rebelalliance",
            "pilots": [
                {
                    "id": 1,
                    "name": "Old Pilot",
                    "initiative": 4,
                    "limited": 1,
                    "cost": 10,
                    "loadout": 10,
                    "xws": "oldpilot",
                    "slots": ["Talent"],
                    "standard": True,
                    "extended": True,
                    "epic": True,
                    "restricted": 0,
                }
            ],
        }
        (data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json").write_text(
            json.dumps(ship, indent=2) + "\n"
        )
        upgrades = [
            {
                "name": "Old Talent",
                "limited": 0,
                "xws": "oldtalent",
                "sides": [
                    {
                        "title": "Old Talent",
                        "type": "Talent",
                        "slots": ["Talent"],
                    }
                ],
                "cost": {"value": 3},
                "standard": True,
                "extended": True,
                "epic": True,
                "restricted": 0,
            }
        ]
        (data_dir / "upgrades" / "talent.json").write_text(
            json.dumps(upgrades, indent=2) + "\n"
        )
        return data_dir

    def _run_sync(
        self,
        base: Path,
        old_text: str,
        new_text: str,
        extra_args=(),
        cards_en: str = "",
    ):
        commits = [
            {
                "sha": "newsha",
                "commit": {
                    "author": {"date": "2026-12-20T04:30:00Z"},
                    "message": "2.2 update",
                },
                "parents": [{"sha": "oldsha"}],
            },
            {
                "sha": "previous-release",
                "commit": {
                    "author": {"date": "2026-10-11T04:30:00Z"},
                    "message": "2.1.1",
                },
                "parents": [{"sha": "older"}],
            },
        ]

        def fake_fetch(url: str) -> str:
            if "api.github.com" in url:
                return json.dumps(commits)
            if "cards-en.coffee" in url:
                if "/newsha/" not in url:
                    raise AssertionError(f"cards-en fetched at wrong SHA: {url}")
                return cards_en
            if "/oldsha/" in url:
                return old_text
            if "/newsha/" in url:
                return new_text
            raise AssertionError(f"unexpected URL {url}")

        meta_path = base / "meta.json"
        argv = [
            "sync_yasb_points.py",
            "--meta",
            str(meta_path),
            *extra_args,
        ]
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(sync, "ROOT", base),
            mock.patch.object(sync, "DATA", base / "data"),
            mock.patch.object(sync, "fetch", fake_fetch),
            mock.patch.object(sync, "current_applied_version", return_value=None),
            mock.patch.object(sys, "argv", argv),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            rc = sync.main()
        return rc, meta_path, stdout.getvalue(), stderr.getvalue()

    def test_simulated_tomorrow_release_adds_new_pilot_and_upgrade_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = self._write_fixture_tree(base)
            old_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=10),
                    upgrade_block("Old Talent", upgrade_id=2, points=3, unique=False),
                ]
            )
            new_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=11),
                    upgrade_block("Old Talent", upgrade_id=2, points=4, unique=False),
                    pilot_block(
                        "Tomorrow Pilot",
                        pilot_id=9001,
                        points=12,
                        loadout=10,
                        keywords=["X-wing"],
                    ),
                    upgrade_block(
                        "Tomorrow Talent",
                        upgrade_id=9002,
                        points=6,
                        charge=1,
                        recurring=True,
                    ),
                ]
            )

            rc, meta_path, stdout, stderr = self._run_sync(base, old_text, new_text)
            self.assertEqual(rc, 0, stderr)
            meta = json.loads(meta_path.read_text())
            self.assertTrue(meta["changed"])
            self.assertEqual(meta["version"], "2.2")
            self.assertEqual(meta["date"], "2026-12-20")
            self.assertEqual(meta["message"], "data: apply YASB 50P 2.2 points (2026-12-20)")
            self.assertEqual(meta["added_pilots"][0]["xws"], "tomorrowpilot")
            self.assertEqual(meta["added_upgrades"][0]["xws"], "tomorrowtalent")

            ship = json.loads(
                (data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json").read_text()
            )
            self.assertEqual(len(ship["pilots"]), 2)
            old_pilot = ship["pilots"][0]
            new_pilot = ship["pilots"][1]
            self.assertEqual(old_pilot["cost"], 11)
            self.assertEqual(new_pilot["xws"], "tomorrowpilot")
            self.assertEqual(new_pilot["id"], 9001)
            self.assertEqual(new_pilot["cost"], 12)
            self.assertEqual(new_pilot["loadout"], 10)
            self.assertEqual(
                new_pilot["slots"],
                ["Talent", "Torpedo", "Astromech", "Modification", "Configuration"],
            )
            self.assertEqual(new_pilot["keywords"], ["X-wing"])

            upgrades = json.loads((data_dir / "upgrades" / "talent.json").read_text())
            self.assertEqual(len(upgrades), 2)
            self.assertEqual(upgrades[0]["cost"], {"value": 4})
            new_upgrade = upgrades[1]
            self.assertEqual(new_upgrade["xws"], "tomorrowtalent")
            self.assertEqual(new_upgrade["cost"], {"value": 6})
            self.assertEqual(new_upgrade["limited"], 1)
            self.assertEqual(
                new_upgrade["sides"][0]["charges"],
                {"value": 1, "recovers": 1},
            )
            self.assertEqual(
                new_upgrade["sides"][0]["slots"],
                ["Talent"],
            )

            # A second run over the same release must be a no-op.
            rc2, meta_path2, _stdout2, stderr2 = self._run_sync(
                base, old_text, new_text
            )
            self.assertEqual(rc2, 0, stderr2)
            meta2 = json.loads(meta_path2.read_text())
            self.assertFalse(meta2["changed"])
            self.assertEqual(meta2["added_pilots"], [])
            self.assertEqual(meta2["added_upgrades"], [])
            self.assertEqual(
                len(
                    json.loads(
                        (
                            data_dir
                            / "pilots"
                            / "rebel-alliance"
                            / "t-65-x-wing.json"
                        ).read_text()
                    )["pilots"]
                ),
                2,
            )
            self.assertEqual(
                len(
                    json.loads(
                        (data_dir / "upgrades" / "talent.json").read_text()
                    )
                ),
                2,
            )


    def test_release_shaped_text_only_commit_is_skipped_for_real_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = self._write_fixture_tree(base)
            old_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=10),
                    upgrade_block("Old Talent", upgrade_id=2, points=3, unique=False),
                ]
            )
            new_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=11),
                    upgrade_block("Old Talent", upgrade_id=2, points=4, unique=False),
                    pilot_block("Tomorrow Pilot", pilot_id=9001, points=12),
                ]
            )
            text_only_text = new_text  # parent already had the release content
            commits = [
                {
                    "sha": "textsha",
                    "commit": {
                        "author": {"date": "2026-12-21T04:30:00Z"},
                        "message": "2.2 update card text",
                    },
                    "parents": [{"sha": "newsha"}],
                },
                {
                    "sha": "newsha",
                    "commit": {
                        "author": {"date": "2026-12-20T04:30:00Z"},
                        "message": "2.2 update",
                    },
                    "parents": [{"sha": "oldsha"}],
                },
            ]

            def fake_fetch(url: str) -> str:
                if "api.github.com" in url:
                    return json.dumps(commits)
                if "cards-en.coffee" in url:
                    return ""
                if "/oldsha/" in url:
                    return old_text
                if "/newsha/" in url:
                    return new_text
                if "/textsha/" in url:
                    return text_only_text
                raise AssertionError(f"unexpected URL {url}")

            meta_path = base / "meta.json"
            argv = ["sync_yasb_points.py", "--meta", str(meta_path)]
            with (
                mock.patch.object(sync, "ROOT", base),
                mock.patch.object(sync, "DATA", base / "data"),
                mock.patch.object(sync, "fetch", fake_fetch),
                mock.patch.object(sync, "current_applied_version", return_value=None),
                mock.patch.object(sys, "argv", argv),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                rc = sync.main()
            self.assertEqual(rc, 0)
            meta = json.loads(meta_path.read_text())
            self.assertTrue(meta["changed"])
            self.assertEqual(meta["release_sha"], "newsha")
            self.assertEqual(meta["date"], "2026-12-20")
            ship = json.loads(
                (data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json").read_text()
            )
            self.assertEqual([p["xws"] for p in ship["pilots"]], ["oldpilot", "tomorrowpilot"])

    def test_already_applied_version_is_a_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = self._write_fixture_tree(base)
            old_text = pilot_block("Old Pilot", pilot_id=1, points=10)
            new_text = pilot_block("Old Pilot", pilot_id=1, points=11)
            before = (data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json").read_text()
            commits = [
                {
                    "sha": "newsha",
                    "commit": {
                        "author": {"date": "2026-12-20T04:30:00Z"},
                        "message": "2.2 update",
                    },
                    "parents": [{"sha": "oldsha"}],
                }
            ]

            def fake_fetch(url: str) -> str:
                if "api.github.com" in url:
                    return json.dumps(commits)
                if "cards-en.coffee" in url:
                    return ""
                if "/oldsha/" in url:
                    return old_text
                if "/newsha/" in url:
                    return new_text
                raise AssertionError(f"unexpected URL {url}")

            meta_path = base / "meta.json"
            argv = ["sync_yasb_points.py", "--meta", str(meta_path)]
            with (
                mock.patch.object(sync, "ROOT", base),
                mock.patch.object(sync, "DATA", base / "data"),
                mock.patch.object(sync, "fetch", fake_fetch),
                mock.patch.object(sync, "current_applied_version", return_value="2.2"),
                mock.patch.object(sys, "argv", argv),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                rc = sync.main()
            self.assertEqual(rc, 0)
            meta = json.loads(meta_path.read_text())
            self.assertFalse(meta["changed"])
            self.assertIn("not newer", meta["skipped_reason"])
            self.assertEqual(
                (data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json").read_text(),
                before,
            )

    def test_blocked_new_card_is_reported_not_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = self._write_fixture_tree(base)
            old_text = pilot_block("Old Pilot", pilot_id=1, points=10)
            new_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=10),
                    pilot_block(
                        "Pilot Of Unknown Ship",
                        pilot_id=9004,
                        ship="Impossible Chassis",
                        points=10,
                    ),
                ]
            )
            before = (
                data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json"
            ).read_text()
            rc, meta_path, _stdout, stderr = self._run_sync(
                base, old_text, new_text
            )
            self.assertEqual(rc, 1)
            self.assertIn("could not be added automatically", stderr)
            self.assertIn("Impossible Chassis", stderr)
            meta = json.loads(meta_path.read_text())
            self.assertEqual(len(meta["blocked_entries"]), 1)
            self.assertIn("not found for faction", meta["blocked_entries"][0]["reason"])
            self.assertEqual(
                (
                    data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json"
                ).read_text(),
                before,
            )

    def test_dropped_faction_entry_updates_existing_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = self._write_fixture_tree(base)
            old_text = upgrade_block(
                "Old Talent",
                upgrade_id=2,
                points=3,
                unique=False,
                faction="Scum and Villainy",
                ship="Firespray-class Patrol Craft",
            )
            new_text = upgrade_block(
                "Old Talent",
                upgrade_id=2,
                points=0,
                unique=False,
                ship="Firespray-class Patrol Craft",
            )
            rc, meta_path, _stdout, stderr = self._run_sync(
                base, old_text, new_text
            )
            self.assertEqual(rc, 0, stderr)
            meta = json.loads(meta_path.read_text())
            self.assertTrue(meta["changed"])
            self.assertEqual(meta["removed_entries"], [])
            self.assertEqual(meta["blocked_entries"], [])
            self.assertEqual(meta["upgrade_changes"], 1)
            self.assertIn("oldtalent: cost 3 -> 0", meta["changes"])
            upgrades = json.loads(
                (data_dir / "upgrades" / "talent.json").read_text()
            )
            self.assertEqual(upgrades[0]["cost"], {"value": 0})

    def test_variant_cards_only_match_their_own_snapshot_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / "data"
            pilots_dir = data_dir / "pilots" / "galactic-republic"
            pilots_dir.mkdir(parents=True)
            upgrades_dir = data_dir / "upgrades"
            upgrades_dir.mkdir(parents=True)
            manifest = {
                "version": "4.0",
                "pilots": [
                    {
                        "faction": "galacticrepublic",
                        "ships": [
                            "data/pilots/galactic-republic/eta-2-actis.json"
                        ],
                    }
                ],
                "upgrades": [],
            }
            (data_dir / "manifest.json").write_text(
                json.dumps(manifest, indent=2) + "\n"
            )
            ship = {
                "name": "Eta-2 Actis",
                "xws": "eta2actis",
                "size": "Small",
                "faction": "galacticrepublic",
                "stats": [],
                "actions": [],
                "dial": [],
                "pilots": [
                    {
                        "id": 441,
                        "name": "Anakin Skywalker",
                        "initiative": 6,
                        "limited": 1,
                        "cost": 12,
                        "loadout": 13,
                        "xws": "anakinskywalker-eta2actis",
                        "slots": ["Talent"],
                        "standard": True,
                        "extended": True,
                        "epic": True,
                        "restricted": 0,
                    },
                    {
                        "id": 574,
                        "name": "Anakin Skywalker",
                        "initiative": 6,
                        "limited": 1,
                        "cost": 12,
                        "loadout": 0,
                        "xws": "anakinskywalker-siegeofcoruscant",
                        "slots": [],
                        "standardLoadout": ["malice"],
                        "standard": True,
                        "extended": True,
                        "epic": True,
                        "restricted": 0,
                    },
                ],
            }
            (pilots_dir / "eta-2-actis.json").write_text(
                json.dumps(ship, indent=2) + "\n"
            )
            normal_old = pilot_block(
                "Anakin Skywalker (Eta-2)",
                pilot_id=441,
                ship="Eta-2 Actis",
                faction="Galactic Republic",
                points=12,
                loadout=13,
            )
            normal_new = pilot_block(
                "Anakin Skywalker (Eta-2)",
                pilot_id=441,
                ship="Eta-2 Actis",
                faction="Galactic Republic",
                points=12,
                loadout=8,
            )
            soc = pilot_block(
                "Anakin Skywalker (SoC)",
                pilot_id=574,
                ship="Eta-2 Actis",
                faction="Galactic Republic",
                points=12,
                loadout=0,
            ).replace(
                '    name: "Anakin Skywalker (SoC)"\n',
                '    name: "Anakin Skywalker (SoC)"\n'
                '    xwsaddon: "siegeofcoruscant"\n',
            )
            soc = soc.replace("    loadout: 0\n", "")
            old_text = "\n".join([normal_old, soc])
            new_text = "\n".join([normal_new, soc])

            rc, meta_path, _stdout, stderr = self._run_sync(
                base, old_text, new_text
            )
            self.assertEqual(rc, 0, stderr)
            meta = json.loads(meta_path.read_text())
            self.assertEqual(meta["pilot_changes"], 1)
            self.assertEqual(meta["changes"], ["anakinskywalker-eta2actis: loadout 13 -> 8"])
            pilots = json.loads(
                (
                    data_dir
                    / "pilots"
                    / "galactic-republic"
                    / "eta-2-actis.json"
                ).read_text()
            )["pilots"]
            by_xws = {pilot["xws"]: pilot for pilot in pilots}
            self.assertEqual(by_xws["anakinskywalker-eta2actis"]["loadout"], 8)
            self.assertEqual(
                by_xws["anakinskywalker-siegeofcoruscant"]["loadout"], 0
            )

    def test_removed_entry_fails_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self._write_fixture_tree(base)
            old_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=10),
                    upgrade_block("Old Talent", upgrade_id=2, points=3, unique=False),
                ]
            )
            new_text = pilot_block("Old Pilot", pilot_id=1, points=10)
            rc, _meta_path, _stdout, stderr = self._run_sync(
                base, old_text, new_text
            )
            self.assertEqual(rc, 1)
            self.assertIn("removes 1 YASB card", stderr)
            self.assertIn("Old Talent", stderr)

    def test_change_limit_is_overridable_and_blocks_whole_dataset_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self._write_fixture_tree(base)
            old_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=10),
                    upgrade_block("Old Talent", upgrade_id=2, points=3, unique=False),
                ]
            )
            new_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=11),
                    upgrade_block("Old Talent", upgrade_id=2, points=4, unique=False),
                ]
            )
            rc, _meta_path, _stdout, stderr = self._run_sync(
                base, old_text, new_text, extra_args=("--max-changes", "1")
            )
            self.assertEqual(rc, 1)
            self.assertIn("exceeds --max-changes 1", stderr)

            rc2, meta_path2, _stdout2, stderr2 = self._run_sync(
                base, old_text, new_text, extra_args=("--max-changes", "2")
            )
            self.assertEqual(rc2, 0, stderr2)
            self.assertTrue(json.loads(meta_path2.read_text())["changed"])

    def test_new_cards_are_enriched_from_cards_en_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = self._write_fixture_tree(base)
            old_text = "\n".join(
                [
                    pilot_block("Old Pilot", pilot_id=1, points=10),
                    upgrade_block("Old Talent", upgrade_id=2, points=3, unique=False),
                ]
            )
            ship_seed = """
exportObj.basicCardData = ->
    ships:
        "T-65 X-wing":
            name: "T-65 X-wing"
            chassis: "Default Chassis"
"""
            tomorrow_pilot = pilot_block(
                "Tomorrow Pilot",
                pilot_id=9001,
                points=12,
                loadout=10,
                keywords=["X-wing", "Bad Batch"],
            )
            tomorrow_upgrade = upgrade_block(
                "Tomorrow Talent",
                upgrade_id=9002,
                points=6,
                charge=1,
                recurring=True,
            ).replace(
                "    points: 6\n",
                '    points: 6\n    restrictions: [\n        ["Keyword", "Bad Batch"]\n    ]\n',
            )
            new_text = "\n".join(
                [
                    ship_seed,
                    pilot_block("Old Pilot", pilot_id=1, points=11),
                    upgrade_block(
                        "Old Talent", upgrade_id=2, points=4, unique=False
                    ),
                    tomorrow_pilot,
                    tomorrow_upgrade,
                ]
            )
            cards_en = '''
    pilot_translations =
        "Tomorrow Pilot":
           text: """After you perform a %BOOST% action, gain 1 %CHARGE%. %LINEBREAK% <strong>Setup:</strong> You may <b>do</b> things."""
    upgrade_translations =
        "Tomorrow Talent":
           text: """<strong>Action:</strong> Spend 1 %CHARGE% to perform a %LOCK% action."""
    chassis_translations =
        "Default Chassis":
           display_name: "Default Chassis"
           text: """While you defend, you may perform a red %EVADE% action."""
'''

            rc, meta_path, stdout, stderr = self._run_sync(
                base, old_text, new_text, cards_en=cards_en
            )
            self.assertEqual(rc, 0, stderr)
            meta = json.loads(meta_path.read_text())
            self.assertTrue(meta["changed"])
            self.assertEqual(meta["added_pilots"][0]["xws"], "tomorrowpilot")
            self.assertEqual(meta["added_upgrades"][0]["xws"], "tomorrowtalent")

            ship = json.loads(
                (data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json").read_text()
            )
            new_pilot = next(
                pilot for pilot in ship["pilots"] if pilot["xws"] == "tomorrowpilot"
            )
            self.assertEqual(
                new_pilot["ability"],
                "After you perform a [Boost] action, gain 1 [Charge].<br>Setup: You may do things.",
            )
            self.assertEqual(new_pilot["keywords"], ["X-wing", "Bad Batch"])
            self.assertEqual(
                new_pilot["shipAbility"],
                {
                    "name": "Default Chassis",
                    "text": "While you defend, you may perform a red [Evade] action.",
                },
            )
            for field in ("caption", "uid", "image", "artwork"):
                self.assertNotIn(field, new_pilot)

            upgrades = json.loads((data_dir / "upgrades" / "talent.json").read_text())
            new_upgrade = next(
                upgrade for upgrade in upgrades if upgrade["xws"] == "tomorrowtalent"
            )
            self.assertEqual(
                new_upgrade["sides"][0]["ability"],
                "Action: Spend 1 [Charge] to perform a [Lock] action.",
            )
            self.assertEqual(
                new_upgrade["restrictions"], [{"keywords": ["Bad Batch"]}]
            )

            # The same release re-run must not duplicate or change the cards.
            rc2, meta_path2, _stdout2, stderr2 = self._run_sync(
                base, old_text, new_text, cards_en=cards_en
            )
            self.assertEqual(rc2, 0, stderr2)
            meta2 = json.loads(meta_path2.read_text())
            self.assertFalse(meta2["changed"])
            self.assertEqual(meta2["added_pilots"], [])
            self.assertEqual(meta2["added_upgrades"], [])

    def test_backfill_enriches_existing_added_cards_without_rewriting(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = self._write_fixture_tree(base)
            new_text = "\n".join(
                [
                    """
exportObj.basicCardData = ->
    ships:
        "T-65 X-wing":
            name: "T-65 X-wing"
            chassis: "Default Chassis"
""",
                    pilot_block(
                        "Old Pilot",
                        pilot_id=1,
                        points=10,
                        keywords=["X-wing", "Bad Batch"],
                    ),
                    upgrade_block(
                        "Old Talent", upgrade_id=2, points=3, unique=False
                    ).replace(
                        "    points: 3\n",
                        '    points: 3\n    restrictions: [\n        ["Keyword", "Bad Batch"]\n    ]\n',
                    ),
                ]
            )
            cards_en = '''
    pilot_translations =
        "Old Pilot":
           text: """While you perform a %FRONTARC% attack, you may reroll 1 %HIT% result."""
    upgrade_translations =
        "Old Talent":
           text: """After you perform an attack, you may spend 1 %CHARGE% to perform a %BOOST% action."""
    chassis_translations =
        "Default Chassis":
           display_name: "Default Chassis"
           text: """After you perform an action, gain 1 %CHARGE%."""
'''
            rc, meta_path, _stdout, stderr = self._run_sync(
                base, "", new_text, cards_en=cards_en
            )
            self.assertEqual(rc, 0, stderr)
            meta = json.loads(meta_path.read_text())
            self.assertTrue(meta["changed"])
            self.assertEqual(meta["added_pilots"], [])
            self.assertEqual(meta["added_upgrades"], [])
            self.assertTrue(
                any("oldpilot" in change and "enriched" in change for change in meta["changes"])
            )
            self.assertTrue(
                any("oldtalent" in change and "enriched" in change for change in meta["changes"])
            )

            ship = json.loads(
                (data_dir / "pilots" / "rebel-alliance" / "t-65-x-wing.json").read_text()
            )
            pilot = ship["pilots"][0]
            self.assertEqual(
                pilot["ability"],
                "While you perform a [Front Arc] attack, you may reroll 1 [Hit] result.",
            )
            self.assertEqual(pilot["keywords"], ["X-wing", "Bad Batch"])
            self.assertEqual(pilot["shipAbility"]["name"], "Default Chassis")
            self.assertEqual(pilot["cost"], 10)

            upgrades = json.loads((data_dir / "upgrades" / "talent.json").read_text())
            upgrade = upgrades[0]
            self.assertEqual(
                upgrade["sides"][0]["ability"],
                "After you perform an attack, you may spend 1 [Charge] to perform a [Boost] action.",
            )
            self.assertEqual(
                upgrade["restrictions"], [{"keywords": ["Bad Batch"]}]
            )
            self.assertEqual(upgrade["cost"], {"value": 3})

            rc2, meta_path2, _stdout2, stderr2 = self._run_sync(
                base, "", new_text, cards_en=cards_en
            )
            self.assertEqual(rc2, 0, stderr2)
            self.assertFalse(json.loads(meta_path2.read_text())["changed"])


if __name__ == "__main__":
    unittest.main()
