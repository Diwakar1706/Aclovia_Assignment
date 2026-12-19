"""Handlers for persisted action tools."""

from typing import Any

from app.action_state import ActionError, ActionState
from app.auth import AuthorizationError, Caller, require_student_access
from app.data_store import DataStore


def _validate_args(args: dict[str, Any], required: set[str], types: dict[str, type]) -> None:
    missing = required - args.keys()
    extra = args.keys() - required
    if missing:
        raise ActionError("invalid_request", f"Missing required argument(s): {', '.join(sorted(missing))}.")
    if extra:
        raise ActionError("invalid_request", f"Unexpected argument(s): {', '.join(sorted(extra))}.")
    for name, value in args.items():
        if type(value) is not types[name]:
            raise ActionError("invalid_request", f"Argument '{name}' must be a {types[name].__name__}.")
        if not value.strip():
            raise ActionError("invalid_request", f"Argument '{name}' must not be empty.")
        if name in {"student_id", "session_id", "new_datetime"} and value != value.strip():
            raise ActionError("invalid_request", f"Argument '{name}' must not have surrounding whitespace.")


def reschedule_session(
    store: DataStore,
    caller: Caller,
    state: ActionState,
    args: dict[str, Any],
) -> dict[str, Any]:
    _validate_args(args, {"session_id", "new_datetime"}, {"session_id": str, "new_datetime": str})
    session_id = args["session_id"].strip()
    session = next((row for row in store.records_for("sessions") if row.get("session_id") == session_id), None)
    if session is None:
        raise ActionError("not_found", "Session was not found.")
    try:
        require_student_access(caller, session.get("student_id"))
    except AuthorizationError as exc:
        raise ActionError("not_found", "Session was not found.") from exc

    expected_start = state.session_overrides().get(session_id, session["start"])
    result = state.reschedule_session(session_id, session["student_id"], args["new_datetime"], expected_start)
    return {"session": {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": result["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": session.get("summary_for_family") or None,
    }}


def escalate_to_coach(
    store: DataStore,
    caller: Caller,
    state: ActionState,
    args: dict[str, Any],
) -> dict[str, Any]:
    _validate_args(args, {"student_id", "reason", "summary"}, {
        "student_id": str, "reason": str, "summary": str,
    })
    student_id = args["student_id"].strip()
    require_student_access(caller, student_id)
    student = next((row for row in store.records_for("students") if row["student_id"] == student_id), None)
    if student is None:
        raise ActionError("not_found", "Student was not found.")
    coach_id = student.get("coach_id")
    coach = next((row for row in store.records_for("coaches") if row.get("coach_id") == coach_id), None)
    if coach is None or student_id not in coach.get("student_ids", ()):
        raise ActionError("not_found", "Assigned coach was not found.")
    return state.escalate_to_coach(student_id, coach_id, args["reason"], args["summary"])


def log_feedback(
    store: DataStore,
    caller: Caller,
    state: ActionState,
    args: dict[str, Any],
) -> dict[str, Any]:
    _validate_args(args, {"student_id", "text"}, {"student_id": str, "text": str})
    student_id = args["student_id"].strip()
    require_student_access(caller, student_id)
    return state.log_feedback(student_id, args["text"])


STATEFUL_TOOLS = {
    "reschedule_session": reschedule_session,
    "escalate_to_coach": escalate_to_coach,
    "log_feedback": log_feedback,
}
