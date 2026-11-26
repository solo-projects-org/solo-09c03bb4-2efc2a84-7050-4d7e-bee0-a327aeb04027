"""In-memory single-race registry and per-lap statistics.

The store owns:

- races (a default race always exists), each with one consistent
  ``total_laps``;
- runner records.  Registration reuses the original reconciliation request;
- asynchronous-safe judge corrections that replace *all* manual measurements
  of one runner while chip readings stay untouched.

Concurrency contract for corrections
------------------------------------
A correction first marks the runner ``processing`` but keeps serving the last
*applied* reconciliation result for statistics.  Recomputation only touches
that one runner.  On success the new manual document and the new result are
swapped in together; on any error the old result (and old manual document)
remain authoritative for statistics and the correction job is marked
``error``.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .reconcile import ReconcileInputError, normalize_manual_times, reconcile

ComputeFn = Callable[..., dict[str, Any]]

DEFAULT_RACE_ID = "default"


class RaceStoreError(Exception):
    """An error mapped to an HTTP status by the API layer."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass
class CorrectionJob:
    id: str
    race_id: str
    runner_id: str
    status: str = "queued"  # queued | processing | applied | error
    manual_times: dict[int, int] = field(default_factory=dict)
    error: dict[str, str] | None = None
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def view(self) -> dict[str, Any]:
        return {
            "job_id": self.id,
            "race_id": self.race_id,
            "runner_id": self.runner_id,
            "status": self.status,
            "manual_times": {str(k): v for k, v in sorted(self.manual_times.items())},
            "manual_laps": sorted(self.manual_times),
            "error": self.error,
            "created_at_ms": int(self.created_at * 1000),
            "started_at_ms": None if self.started_at is None else int(self.started_at * 1000),
            "finished_at_ms": None if self.finished_at is None else int(self.finished_at * 1000),
            "processing": self.status in {"queued", "processing"},
            "applied": self.status == "applied",
        }


@dataclass
class RunnerRecord:
    runner_id: str
    start_time_ms: int
    total_laps: int
    min_lap_ms: int
    max_lap_ms: int
    readings_ms: list[int]
    applied_manual: dict[int, int]
    applied_result: dict[str, Any]
    registered_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    revision: int = 1
    correction_status: str = "applied"  # applied | processing | error
    last_correction: CorrectionJob | None = None
    last_error: dict[str, str] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def summary(self) -> dict[str, Any]:
        result = self.applied_result
        return {
            "runner_id": self.runner_id,
            "total_laps": self.total_laps,
            "status": result.get("status"),
            "status_zh": result.get("status_zh"),
            "can_store_net_time": result.get("can_store_net_time"),
            "finish_time_ms": result.get("finish_time_ms"),
            "net_time_ms": result.get("net_time_ms"),
            "manual_laps": result.get("manual_laps", sorted(self.applied_manual)),
            "revision": self.revision,
            "correction_status": self.correction_status,
            "last_error": self.last_error,
            "registered_at_ms": int(self.registered_at * 1000),
            "updated_at_ms": int(self.updated_at * 1000),
        }

    def detail(self) -> dict[str, Any]:
        view = self.summary()
        view["manual_times"] = {
            str(lap): when for lap, when in sorted(self.applied_manual.items())
        }
        view["lap_contributions"] = self.applied_result.get("lap_contributions", [])
        view["reconciliation"] = self.applied_result
        view["last_correction"] = (
            self.last_correction.view() if self.last_correction is not None else None
        )
        return view


@dataclass
class Race:
    race_id: str
    total_laps: int | None = None
    created_at: float = field(default_factory=time.time)
    runners: dict[str, RunnerRecord] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def summary(self) -> dict[str, Any]:
        with self.lock:
            return {
                "race_id": self.race_id,
                "total_laps": self.total_laps,
                "runner_count": len(self.runners),
                "created_at_ms": int(self.created_at * 1000),
            }


class RaceStore:
    def __init__(self, *, compute: ComputeFn = reconcile) -> None:
        self._races: dict[str, Race] = {}
        self._jobs: dict[str, CorrectionJob] = {}
        self._lock = threading.RLock()
        self._compute: ComputeFn = compute
        # The single race the unscoped /runners and /stats routes refer to.
        self._races[DEFAULT_RACE_ID] = Race(race_id=DEFAULT_RACE_ID)

    # ------------------------------------------------------------------ races
    def reset(self) -> None:
        """Remove every race/job and restore the empty default race (tests)."""
        with self._lock:
            self._races = {DEFAULT_RACE_ID: Race(race_id=DEFAULT_RACE_ID)}
            self._jobs = {}

    def list_races(self) -> list[dict[str, Any]]:
        with self._lock:
            races = list(self._races.values())
        return [race.summary() for race in races]

    def create_race(self, race_id: str, total_laps: int | None = None) -> dict[str, Any]:
        if not isinstance(race_id, str) or not race_id.strip():
            raise RaceStoreError(422, "INVALID_RACE_ID", "race_id must be a non-empty string")
        if total_laps is not None and (
            not isinstance(total_laps, int) or isinstance(total_laps, bool)
            or not 1 <= total_laps <= 50
        ):
            raise RaceStoreError(422, "INVALID_TOTAL_LAPS", "total_laps must be in [1, 50]")
        with self._lock:
            if race_id in self._races:
                raise RaceStoreError(409, "RACE_ID_EXISTS", f"race {race_id!r} already exists")
            race = Race(race_id=race_id, total_laps=total_laps)
            self._races[race_id] = race
        return race.summary()

    def _get_race(self, race_id: str) -> Race:
        with self._lock:
            race = self._races.get(race_id)
        if race is None:
            raise RaceStoreError(404, "RACE_NOT_FOUND", f"race {race_id!r} does not exist")
        return race

    def get_race_detail(self, race_id: str, *, include_runners: bool = True) -> dict[str, Any]:
        race = self._get_race(race_id)
        stats = self.get_stats(race_id)
        detail = race.summary()
        detail["stats"] = stats
        if include_runners:
            with race.lock:
                detail["runners"] = [record.summary() for record in race.runners.values()]
        return detail

    # ------------------------------------------------------------- registration
    def register_runner(
        self,
        race_id: str,
        *,
        runner_id: Any,
        start_time_ms: int,
        total_laps: int,
        min_lap_ms: int,
        max_lap_ms: int,
        readings_ms: list[int],
        manual_times: Any = None,
    ) -> dict[str, Any]:
        generated_id = False
        if runner_id is None or (isinstance(runner_id, str) and not runner_id.strip()):
            # Registration needs an addressable unique id; invent one when the
            # caller reuses a runner_id-less /verify payload.
            runner_id = f"runner-{uuid.uuid4().hex[:12]}"
            generated_id = True
        else:
            runner_id = str(runner_id)

        try:
            manual = normalize_manual_times(manual_times)
            result = self._compute(
                runner_id=runner_id,
                start_time_ms=start_time_ms,
                total_laps=total_laps,
                min_lap_ms=min_lap_ms,
                max_lap_ms=max_lap_ms,
                readings_ms=readings_ms,
                manual_times=manual,
            )
        except ReconcileInputError as exc:
            raise RaceStoreError(422, "INVALID_RECONCILIATION_REQUEST", str(exc)) from exc

        with self._lock:
            race = self._races.get(race_id)
            if race is None:
                # Implicit creation for POST /races/{id}/runners.
                race = Race(race_id=race_id)
                self._races[race_id] = race

        with race.lock:
            if runner_id in race.runners:
                raise RaceStoreError(
                    409,
                    "RUNNER_ID_EXISTS",
                    f"runner_id {runner_id!r} is already registered in race {race_id!r}",
                )
            if race.total_laps is None:
                race.total_laps = int(total_laps)
            elif race.total_laps != int(total_laps):
                raise RaceStoreError(
                    422,
                    "LAP_COUNT_MISMATCH",
                    f"race {race_id!r} has total_laps={race.total_laps}, "
                    f"but runner {runner_id!r} declares total_laps={total_laps}; "
                    "all runners in one race must use the same total_laps",
                )

            record = RunnerRecord(
                runner_id=runner_id,
                start_time_ms=int(start_time_ms),
                total_laps=int(total_laps),
                min_lap_ms=int(min_lap_ms),
                max_lap_ms=int(max_lap_ms),
                readings_ms=list(readings_ms),
                applied_manual=manual,
                applied_result=result,
            )
            race.runners[runner_id] = record

        detail = record.detail()
        detail["runner_id_generated"] = generated_id
        return detail

    def list_runners(self, race_id: str) -> list[dict[str, Any]]:
        race = self._get_race(race_id)
        with race.lock:
            return [record.summary() for record in race.runners.values()]

    def get_runner(self, race_id: str, runner_id: str) -> dict[str, Any]:
        record = self._get_runner_record(race_id, runner_id)
        return record.detail()

    def _get_runner_record(self, race_id: str, runner_id: str) -> RunnerRecord:
        race = self._get_race(race_id)
        with race.lock:
            record = race.runners.get(str(runner_id))
        if record is None:
            raise RaceStoreError(
                404,
                "RUNNER_NOT_FOUND",
                f"runner {runner_id!r} is not registered in race {race_id!r}",
            )
        return record

    # ------------------------------------------------------------------- stats
    def get_stats(self, race_id: str, *, include_runners: bool = False) -> dict[str, Any]:
        race = self._get_race(race_id)

        with race.lock:
            total_laps = race.total_laps
            runner_count = len(race.runners)
            snapshot = [
                (
                    record.runner_id,
                    record.applied_result,
                    record.correction_status,
                    record.revision,
                )
                for record in race.runners.values()
            ]

        lap_count = total_laps or 0
        durations_by_lap: dict[int, list[int]] = {lap: [] for lap in range(1, lap_count + 1)}
        runner_rows: list[dict[str, Any]] = []
        processing_count = 0
        error_count = 0

        for runner_id, result, correction_status, revision in snapshot:
            if correction_status == "processing":
                processing_count += 1
            elif correction_status == "error":
                error_count += 1

            status_by_lap: dict[int, dict[str, Any]] = {}
            for contribution in result.get("lap_contributions", []):
                lap = int(contribution["lap"])
                status_by_lap[lap] = contribution
                if contribution.get("counted"):
                    durations_by_lap.setdefault(lap, []).append(int(contribution["duration_ms"]))

            if include_runners:
                runner_rows.append(
                    {
                        "runner_id": runner_id,
                        "revision": revision,
                        "correction_status": correction_status,
                        "laps": [
                            {
                                "lap": lap,
                                "counted": status_by_lap.get(lap, {}).get("counted", False),
                                "pending": not status_by_lap.get(lap, {}).get("counted", False),
                                "duration_ms": status_by_lap.get(lap, {}).get("duration_ms"),
                                "reason_code": status_by_lap.get(lap, {}).get("reason_code"),
                            }
                            for lap in range(1, lap_count + 1)
                        ],
                    }
                )

        laps: list[dict[str, Any]] = []
        by_lap: dict[str, dict[str, Any]] = {}
        for lap in range(1, lap_count + 1):
            durations = durations_by_lap.get(lap, [])
            sample_count = len(durations)
            pending_count = runner_count - sample_count
            total_duration = sum(durations)
            if sample_count == 0:
                average: int | float | None = None
                exact: dict[str, int] | None = None
            else:
                exact = {"numerator": total_duration, "denominator": sample_count}
                if total_duration % sample_count == 0:
                    average = total_duration // sample_count
                else:
                    average = total_duration / sample_count

            entry = {
                "lap": lap,
                "lap_number": lap,
                # Primary contract fields.
                "sample_count": sample_count,
                "pending_count": pending_count,
                "average_duration_ms": average,
                # Convenience aliases for different client naming styles.
                "counted_count": sample_count,
                "samples": sample_count,
                "sample_size": sample_count,
                "pending": pending_count,
                "pending_review_count": pending_count,
                "review_count": pending_count,
                "runner_count_for_lap": runner_count,
                "total_duration_ms": total_duration if sample_count else 0,
                "avg_duration_ms": average,
                "average_lap_duration_ms": average,
                "avg_lap_duration_ms": average,
                "average_lap_ms": average,
                "average_time_ms": average,
                "average_ms": average,
                "avg_ms": average,
                "mean_duration_ms": average,
                "mean_ms": average,
                "average": average,
                "average_duration_ms_exact": exact,
                # Chinese field aliases.
                "样本人数": sample_count,
                "待核人数": pending_count,
                "平均耗时_ms": average,
                "平均耗时毫秒": average,
                "平均耗时": average,
            }
            laps.append(entry)
            by_lap[str(lap)] = entry

        stats: dict[str, Any] = {
            "race_id": race_id,
            "total_laps": total_laps,
            "runner_count": runner_count,
            "registered_count": runner_count,
            "sample_runner_count": runner_count,
            "corrections_processing_count": processing_count,
            "corrections_error_count": error_count,
            "laps": laps,
            "lap_stats": laps,
            "by_lap": by_lap,
            "stats_by_lap": by_lap,
            "各圈统计": laps,
            "average_duration_unit": "milliseconds",
            "unit": "ms",
        }
        if include_runners:
            stats["runners"] = runner_rows
        return stats

    # ------------------------------------------------------------- corrections
    def prepare_manual_document(self, manual_times: Any) -> dict[int, int]:
        """Validate/normalize a full replacement manual-measurement document."""
        try:
            return normalize_manual_times(manual_times)
        except ReconcileInputError as exc:
            raise RaceStoreError(422, "INVALID_MANUAL_TIMES", str(exc)) from exc

    def replace_manual_times(
        self,
        race_id: str,
        runner_id: str,
        manual_times: Any,
        *,
        wait: bool = True,
    ) -> tuple[CorrectionJob, RunnerRecord]:
        record = self._get_runner_record(race_id, runner_id)
        new_manual = self.prepare_manual_document(manual_times)

        if any(lap > record.total_laps for lap in new_manual):
            raise RaceStoreError(
                422,
                "INVALID_MANUAL_TIMES",
                f"manual lap must be in [1, {record.total_laps}] for this runner",
            )

        job = CorrectionJob(
            id=uuid.uuid4().hex,
            race_id=race_id,
            runner_id=record.runner_id,
            manual_times=new_manual,
        )
        with self._lock:
            self._jobs[job.id] = job
        record.last_correction = job

        if wait:
            self._execute_correction(job, record)
        else:
            thread = threading.Thread(
                target=self._execute_correction,
                args=(job, record),
                name=f"correction-{job.id[:8]}",
                daemon=True,
            )
            thread.start()

        return job, record

    def _execute_correction(self, job: CorrectionJob, record: RunnerRecord) -> None:
        job.status = "processing"
        job.started_at = time.time()
        with record.lock:
            record.correction_status = "processing"

        try:
            result = self._compute(
                runner_id=record.runner_id,
                start_time_ms=record.start_time_ms,
                total_laps=record.total_laps,
                min_lap_ms=record.min_lap_ms,
                max_lap_ms=record.max_lap_ms,
                readings_ms=record.readings_ms,  # chip readings stay unchanged
                manual_times=job.manual_times,
            )
        except Exception as exc:  # noqa: BLE001 - must retain old stats on error
            error = {
                "code": "CORRECTION_PROCESSING_ERROR",
                "message": f"{type(exc).__name__}: {exc}",
            }
            job.status = "error"
            job.error = error
            job.finished_at = time.time()
            with record.lock:
                # Deliberately do NOT touch applied_manual/applied_result:
                # queries keep using the runner's previous result.
                record.correction_status = "error"
                record.last_error = error
                record.updated_at = time.time()
            return

        # Atomic effective update: manual document + result become visible together.
        with record.lock:
            record.applied_manual = dict(job.manual_times)
            record.applied_result = result
            record.correction_status = "applied"
            record.last_error = None
            record.revision += 1
            record.updated_at = time.time()

        job.status = "applied"
        job.finished_at = time.time()

    def get_job(self, job_id: str) -> CorrectionJob:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise RaceStoreError(404, "CORRECTION_JOB_NOT_FOUND", f"job {job_id!r} does not exist")
        return job

    def get_latest_correction(self, race_id: str, runner_id: str) -> CorrectionJob | None:
        record = self._get_runner_record(race_id, runner_id)
        return record.last_correction


# Module-level singleton used by the HTTP layer.
store = RaceStore()
