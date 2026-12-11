#!/usr/bin/env python3
"""Unit event and boss chat rows (Forever debug logs) through filtering, consensus, repair and audit."""

import unittest

import ocr_logs

START = "18.23: UNIT_SPELLCAST_START fired for nameplate1: Onyxia's Wing Buffet (18500) [Level:-1]"
SUCCEEDED = "19.25: UNIT_SPELLCAST_SUCCEEDED fired for focus: Onyxia's Wing Buffet (18500) [Level:-1]"
BREATH = "19.43: UNIT_SPELLCAST_START fired for nameplate1: Onyxia's Flame Breath (18435) [Level:-1]"
YELL = "26.69: CHAT_MSG_MONSTER_YELL: fired: 'Learn your place, mortal!' with sender of Onyxia while looking at Ayala"
ADDED = ("23.45: ENCOUNTER_TIMELINE_EVENT_ADDED: fired for eventID: 12 with spellID: "
         "1234567 with spellName: A Test and duration: 31.965 (Rounded: 32) and state: 0")


class NormalizeTests(unittest.TestCase):
    def test_ocr_garbles_from_real_captures(self):
        cases = {
            "18.23: LINIT_SPELLCAST_START fired for nameplate!: Onyxia's Wing Buffet (18500) [Level:-1]":
                "18.23: UNIT_SPELLCAST_START fired for nameplate1: Onyxia's Wing Buffet (18500) [Level:-1]",
            "19.25: LNIT_SPELLCAST_ SUCCEEDED fired for focus: Onyxia's Wing Buffet (18500) [Level:-1]":
                "19.25: UNIT_SPELLCAST_SUCCEEDED fired for focus: Onyxia's Wing Buffet (18500) [Level:-1]",
            "19.43: UNIT. SPELLCAST_ START fired for nameplatel: Onyxia's Flame Breath (18435) [Level-1]":
                "19.43: UNIT_SPELLCAST_START fired for nameplate1: Onyxia's Flame Breath (18435) [Level:-1]",
            "37-23: UNIT_SPELLCAST. SUCCEEDED fired for focus: Onyxia's Flame Breath (18435) [Level:-1]":
                "37.23: UNIT_SPELLCAST_SUCCEEDED fired for focus: Onyxia's Flame Breath (18435) [Level:-1]",
            "{89.79: UNIT_SPELLCAST_CHANNEL START fired for nameplate1: Boss's Squall (1302882) [Level:-1]":
                "89.79: UNIT_SPELLCAST_CHANNEL_START fired for nameplate1: Boss's Squall (1302882) [Level:-1]",
            "5.00: UNIT_SPELLCAST_NOT_ INTERRUPTIBLE fired for nameplate2: Boss [Level:-1]":
                "5.00: UNIT_SPELLCAST_NOT_INTERRUPTIBLE fired for nameplate2: Boss [Level:-1]",
            "278.52: CHAT MSG_MONSTER. EMOTE: fired: %s takes in a deep breath...":
                "278.52: CHAT_MSG_MONSTER_EMOTE: fired: %s takes in a deep breath...",
            "178.97; CH) N50. MONSTER YELL. fired: 'Burn!' with sender of Onyxia while looking at":
                "178.97; CHAT_MSG_MONSTER_YELL: fired: 'Burn!' with sender of Onyxia while looking at",
            "0.20: C111 Sc MONSTER YELL. fred: 'How fortuitous.' with sender of Onyxia":
                "0.20: CHAT_MSG_MONSTER_YELL: fired: 'How fortuitous.' with sender of Onyxia",
            "37.65: UNIT_SPELLCAST_START Fired for nameplate1: Onyxia's Wing Buffet (18500) [Level:-1]": START.replace("18.23", "37.65"),
            "131.01; UNIT_SPELLCAST_STOP fired for nameplate 1: Onyxia's Flame Breath (18435) [Level:-1]":
                "131.01; UNIT_SPELLCAST_STOP fired for nameplate1: Onyxia's Flame Breath (18435) [Level:-1]",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(ocr_logs.normalize_ocr_line(raw), expected)

    def test_clean_rows_unchanged(self):
        for line in (START, SUCCEEDED, YELL, ADDED):
            self.assertEqual(ocr_logs.normalize_ocr_line(line), line)


class RelevanceTests(unittest.TestCase):
    def test_unit_and_chat_rows_are_kept(self):
        for line in (START, SUCCEEDED, YELL, ADDED,
                     "209.49: UNIT_MODEL_CHANGED fired for target: Name (Player-1-2) [CanAttack:false Exists:true IsVisible:true Level:60]",
                     "12.00: UNIT_POWER_BAR_SHOW fired for player: Name (Player-1-2) [BarID:1 AltPower:0/100]"):
            with self.subTest(line=line):
                self.assertTrue(ocr_logs.is_relevant_line(line))

    def test_internal_rows_are_dropped(self):
        self.assertFalse(ocr_logs.is_relevant_line("203.95: GenericTrash target: boss permission: true"))
        self.assertFalse(ocr_logs.is_relevant_line("268.16: GenericTrash softenemy: rejected: duplicate target token"))


class ConsensusTests(unittest.TestCase):
    def test_pass_that_lost_a_row_cannot_replace_a_cast_row(self):
        # Passes 2 and 3 lost START, so their first row is the next cast. Same index, different event.
        pages = [[("p.png", [START, BREATH])], [("p.png", [BREATH, SUCCEEDED])], [("p.png", [BREATH, SUCCEEDED])]]
        merged = ocr_logs._consensus_pages(pages)[0][1]
        self.assertEqual(merged[0], START)

    def test_majority_fixes_a_misread_cast_row(self):
        misread = START.replace("18.23", "18.2")
        pages = [[("p.png", [misread])], [("p.png", [START])], [("p.png", [START])]]
        self.assertEqual(ocr_logs._consensus_pages(pages)[0][1], [START])


class RepairTests(unittest.TestCase):
    def test_missing_timestamp_restored_between_equal_neighbors(self):
        lines = [START.replace("18.23", "19.25"), ": UNIT_SPELLCAST_SUCCEEDED fired for nameplate1: Onyxia's Wing Buffet (18500) [Level:-1]", SUCCEEDED]
        repaired, count = ocr_logs._repair_missing_timestamp_prefixes(lines)
        self.assertEqual(count, 1)
        self.assertTrue(repaired[1].startswith("19.25: UNIT_SPELLCAST_SUCCEEDED"))

    def test_rows_borrow_from_siblings_of_the_same_cast(self):
        flame = "UNIT_SPELLCAST_{} fired for {}: Onyxia's Flame Breath (18435) [Level:-1]"
        lines = [
            "19.43: " + flame.format("START", "nameplate1"),
            "21.4: " + flame.format("SUCCEEDED", "nameplate"),
            "21.4: " + flame.format("SUCCEEDED", "focus"),
            "21.44: " + flame.format("STOP", "nameplate1"),
            "3747: CHAT_MSG_MONSTER_YELL: fired: 'Learn your place, mortal!' with sender of Onyxia",
            "37.65: " + START.split(": ", 1)[1],
        ]
        repaired, _ = ocr_logs._repair_unit_event_rows(lines)
        self.assertEqual(repaired[1], "21.44: " + flame.format("SUCCEEDED", "nameplate1"))
        self.assertEqual(repaired[2], "21.44: " + flame.format("SUCCEEDED", "focus"))
        self.assertTrue(repaired[4].startswith("37.47: CHAT_MSG_MONSTER_YELL"))

    def test_ambiguous_rows_are_left_for_the_audit(self):
        # Two nameplates cast the same spell at the same time: the lost number can't be chosen.
        row = "50.00: UNIT_SPELLCAST_START fired for {}: Add's Bolt (1234) [Level:-1]"
        lines = [row.format("nameplate1"), row.format("nameplate"), row.format("nameplate2")]
        repaired, count = ocr_logs._repair_unit_event_rows(lines)
        self.assertEqual((repaired, count), (lines, 0))


class AuditTests(unittest.TestCase):
    def test_clean_rows_have_no_issues(self):
        self.assertEqual(ocr_logs.audit_ocr_lines(["=== p.png ===", START, SUCCEEDED, YELL]), [])

    def test_damaged_rows_are_reported(self):
        lines = [
            "=== p.png ===",
            START.replace("18.23", "18.2"),
            SUCCEEDED.replace("focus", "nameplate"),
            "20.00: UNIT_SPELLCAST_START fired for nameplate1: Onyxia's Wing Buffet [Level:-1]",
            "UNIT_SPELLCAST_STOP fired for nameplate1: Onyxia's Wing Buffet (18500) [Level:-1]",
        ]
        issues = ocr_logs.audit_ocr_lines(lines)
        self.assertEqual(len(issues), 4, issues)
        self.assertTrue(issues[0].startswith("MALFORMED TIMESTAMP"))
        self.assertIn("unit number lost", issues[1])
        self.assertIn("no spell ID", issues[2])
        self.assertTrue(issues[3].startswith("MISSING TIMESTAMP"))


if __name__ == "__main__":
    unittest.main()
