"""Request and response models shared by the HTTP API."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, StrictStr


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    caller_id: StrictStr
    role: Literal["teen", "parent", "coach"]
    args: dict[str, Any]


def success(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def failure(code: Literal["forbidden", "not_found", "invalid_request", "needs_clarification"], message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}
