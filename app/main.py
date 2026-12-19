"""FastAPI application foundation for the Alcovia tools."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.action_state import ActionError, ActionLogError, ActionState
from app.auth import AuthorizationError, resolve_caller
from app.data_store import DataStore
from app.schemas import ToolRequest, failure, success
from app.tools import TOOL_NAMES, TOOLS
from app.tools.read_only import READ_TOOLS, ToolError
from app.tools.stateful import STATEFUL_TOOLS


def create_app(
    store: DataStore | None = None,
    action_log_path: Path | None = None,
    *,
    _defer_action_state: bool = False,
) -> FastAPI:
    data_store = store or DataStore()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Defer log validation until startup: importing this module for tests or
        # tooling must not read the repository's default action log.
        if app.state.action_state is None:
            app.state.action_state = ActionState(data_store, action_log_path)
        yield

    app = FastAPI(title="Alcovia Tools", version="0.1.0", lifespan=lifespan)
    app.state.data_store = data_store
    app.state.action_state = None if _defer_action_state else ActionState(data_store, action_log_path)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = ", ".join(".".join(str(part) for part in error["loc"][1:]) for error in exc.errors())
        message = f"Request is missing or malformed: {details or 'invalid JSON body'}."
        return JSONResponse(status_code=200, content=failure("invalid_request", message))

    @app.get("/")
    async def root() -> dict:
        return {
            "name": "Alcovia Tools",
            "status": "ok",
            "docs": "/docs",
            "tools": "/tools",
        }

    @app.get("/tools")
    async def list_tools() -> dict:
        return {"tools": TOOLS}

    @app.post("/tools/{tool_name}")
    async def call_tool(tool_name: str, payload: ToolRequest) -> dict:
        if tool_name not in TOOL_NAMES:
            return failure("invalid_request", "Unknown tool name.")
        try:
            caller = resolve_caller(app.state.data_store, payload.caller_id, payload.role)
        except AuthorizationError as exc:
            return failure(exc.code, exc.message)
        handler = READ_TOOLS.get(tool_name)
        if handler is not None:
            try:
                if tool_name == "list_sessions":
                    data = handler(
                        app.state.data_store,
                        caller,
                        payload.args,
                        app.state.action_state.session_overrides(),
                    )
                else:
                    data = handler(app.state.data_store, caller, payload.args)
                return {"ok": True, "data": data}
            except (AuthorizationError, ToolError) as exc:
                return failure(exc.code, exc.message)
            except ActionLogError as exc:
                return failure("needs_clarification", f"Persisted action state is invalid: {exc}")
        action_handler = STATEFUL_TOOLS.get(tool_name)
        if action_handler is not None:
            try:
                data = action_handler(
                    app.state.data_store,
                    caller,
                    app.state.action_state,
                    payload.args,
                )
                return {"ok": True, "data": data}
            except (AuthorizationError, ActionError) as exc:
                return failure(exc.code, exc.message)
            except ActionLogError as exc:
                return failure("needs_clarification", f"Persisted action state is invalid: {exc}")
        return failure("needs_clarification", "Tool handler is unavailable.")

    @app.post("/reset")
    async def reset() -> dict:
        try:
            app.state.action_state.reset()
        except ActionLogError as exc:
            return failure("needs_clarification", f"Persisted action state is invalid: {exc}")
        return success({})

    return app


app = create_app(_defer_action_state=True)
