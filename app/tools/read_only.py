"""Handlers for the five read-only tools."""

import re
from datetime import date, datetime
from typing import Any

from app.auth import AuthorizationError, Caller, require_student_access
from app.data_store import DataStore


class ToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _validate_args(args: dict[str, Any], required: set[str], optional: set[str], types: dict[str, type]) -> None:
    missing = required - args.keys()
    extra = args.keys() - required - optional
    if missing:
        raise ToolError("invalid_request", f"Missing required argument(s): {', '.join(sorted(missing))}.")
    if extra:
        raise ToolError("invalid_request", f"Unexpected argument(s): {', '.join(sorted(extra))}.")
    for name, value in args.items():
        if name in types and type(value) is not types[name]:
            raise ToolError("invalid_request", f"Argument '{name}' must be a {types[name].__name__}.")


def _student_id(args: dict[str, Any]) -> str:
    value = args["student_id"]
    if not value.strip():
        raise ToolError("invalid_request", "Argument 'student_id' must not be empty.")
    return value


def _plain(value: Any) -> Any:
    if hasattr(value, "items"):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


def list_students(store: DataStore, caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    _validate_args(args, set(), {"name"}, {"name": str})
    query = args.get("name")
    if query is not None and not query.strip():
        raise ToolError("invalid_request", "Argument 'name' must not be empty when supplied.")
    normalized_query = query.strip().casefold() if query is not None else None

    students = []
    for student in store.records_for("students"):
        student_id = student.get("student_id")
        if not isinstance(student_id, str) or student_id not in caller.student_ids:
            continue
        require_student_access(caller, student_id)
        if normalized_query and normalized_query not in student["name"].strip().casefold():
            continue
        students.append({
            "student_id": student_id,
            "name": student["name"],
            "grade": student["grade"],
            "coach_id": student["coach_id"],
            "status": student["status"],
        })
    return {"students": students}


def get_roadmap(store: DataStore, caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    _validate_args(args, {"student_id"}, set(), {"student_id": str})
    student_id = _student_id(args)
    require_student_access(caller, student_id)
    roadmap = next((row for row in store.records_for("roadmaps") if row.get("student_id", "").casefold() == student_id.casefold()), None)
    if roadmap is None:
        raise ToolError("not_found", "Roadmap was not found.")
    return _plain(roadmap)


def _session_datetime(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("session timestamp must include timezone")
    return result


def list_sessions(
    store: DataStore,
    caller: Caller,
    args: dict[str, Any],
    session_overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    _validate_args(args, {"student_id"}, {"status"}, {"student_id": str, "status": str})
    student_id = _student_id(args)
    status_filter = args.get("status")
    if status_filter not in (None, "upcoming", "past"):
        raise ToolError("invalid_request", "Argument 'status' must be 'upcoming', 'past', or omitted.")
    require_student_access(caller, student_id)
    session_overrides = session_overrides or {}

    selected: dict[str, tuple[datetime, Any, str]] = {}
    for session in store.records_for("sessions"):
        if str(session.get("student_id", "")).casefold() != student_id.casefold():
            continue
        session_id = session.get("session_id")
        if session_id in selected:
            continue
        start_value = session_overrides.get(session_id, session["start"])
        start = _session_datetime(start_value)
        if status_filter == "upcoming" and start <= store.now:
            continue
        if status_filter == "past" and start > store.now:
            continue
        selected[session_id] = (start, session, start_value)

    public_sessions = []
    for _, session, start_value in sorted(selected.values(), key=lambda item: item[0]):
        status = session["status"]
        public_sessions.append({
            "session_id": session["session_id"],
            "student_id": session["student_id"],
            "type": session["type"],
            "mentor_name": session["mentor_name"],
            "start": start_value,
            "duration_min": session["duration_min"],
            "status": status,
            "summary": session.get("summary_for_family") or None,
        })
    return {"sessions": public_sessions}


def _progress_date(value: str) -> date:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", value):
        return datetime.strptime(value, "%d/%m/%Y").date()
    raise ValueError("unsupported progress date")


def _request_date(value: str, argument: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ToolError("invalid_request", f"Argument '{argument}' must use YYYY-MM-DD format.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ToolError("invalid_request", f"Argument '{argument}' is not a valid calendar date.") from exc


def get_progress(store: DataStore, caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    _validate_args(args, {"student_id"}, {"from", "to"}, {"student_id": str, "from": str, "to": str})
    student_id = _student_id(args)
    require_student_access(caller, student_id)
    from_date = _request_date(args["from"], "from") if "from" in args else None
    to_date = _request_date(args["to"], "to") if "to" in args else None
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ToolError("invalid_request", "Argument 'from' must be on or before 'to'.")

    entries = []
    for log in store.records_for("progress_logs"):
        if str(log.get("student_id", "")).casefold() != student_id.casefold():
            continue
        entry_date = _progress_date(log["date"])
        if from_date is not None and entry_date < from_date:
            continue
        if to_date is not None and entry_date > to_date:
            continue
        entries.append((entry_date, {
            "log_id": log["log_id"],
            "student_id": student_id,
            "date": entry_date.isoformat(),
            "text": log["text"],
        }))
    entries.sort(key=lambda item: item[0])
    return {"entries": [entry for _, entry in entries]}


_STOP_WORDS = {"a", "an", "and", "are", "can", "do", "does", "for", "how", "i", "is", "it", "my", "of", "on", "the", "to", "what", "when", "where", "who", "with"}


def _terms(value: str) -> set[str]:
    return {term for term in re.findall(r"[a-z0-9]+", value.casefold()) if term not in _STOP_WORDS}


def search_faqs(store: DataStore, caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
    _validate_args(args, {"query"}, set(), {"query": str})
    query = args["query"].strip()
    if not query:
        raise ToolError("invalid_request", "Argument 'query' must not be empty.")
    query_terms = _terms(query)
    if not query_terms:
        raise ToolError("invalid_request", "Argument 'query' must include searchable words.")

    matches = []
    for faq in store.records_for("faqs"):
        audience = faq.get("audience")
        if audience != "all" and not (audience == "internal" and caller.role == "coach"):
            continue
        question_terms = _terms(faq["question"])
        answer_terms = _terms(faq["answer"])
        matched_terms = query_terms & (question_terms | answer_terms)
        overlap = len(matched_terms)
        question_overlap = len(query_terms & question_terms)
        if len(query_terms) == 1:
            # A one-word search is useful only when that term appears in the FAQ question.
            if not question_overlap:
                continue
        elif overlap < 2 or overlap / len(query_terms) < 0.5:
            continue
        score = (overlap / len(query_terms)) + (question_overlap / max(len(query_terms), 1))
        matches.append((score, faq["updated_at"], {
            "faq_id": faq["faq_id"],
            "question": faq["question"],
            "answer": faq["answer"],
            "updated_at": faq["updated_at"],
        }))
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return {"results": [item[2] for item in matches]}


READ_TOOLS = {
    "list_students": list_students,
    "get_roadmap": get_roadmap,
    "list_sessions": list_sessions,
    "get_progress": get_progress,
    "search_faqs": search_faqs,
}
