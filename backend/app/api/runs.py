from fastapi import APIRouter, HTTPException, Query, Request, Response, status

from backend.app.db.repositories import RunRepository
from backend.app.models import RunRecord, RunSummary

router = APIRouter(prefix="/runs", tags=["runs"])


@router.get("", response_model=list[RunSummary])
async def list_runs(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[RunSummary]:
    """List recent run traces ordered by most recent start time."""
    run_repo: RunRepository = request.app.state.run_repo
    return await run_repo.list_summaries(limit=limit)


@router.get("/{run_id}", response_model=RunRecord)
async def get_run(run_id: str, request: Request) -> RunRecord:
    """Return one complete run trace record."""
    run_repo: RunRepository = request.app.state.run_repo
    record = await run_repo.get(run_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run not found: {run_id}",
        )
    return record


@router.get("/{run_id}/export")
async def export_run(run_id: str, request: Request) -> Response:
    """Download one run trace as formatted JSON."""
    run_repo: RunRepository = request.app.state.run_repo
    record = await run_repo.get(run_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run not found: {run_id}",
        )
    return Response(
        content=record.model_dump_json(indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="run-{run_id}.json"'
        },
    )
