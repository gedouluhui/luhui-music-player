"""Bounded smart-playlist rule validation and parameterized SQL compilation."""
from __future__ import annotations

import math
import unittest

from sp.rules import FIELD_SPECS, RuleError, compile_rule, validate_rule


class TestRules(unittest.TestCase):
    def test_nested_boolean_rule_compiles_to_parameters(self):
        rule = {"op": "and", "rules": [
            {"field": "artist", "op": "contains", "value": "周"},
            {"field": "year", "op": "gte", "value": 2000},
        ]}
        sql, args = compile_rule(validate_rule(rule))
        self.assertIn("AND", sql)
        self.assertEqual(args, ["%周%", 2000])
        self.assertIn("t.artist", sql)
        self.assertIn("t.year", sql)

    def test_or_not_and_in_are_supported(self):
        rule = {"op": "or", "rules": [
            {"op": "not", "rule": {"field": "favorite", "op": "eq", "value": True}},
            {"field": "genre", "op": "in", "value": ["Rock", "Jazz"]},
        ]}
        sql, args = compile_rule(validate_rule(rule))
        self.assertIn("OR", sql)
        self.assertIn("NOT", sql)
        self.assertIn("EXISTS", sql)
        self.assertEqual(args, [True, "Rock", "Jazz"])

    def test_unknown_field_and_extra_keys_are_rejected(self):
        with self.assertRaises(RuleError):
            validate_rule({"field": "title; DROP TABLE tracks", "op": "eq", "value": "x"})
        with self.assertRaises(RuleError):
            validate_rule({"field": "title", "op": "eq", "value": "x", "sql": "OR 1=1"})
        with self.assertRaises(RuleError):
            validate_rule({"op": "and", "rules": [], "extra": 1})

    def test_depth_node_count_and_child_count_are_bounded(self):
        deep = {"field": "title", "op": "eq", "value": "x"}
        for _ in range(10):
            deep = {"op": "not", "rule": deep}
        with self.assertRaises(RuleError):
            validate_rule(deep)
        with self.assertRaises(RuleError):
            validate_rule({"op": "and", "rules": [
                {"field": "title", "op": "eq", "value": "x"}
                for _ in range(9)
            ]})
        wide = {"op": "or", "rules": [
            {"field": "title", "op": "eq", "value": str(i)}
            for i in range(40)
        ]}
        with self.assertRaises(RuleError):
            validate_rule(wide)

    def test_like_wildcards_are_escaped(self):
        sql, args = compile_rule(validate_rule(
            {"field": "title", "op": "contains", "value": "100%_real"}))
        self.assertEqual(args, [r"%100\%\_real%"])
        self.assertIn("ESCAPE", sql)

    def test_nonfinite_numbers_and_bad_in_values_are_rejected(self):
        for value in (math.nan, math.inf, -math.inf):
            with self.assertRaises(RuleError):
                validate_rule({"field": "duration", "op": "gt", "value": value})
        for value in ([], "Rock", list(range(65))):
            with self.assertRaises(RuleError):
                validate_rule({"field": "genre", "op": "in", "value": value})

    def test_null_operators_do_not_require_values(self):
        for op in ("is_null", "not_null"):
            rule = validate_rule({"field": "album", "op": op})
            sql, args = compile_rule(rule)
            self.assertIn("IS NULL" if op == "is_null" else "IS NOT NULL", sql)
            self.assertEqual(args, [])

    def test_favorite_and_play_count_use_fixed_subqueries(self):
        sql, args = compile_rule(validate_rule({"op": "and", "rules": [
            {"field": "favorite", "op": "eq", "value": True},
            {"field": "play_count", "op": "gte", "value": 2},
        ]}))
        self.assertIn("favorites", sql)
        self.assertIn("plays", sql)
        self.assertEqual(args, [True, 2])

    def test_field_specs_cover_the_first_slice(self):
        self.assertEqual(set(FIELD_SPECS), {
            "title", "artist", "album", "album_artist", "genre", "year",
            "duration", "bitrate", "sample_rate", "added_at", "favorite", "play_count",
        })


if __name__ == "__main__":
    unittest.main(verbosity=2)
