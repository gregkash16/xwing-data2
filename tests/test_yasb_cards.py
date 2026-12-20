import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import yasb_cards as yasb  # noqa: E402


YASB_TEXT = '''
        {
            name: "Anakin Skywalker (Delta-7b)"
            ship: "Delta-7b Aethersprite"
            faction: "Galactic Republic"
            skill: 6
            points: 17
            loadout: 14
        }
        {
            name: "Anakin Skywalker"
            ship: "Delta-7 Aethersprite"
            faction: "Galactic Republic"
            skill: 6
            points: 13
            loadout: 8
        }
        {
            name: '"Klick"'
            ship: "Nimbus-class V-wing"
            faction: "Galactic Republic"
            skill: 4
            points: 10
            loadout: 17
        }
        {
            name: "Poe Dameron (HoH)"
            xwsaddon: 'swz68'
            ship: "T-70 X-wing"
            faction: "Resistance"
            skill: 6
            points: 15
            loadout: 13
        }
        {
            name: "Han Solo (Scum)"
            ship: "Customized YT-1300 Light Freighter"
            faction: "Scum and Villainy"
            skill: 6
            points: 14
            loadout: 16
        }
        {
            name: "Zorii Bliss (Wartime)"
            xwsaddon: "wartime"
            ship: "BTA-NR2-W Y-wing"
            faction: "Resistance"
            skill: 5
            points: 11
            loadout: 20
        }
        {
            name: "Wedge Antilles (A-Wing)"
            ship: "RZ-1 A-wing"
            faction: "Rebel Alliance"
            skill: 6
            points: 9
            loadout: 6
        }
'''


class YasbCardsTest(unittest.TestCase):
    def setUp(self):
        self.entries = yasb.parse_yasb(YASB_TEXT)
        self.index = yasb.build_pilot_index(self.entries)

    def lookup(self, name, xws, ship, faction):
        return yasb.lookup_pilot(
            self.index, {"name": name, "xws": xws}, ship, faction
        )

    def test_parses_single_quoted_name_and_xwsaddon(self):
        klick = next(e for e in self.entries if "Klick" in e["name"])
        self.assertEqual(klick["points"], 10)
        poe = next(e for e in self.entries if e["name"] == "Poe Dameron (HoH)")
        self.assertEqual(poe["xwsaddon"], "swz68")

    def test_matches_delta7b_variant_by_ship(self):
        match = self.lookup(
            "Anakin Skywalker",
            "anakinskywalker-delta7baethersprite",
            "Delta-7B Aethersprite",
            "galacticrepublic",
        )
        self.assertIsNotNone(match)
        self.assertEqual((match["points"], match["loadout"]), (17, 14))
        self.assertEqual(match["suffix"], "Delta-7b")

    def test_does_not_match_delta7b_entry_to_plain_delta7(self):
        match = self.lookup(
            "Anakin Skywalker",
            "anakinskywalker",
            "Delta-7 Aethersprite",
            "galacticrepublic",
        )
        self.assertIsNotNone(match)
        self.assertEqual((match["points"], match["loadout"]), (13, 8))

    def test_matches_nickname_with_single_quotes(self):
        match = self.lookup(
            "“Klick”", "klick", "Nimbus-class V-wing", "galacticrepublic"
        )
        self.assertIsNotNone(match)
        self.assertEqual(match["points"], 10)

    def test_xwsaddon_disambiguates_poe_variants(self):
        self.assertIsNone(
            self.lookup("Poe Dameron", "poedameron", "T-70 X-wing", "resistance")
        )
        match = self.lookup(
            "Poe Dameron", "poedameron-swz68", "T-70 X-wing", "resistance"
        )
        self.assertIsNotNone(match)
        self.assertEqual((match["points"], match["loadout"]), (15, 13))

    def test_faction_suffix_maps_to_plain_card(self):
        match = self.lookup(
            "Han Solo",
            "hansolo",
            "Customized YT-1300 Light Freighter",
            "scumandvillainy",
        )
        self.assertIsNotNone(match)
        self.assertEqual((match["points"], match["loadout"]), (14, 16))

    def test_xwsaddon_bridges_spelling_difference_in_ship(self):
        match = self.lookup(
            "Zorii Bliss",
            "zoriibliss-wartime",
            "BTA-NR2 Y-Wing",
            "resistance",
        )
        self.assertIsNotNone(match)
        self.assertEqual(match["points"], 11)
        self.assertEqual(match["suffix"], "Wartime")

    def test_ship_mismatch_does_not_match_other_chassis(self):
        self.assertIsNone(
            self.lookup("Wedge Antilles", "wedgeantilles", "T-65 X-wing", "rebelalliance")
        )

    def test_release_diff_detects_delta7b_change(self):
        old = YASB_TEXT.replace("points: 17", "points: 16").replace(
            "loadout: 14", "loadout: 12"
        )
        changes = yasb.release_diff(old, YASB_TEXT)
        vader = [e for e in changes if e["name"] == "Anakin Skywalker (Delta-7b)"]
        self.assertEqual(len(vader), 1)
        self.assertEqual(vader[0]["points"], 17)

    def test_release_diff_matches_entry_with_dropped_faction(self):
        old = """
        {
            name: "Marauder"
            id: 153
            slot: "Title"
            unique: true
            faction: "Scum and Villainy"
            ship: "Firespray-class Patrol Craft"
            points: 2
        }
        {
            name: "Slave I"
            id: 154
            slot: "Title"
            unique: true
            faction: "Scum and Villainy"
            ship: "Firespray-class Patrol Craft"
            points: 10
        }
        """
        new = """
        {
            name: "Marauder"
            id: 153
            slot: "Title"
            unique: true
            restrictions: [["IsPilot", ["Kath Scarlet"]]]
            ship: "Firespray-class Patrol Craft"
            points: 0
        }
        {
            name: "Slave I"
            id: 154
            slot: "Title"
            unique: true
            restrictions: [["IsPilot", ["Boba Fett"]]]
            ship: "Firespray-class Patrol Craft"
            points: 10
        }
        """
        changes = yasb.release_diff(old, new)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["name"], "Marauder")
        self.assertEqual(changes[0]["change_type"], "updated")
        self.assertEqual(changes[0]["previous_points"], 2)
        self.assertEqual(changes[0]["points"], 0)
        self.assertEqual(yasb.release_removals(old, new), [])

    def test_dropped_faction_does_not_collapse_ambiguous_cards(self):
        old = """
        {
            name: "Shared Title"
            id: 1
            slot: "Title"
            unique: true
            faction: "Rebel Alliance"
            ship: "Shared Ship"
            points: 2
        }
        {
            name: "Shared Title"
            id: 2
            slot: "Title"
            unique: true
            faction: "Galactic Empire"
            ship: "Shared Ship"
            points: 3
        }
        """
        new = """
        {
            name: "Shared Title"
            id: 1
            slot: "Title"
            unique: true
            ship: "Shared Ship"
            points: 0
        }
        """
        changes = yasb.release_diff(old, new)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["change_type"], "added")
        removals = yasb.release_removals(old, new)
        self.assertEqual(len(removals), 2)
        self.assertEqual({entry["faction"] for entry in removals},
                         {"Rebel Alliance", "Galactic Empire"})


CARDS_EN_TEXT = '''
    pilot_translations =
        "Test Pilot":
           display_name: """Test Pilot"""
           text: """<strong>Setup:</strong> Gain 1 %CHARGE%. %LINEBREAK% While you perform a %TORPEDO% or %MISSILE% attack, treat the %FRONTARC% requirement as %SINGLETURRETARC%. Change 1 %HIT% result to a %CRIT% result. %LINEBREAK% <i class = flavor_text>A test pilot with <b>bold</b> flavor.</i>"""
        "Flavor Pilot":
           text: """<i class = flavor_text>Only flavor lives here.</i>"""
        "Multi Pilot":
           text: """Line one.
           Line two with a %LOCK% action."""
        '"Quoted" ':
           text: """Quoted pilot ability."""

    upgrade_translations =
        "Upgrade Test":
           text: """<strong>Action:</strong> Spend 1 %CHARGE% to perform a %BOOST% action. %LINEBREAK% Then change 1 %HIT% result to a %CRIT% result."""
        "Power Test":
           text: """<strong>Turrets:</strong> %LINEBREAK% While you have exactly 1 disarm token, you can still perform primary attacks at range 1. %LINEBREAK% After you gain a disarm token, you may flip this card. %LINEBREAK% <strong>Ordinance:</strong> %LINEBREAK% While you have exactly 1 disarm token, you can still perform %MISSILE% attacks. %LINEBREAK% After you gain a disarm token, you may flip this card."""
        "Empty Upgrade":
           text: """"""

    condition_translations =
        "Ignored Condition":
           text: """Should not appear in upgrades."""

    chassis_translations =
        "Test Chassis":
           display_name: "Test Chassis"
           text: """While you defend, you may perform a red %BOOST% action."""
        "Default Chassis":
           display_name: "Default Chassis"
           text: """After you perform an action, gain 1 %CHARGE%."""

    damage_translations =
        "Direct Hit":
           text: """Suffer 1 %HIT% damage."""
'''

SHIP_DATA_TEXT = '''
exportObj.basicCardData = ->
    ships:
        "Test Ship":
            name: "Test Ship"
            factions: ["Rebel Alliance"]
            chassis: "Test Chassis"
        "Other Ship":
            name: "Other Ship"
            factions: ["Galactic Empire"]
            chassis: "Default Chassis"

    pilotsById: [
    ]
'''


class EnrichmentTest(unittest.TestCase):
    def setUp(self):
        self.translations = yasb.parse_cards_en(CARDS_EN_TEXT)
        self.ship_chassis = yasb.parse_ship_chassis(SHIP_DATA_TEXT)

    def test_parses_cards_en_sections_and_multiline_values(self):
        self.assertIn("Test Pilot", self.translations["pilots"])
        self.assertIn("Upgrade Test", self.translations["upgrades"])
        self.assertIn("Test Chassis", self.translations["chassis"])
        self.assertNotIn(
            "Ignored Condition", self.translations["upgrades"]
        )
        self.assertNotIn("Direct Hit", self.translations["chassis"])
        self.assertEqual(
            self.translations["pilots"]['"Quoted" ']["name"], '"Quoted" '
        )
        self.assertEqual(
            yasb.convert_yasb_card_text(
                self.translations["pilots"]["Multi Pilot"]["text"]
            )[0],
            "Line one. Line two with a [Lock] action.",
        )

    def test_parses_default_ship_chassis(self):
        self.assertEqual(
            self.ship_chassis,
            {"Test Ship": "Test Chassis", "Other Ship": "Default Chassis"},
        )

    def test_converts_tokens_markup_linebreaks_and_flavor(self):
        ability, flavor = yasb.convert_yasb_card_text(
            """<strong>Setup:</strong> Gain 1 %CHARGE%. %LINEBREAK% While you perform a %TORPEDO% or %MISSILE% attack, treat the %FRONTARC% requirement as %SINGLETURRETARC%. Change 1 %HIT% result to a %CRIT% result. You <b>must</b> do it. %LINEBREAK% <i class = flavor_text>Flavor <b>text</b>.</i>"""
        )
        self.assertEqual(
            ability,
            "Setup: Gain 1 [Charge].<br>While you perform a [Torpedo] or [Missile] attack, treat the [Front Arc] requirement as [Single Turret Arc]. Change 1 [Hit] result to a [Critical Hit] result. You must do it.",
        )
        self.assertEqual(flavor, "Flavor text.")

    def test_build_pilot_applies_ability_flavor_chassis_override_and_keywords(self):
        text = """
        {
            name: "Test Pilot"
            id: 9101
            unique: true
            faction: "Rebel Alliance"
            ship: "Test Ship"
            skill: 4
            points: 12
            loadout: 10
            chassis: "Test Chassis"
            keyword: ["X-wing", "Bad Batch"]
            slots: [
                "Talent"
                "Astromech"
            ]
        }
        """
        entry = yasb.parse_yasb(text)[0]
        card, error = yasb.build_pilot_card(
            entry,
            {
                "name": "Test Ship",
                "xws": "testship",
                "size": "Small",
                "pilots": [{"standard": True, "extended": True, "epic": True}],
            },
            translations=self.translations,
            ship_chassis=self.ship_chassis,
        )
        self.assertIsNone(error)
        self.assertIsNotNone(card)
        self.assertEqual(
            card["ability"],
            "Setup: Gain 1 [Charge].<br>While you perform a [Torpedo] or [Missile] attack, treat the [Front Arc] requirement as [Single Turret Arc]. Change 1 [Hit] result to a [Critical Hit] result.",
        )
        self.assertEqual(card["text"], "A test pilot with bold flavor.")
        self.assertEqual(card["keywords"], ["X-wing", "Bad Batch"])
        self.assertEqual(
            card["shipAbility"],
            {
                "name": "Test Chassis",
                "text": "While you defend, you may perform a red [Boost] action.",
            },
        )
        for field in ("caption", "uid", "image", "artwork"):
            self.assertNotIn(field, card)

    def test_build_pilot_uses_default_chassis_and_flavor_only_text(self):
        default_entry = yasb.parse_yasb(
            """
        {
            name: "Other Pilot"
            id: 9102
            faction: "Rebel Alliance"
            ship: "Test Ship"
            skill: 2
            points: 8
            loadout: 5
            slots: ["Talent"]
        }
        """
        )[0]
        card, error = yasb.build_pilot_card(
            default_entry,
            {"name": "Test Ship", "size": "Small", "pilots": []},
            translations=self.translations,
            ship_chassis=self.ship_chassis,
        )
        self.assertIsNone(error)
        self.assertEqual(card["shipAbility"]["name"], "Test Chassis")

        flavor_entry = yasb.parse_yasb(
            """
        {
            name: "Flavor Pilot"
            id: 9103
            faction: "Rebel Alliance"
            ship: "Other Ship"
            skill: 1
            points: 6
            loadout: 4
            slots: ["Talent"]
        }
        """
        )[0]
        flavor_card, error = yasb.build_pilot_card(
            flavor_entry,
            {"name": "Other Ship", "size": "Small", "pilots": []},
            translations=self.translations,
            ship_chassis=self.ship_chassis,
        )
        self.assertIsNone(error)
        self.assertNotIn("ability", flavor_card)
        self.assertEqual(flavor_card["text"], "Only flavor lives here.")
        self.assertEqual(flavor_card["shipAbility"]["name"], "Default Chassis")

    def test_build_upgrade_applies_ability_and_restrictions(self):
        entry = yasb.parse_yasb(
            """
        {
            name: "Upgrade Test"
            id: 9201
            unique: true
            slot: "Crew"
            points: 5
            restrictions: [
                ["FactionOrKeyword", "Bad Batch", "Galactic Republic"]
            ]
        }
        """
        )[0]
        card, error = yasb.build_upgrade_card(
            entry,
            [{"standard": True, "extended": True, "epic": True}],
            translations=self.translations,
        )
        self.assertIsNone(error)
        self.assertEqual(
            card["restrictions"],
            [{"factions": ["galacticrepublic"], "keywords": ["Bad Batch"]}],
        )
        self.assertEqual(
            card["sides"][0]["ability"],
            "Action: Spend 1 [Charge] to perform a [Boost] action.<br>Then change 1 [Hit] result to a [Critical Hit] result.",
        )

        empty_entry = yasb.parse_yasb(
            """
        {
            name: "Empty Upgrade"
            id: 9202
            slot: "Crew"
            faction: "Separatist Alliance"
            ship: "Test Ship"
            points: 0
        }
        """
        )[0]
        empty_card, error = yasb.build_upgrade_card(
            empty_entry,
            [{"standard": True, "extended": True, "epic": True}],
            translations=self.translations,
        )
        self.assertIsNone(error)
        self.assertNotIn("ability", empty_card["sides"][0])
        self.assertEqual(
            empty_card["restrictions"],
            [
                {"factions": ["separatistalliance"]},
                {"ships": ["testship"]},
            ],
        )

    def test_build_upgrade_splits_multi_mode_text_into_sides(self):
        entry = yasb.parse_yasb(
            """
        {
            name: "Power Test"
            id: 9203
            slot: "Configuration"
            ship: "Test Ship"
            points: 0
        }
        """
        )[0]
        card, error = yasb.build_upgrade_card(
            entry,
            [{"standard": True, "extended": True, "epic": True}],
            translations=self.translations,
        )
        self.assertIsNone(error)
        self.assertEqual(
            [side["title"] for side in card["sides"]],
            ["Power Test (Turrets)", "Power Test (Ordinance)"],
        )
        self.assertEqual(
            card["sides"][0]["ability"],
            "While you have exactly 1 disarm token, you can still perform primary attacks at range 1.<br>After you gain a disarm token, you may flip this card.",
        )
        self.assertEqual(
            card["sides"][1]["ability"],
            "While you have exactly 1 disarm token, you can still perform [Missile] attacks.<br>After you gain a disarm token, you may flip this card.",
        )

    def test_maps_supported_restriction_types(self):
        translations = {
            "chassis": {
                "Networked Calculations": {
                    "name": "Networked Calculations",
                    "text": "x",
                }
            }
        }
        entry = {
            "restrictions": [
                ["Base", "Small", "Medium"],
                ["Base", "Non-Small"],
                ["Base", "Standard"],
                ["Action", "R-Coordinate"],
                ["AttackArc", "Rear Arc"],
                ["Keyword", "Networked Calculations"],
                ["Keyword", "Dark Side"],
                ["Keyword", "Bad Batch"],
                ["Equipped", "Configuration"],
                ["ShieldsGreaterThan", 0],
                ["InitiativeGreaterThan", 3],
                ["InitiativeLessThan", 4],
                ["EnergyGreatterThan", 4],
                ["Slot", "Crew"],
                ["AgilityEquals", 3],
                ["FactionOrUnique", "Ezra Bridger", "Scum and Villainy"],
                ["IsPilot", ["Boba Fett", "Jango Fett"]],
            ],
            "factions": ["Scum and Villainy", "Rebel Alliance"],
            "ships": ["Test Ship", "Other Ship"],
            "solitary": True,
            "standardized": True,
        }
        restrictions = yasb.build_upgrade_restrictions(entry, translations)
        self.assertEqual(
            restrictions,
            [
                {"sizes": ["Small", "Medium"]},
                {"sizes": ["Medium", "Large", "Huge"]},
                {"sizes": ["Small", "Medium", "Large"]},
                {"action": {"type": "Coordinate", "difficulty": "Red"}},
                {"arcs": ["Rear Arc"]},
                {"shipAbility": ["Networked Calculations"]},
                {"force_side": ["dark"]},
                {"keywords": ["Bad Batch"]},
                {"equipped": ["Configuration"]},
                {"shields": ["1 OR MORE"]},
                {"initiative": ["4 OR HIGHER"]},
                {"initiative": ["3 OR LOWER"]},
                {"energy": ["5 OR HIGHER"]},
                {"factions": ["scumandvillainy"], "names": ["Ezra Bridger"]},
                {"names": ["Boba Fett", "Jango Fett"]},
                {"ships": ["testship", "othership"]},
                {"standardized": True},
                {"solitary": True},
            ],
        )

    def test_enrichment_is_idempotent_and_preserves_curated_data(self):
        pilot = {
            "name": "Test Pilot",
            "xws": "testpilot",
            "ability": "Curated ability.",
            "keywords": ["Droid"],
            "uid": "curated-uid",
        }
        entry = {"name": "Test Pilot", "ship": "Test Ship", "keywords": ["Bad Batch", "Droid"]}
        added = yasb.enrich_pilot_card(
            pilot, entry, self.translations, self.ship_chassis
        )
        self.assertEqual(pilot["ability"], "Curated ability.")
        self.assertEqual(pilot["keywords"], ["Droid", "Bad Batch"])
        self.assertEqual(pilot["uid"], "curated-uid")
        self.assertEqual(pilot["shipAbility"]["name"], "Test Chassis")
        self.assertEqual(added, ["text", "shipAbility", "keywords"])
        self.assertEqual(pilot["text"], "A test pilot with bold flavor.")
        self.assertEqual(
            yasb.enrich_pilot_card(
                pilot, entry, self.translations, self.ship_chassis
            ),
            [],
        )

        upgrade = {
            "name": "Power Test",
            "xws": "powertest",
            "sides": [
                {
                    "title": "Curated Side",
                    "type": "Configuration",
                    "slots": ["Configuration"],
                    "ability": "Curated upgrade ability.",
                }
            ],
            "restrictions": [{"sizes": ["Small"]}],
        }
        power_entry = {
            "name": "Power Test",
            "slot": "Configuration",
            "ship": "Test Ship",
        }
        self.assertEqual(
            yasb.enrich_upgrade_card(upgrade, power_entry, self.translations),
            [],
        )
        self.assertEqual(len(upgrade["sides"]), 1)
        self.assertEqual(upgrade["sides"][0]["title"], "Curated Side")
        self.assertEqual(
            upgrade["sides"][0]["ability"], "Curated upgrade ability."
        )
        self.assertEqual(upgrade["restrictions"], [{"sizes": ["Small"]}])

        unenriched = {
            "name": "Upgrade Test",
            "xws": "upgradetest",
            "sides": [{"title": "Upgrade Test", "type": "Crew", "slots": ["Crew"]}],
        }
        upgrade_entry = {
            "name": "Upgrade Test",
            "slot": "Crew",
            "restrictions": [["Keyword", "Bad Batch"]],
        }
        added = yasb.enrich_upgrade_card(
            unenriched, upgrade_entry, self.translations
        )
        self.assertEqual(added, ["ability", "restrictions"])
        self.assertEqual(
            yasb.enrich_upgrade_card(
                unenriched, upgrade_entry, self.translations
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
