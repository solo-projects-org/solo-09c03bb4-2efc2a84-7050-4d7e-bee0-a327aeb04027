from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .race_api import router as race_router
from .race_store import RaceStoreError
from .reconcile import ReconcileInputError, reconcile
from .schemas import ReadingInput, ReconcileRequest

app = FastAPI(
    title="Loop Course Timing Reconciliation API",
    description=(
        "Reconcile one runner's chip readings and optional judge measurements "
        "into complete, strictly increasing lap-crossing sequences; register "
        "runners for a race and query per-lap sample/pending/average statistics."
    ),
    version="1.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RaceStoreError)
async def race_store_error_handler(_request: Request, exc: RaceStoreError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.message, "code": exc.code},
    )


app.include_router(race_router)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", tags=["system"])
def root() -> dict[str, object]:
    return {
        "service": "lap-timing-reconciliation",
        "version": "1.1.0",
        "docs": "/docs",
        "health": "/health",
        "endpoints": [
            "POST /",
            "/verify",
            "/reconcile",
            "/api/reconcile",
            "/api/v1/reconcile",
            "POST /runners",
            "GET /runners",
            "GET /runners/{runner_id}",
            "PUT /runners/{runner_id}/manual-times",
            "POST /runners/{runner_id}/corrections",
            "GET /stats",
            "GET /stats/laps",
            "GET /lap-stats",
            "POST /races",
            "GET /races/{race_id}/stats",
            "POST /races/{race_id}/runners",
            "PUT /races/{race_id}/runners/{runner_id}/manual-times",
        ],
    }


def _run_request(request: ReconcileRequest) -> dict[str, object]:
    readings = [
        reading.time_ms if isinstance(reading, ReadingInput) else reading
        for reading in request.readings_ms
    ]

    try:
        return reconcile(
            runner_id=request.runner_id,
            start_time_ms=request.start_time_ms,
            total_laps=request.total_laps,
            min_lap_ms=request.min_lap_ms,  # type: ignore[arg-type]
            max_lap_ms=request.max_lap_ms,  # type: ignore[arg-type]
            readings_ms=readings,
            manual_times=request.manual_times,
        )
    except ReconcileInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/", tags=["reconciliation"])
@app.post("/verify", tags=["reconciliation"])
@app.post("/reconcile", tags=["reconciliation"])
@app.post("/api/reconcile", tags=["reconciliation"])
@app.post("/api/v1/reconcile", tags=["reconciliation"])
def verify(request: ReconcileRequest) -> dict[str, object]:
    """Verify timing data before the result is stored.

    Returns:
    - ``finish_time_unique`` with ``net_time_ms`` when every feasible complete
      sequence has the same final crossing time;
    - ``multiple_finish_times`` with earliest/latest witness sequences;
    - ``pending_review`` / ``待核`` when no complete sequence exists.

    Every response also carries ``lap_contributions``: for each lap whether
    its duration is identical across all feasible complete sequences, which
    is the criterion used by the race lap statistics.
    """
    return _run_request(request)
