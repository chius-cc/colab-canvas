"""Workflow registry endpoints, including administrator custom imports."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel

from app.auth.deps import get_current_user, require_admin
from app.auth.service import UserRecord
from app.workflows.imported import (
    ImportWorkflowRequest,
    delete_imported_workflow,
    inspect_graph,
    save_imported_workflow,
    validate_graph,
)
from app.workflows.registry import WorkflowRegistry

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


class InspectWorkflowRequest(BaseModel):
    workflow_api: dict[str, Any]


def _registry(request: Request) -> WorkflowRegistry:
    return request.app.state.workflows


@router.get("")
async def list_workflows(
    request: Request,
    user: UserRecord = Depends(get_current_user),
) -> dict:
    registry = _registry(request)
    return {"workflows": registry.list_for_user(is_admin=user.is_admin)}


@router.post("/inspect")
async def inspect_workflow(
    body: InspectWorkflowRequest,
    _admin: UserRecord = Depends(require_admin),
) -> dict[str, Any]:
    return inspect_graph(validate_graph(body.workflow_api))


@router.post("/import", status_code=status.HTTP_201_CREATED)
async def import_workflow(
    body: ImportWorkflowRequest,
    request: Request,
    _admin: UserRecord = Depends(require_admin),
) -> dict[str, Any]:
    workflow = save_imported_workflow(_registry(request), body, replace=body.replace)
    return {"workflow": workflow}


@router.put("/{workflow_id}")
async def replace_workflow(
    workflow_id: str,
    body: ImportWorkflowRequest,
    request: Request,
    _admin: UserRecord = Depends(require_admin),
) -> dict[str, Any]:
    payload = body.model_copy(update={"id": workflow_id, "replace": True})
    workflow = save_imported_workflow(_registry(request), payload, replace=True)
    return {"workflow": workflow}


@router.delete("/{workflow_id}")
async def delete_workflow(
    workflow_id: str,
    request: Request,
    _admin: UserRecord = Depends(require_admin),
) -> dict[str, bool]:
    delete_imported_workflow(_registry(request), workflow_id)
    return {"ok": True}
