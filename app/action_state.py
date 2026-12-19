"""Persistent action log and session-reschedule overlay."""

import json
import hashlib
import os
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from app.data_store import DataStore


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _default_log_path() -> Path:
    configured = os.environ.get("ACTION_LOG_PATH")
    if configured:
        return Path(configured)
    if os.environ.get("VERCEL"):
        return Path(tempfile.gettempdir()) / "actions_log.jsonl"
    return PROJECT_ROOT / "actions_log.jsonl"


class ActionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class ActionLogError(RuntimeError):
    """The persisted action log cannot be trusted and must not be replayed."""


class ActionState:
    """Serializes state changes and persists them in actions_log.jsonl."""

    def __init__(self, store: DataStore, log_path: Path | None = None) -> None:
        self.store = store
        self.log_path = Path(log_path) if log_path is not None else _default_log_path()
        self.lock_path = self.log_path.with_suffix(self.log_path.suffix + ".lock")
        self._thread_lock = threading.RLock()
        # Fail closed before serving requests if persisted state is malformed.
        self._read_actions()

    def _initialize_windows_lock_file(self) -> None:
        """Atomically initialize the lock byte while serializing first use."""
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        kernel32.ReleaseMutex.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL

        lock_identity = os.path.normcase(str(self.lock_path.resolve())).encode("utf-8")
        mutex_name = "Local\\AlcoviaActionInit-" + hashlib.sha256(lock_identity).hexdigest()
        mutex = kernel32.CreateMutexW(None, False, mutex_name)
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())

        acquired = False
        try:
            wait_result = kernel32.WaitForSingleObject(mutex, 0xFFFFFFFF)
            if wait_result not in (0x00000000, 0x00000080):  # object signaled or abandoned
                raise ctypes.WinError(ctypes.get_last_error())
            acquired = True

            if not self.lock_path.exists() or self.lock_path.stat().st_size == 0:
                temporary_path: str | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="wb", dir=self.lock_path.parent,
                        prefix=f"{self.lock_path.name}.", suffix=".init", delete=False,
                    ) as temporary:
                        temporary_path = temporary.name
                        temporary.write(b"\0")
                        temporary.flush()
                        os.fsync(temporary.fileno())
                    os.replace(temporary_path, self.lock_path)
                finally:
                    if temporary_path and os.path.exists(temporary_path):
                        os.unlink(temporary_path)
        finally:
            try:
                if acquired and not kernel32.ReleaseMutex(mutex):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                kernel32.CloseHandle(mutex)

    @contextmanager
    def _write_lock(self) -> Iterator[None]:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                # Every process completes this serialized, atomic initialization
                # before opening the file and attempting the byte-range lock.
                self._initialize_windows_lock_file()
            with self._thread_lock, self.lock_path.open("a+b") as lock_file:
                if os.name == "nt":
                    import msvcrt

                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                    try:
                        yield
                    finally:
                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        except ActionLogError:
            raise
        except OSError as exc:
            raise ActionLogError(f"Could not acquire action log lock '{self.lock_path}': {exc}") from exc

    def _read_actions(self) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        try:
            contents = self.log_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ActionLogError(f"Cannot read action log '{self.log_path}': {exc}") from exc
        if contents and not contents.endswith("\n"):
            raise ActionLogError(f"Action log '{self.log_path}' has a truncated final line.")

        def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError(f"duplicate JSON field '{key}'")
                result[key] = value
            return result

        actions: list[dict[str, Any]] = []
        task_ids: set[str] = set()
        feedback_ids: set[str] = set()
        for line_number, line in enumerate(contents.splitlines(), start=1):
            try:
                action = json.loads(line, object_pairs_hook=reject_duplicate_keys)
            except (json.JSONDecodeError, ValueError) as exc:
                raise ActionLogError(f"Invalid action log JSON at line {line_number}: {exc}") from exc
            if not isinstance(action, dict):
                raise ActionLogError(f"Action log line {line_number} must contain a JSON object.")
            self._validate_action(action, line_number)
            if action["action"] == "escalate_to_coach":
                field, seen = "task_id", task_ids
            elif action["action"] == "log_feedback":
                field, seen = "feedback_id", feedback_ids
            else:
                field, seen = None, set()
            if field is not None:
                if action[field] in seen:
                    raise ActionLogError(f"Duplicate {field} '{action[field]}' at line {line_number}.")
                seen.add(action[field])
            actions.append(action)
        return actions

    def _validate_action(self, action: dict[str, Any], line_number: int) -> None:
        schemas = {
            "reschedule_session": ({"action", "session_id", "student_id", "new_datetime"}, {"session_id", "student_id", "new_datetime"}),
            "escalate_to_coach": ({"action", "task_id", "student_id", "coach_id", "reason", "summary"}, {"task_id", "student_id", "coach_id", "reason", "summary"}),
            "log_feedback": ({"action", "feedback_id", "student_id", "text"}, {"feedback_id", "student_id", "text"}),
        }
        action_type = action.get("action")
        if not isinstance(action_type, str) or action_type not in schemas:
            raise ActionLogError(f"Unknown action type {action_type!r} at line {line_number}; refusing to replay the log.")
        expected_fields, required_fields = schemas[action_type]
        if set(action) != expected_fields:
            missing = required_fields - action.keys()
            extra = action.keys() - expected_fields
            problems = []
            if missing:
                problems.append(f"missing fields: {', '.join(sorted(missing))}")
            if extra:
                problems.append(f"unexpected fields: {', '.join(sorted(extra))}")
            raise ActionLogError(f"Invalid {action_type} record at line {line_number} ({'; '.join(problems)}).")
        for field in required_fields:
            value = action[field]
            if not isinstance(value, str) or not value.strip():
                raise ActionLogError(f"Action log line {line_number} field '{field}' must be a non-empty string.")
        if action_type == "reschedule_session":
            try:
                ActionState._parse_datetime(action["new_datetime"])
            except (TypeError, ValueError) as exc:
                raise ActionLogError(f"Action log line {line_number} has an invalid timezone-aware new_datetime.") from exc

        student_id = action["student_id"]
        student = next((
            row for row in self.store.records_for("students")
            if row.get("student_id") == student_id
        ), None)
        if student is None:
            raise ActionLogError(
                f"Action log line {line_number} references unknown student_id '{student_id}'."
            )

        if action_type == "reschedule_session":
            session = next((
                row for row in self.store.records_for("sessions")
                if row.get("session_id") == action["session_id"]
            ), None)
            if session is None:
                raise ActionLogError(
                    f"Action log line {line_number} references unknown session_id '{action['session_id']}'."
                )
            if session.get("student_id") != student_id:
                raise ActionLogError(
                    f"Action log line {line_number} session_id '{action['session_id']}' "
                    f"does not belong to student_id '{student_id}'."
                )
        elif action_type == "escalate_to_coach":
            coach_id = action["coach_id"]
            if coach_id != student.get("coach_id"):
                raise ActionLogError(
                    f"Action log line {line_number} coach_id '{coach_id}' is not assigned "
                    f"to student_id '{student_id}'."
                )
            coach = next((
                row for row in self.store.records_for("coaches")
                if row.get("coach_id") == coach_id
            ), None)
            if coach is None or student_id not in coach.get("student_ids", ()):
                raise ActionLogError(
                    f"Action log line {line_number} does not reference the student's assigned coach."
                )

    def _replace_log(self, actions: list[dict[str, Any]]) -> None:
        temporary_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n", dir=self.log_path.parent,
                prefix=f"{self.log_path.name}.", suffix=".tmp", delete=False,
            ) as temporary:
                temporary_path = temporary.name
                for action in actions:
                    temporary.write(json.dumps(action, ensure_ascii=False, separators=(",", ":")) + "\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_path, self.log_path)
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)

    def _commit(self, build_action: Any) -> dict[str, Any]:
        with self._write_lock():
            actions = self._read_actions()
            action, response = build_action(actions)
            self._replace_log([*actions, action])
            return response

    def session_overrides(self) -> dict[str, str]:
        """Return the latest persisted start time for each rescheduled session."""
        overrides: dict[str, str] = {}
        for action in self._read_actions():
            if action.get("action") == "reschedule_session":
                overrides[action["session_id"]] = action["new_datetime"]
        return overrides

    def reset(self) -> None:
        """Atomically clear valid action history while serializing with writes."""
        with self._write_lock():
            # Do not turn a corrupt log into an apparently clean state.
            self._read_actions()
            self._replace_log([])

    @staticmethod
    def _parse_datetime(value: str) -> datetime:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return parsed

    @staticmethod
    def _next_id(actions: list[dict[str, Any]], field: str, prefix: str) -> str:
        numbers = []
        for action in actions:
            value = action.get(field, "")
            if isinstance(value, str) and value.startswith(prefix):
                suffix = value[len(prefix):]
                if suffix.isdigit():
                    numbers.append(int(suffix))
        return f"{prefix}{max(numbers, default=0) + 1:04d}"

    def reschedule_session(
        self,
        session_id: str,
        student_id: str,
        new_datetime: str,
        expected_start: str,
    ) -> dict[str, Any]:
        base_session = next((
            session for session in self.store.records_for("sessions")
            if session.get("session_id") == session_id
        ), None)
        if base_session is None or base_session.get("student_id") != student_id:
            raise ActionError("not_found", "Session was not found.")
        if base_session.get("status") != "scheduled":
            raise ActionError("invalid_request", "Only scheduled sessions can be rescheduled.")

        try:
            new_start = self._parse_datetime(new_datetime)
        except (TypeError, ValueError) as exc:
            raise ActionError("invalid_request", "new_datetime must be a timezone-aware ISO timestamp.") from exc
        if new_start <= self.store.now:
            raise ActionError("invalid_request", "new_datetime must be in the future.")

        def build(actions: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
            overrides = {
                action["session_id"]: action["new_datetime"]
                for action in actions if action.get("action") == "reschedule_session"
            }
            current_start_value = overrides.get(session_id, base_session["start"])
            if current_start_value != expected_start:
                raise ActionError("invalid_request", "Session changed during this reschedule request; fetch it again and retry.")
            current_start = self._parse_datetime(current_start_value)
            if current_start <= self.store.now:
                raise ActionError("invalid_request", "A session that has already started cannot be rescheduled.")
            if new_start == current_start:
                raise ActionError("invalid_request", "The session is already scheduled for that time.")

            duration = timedelta(minutes=base_session.get("duration_min", 0))
            proposed_end = new_start + duration
            for other in self.store.records_for("sessions"):
                if other.get("student_id") != student_id or other.get("session_id") == session_id:
                    continue
                if other.get("status") == "cancelled":
                    continue
                other_start = self._parse_datetime(overrides.get(other["session_id"], other["start"]))
                other_end = other_start + timedelta(minutes=other.get("duration_min", 0))
                if new_start < other_end and other_start < proposed_end:
                    raise ActionError("invalid_request", "The requested time conflicts with another session.")

            action = {
                "action": "reschedule_session",
                "session_id": session_id,
                "student_id": student_id,
                "new_datetime": new_datetime.strip(),
            }
            return action, {"start": action["new_datetime"]}

        return self._commit(build)

    def escalate_to_coach(self, student_id: str, coach_id: str, reason: str, summary: str) -> dict[str, Any]:
        def build(actions: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
            task_id = self._next_id(actions, "task_id", "T-")
            action = {
                "action": "escalate_to_coach",
                "task_id": task_id,
                "student_id": student_id,
                "coach_id": coach_id,
                "reason": reason.strip(),
                "summary": summary.strip(),
            }
            return action, {
                "task": {
                    "task_id": task_id,
                    "student_id": student_id,
                    "coach_id": coach_id,
                    "reason": reason.strip(),
                }
            }

        return self._commit(build)

    def log_feedback(self, student_id: str, text: str) -> dict[str, Any]:
        def build(actions: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
            feedback_id = self._next_id(actions, "feedback_id", "FB-")
            action = {
                "action": "log_feedback",
                "feedback_id": feedback_id,
                "student_id": student_id,
                "text": text.strip(),
            }
            return action, {"feedback": {"feedback_id": feedback_id, "student_id": student_id}}

        return self._commit(build)
