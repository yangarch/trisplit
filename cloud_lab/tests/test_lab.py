from __future__ import annotations

import ast
import copy
import json
import random
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from contract import classify, compare_metrics, merge, reference, validate
from lab import export_raw, local_check, local_sql_metrics, prepare, synthetic_batches
from queries import conflict_queries


class LabTests(unittest.TestCase):
    def setUp(self):
        self.initial = synthetic_batches()[0][1]

    def test_all_scenarios_and_independent_sql_reference(self):
        result = local_check(synthetic_batches())
        self.assertEqual(len(result["scenarios"]), 5)
        self.assertFalse(result["cloud_executed"])

    def test_transitive_overlap_and_zero_distance(self):
        rows = {row["activity_id"]: row for row in classify(self.initial)}
        self.assertEqual(rows[1]["duplicate_of_activity_id"], 3)
        self.assertEqual(rows[2]["duplicate_of_activity_id"], 3)
        self.assertFalse(rows[3]["is_duplicate"])
        self.assertFalse(rows[4]["is_duplicate"])

    def test_ties_boundaries_and_input_order(self):
        base = self.initial[0]
        rows = [base, dict(base, activity_id=20),
                dict(base, activity_id=21, start_epoch=base["start_epoch"] + base["elapsed_s"])]
        current = merge({}, reversed(rows))
        actual = classify(current.values())
        self.assertEqual(next(r for r in actual if r["activity_id"] == 20)["duplicate_of_activity_id"], 1)
        self.assertFalse(next(r for r in actual if r["activity_id"] == 21)["is_duplicate"])
        compare_metrics(reference(current), local_sql_metrics(current))

    def test_weighted_swim_and_unknown_pace(self):
        state = {}
        for name, batch in synthetic_batches():
            state = merge(state, batch)
        values = {(r["entity"], r["metric"]): r["value"] for r in reference(state)
                  if r["check_name"] == "swim_monthly"}
        self.assertAlmostEqual(float(values[("2026-01", "pace_s_per_100m")]), 100 * 1400 / 1500)
        self.assertIsNone(values[("2026-02", "pace_s_per_100m")])

    def test_missing_time_stays_null_and_zero_stays_zero(self):
        values = {(r["entity"], r["metric"]): r["value"] for r in reference(merge({}, self.initial))
                  if r["check_name"] == "sport_totals"}
        self.assertIsNone(values[("walking", "moving_h")])
        self.assertEqual(float(values[("other", "moving_h")]), 0)

    def test_atomic_conflicting_versions(self):
        state = merge({}, self.initial)
        before = copy.deepcopy(state)
        with self.assertRaises(ValueError):
            merge(state, [dict(self.initial[1], source_version=2), dict(self.initial[0], distance_m=1)])
        self.assertEqual(state, before)
        with self.assertRaises(ValueError):
            merge({}, [self.initial[0], dict(self.initial[0], distance_m=1)])

    def test_replay_and_stale_replay(self):
        state = merge({}, self.initial)
        self.assertEqual(merge(state, self.initial), state)
        new = merge(state, [dict(self.initial[0], source_version=2, distance_m=111)])
        self.assertEqual(merge(new, self.initial)[1]["distance_m"], 111)

    def test_reject_invalid_contract(self):
        for changes in ({"distance_m": float("nan")}, {"distance_m": -1}, {"activity_id": 1.5},
                        {"moving_s": 100000}, {"start_date_key": "2026-02-30"},
                        {"elapsed_s": 0}, {"source_version": 0}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate(dict(self.initial[0], **changes))

    def test_mutated_missing_extra_duplicate_and_null_metrics_fail(self):
        expected = reference(merge({}, self.initial))
        corrupted = copy.deepcopy(expected)
        corrupted[0]["value"] = "999"
        null_mutation = copy.deepcopy(expected)
        null_index = next(i for i, row in enumerate(expected) if row["value"] is None)
        null_mutation[null_index]["value"] = "0"
        variants = [corrupted, expected[1:], expected + [expected[0]], null_mutation,
                    expected + [dict(expected[0], entity="extra")]]
        for actual in variants:
            with self.subTest(length=len(actual)), self.assertRaises(ValueError):
                compare_metrics(expected, actual)
        uppercase = [{key.upper(): value for key, value in row.items()} for row in expected]
        self.assertEqual(compare_metrics(expected, uppercase), len(expected))

    def test_randomised_overlap_sql_against_graph_oracle(self):
        for seed in range(30):
            rng = random.Random(seed)
            rows = []
            for aid in range(1, 26):
                elapsed = rng.randrange(1, 1800)
                rows.append(dict(self.initial[0], activity_id=aid,
                                 activity_type=rng.choice(["Ride", "Run", "Swim", "OpenWaterSwim", "Yoga"]),
                                 start_epoch=self.initial[0]["start_epoch"] + rng.randrange(0, 7200),
                                 elapsed_s=elapsed, moving_s=rng.randrange(0, elapsed + 1),
                                 distance_m=rng.choice([0, 100, 500, 2000])))
            current = merge({}, rows)
            compare_metrics(reference(current), local_sql_metrics(current))

    def test_sql_conflict_guards_detect_stored_null_and_value_changes(self):
        with sqlite3.connect(":memory:") as db:
            ddl = "(activity_id INTEGER,source_version INTEGER,activity_type TEXT,start_epoch INTEGER,start_date_key TEXT,distance_m REAL,moving_s INTEGER,elapsed_s INTEGER,elev_m REAL)"
            db.execute("CREATE TABLE activities " + ddl)
            db.execute("CREATE TABLE batch " + ddl)
            from contract import FIELDS
            row = dict(self.initial[0], elev_m=None)
            db.execute("INSERT INTO activities VALUES (?,?,?,?,?,?,?,?,?)", [row[k] for k in FIELDS])
            changed = dict(row, elev_m=0)
            db.execute("INSERT INTO batch VALUES (?,?,?,?,?,?,?,?,?)", [changed[k] for k in FIELDS])
            self.assertEqual(len(db.execute(conflict_queries()[1]).fetchall()), 1)
            db.execute("INSERT INTO batch SELECT * FROM activities")
            self.assertEqual(len(db.execute(conflict_queries()[0]).fetchall()), 1)

    def test_generated_notebook_compiles_and_all_scenario_files_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            prepare(out)
            ast.parse((out / "databricks/trisplit_lab.py").read_text())
            for name, _ in synthetic_batches():
                self.assertTrue((out / "snowflake" / f"{name}.sql").exists())
                self.assertTrue((out / "inputs" / f"expected_{name}.csv").exists())
            self.assertIn("row_number()", (out / "snowflake/01_initial.sql").read_text().lower())

    def test_real_export_whitelist_and_no_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "raw"
            raw.mkdir()
            payload = dict(id=99999999999, type="Swim", start_date="2025-01-01T23:00:00Z",
                           start_date_local="2025-01-02T08:00:00Z", distance=1000,
                           moving_time=1000, elapsed_time=2000, name="PRIVATE NAME",
                           start_latlng=[37, 127], description="PRIVATE NOTES")
            (raw / "one.json").write_text(json.dumps(payload))
            export_raw([raw], root / "export", 1)
            output = (root / "export/activities.csv").read_text()
            self.assertNotIn("PRIVATE", output)
            self.assertNotIn("99999999999", output)
            self.assertNotIn("latlng", output)
            self.assertIn("2026-01-02", output)


if __name__ == "__main__":
    unittest.main()
