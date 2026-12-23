#!/usr/bin/env python3
"""Synthetic-source regression tests for the Gen 1 progression extractor."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from extract import gen1_progression  # noqa: E402


EVENT_CONSTANTS = """; wEventFlags bit flags
	const_def
	const EVENT_ONE
	const EVENT_TWO
	const_skip
	const EVENT_THREE
	const_next $20
DEF NUM_EVENTS EQU const_value
"""

WRAM = """wGameProgressFlags::
wTestCurScript:: db
wAliasedTestCurScript:: ; overload
wTest2CurScript:: db
	ds 2
wGameProgressFlagsEnd::
"""

SCRIPT = """Test_Script:
	ld hl, Test_ScriptPointers
	ld a, [wTestCurScript]
	jp CallFunctionInTable

Test_ScriptPointers:
	def_script_pointers
	dw_const TestDefaultScript, SCRIPT_TEST_DEFAULT
	dw_const TestNextScript,    SCRIPT_TEST_NEXT
	dw_const TestNoopScript,    SCRIPT_TEST_NOOP

TestDefaultScript:
	CheckEvent EVENT_ONE
	ret z
	SetEvent EVENT_TWO
	ld a, SCRIPT_TEST_NEXT
	ld [wTestCurScript], a
	ret

TestNextScript:
	ld a, SCRIPT_TEST_NOOP
	jp TestSetScript

TestSetDefault:
	xor a
TestSetScript:
	ld [wTestCurScript], a
	ret

TestNoopScript:
	ret

TestTrainerHeaders:
	def_trainers 1
	trainer EVENT_THREE, 2, BeforeText, EndText, AfterText
	db -1

Test_TextPointers:
	def_text_pointers
	dw_const TestText, TEXT_TEST_TEST

BeforeText:
	text_end
EndText:
	text_end
AfterText:
	text_end
TestText:
	text_end
"""


class Gen1ProgressionTest(unittest.TestCase):
    def make_fixture(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        for directory in ("constants", "ram", "scripts"):
            (root / directory).mkdir()
        (root / "constants" / "event_constants.asm").write_text(EVENT_CONSTANTS)
        (root / "ram" / "wram.asm").write_text(WRAM)
        (root / "scripts" / "Test.asm").write_text(SCRIPT)
        return root

    def test_extracts_layout_tables_writes_and_implicit_trainer_event(self):
        root = self.make_fixture()
        model = gen1_progression.extract_game(root)

        progress = model["progressVariables"]
        self.assertEqual(progress["byteWidth"], 4)
        self.assertEqual(progress["labelCount"], 3)
        self.assertEqual(progress["storageCount"], 2)
        self.assertEqual(progress["variables"]["wAliasedTestCurScript"]["aliasOf"], "wTest2CurScript")

        entries = model["scriptTables"]["Test_ScriptPointers"]["entries"]
        self.assertEqual([entry["symbol"] for entry in entries], [
            "SCRIPT_TEST_DEFAULT", "SCRIPT_TEST_NEXT", "SCRIPT_TEST_NOOP"])
        self.assertEqual(len(entries), 3)
        self.assertNotIn("TEXT_TEST_TEST", model["scriptConstants"])

        setter_write = next(
            write for write in model["writes"] if write["scope"] == "TestSetScript")
        self.assertIn("possibleValues", setter_write)
        self.assertEqual(
            {value["value"] for value in setter_write["possibleValues"]},
            {2})

        trainer_effects = [
            effect for effect in model["eventEffects"]
            if effect["macro"] == "trainer-header" and effect["event"] == "EVENT_THREE"]
        self.assertEqual(len(trainer_effects), 1)
        self.assertEqual(trainer_effects[0]["op"], "set")

        variable = model["summary"]["variables"]["wTestCurScript"]
        self.assertEqual(variable["writes"], 2)
        self.assertIn(2, variable["reachableStates"])

    def test_raw_dw_script_table_is_captured_without_inventing_script_constant(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        for directory in ("constants", "ram", "scripts"):
            (root / directory).mkdir()
        (root / "constants" / "event_constants.asm").write_text(EVENT_CONSTANTS)
        (root / "ram" / "wram.asm").write_text(WRAM)
        (root / "scripts" / "Raw.asm").write_text(
            "Raw_ScriptPointers:\n"
            "	dw RawScript1\n"
            "\n"
            "RawScript1:\n"
            "	ret\n")
        _, tables = gen1_progression.parse_script_tables(root)
        entries = tables["Raw_ScriptPointers"]["entries"]
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["synthetic"])
        self.assertEqual(entries[0]["target"], "RawScript1")


if __name__ == "__main__":
    unittest.main()
