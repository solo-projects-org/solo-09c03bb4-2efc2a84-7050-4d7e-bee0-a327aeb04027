from __future__ import annotations

import time
import unittest

try:
    from fastapi.testclient import TestClient

    from app.main import app
    from app.race_store import store

    _CLIENT = TestClient(app)
except Exception:  # pragma: no cover
    TestClient = None  # type: ignore[assignment]
    _CLIENT = None


RUNNER_A = {
    "runner_id": "r-a",
    "start_time_ms": 0,
    "total_laps": 2,
    "min_lap_ms": 10000,
    "max_lap_ms": 20000,
    "readings_ms": [10000, 25000],
}
RUNNER_B = {
    "runner_id": "r-b",
    "start_time_ms": 0,
    "total_laps": 2,
    "min_lap_ms": 10000,
    "max_lap_ms": 20000,
    "readings_ms": [10000, 19000, 28000, 37000],
}
RUNNER_C = {
    "runner_id": "r-c",
    "start_time_ms": 0,
    "total_laps": 2,
    "min_lap_ms": 10000,
    "max_lap_ms": 20000,
    "readings_ms": [10000, 999000],
}
RUNNER_D = {
    "runner_id": "r-d",
    "start_time_ms": 0,
    "total_laps": 2,
    "min_lap_ms": 10000,
    "max_lap_ms": 20000,
    "readings_ms": [22000],
    "manual_times": [{"lap": 1, "time_ms": 10000}],
}


@unittest.skipIf(_CLIENT is None, "FastAPI test dependencies are not installed")
class RaceApiTests(unittest.TestCase):
    def setUp(self):
        store.reset()

    def tearDown(self):
        # Leave the module-level singleton empty for any other test module.
        store.reset()

    def _register_demo(self):
        for payload in (RUNNER_A, RUNNER_B, RUNNER_C, RUNNER_D):
            response = _CLIENT.post("/runners", json=payload)
            self.assertEqual(response.status_code, 200, response.text)

    def test_empty_default_stats(self):
        response = _CLIENT.get("/stats")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["race_id"], "default")
        self.assertEqual(body["runner_count"], 0)
        self.assertEqual(body["laps"], [])

    def test_registration_returns_verify_payload_and_stats(self):
        response = _CLIENT.post("/runners", json=RUNNER_A)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["registered"])
        self.assertEqual(body["race_id"], "default")
        self.assertEqual(body["status"], "finish_time_unique")
        self.assertIn("lap_contributions", body)
        self.assertEqual(body["lap_contributions"][0]["duration_ms"], 10000)
        self.assertEqual(body["runner"]["runner_id"], "r-a")

    def test_stats_before_correction_on_all_aliases(self):
        self._register_demo()
        paths = [
            "/stats",
            "/stats/laps",
            "/lap-stats",
            "/lap_stats",
            "/lap-statistics",
            "/laps/stats",
            "/race/stats",
            "/api/stats",
            "/api/lap-stats",
            "/races/default/stats",
            "/races/default/lap-stats",
        ]
        for path in paths:
            with self.subTest(path=path):
                response = _CLIENT.get(path)
                self.assertEqual(response.status_code, 200, response.text)
                laps = response.json()["laps"]
                self.assertEqual(
                    [(l["sample_count"], l["pending_count"]) for l in laps],
                    [(2, 2), (3, 1)],
                    path,
                )
                self.assertEqual(laps[0]["average_duration_ms"], 10000)
                self.assertEqual(laps[1]["average_duration_ms"], 15000)
                self.assertEqual(laps[0]["样本人数"], 2)
                self.assertEqual(laps[0]["待核人数"], 2)

    def test_single_lap_query(self):
        self._register_demo()
        for path in ["/stats?lap=2", "/stats/laps/2", "/lap-stats/2"]:
            with self.subTest(path=path):
                body = _CLIENT.get(path).json()
                self.assertEqual(body["lap"], 2)
                self.assertEqual(body["sample_count"], 3)
                self.assertEqual(body["pending_count"], 1)
                self.assertEqual(body["average_duration_ms"], 15000)
                self.assertEqual(len(body["laps"]), 1)
        self.assertEqual(_CLIENT.get("/stats/laps/9").status_code, 404)

    def test_duplicate_runner_and_lap_mismatch(self):
        self.assertEqual(_CLIENT.post("/runners", json=RUNNER_A).status_code, 200)
        duplicate = _CLIENT.post("/runners", json=RUNNER_A)
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json()["code"], "RUNNER_ID_EXISTS")

        bad = dict(RUNNER_B)
        bad["runner_id"] = "r-z"
        bad["total_laps"] = 3
        mismatch = _CLIENT.post("/runners", json=bad)
        self.assertEqual(mismatch.status_code, 422)
        self.assertEqual(mismatch.json()["code"], "LAP_COUNT_MISMATCH")

    def test_correct_runner_then_withdraw_empty_object(self):
        self._register_demo()

        response = _CLIENT.put(
            "/runners/r-c/manual-times",
            json={"manual_times": [{"lap": 2, "time_ms": 25000}]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "applied")
        laps = body["stats"]["laps"]
        self.assertEqual(
            [(l["sample_count"], l["pending_count"]) for l in laps],
            [(3, 1), (4, 0)],
        )
        self.assertEqual(laps[1]["average_duration_ms"], 15000)

        # Bare lap->time mapping is accepted as the full replacement document.
        response = _CLIENT.put("/runners/r-d/manual-times", json={"1": 10000})
        self.assertEqual(response.status_code, 200, response.text)
        # Same manual as before: unchanged stats.
        self.assertEqual(
            [
                (l["sample_count"], l["pending_count"])
                for l in response.json()["stats"]["laps"]
            ],
            [(3, 1), (4, 0)],
        )

        # Empty object withdraws all manual measurements.
        response = _CLIENT.put("/runners/r-d/manual-times", json={})
        self.assertEqual(response.status_code, 200)
        laps = response.json()["stats"]["laps"]
        self.assertEqual(
            [(l["sample_count"], l["pending_count"]) for l in laps],
            [(2, 2), (3, 1)],
        )
        self.assertEqual(laps[1]["average_duration_ms"], 16000)

    def test_empty_body_and_null_withdraw(self):
        self._register_demo()
        response = _CLIENT.put("/runners/r-d/manual-times", content=b"")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "applied")

        # Re-register D manual then withdraw via explicit null.
        _CLIENT.put("/runners/r-d/manual-times", json={"1": 10000})
        response = _CLIENT.put("/runners/r-d/manual-times", json=None)
        self.assertEqual(response.status_code, 200, response.text)

        response = _CLIENT.delete("/runners/r-d/manual-times")
        self.assertEqual(response.status_code, 200)

    def test_correction_aliases(self):
        self._register_demo()
        for method, path, payload in [
            ("put", "/runners/r-c/manual_times", {"2": 25000}),
        ]:
            # First correction makes C feasible; second call replaces again.
            response = getattr(_CLIENT, method)(path, json={"manual_times": payload})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "applied")

        response = _CLIENT.put(
            "/api/runners/r-c/manual-times",
            json={"manual_times": [{"lap": 2, "time_ms": 25000}]},
        )
        self.assertEqual(response.status_code, 200)
        response = _CLIENT.post(
            "/runners/r-c/manual-times",
            json={"manual_times": [{"lap": 2, "time_ms": 25000}]},
        )
        self.assertEqual(response.status_code, 200)

    def test_invalid_correction_keeps_old_result(self):
        self._register_demo()
        before = _CLIENT.get("/stats").json()["laps"]

        response = _CLIENT.put("/runners/r-a/manual-times", json={"1": "not-an-int"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["code"], "INVALID_MANUAL_TIMES")

        runner = _CLIENT.get("/runners/r-a").json()
        self.assertEqual(runner["revision"], 1)
        self.assertEqual(_CLIENT.get("/stats").json()["laps"], before)

        # Unknown runner -> 404.
        self.assertEqual(
            _CLIENT.put("/runners/nobody/manual-times", json={}).status_code, 404
        )

    def test_no_feasible_sequence_after_correction_marks_all_pending(self):
        _CLIENT.post("/runners", json=RUNNER_A)
        # Replace with a manual time that makes every complete sequence impossible
        # (lap 1 fixed at an unreachable timestamp).
        response = _CLIENT.put(
            "/runners/r-a/manual-times", json={"manual_times": {"1": -999999}}
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["runner"]["status"], "pending_review")
        self.assertTrue(all(x["pending"] for x in body["lap_contributions"]))
        stats = body["stats"]["laps"]
        self.assertEqual(
            [(l["sample_count"], l["pending_count"]) for l in stats],
            [(0, 1), (0, 1)],
        )
        self.assertIsNone(stats[0]["average_duration_ms"])

    def test_async_correction_job_and_poll(self):
        self._register_demo()
        response = _CLIENT.post(
            "/runners/r-c/corrections",
            json={"manual_times": [{"lap": 2, "time_ms": 25000}]},
        )
        self.assertEqual(response.status_code, 202, response.text)
        job = response.json()["correction"]
        self.assertIn(job["status"], {"queued", "processing", "applied"})

        deadline = time.time() + 5
        final = None
        while time.time() < deadline:
            polled = _CLIENT.get(f"/corrections/{job['job_id']}")
            self.assertEqual(polled.status_code, 200)
            final = polled.json()
            if final["status"] in {"applied", "error"}:
                break
            time.sleep(0.02)
        self.assertIsNotNone(final)
        self.assertEqual(final["status"], "applied", final)

        stats = _CLIENT.get("/stats").json()["laps"]
        self.assertEqual(
            [(l["sample_count"], l["pending_count"]) for l in stats],
            [(3, 1), (4, 0)],
        )

        latest = _CLIENT.get("/runners/r-c/correction")
        self.assertEqual(latest.status_code, 200)
        self.assertEqual(latest.json()["status"], "applied")

    def test_scoped_race_flow(self):
        created = _CLIENT.post("/races", json={"race_id": "heat-1", "total_laps": 2})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["total_laps"], 2)
        self.assertEqual(_CLIENT.post("/races", json={"race_id": "heat-1"}).status_code, 409)

        response = _CLIENT.post("/races/heat-1/runners", json=RUNNER_A)
        self.assertEqual(response.status_code, 200, response.text)
        stats = _CLIENT.get("/races/heat-1/stats").json()
        self.assertEqual(stats["runner_count"], 1)
        self.assertEqual(stats["laps"][0]["sample_count"], 1)

        response = _CLIENT.put(
            "/races/heat-1/runners/r-a/manual-times",
            json={"manual_times": {}},
        )
        self.assertEqual(response.status_code, 200)

        detail = _CLIENT.get("/races/heat-1").json()
        self.assertIn("runners", detail)
        self.assertEqual(detail["race_id"], "heat-1")

        self.assertEqual(_CLIENT.get("/races/missing/stats").status_code, 404)

    def test_registration_without_runner_id_is_generated(self):
        payload = {
            "start_time_ms": 0,
            "total_laps": 1,
            "min_lap_ms": 10,
            "max_lap_ms": 20,
            "readings_ms": [15],
        }
        response = _CLIENT.post("/runners", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["runner_id_generated"])
        self.assertTrue(body["runner_id"].startswith("runner-"))
        # The generated id is directly addressable for correction.
        runner_id = body["runner_id"]
        got = _CLIENT.get(f"/runners/{runner_id}")
        self.assertEqual(got.status_code, 200)

    def test_chinese_registration_keys(self):
        payload = {
            "跑者编号": "zh-1",
            "起跑时刻": 0,
            "总圈数": 2,
            "单圈耗时闭区间": [10, 20],
            "读数时刻": [10, 20],
        }
        response = _CLIENT.post("/runners", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["runner_id"], "zh-1")
        stats = _CLIENT.get("/stats").json()
        self.assertEqual(stats["runner_count"], 1)
        self.assertEqual(stats["laps"][1]["average_duration_ms"], 10)

    def test_verify_endpoint_still_works_and_reports_contributions(self):
        response = _CLIENT.post(
            "/verify",
            json={
                "start_time_ms": 0,
                "total_laps": 1,
                "min_lap_ms": 10,
                "max_lap_ms": 20,
                "readings_ms": [11],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "finish_time_unique")
        self.assertTrue(body["lap_contributions"][0]["counted"])


if __name__ == "__main__":
    unittest.main()
