"""Focused tests for six-digit identity, ambiguity and local TNF format boundaries."""

import unittest

from dayline_research.adapters.tdx_catalog import CatalogRead, include_day_only_codes, parse_tnf360
from dayline_research.domain.errors import ConfigurationIncomplete
from dayline_research.domain.models import Market
from dayline_research.domain.symbols import (
    AmbiguousCode, CodeCandidate, CodeNotFound, normalize_code, resolve_code,
)


class SixDigitCodes(unittest.TestCase):
    def setUp(self):
        self.stock = CodeCandidate(Market.SZ, "000001", "平安银行", True, "fixture")
        self.index = CodeCandidate(Market.SH, "000001", "上证指数", True, "fixture")

    def test_leading_zero_is_preserved(self):
        self.assertEqual(normalize_code(" 000001 "), "000001")

    def test_reject_integer_prefix_unicode_and_wrong_length(self):
        for code in [1, "sh000001", "sz.000001", "０００００１", "00001", "0000017"]:
            with self.subTest(code=code), self.assertRaises(ConfigurationIncomplete):
                normalize_code(code)

    def test_unique_catalogue_match_needs_no_prefix(self):
        self.assertEqual(resolve_code("000001", [self.stock]).instrument_id, "sz.000001")

    def test_collision_returns_names_instead_of_guessing(self):
        with self.assertRaises(AmbiguousCode) as result:
            resolve_code("000001", [self.index, self.stock])
        self.assertEqual({entry.name for entry in result.exception.candidates}, {"上证指数", "平安银行"})

    def test_saved_choice_resolves_without_changing_code_input(self):
        self.assertEqual(resolve_code("000001", [self.stock, self.index], selected_id="sz.000001"), self.stock)
        with self.assertRaises(ConfigurationIncomplete):
            resolve_code("000001", [self.stock], selected_id="sh.600000")

    def test_missing_day_file_does_not_hide_a_real_collision(self):
        missing = CodeCandidate(Market.SH, "000001", "上证指数", False, "fixture")
        with self.assertRaises(AmbiguousCode):
            resolve_code("000001", [self.stock, missing])

    def test_not_found_and_conflicting_metadata_are_explicit(self):
        with self.assertRaises(CodeNotFound):
            resolve_code("600000", [self.stock])
        conflict = CodeCandidate(Market.SZ, "000001", "不同名称", True, "other-source")
        with self.assertRaises(ConfigurationIncomplete):
            resolve_code("000001", [self.stock, conflict])


class TnfFormatBoundary(unittest.TestCase):
    def test_day_file_missing_from_name_cache_is_not_discarded(self):
        result = include_day_only_codes(CatalogRead((), (), "fixture", 360), Market.SZ,
                                         frozenset({"000001"}))
        self.assertEqual(result.entries[0].instrument_id, "sz.000001")
        self.assertIsNone(result.entries[0].name)
        self.assertEqual(result.entries[0].metadata_source, "day-file-name-only")
        self.assertEqual(len(result.issues), 1)

    def test_existing_catalogue_name_is_not_replaced_by_file_fallback(self):
        item = CodeCandidate(Market.SZ, "000001", "平安银行", True, "fixture")
        result = include_day_only_codes(CatalogRead((item,), (), "fixture", 360), Market.SZ,
                                         frozenset({"000001"}))
        self.assertEqual(result.entries, (item,))
        self.assertFalse(result.issues)

    def test_known_layout_name_and_file_availability(self):
        record = bytearray(360)
        record[:6] = b"600000"
        name = "浦发银行".encode("gb18030")
        record[31:31+len(name)] = name
        result = parse_tnf360(bytes(50) + record, Market.SH, frozenset({"600000"}), "fixture")
        self.assertEqual(result.entries[0].name, "浦发银行")
        self.assertTrue(result.entries[0].day_file_available)
        self.assertIsNone(result.entries[0].kind_hint)
        self.assertFalse(result.issues)

    def test_unknown_or_truncated_layout_fails(self):
        for data in [b"", bytes(50), bytes(50+314), bytes(50+359)]:
            with self.subTest(length=len(data)), self.assertRaises(ConfigurationIncomplete):
                parse_tnf360(data, Market.SH, frozenset(), "fixture")

    def test_invalid_code_does_not_become_a_candidate(self):
        with self.assertRaises(ConfigurationIncomplete):
            parse_tnf360(bytes(50+360), Market.SH, frozenset(), "fixture")

    def test_invalid_name_is_flagged_without_inventing_name(self):
        record = bytearray(360)
        record[:6] = b"600000"
        record[31] = 0xff
        result = parse_tnf360(bytes(50)+record, Market.SH, frozenset(), "fixture")
        self.assertIsNone(result.entries[0].name)
        self.assertEqual(len(result.issues), 1)


if __name__ == "__main__":
    unittest.main()
