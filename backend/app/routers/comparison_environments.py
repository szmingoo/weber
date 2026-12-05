"""Project configuration for the two environments used by client comparisons."""
import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app.routers.project_config import require_project_config
from app.services.comparison_environment import delete_environment, environment_view, save_environment, select_environments

router = APIRouter(prefix="/api/project-config/comparison-environments", tags=["project-config"], dependencies=[Depends(require_project_config)])


class EnvironmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    source: Literal["private", "public"] = "public"
    hosts: str = Field(default="", max_length=16384)
    version: int = Field(ge=0)


class SelectionIn(BaseModel):
    selected_ids: list[str] = Field(min_length=2, max_length=2)
    version: int = Field(ge=0)


async def mutate(function, *args):
    try:
        return await asyncio.to_thread(function, *args)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("")
async def list_environments(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await asyncio.to_thread(environment_view)


@router.put("/selection")
async def set_selection(payload: SelectionIn):
    return await mutate(select_environments, payload.selected_ids, payload.version)


@router.post("", status_code=201)
async def create_environment(payload: EnvironmentIn):
    return await mutate(save_environment, payload.model_dump())


@router.put("/{identifier}")
async def update_environment(identifier: str, payload: EnvironmentIn):
    return await mutate(save_environment, payload.model_dump(), identifier)


@router.delete("/{identifier}")
async def remove_environment(identifier: str, version: int = Query(ge=0)):
    return await mutate(delete_environment, identifier, version)
