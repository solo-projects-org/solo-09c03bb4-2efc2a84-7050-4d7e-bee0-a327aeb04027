from __future__ import annotations

import itertools
import random
import threading
import time
import unittest

from app.race_store import RaceStore
from app.reconcile import reconcile


def brute_force_durations(start, n, low, high, readings, manual):
    uniq = sorted(set(readings))
    layers = [[manual[k]] if k in manual else uniq for k in range(1, n + 1)]
    durations = {lap: set() for lap in range(1, n + 1)}
    any_sequence = False
    for seq in itertools.product(*layers):
        prev = start
        ok = True
        for cur in seq:
            if cur <= prev or not (low <= cur - prev <= high):
                ok = False
                break
            prev = cur
        if not ok:
            continue
        any_sequence = True
        points = [start, *seq]
        for lap in range(1, n + 1):
            durations[lap].add(points[lap] - points[lap - 1])
    return any_sequence, durations


class LapContributionTests(unittest.TestCase):
    def test_random_cases_match_brute_force(self):
        rng = random.Random(99173)
        checked = 0
        for case in range(400):
            n = rng.randint(1, 5)
            low = rng.randint(0, 4)
            high = low + rng.randint(0, 6)
            start = rng.randint(0, 3)
            readings = [rng.randint(start, start + n * (high + 2)) for _ in range(8)]
            manual = {}
            if rng.random() < 0.45:
                lap = rng.randint(1, n)
                manual[lap] = (
                    rng.choice(readings)
                    if readings and rng.random() < 0.7
                    else rng.randint(start, start + n * high)
                )

            with self.subTest(case=case):
                result = reconcile(
                    start_time_ms=start,
                    total_laps=n,
                    min_lap_ms=low,
                    max_lap_ms=high,
                    readings_ms=readings,
                    manual_times=manual,
                )
                any_sequence, durations = brute_force_durations(
                    start, n, low, high, readings, manual
                )
                contributions = result["lap_contributions"]
                self.assertEqual(len(contributions), n)

                for lap in range(1, n + 1):
                    entry = contributions[lap - 1]
                    checked += 1
                    if not any_sequence:
                        self.assertFalse(entry["counted"])
                        self.assertIsNone(entry["duration_ms"])
                        self.assertEqual(entry["reason_code"], "NO_FEASIBLE_COMPLETE_SEQUENCE")
                        continue
                    values = durations[lap]
                    self.assertEqual(entry["counted"], len(values) == 1, (case, lap, values))
                    if len(values) == 1:
                        self.assertEqual(entry["duration_ms"], next(iter(values)))
                        self.assertFalse(entry["pending"])
                    else:
                        self.assertIsNone(entry["duration_ms"])
                        self.assertEqual(
                            entry["reason_code"], "LAP_DURATION_NOT_UNIQUE"
                        )
        self.assertGreater(checked, 0)

    def test_both_endpoints_vary_but_duration_is_constant(self):
        # Exactly two complete sequences: [10,28] and [19,37].
        # Lap 1 duration varies (10 vs 19); lap 2 duration is always 18.
        result = reconcile(
            start_time_ms=0,
            total_laps=2,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[10, 19, 28, 37],
        )
        laps = result["lap_contributions"]
        self.assertFalse(laps[0]["counted"])
        self.assertIsNone(laps[0]["duration_ms"])
        self.assertTrue(laps[0]["pending"])
        self.assertTrue(laps[1]["counted"])
        self.assertEqual(laps[1]["duration_ms"], 18)
        self.assertFalse(laps[1]["pending"])

    def test_no_sequence_marks_every_lap_pending(self):
        result = reconcile(
            start_time_ms=0,
            total_laps=3,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[10, 999],
        )
        self.assertEqual(result["status"], "pending_review")
        self.assertEqual(len(result["lap_contributions"]), 3)
        for entry in result["lap_contributions"]:
            self.assertFalse(entry["counted"])
            self.assertTrue(entry["pending"])
            self.assertIsNone(entry["duration_ms"])

    def test_single_runner_unique_durations_count(self):
        result = reconcile(
            start_time_ms=0,
            total_laps=2,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[10, 25],
        )
        self.assertEqual(
            [(x["counted"], x["duration_ms"]) for x in result["lap_contributions"]],
            [(True, 10), (True, 15)],
        )


DEMO_RUNNERS = [
    {
        "runner_id": "r-a",
        "start_time_ms": 0,
        "total_laps": 2,
        "min_lap_ms": 10000,
        "max_lap_ms": 20000,
        "readings_ms": [10000, 25000],
    },
    {
        "runner_id": "r-b",
        "start_time_ms": 0,
        "total_laps": 2,
        "min_lap_ms": 10000,
        "max_lap_ms": 20000,
        "readings_ms": [10000, 19000, 28000, 37000],
    },
    {
        "runner_id": "r-c",
        "start_time_ms": 0,
        "total_laps": 2,
        "min_lap_ms": 10000,
        "max_lap_ms": 20000,
        "readings_ms": [10000, 999000],
    },
    {
        "runner_id": "r-d",
        "start_time_ms": 0,
        "total_laps": 2,
        "min_lap_ms": 10000,
        "max_lap_ms": 20000,
        "readings_ms": [22000],
        "manual_times": [{"lap": 1, "time_ms": 10000}],
    },
]


class StoreStatsTests(unittest.TestCase):
    def setUp(self):
        self.store = RaceStore()
        for payload in DEMO_RUNNERS:
            self.store.register_runner("default", **payload)

    def test_aggregation_before_correction(self):
        stats = self.store.get_stats("default")
        self.assertEqual(stats["runner_count"], 4)
        self.assertEqual(stats["total_laps"], 2)
        first, second = stats["laps"]
        self.assertEqual((first["sample_count"], first["pending_count"]), (2, 2))
        self.assertEqual(first["average_duration_ms"], 10000)
        self.assertEqual((second["sample_count"], second["pending_count"]), (3, 1))
        self.assertEqual(second["average_duration_ms"], 15000)

    def test_average_null_without_samples(self):
        store = RaceStore()
        store.create_race("empty", total_laps=2)
        stats = store.get_stats("empty")
        self.assertEqual(len(stats["laps"]), 2)
        for lap in stats["laps"]:
            self.assertEqual(lap["sample_count"], 0)
            self.assertEqual(lap["pending_count"], 0)
            self.assertIsNone(lap["average_duration_ms"])

        # A registered no-solution runner yields one pending count per lap.
        store.register_runner(
            "dead",
            runner_id="x",
            start_time_ms=0,
            total_laps=1,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[999],
        )
        stats = store.get_stats("dead")
        lap1 = stats["laps"][0]
        self.assertEqual((lap1["sample_count"], lap1["pending_count"]), (0, 1))
        self.assertIsNone(lap1["average_duration_ms"])

    def test_non_integer_average_is_fractional(self):
        store = RaceStore()
        for i, duration_finish in enumerate([10, 11]):
            store.register_runner(
                "default",
                runner_id=f"r{i}",
                start_time_ms=0,
                total_laps=1,
                min_lap_ms=0,
                max_lap_ms=100,
                readings_ms=[duration_finish],
            )
        stats = store.get_stats("default")
        lap1 = stats["laps"][0]
        self.assertEqual(lap1["sample_count"], 2)
        self.assertEqual(lap1["average_duration_ms"], 10.5)
        self.assertEqual(
            lap1["average_duration_ms_exact"], {"numerator": 21, "denominator": 2}
        )

        # 31 / 3 is repeating; raw float plus exact fraction is exposed.
        store2 = RaceStore()
        for i, duration_finish in enumerate([10, 10, 11]):
            store2.register_runner(
                "default",
                runner_id=f"q{i}",
                start_time_ms=0,
                total_laps=1,
                min_lap_ms=0,
                max_lap_ms=100,
                readings_ms=[duration_finish],
            )
        lap1 = store2.get_stats("default")["laps"][0]
        self.assertAlmostEqual(lap1["average_duration_ms"], 31 / 3)
        self.assertEqual(
            lap1["average_duration_ms_exact"], {"numerator": 31, "denominator": 3}
        )

    def test_correction_then_withdraw_update_stats(self):
        job, _ = self.store.replace_manual_times(
            "default", "r-c", [{"lap": 2, "time_ms": 25000}], wait=True
        )
        self.assertEqual(job.status, "applied")
        stats = self.store.get_stats("default")
        first, second = stats["laps"]
        self.assertEqual((first["sample_count"], first["pending_count"]), (3, 1))
        self.assertEqual(first["average_duration_ms"], 10000)
        self.assertEqual((second["sample_count"], second["pending_count"]), (4, 0))
        self.assertEqual(second["average_duration_ms"], 15000)

        # Empty document withdraws all manual measurements; D becomes infeasible.
        job, record = self.store.replace_manual_times("default", "r-d", {}, wait=True)
        self.assertEqual(job.status, "applied")
        self.assertEqual(record.applied_manual, {})
        stats = self.store.get_stats("default")
        first, second = stats["laps"]
        self.assertEqual((first["sample_count"], first["pending_count"]), (2, 2))
        self.assertEqual(first["average_duration_ms"], 10000)
        self.assertEqual((second["sample_count"], second["pending_count"]), (3, 1))
        self.assertEqual(second["average_duration_ms"], 16000)

    def test_failed_processing_keeps_old_result(self):
        class FlakyCompute:
            def __init__(self):
                self.fail = False

            def __call__(self, **kwargs):
                if self.fail:
                    raise RuntimeError("boom")
                return reconcile(**kwargs)

        compute = FlakyCompute()
        store = RaceStore(compute=compute)
        store.register_runner("default", **dict(DEMO_RUNNERS[0]))
        before = store.get_stats("default")
        before_laps = before["laps"]
        compute.fail = True
        job, record = store.replace_manual_times("default", "r-a", {}, wait=True)
        self.assertEqual(job.status, "error")
        self.assertEqual(job.error["code"], "CORRECTION_PROCESSING_ERROR")
        self.assertEqual(record.correction_status, "error")
        self.assertEqual(record.revision, 1)
        # Old result still drives the per-lap statistics.
        after_error = store.get_stats("default")
        self.assertEqual(after_error["laps"], before_laps)
        self.assertEqual(after_error["runner_count"], before["runner_count"])
        self.assertEqual(after_error["corrections_error_count"], 1)

        compute.fail = False
        job, _ = store.replace_manual_times("default", "r-a", {}, wait=True)
        self.assertEqual(job.status, "applied")
        self.assertEqual(store.get_runner("default", "r-a")["revision"], 2)

    def test_processing_window_serves_old_stats(self):
        entered = threading.Event()
        release = threading.Event()

        class GatedCompute:
            armed = False

            def __call__(self, **kwargs):
                if self.armed and kwargs.get("runner_id") == "r-c":
                    entered.set()
                    if not release.wait(timeout=5):
                        raise RuntimeError("test gate timeout")
                return reconcile(**kwargs)

        compute = GatedCompute()
        store = RaceStore(compute=compute)
        for payload in DEMO_RUNNERS:
            store.register_runner("default", **payload)

        before = store.get_stats("default")
        before_laps = before["laps"]
        compute.armed = True
        job, record = store.replace_manual_times(
            "default", "r-c", [{"lap": 2, "time_ms": 25000}], wait=False
        )
        self.assertTrue(entered.wait(timeout=2), "correction thread did not start")

        # While recomputation is in flight: processing flag, old statistics.
        self.assertEqual(job.status, "processing")
        self.assertEqual(record.correction_status, "processing")
        during = store.get_stats("default")
        self.assertEqual(during["corrections_processing_count"], 1)
        self.assertEqual(
            [(l["sample_count"], l["pending_count"]) for l in during["laps"]],
            [(2, 2), (3, 1)],
        )
        self.assertEqual(during["laps"], before_laps)

        release.set()
        deadline = time.time() + 5
        while time.time() < deadline:
            job = store.get_job(job.id)
            if job.status in {"applied", "error"}:
                break
            time.sleep(0.02)
        self.assertEqual(job.status, "applied")
        after = store.get_stats("default")
        self.assertEqual(
            [(l["sample_count"], l["pending_count"]) for l in after["laps"]],
            [(3, 1), (4, 0)],
        )

    def test_duplicate_and_lap_mismatch(self):
        with self.assertRaises(Exception) as ctx:
            self.store.register_runner("default", **DEMO_RUNNERS[0])
        self.assertEqual(ctx.exception.status_code, 409)

        bad = dict(DEMO_RUNNERS[0])
        bad["runner_id"] = "r-z"
        bad["total_laps"] = 9
        with self.assertRaises(Exception) as ctx:
            self.store.register_runner("default", **bad)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.code, "LAP_COUNT_MISMATCH")


if __name__ == "__main__":
    unittest.main()
