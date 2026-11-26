"""HTTP routes for race registration, lap statistics and judge corrections.

The same operations are exposed under several compatible path styles
(unscoped routes address the single default race; ``/races/{race_id}`` and
``/events/{event_id}`` address an explicit race).
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from .race_store import DEFAULT_RACE_ID, RaceStoreError, store
from .schemas import ReadingInput, ReconcileRequest

router = APIRouter()

_WRAPPER_KEYS = (
    "manual_times",
    "judge_times",
    "manual_measurements",
    "official_times",
    "measurements",
    "manual",
    "裁判实测",
    "裁判实测时刻",
)
_LAP_KEYS = ("judge_lap", "manual_lap", "lap", "lap_number", "圈", "圈次", "圈号")
_TIME_KEYS = ("judge_time_ms", "manual_time_ms", "judge_time", "time_ms", "time", "裁判实测时刻值")


def _first_key(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def extract_manual_document(body: Any) -> Any:
    """Accept wrapper objects, bare lap->time maps, lists, null and empties."""
    if body is None:
        return None
    if isinstance(body, str):
        # An empty string is another "pass empty to withdraw" spelling.
        return None if not body.strip() else body
    if isinstance(body, (list, int, float, bool)):
        return body
    if isinstance(body, dict):
        for key in _WRAPPER_KEYS:
            if key in body:
                value = body[key]
                if isinstance(value, str) and not value.strip():
                    return None
                return value
        lap = _first_key(body, _LAP_KEYS)
        when = _first_key(body, _TIME_KEYS)
        if lap is not None and when is not None:
            return {"lap": lap, "time_ms": when}
        # A bare {"1": 10000, "2": 12000} map (including {}) is a document.
        return body
    raise RaceStoreError(
        422,
        "INVALID_REQUEST_BODY",
        "correction body must be a manual-times document, an array, or empty/null",
    )


async def _parse_json_body(request: Request) -> Any:
    raw = await request.body()
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RaceStoreError(422, "INVALID_JSON", f"request body is not valid JSON: {exc}") from exc


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return None


def _wait_choice(request: Request, body: Any, default: bool) -> bool:
    query_value = _as_bool(request.query_params.get("wait"))
    if query_value is not None:
        return query_value
    if isinstance(body, dict):
        for key in ("wait", "synchronous", "sync"):
            value = _as_bool(body.get(key))
            if value is not None:
                return value if key == "wait" else value
        if "async" in body:
            async_value = _as_bool(body.get("async"))
            if async_value is not None:
                return not async_value
    return default


def _readings_from(request: ReconcileRequest) -> list[int]:
    return [
        reading.time_ms if isinstance(reading, ReadingInput) else reading
        for reading in request.readings_ms
    ]


def _register_response(race_id: str, request: ReconcileRequest) -> dict[str, Any]:
    detail = store.register_runner(
        race_id,
        runner_id=request.runner_id,
        start_time_ms=request.start_time_ms,
        total_laps=request.total_laps,
        min_lap_ms=request.min_lap_ms,  # type: ignore[arg-type]
        max_lap_ms=request.max_lap_ms,  # type: ignore[arg-type]
        readings_ms=_readings_from(request),
        manual_times=request.manual_times,
    )
    # Start from the familiar /verify reconciliation payload so existing
    # response field expectations keep working after registration.
    payload = dict(detail["reconciliation"])
    payload["registered"] = True
    payload["race_id"] = race_id
    payload["runner_id_generated"] = detail.get("runner_id_generated", False)
    payload["runner"] = {
        key: value
        for key, value in detail.items()
        if key not in {"reconciliation"}
    }
    payload["stats_url"] = f"/races/{race_id}/stats"
    return payload


def _correction_response(
    race_id: str, runner_id: str, job: Any, *, status_code: int = 200
) -> JSONResponse:
    record = store.get_runner(race_id, runner_id)
    if job.status == "applied":
        stats = store.get_stats(race_id)
        content: dict[str, Any] = {
            "race_id": race_id,
            "runner_id": runner_id,
            "status": "applied",
            "status_zh": "更正已生效",
            "correction": job.view(),
            "manual_times": record["manual_times"],
            "lap_contributions": record["lap_contributions"],
            "runner": {
                k: v
                for k, v in record.items()
                if k not in {"reconciliation", "lap_contributions", "manual_times"}
            },
            "stats": stats,
        }
        return JSONResponse(status_code=status_code, content=content)

    # queued / processing / error: statistics still reflect the old result.
    content = {
        "race_id": race_id,
        "runner_id": runner_id,
        "status": job.status,
        "status_zh": "更正处理中，统计暂按旧结果" if job.status != "error" else "更正处理报错，统计仍按旧结果",
        "correction": job.view(),
        "stats": store.get_stats(race_id),
    }
    if job.status in {"queued", "processing"}:
        content["poll_url"] = f"/races/{race_id}/runners/{runner_id}/correction"
    return JSONResponse(status_code=status_code, content=content)


# ----------------------------------------------------------------- race CRUD
@router.post("/races", tags=["races"])
@router.post("/events", tags=["races"])
def create_race(body: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = body or {}
    race_id = payload.get("race_id") or payload.get("event_id") or payload.get("id")
    if race_id is None:
        raise RaceStoreError(422, "RACE_ID_REQUIRED", "race_id is required")
    total_laps = payload.get("total_laps", payload.get("laps"))
    return store.create_race(str(race_id), total_laps)


@router.get("/races", tags=["races"])
@router.get("/events", tags=["races"])
def list_races() -> dict[str, Any]:
    races = store.list_races()
    return {"races": races, "count": len(races)}


@router.get("/races/{race_id}", tags=["races"])
@router.get("/events/{race_id}", tags=["races"])
def get_race(race_id: str) -> dict[str, Any]:
    return store.get_race_detail(race_id)


# ------------------------------------------------- registration: race scoped
@router.post("/races/{race_id}/runners", tags=["runners"])
@router.post("/events/{race_id}/runners", tags=["runners"])
@router.post("/api/races/{race_id}/runners", tags=["runners"])
@router.post("/race/{race_id}/runners", tags=["runners"])
def register_scoped(race_id: str, request: ReconcileRequest) -> dict[str, Any]:
    return _register_response(race_id, request)


@router.get("/races/{race_id}/runners", tags=["runners"])
@router.get("/events/{race_id}/runners", tags=["runners"])
@router.get("/api/races/{race_id}/runners", tags=["runners"])
def list_runners_scoped(race_id: str) -> dict[str, Any]:
    runners = store.list_runners(race_id)
    return {"race_id": race_id, "runner_count": len(runners), "runners": runners}


@router.get("/races/{race_id}/runners/{runner_id}", tags=["runners"])
@router.get("/events/{race_id}/runners/{runner_id}", tags=["runners"])
@router.get("/api/races/{race_id}/runners/{runner_id}", tags=["runners"])
def get_runner_scoped(race_id: str, runner_id: str) -> dict[str, Any]:
    return store.get_runner(race_id, runner_id)


# ---------------------------------------------- registration: default race
@router.post("/runners", tags=["runners"])
@router.post("/runners/register", tags=["runners"])
@router.post("/race/runners", tags=["runners"])
@router.post("/api/runners", tags=["runners"])
@router.post("/api/v1/runners", tags=["runners"])
@router.post("/register", tags=["runners"])
@router.post("/race/register", tags=["runners"])
@router.post("/race/reconcile", tags=["runners"])
@router.post("/race/results", tags=["runners"])
def register_default(request: ReconcileRequest) -> dict[str, Any]:
    return _register_response(DEFAULT_RACE_ID, request)


@router.get("/runners", tags=["runners"])
@router.get("/race/runners", tags=["runners"])
@router.get("/api/runners", tags=["runners"])
@router.get("/api/v1/runners", tags=["runners"])
def list_runners_default() -> dict[str, Any]:
    runners = store.list_runners(DEFAULT_RACE_ID)
    return {"race_id": DEFAULT_RACE_ID, "runner_count": len(runners), "runners": runners}


@router.get("/runners/{runner_id}", tags=["runners"])
@router.get("/race/runners/{runner_id}", tags=["runners"])
@router.get("/api/runners/{runner_id}", tags=["runners"])
@router.get("/api/v1/runners/{runner_id}", tags=["runners"])
def get_runner_default(runner_id: str) -> dict[str, Any]:
    return store.get_runner(DEFAULT_RACE_ID, runner_id)


# ---------------------------------------------------------------- statistics
def _stats_response(
    race_id: str, include_runners: bool, lap: int | None = None
) -> dict[str, Any]:
    stats = store.get_stats(race_id, include_runners=include_runners)
    if lap is None:
        return stats

    laps = stats["laps"]
    if not 1 <= lap <= len(laps):
        raise RaceStoreError(
            404,
            "LAP_NOT_FOUND",
            f"lap {lap} is outside total_laps={stats['total_laps']}",
        )
    entry = dict(laps[lap - 1])
    # Keep the race envelope and also expose the lap's fields at top level so
    # both body["sample_count"] and body["laps"][0]["sample_count"] work.
    response = dict(stats)
    response["lap"] = lap
    response["laps"] = [entry]
    response["lap_stats"] = [entry]
    response["by_lap"] = {str(lap): entry}
    response["stats_by_lap"] = {str(lap): entry}
    response.update(entry)
    return response


@router.get("/stats", tags=["lap-statistics"])
@router.get("/stats/laps", tags=["lap-statistics"])
@router.get("/lap-stats", tags=["lap-statistics"])
@router.get("/lap_stats", tags=["lap-statistics"])
@router.get("/lap-statistics", tags=["lap-statistics"])
@router.get("/lap_statistics", tags=["lap-statistics"])
@router.get("/laps/stats", tags=["lap-statistics"])
@router.get("/laps/statistics", tags=["lap-statistics"])
@router.get("/laps-statistics", tags=["lap-statistics"])
@router.get("/race/stats", tags=["lap-statistics"])
@router.get("/race/statistics", tags=["lap-statistics"])
@router.get("/race/lap-stats", tags=["lap-statistics"])
@router.get("/race/lap-statistics", tags=["lap-statistics"])
@router.get("/lap-averages", tags=["lap-statistics"])
@router.get("/average-lap-times", tags=["lap-statistics"])
@router.get("/api/stats", tags=["lap-statistics"])
@router.get("/api/lap-stats", tags=["lap-statistics"])
@router.get("/api/lap-statistics", tags=["lap-statistics"])
@router.get("/api/v1/stats", tags=["lap-statistics"])
@router.get("/api/v1/lap-stats", tags=["lap-statistics"])
@router.get("/api/v1/lap-statistics", tags=["lap-statistics"])
def stats_default(
    include_runners: bool = False, lap: int | None = None
) -> dict[str, Any]:
    return _stats_response(DEFAULT_RACE_ID, include_runners, lap)


@router.get("/stats/laps/{lap}", tags=["lap-statistics"])
@router.get("/lap-stats/{lap}", tags=["lap-statistics"])
def stats_default_single_lap(lap: int, include_runners: bool = False) -> dict[str, Any]:
    return _stats_response(DEFAULT_RACE_ID, include_runners, lap)


@router.get("/races/{race_id}/stats", tags=["lap-statistics"])
@router.get("/races/{race_id}/lap-stats", tags=["lap-statistics"])
@router.get("/races/{race_id}/lap_stats", tags=["lap-statistics"])
@router.get("/races/{race_id}/lap-statistics", tags=["lap-statistics"])
@router.get("/races/{race_id}/statistics", tags=["lap-statistics"])
@router.get("/race/{race_id}/stats", tags=["lap-statistics"])
@router.get("/race/{race_id}/lap-stats", tags=["lap-statistics"])
@router.get("/race/{race_id}/lap-statistics", tags=["lap-statistics"])
@router.get("/events/{race_id}/stats", tags=["lap-statistics"])
@router.get("/events/{race_id}/lap-stats", tags=["lap-statistics"])
@router.get("/events/{race_id}/lap-statistics", tags=["lap-statistics"])
def stats_scoped(
    race_id: str, include_runners: bool = False, lap: int | None = None
) -> dict[str, Any]:
    return _stats_response(race_id, include_runners, lap)


@router.get("/races/{race_id}/stats/laps/{lap}", tags=["lap-statistics"])
@router.get("/races/{race_id}/lap-stats/{lap}", tags=["lap-statistics"])
@router.get("/events/{race_id}/stats/laps/{lap}", tags=["lap-statistics"])
def stats_scoped_single_lap(
    race_id: str, lap: int, include_runners: bool = False
) -> dict[str, Any]:
    return _stats_response(race_id, include_runners, lap)


# --------------------------------------------------------- judge corrections
@router.put("/runners/{runner_id}/manual-times", tags=["corrections"])
@router.put("/runners/{runner_id}/manual_times", tags=["corrections"])
@router.put("/runners/{runner_id}/manual", tags=["corrections"])
@router.put("/runners/{runner_id}/manual-measurements", tags=["corrections"])
@router.put("/runners/{runner_id}/measurements", tags=["corrections"])
@router.put("/runners/{runner_id}/judge-times", tags=["corrections"])
@router.put("/runners/{runner_id}/judge-data", tags=["corrections"])
@router.put("/runners/{runner_id}/judge-measurements", tags=["corrections"])
@router.put("/api/runners/{runner_id}/manual-times", tags=["corrections"])
@router.put("/api/v1/runners/{runner_id}/manual-times", tags=["corrections"])
@router.put("/race/runners/{runner_id}/manual-times", tags=["corrections"])
@router.post("/runners/{runner_id}/manual-times", tags=["corrections"])
@router.post("/runners/{runner_id}/manual_times", tags=["corrections"])
@router.patch("/runners/{runner_id}", tags=["corrections"])
async def replace_manual_default(
    runner_id: str, request: Request, wait: bool = True
) -> JSONResponse:
    body = await _parse_json_body(request)
    document = extract_manual_document(body)
    job, _ = await run_in_threadpool(
        store.replace_manual_times, DEFAULT_RACE_ID, runner_id, document, wait=wait
    )
    return _correction_response(DEFAULT_RACE_ID, runner_id, job)


@router.put("/races/{race_id}/runners/{runner_id}/manual-times", tags=["corrections"])
@router.put("/races/{race_id}/runners/{runner_id}/manual_times", tags=["corrections"])
@router.put("/races/{race_id}/runners/{runner_id}/measurements", tags=["corrections"])
@router.put("/race/{race_id}/runners/{runner_id}/manual-times", tags=["corrections"])
@router.put("/events/{race_id}/runners/{runner_id}/manual-times", tags=["corrections"])
@router.post("/races/{race_id}/runners/{runner_id}/manual-times", tags=["corrections"])
@router.post("/events/{race_id}/runners/{runner_id}/manual-times", tags=["corrections"])
async def replace_manual_scoped(
    race_id: str, runner_id: str, request: Request, wait: bool = True
) -> JSONResponse:
    body = await _parse_json_body(request)
    document = extract_manual_document(body)
    job, _ = await run_in_threadpool(
        store.replace_manual_times, race_id, runner_id, document, wait=wait
    )
    return _correction_response(race_id, runner_id, job)


@router.delete("/runners/{runner_id}/manual-times", tags=["corrections"])
@router.delete("/api/runners/{runner_id}/manual-times", tags=["corrections"])
async def withdraw_manual_default(runner_id: str) -> JSONResponse:
    job, _ = await run_in_threadpool(
        store.replace_manual_times, DEFAULT_RACE_ID, runner_id, None, wait=True
    )
    return _correction_response(DEFAULT_RACE_ID, runner_id, job)


@router.delete("/races/{race_id}/runners/{runner_id}/manual-times", tags=["corrections"])
async def withdraw_manual_scoped(race_id: str, runner_id: str) -> JSONResponse:
    job, _ = await run_in_threadpool(
        store.replace_manual_times, race_id, runner_id, None, wait=True
    )
    return _correction_response(race_id, runner_id, job)


@router.post("/runners/{runner_id}/corrections", tags=["corrections"])
@router.post("/api/runners/{runner_id}/corrections", tags=["corrections"])
async def create_correction_default(
    runner_id: str, request: Request
) -> JSONResponse:
    body = await _parse_json_body(request)
    document = extract_manual_document(body)
    wait = _wait_choice(request, body, default=False)
    job, _ = await run_in_threadpool(
        store.replace_manual_times, DEFAULT_RACE_ID, runner_id, document, wait=wait
    )
    if wait:
        return _correction_response(DEFAULT_RACE_ID, runner_id, job)
    return _correction_response(DEFAULT_RACE_ID, runner_id, job, status_code=202)


@router.post("/races/{race_id}/runners/{runner_id}/corrections", tags=["corrections"])
@router.post("/events/{race_id}/runners/{runner_id}/corrections", tags=["corrections"])
async def create_correction_scoped(
    race_id: str, runner_id: str, request: Request
) -> JSONResponse:
    body = await _parse_json_body(request)
    document = extract_manual_document(body)
    wait = _wait_choice(request, body, default=False)
    job, _ = await run_in_threadpool(
        store.replace_manual_times, race_id, runner_id, document, wait=wait
    )
    if wait:
        return _correction_response(race_id, runner_id, job)
    return _correction_response(race_id, runner_id, job, status_code=202)


@router.get("/runners/{runner_id}/correction", tags=["corrections"])
@router.get("/api/runners/{runner_id}/correction", tags=["corrections"])
def latest_correction_default(runner_id: str) -> dict[str, Any]:
    job = store.get_latest_correction(DEFAULT_RACE_ID, runner_id)
    if job is None:
        raise RaceStoreError(404, "NO_CORRECTION", f"runner {runner_id!r} has no correction yet")
    return job.view()


@router.get("/races/{race_id}/runners/{runner_id}/correction", tags=["corrections"])
async def latest_correction_scoped(race_id: str, runner_id: str) -> dict[str, Any]:
    job = store.get_latest_correction(race_id, runner_id)
    if job is None:
        raise RaceStoreError(404, "NO_CORRECTION", f"runner {runner_id!r} has no correction yet")
    return job.view()


@router.get("/corrections/{job_id}", tags=["corrections"])
def get_correction_job(job_id: str) -> dict[str, Any]:
    return store.get_job(job_id).view()
