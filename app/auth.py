"""Caller resolution and centralized student authorization."""

from dataclasses import dataclass
from typing import Any

from app.data_store import DataStore


@dataclass(frozen=True)
class Caller:
    caller_id: str
    role: str
    student_ids: frozenset[str]


class AuthorizationError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def resolve_caller(store: DataStore, caller_id: str, role: str) -> Caller:
    datasets: dict[str, tuple[str, str]] = {
        "teen": ("students", "student_id"),
        "parent": ("parents", "parent_id"),
        "coach": ("coaches", "coach_id"),
    }
    if role not in datasets:
        raise AuthorizationError("forbidden", "Caller identity is not valid for the supplied role.")
    dataset, id_field = datasets[role]
    identity = next((row for row in store.records_for(dataset) if row.get(id_field) == caller_id), None)
    if identity is None:
        raise AuthorizationError("forbidden", "Caller identity is not valid for the supplied role.")

    if role == "teen":
        student_ids = frozenset({caller_id})
    else:
        student_ids = frozenset(identity.get("student_ids", ()))
    return Caller(caller_id=caller_id, role=role, student_ids=student_ids)


def can_access_student(caller: Caller, student_id: Any) -> bool:
    """Return whether this resolved caller may act for the student."""
    return isinstance(student_id, str) and student_id in caller.student_ids


def require_student_access(caller: Caller, student_id: Any) -> None:
    if not can_access_student(caller, student_id):
        raise AuthorizationError("not_found", "Student was not found.")
