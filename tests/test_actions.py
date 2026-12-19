from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier
from multiprocessing import get_context

from fastapi.testclient import TestClient
import pytest

from app import action_state as action_state_module
from app.action_state import ActionError, ActionLogError, ActionState
from app.data_store import DataStore
from app.main import create_app


def make_client(log_path: Path) -> TestClient:
    return TestClient(create_app(DataStore(), log_path))


def call(client: TestClient, tool: str, caller_id: str, role: str, args: dict) -> dict:
    response = client.post(f"/tools/{tool}", json={"caller_id": caller_id, "role": role, "args": args})
    assert response.status_code == 200
    return response.json()


def read_log(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _windows_first_write_worker(log_path: str, start_event, results, worker_id: int) -> None:
    try:
        path = Path(log_path)
        client = make_client(path)
        lock_path = path.with_suffix(path.suffix + ".lock")
        results.put(("ready", not lock_path.exists()))
        if not start_event.wait(timeout=45):
            raise TimeoutError("test start event was not set")
        response = client.post("/tools/log_feedback", json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "text": f"Concurrent first write {worker_id}."},
        })
        results.put(("response", response.status_code, response.json()))
        client.close()
    except BaseException as exc:
        results.put(("exception", type(exc).__name__, str(exc)))


def test_reschedule_authorized_teen_parent_and_coach(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        teen = call(client, "reschedule_session", "ST001", "teen", {
            "session_id": "S001", "new_datetime": "2026-12-22T20:00:00+05:30",
        })
        parent = call(client, "reschedule_session", "P014", "parent", {
            "session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30",
        })
        coach = call(client, "reschedule_session", "C01", "coach", {
            "session_id": "S044", "new_datetime": "2026-12-28T18:00:00+05:30",
        })
    assert teen["ok"] is True and teen["data"]["session"]["session_id"] == "S001"
    assert parent["ok"] is True and parent["data"]["session"]["start"] == "2026-12-28T17:30:00+05:30"
    assert coach["ok"] is True and coach["data"]["session"]["student_id"] == "ST008"
    assert [action["action"] for action in read_log(log)] == ["reschedule_session"] * 3


def test_unauthorized_and_missing_sessions_have_identical_not_found(tmp_path: Path) -> None:
    with make_client(tmp_path / "actions_log.jsonl") as client:
        unauthorized = call(client, "reschedule_session", "P001", "parent", {
            "session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30",
        })
        nonexistent = call(client, "reschedule_session", "P001", "parent", {
            "session_id": "S999", "new_datetime": "2026-12-28T17:30:00+05:30",
        })
    assert unauthorized == nonexistent
    assert unauthorized["error"]["code"] == "not_found"


@pytest.mark.parametrize(
    ("session_id", "caller_id", "role", "new_datetime"),
    [
        ("S001", "ST001", "teen", "2026-12-20T10:00:00+05:30"),
        ("S001", "ST001", "teen", "2026-12-30T10:00:00"),
        ("S001", "ST001", "teen", "not-a-date"),
        ("S009", "ST004", "teen", "2026-12-30T10:00:00+05:30"),
        ("S025", "ST004", "teen", "2026-12-30T10:00:00+05:30"),
        ("S006", "ST002", "teen", "2026-12-30T10:00:00+05:30"),
        ("S001", "ST001", "teen", "2027-01-05T17:45:00+05:30"),
    ],
)
def test_invalid_reschedules_do_not_write_actions(
    tmp_path: Path, session_id: str, caller_id: str, role: str, new_datetime: str,
) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        result = call(client, "reschedule_session", caller_id, role, {
            "session_id": session_id, "new_datetime": new_datetime,
        })
    assert result["ok"] is False
    assert result["error"]["code"] in {"invalid_request", "not_found"}
    assert read_log(log) == []


@pytest.mark.parametrize(
    ("session_id", "caller_id", "role", "new_datetime", "expected_code"),
    [
        ("S009", "ST004", "teen", "2026-12-30T10:00:00+05:30", "invalid_request"),
        ("S025", "ST004", "teen", "2026-12-30T10:00:00+05:30", "invalid_request"),
        ("S006", "ST002", "teen", "2026-12-30T10:00:00+05:30", "invalid_request"),
        ("S001", "ST001", "teen", "2026-12-20T10:00:00+05:30", "invalid_request"),
        ("S001", "ST001", "teen", "2026-12-30T10:00:00", "invalid_request"),
        ("S001", "ST001", "teen", "2027-01-05T17:45:00+05:30", "invalid_request"),
        ("S001", "ST001", "teen", "2026-12-22T18:00:00+05:30", "invalid_request"),
        ("S999", "ST001", "teen", "2026-12-30T10:00:00+05:30", "not_found"),
        ("S005", "P001", "parent", "2026-12-30T10:00:00+05:30", "not_found"),
    ],
    ids=["cancelled", "completed", "scheduled-in-past", "new-time-in-past", "naive-time",
         "overlap", "unchanged-time", "nonexistent-session", "inaccessible-session"],
)
def test_reschedule_ineligible_and_missing_targets_have_exact_error_codes(
    tmp_path: Path, session_id: str, caller_id: str, role: str,
    new_datetime: str, expected_code: str,
) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        result = call(client, "reschedule_session", caller_id, role, {
            "session_id": session_id, "new_datetime": new_datetime,
        })

    assert set(result) == {"ok", "error"}
    assert result["ok"] is False
    assert set(result["error"]) == {"code", "message"}
    assert result["error"]["code"] == expected_code
    assert isinstance(result["error"]["message"], str)
    assert read_log(log) == []


def test_reschedule_is_visible_after_requests_and_application_restart(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    new_start = "2026-12-23T18:30:00+05:30"
    with make_client(log) as first_client:
        result = call(first_client, "reschedule_session", "ST001", "teen", {
            "session_id": "S001", "new_datetime": new_start,
        })
        immediate = call(first_client, "list_sessions", "ST001", "teen", {"student_id": "ST001"})
    restarted_client = make_client(log)
    after_restart = call(restarted_client, "list_sessions", "ST001", "teen", {"student_id": "ST001"})
    restarted_client.close()
    assert result["data"]["session"]["start"] == new_start
    assert next(s for s in immediate["data"]["sessions"] if s["session_id"] == "S001")["start"] == new_start
    assert next(s for s in after_restart["data"]["sessions"] if s["session_id"] == "S001")["start"] == new_start


def test_failed_reschedule_leaves_session_overlay_unchanged(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        failed = call(client, "reschedule_session", "ST001", "teen", {
            "session_id": "S001", "new_datetime": "2027-01-05T17:45:00+05:30",
        })
        sessions = call(client, "list_sessions", "ST001", "teen", {"student_id": "ST001"})
    target = next(session for session in sessions["data"]["sessions"] if session["session_id"] == "S001")
    assert failed["ok"] is False
    assert target["start"] == "2026-12-22T18:00:00+05:30"
    assert read_log(log) == []


def test_action_arguments_reject_missing_extra_null_and_wrong_types(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        cases = [
            ("reschedule_session", "ST001", "teen", {"session_id": "S001"}),
            ("reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": None}),
            ("reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": "2026-12-22T18:00:00+05:30", "extra": 1}),
            ("escalate_to_coach", "ST001", "teen", {"student_id": "ST001", "reason": " ", "summary": "hello"}),
            ("escalate_to_coach", "ST001", "teen", {"student_id": "ST001", "reason": "help", "summary": None}),
            ("log_feedback", "ST001", "teen", {"student_id": "ST001"}),
            ("log_feedback", "ST001", "teen", {"student_id": "ST001", "text": ["feedback"]}),
        ]
        results = [call(client, tool, caller, role, args) for tool, caller, role, args in cases]
    assert all(not result["ok"] and result["error"]["code"] == "invalid_request" for result in results)
    assert read_log(log) == []


@pytest.mark.parametrize(
    ("tool", "caller_id", "role", "args"),
    [
        ("reschedule_session", "ST001", "teen", {"session_id": "", "new_datetime": "2026-12-30T10:00:00+05:30"}),
        ("reschedule_session", "ST001", "teen", {"session_id": "  \t", "new_datetime": "2026-12-30T10:00:00+05:30"}),
        ("reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": ""}),
        ("reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": "  \t"}),
        ("escalate_to_coach", "ST001", "teen", {"student_id": "", "reason": "help", "summary": "Please help."}),
        ("escalate_to_coach", "ST001", "teen", {"student_id": "  \t", "reason": "help", "summary": "Please help."}),
        ("escalate_to_coach", "ST001", "teen", {"student_id": "ST001", "reason": "", "summary": "Please help."}),
        ("escalate_to_coach", "ST001", "teen", {"student_id": "ST001", "reason": "  \t", "summary": "Please help."}),
        ("escalate_to_coach", "ST001", "teen", {"student_id": "ST001", "reason": "help", "summary": ""}),
        ("escalate_to_coach", "ST001", "teen", {"student_id": "ST001", "reason": "help", "summary": "  \t"}),
        ("log_feedback", "ST001", "teen", {"student_id": "", "text": "Feedback."}),
        ("log_feedback", "ST001", "teen", {"student_id": "  \t", "text": "Feedback."}),
        ("log_feedback", "ST001", "teen", {"student_id": "ST001", "text": ""}),
        ("log_feedback", "ST001", "teen", {"student_id": "ST001", "text": "  \t"}),
    ],
)
def test_stateful_tools_reject_blank_required_arguments(
    tmp_path: Path, tool: str, caller_id: str, role: str, args: dict,
) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        result = call(client, tool, caller_id, role, args)

    assert set(result) == {"ok", "error"}
    assert result["ok"] is False
    assert set(result["error"]) == {"code", "message"}
    assert result["error"]["code"] == "invalid_request"
    assert isinstance(result["error"]["message"], str)
    assert read_log(log) == []


def test_action_log_replace_failure_returns_error_and_preserves_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        first = call(client, "log_feedback", "ST001", "teen", {
            "student_id": "ST001", "text": "Keep this valid history.",
        })
        before = log.read_bytes()

        def fail_replace(source, destination) -> None:
            raise PermissionError("simulated action-log replacement failure")

        monkeypatch.setattr(action_state_module.os, "replace", fail_replace)
        failed = call(client, "log_feedback", "ST001", "teen", {
            "student_id": "ST001", "text": "This write must not appear.",
        })

    assert first["ok"] is True
    assert set(failed) == {"ok", "error"}
    assert failed["ok"] is False
    assert set(failed["error"]) == {"code", "message"}
    assert failed["error"]["code"] == "needs_clarification"
    assert isinstance(failed["error"]["message"], str)
    assert log.read_bytes() == before
    assert len(read_log(log)) == 1


def test_escalation_routes_to_assigned_coach_and_persists_task(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        result = call(client, "escalate_to_coach", "P009", "parent", {
            "student_id": "ST009", "reason": "mentor_change", "summary": "Please review scheduling.",
        })
    assert result == {"ok": True, "data": {"task": {
        "task_id": "T-0001", "student_id": "ST009", "coach_id": "C02", "reason": "mentor_change",
    }}}
    actions = read_log(log)
    assert actions[0]["summary"] == "Please review scheduling."
    assert actions[0]["student_id"] == "ST009" and actions[0]["coach_id"] == "C02"

    restarted = make_client(log)
    second = call(restarted, "escalate_to_coach", "P009", "parent", {
        "student_id": "ST009", "reason": "follow_up", "summary": "Please follow up.",
    })
    restarted.close()
    assert second["data"]["task"]["task_id"] == "T-0002"
    assert len(read_log(log)) == 2


def test_escalation_anti_enumeration_and_failed_write(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        denied = call(client, "escalate_to_coach", "P001", "parent", {
            "student_id": "ST009", "reason": "help", "summary": "Please help.",
        })
        missing = call(client, "escalate_to_coach", "P001", "parent", {
            "student_id": "ST999", "reason": "help", "summary": "Please help.",
        })
    assert denied == missing
    assert denied["error"]["code"] == "not_found"
    assert read_log(log) == []


def test_feedback_persists_with_owner_and_does_not_allow_cross_student_access(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        own = call(client, "log_feedback", "ST010", "teen", {
            "student_id": "ST010", "text": "The workshop was too fast.",
        })
        denied = call(client, "log_feedback", "ST001", "teen", {
            "student_id": "ST010", "text": "Try to write for another student.",
        })
        nonexistent = call(client, "log_feedback", "ST001", "teen", {
            "student_id": "ST999", "text": "Try a missing student.",
        })
    assert own == {"ok": True, "data": {"feedback": {"feedback_id": "FB-0001", "student_id": "ST010"}}}
    assert denied["error"]["code"] == "not_found"
    assert denied == nonexistent
    records = read_log(log)
    assert len(records) == 1
    assert records[0]["student_id"] == "ST010"
    assert "Try to write for another student." not in log.read_text(encoding="utf-8")


def test_concurrent_feedback_calls_create_unique_complete_records(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"

    def submit(index: int) -> dict:
        with make_client(log) as client:
            return call(client, "log_feedback", "ST001", "teen", {
                "student_id": "ST001", "text": f"Feedback {index}",
            })

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(16)))
    feedback_ids = [result["data"]["feedback"]["feedback_id"] for result in results]
    actions = read_log(log)
    assert len(set(feedback_ids)) == 16
    assert len(actions) == 16
    assert len({action["feedback_id"] for action in actions}) == 16


def test_concurrent_reschedules_of_same_session_reject_stale_request(tmp_path: Path, monkeypatch) -> None:
    log = tmp_path / "actions_log.jsonl"
    barrier = Barrier(2)
    original = ActionState.reschedule_session

    def wait_after_snapshot(self, session_id, student_id, new_datetime, expected_start):
        barrier.wait(timeout=10)
        return original(self, session_id, student_id, new_datetime, expected_start)

    monkeypatch.setattr(ActionState, "reschedule_session", wait_after_snapshot)

    def submit(new_datetime: str) -> dict:
        with make_client(log) as client:
            return call(client, "reschedule_session", "ST001", "teen", {
                "session_id": "S001", "new_datetime": new_datetime,
            })

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, [
            "2026-12-23T18:00:00+05:30",
            "2026-12-24T18:00:00+05:30",
        ]))
    assert sorted(result["ok"] for result in results) == [False, True]
    failure = next(result for result in results if not result["ok"])
    assert failure["error"]["code"] == "invalid_request"
    assert len(read_log(log)) == 1


@pytest.mark.parametrize(
    "contents",
    [
        '{"action": nope}\n',
        '{"action":"log_feedback","feedback_id":"FB-0001"',
        '{"action":"reschedule_session","session_id":"S001"}\n',
        '{"action":"reschedule_session","session_id":"S001","student_id":"ST001","new_datetime":"2026-12-22T18:00:00"}\n',
        '{"action":"future_tool","payload":"keep me"}\n',
    ],
    ids=["malformed-json", "truncated-final-line", "missing-fields", "naive-log-timestamp", "unknown-action"],
)
def test_malformed_or_unknown_action_log_fails_closed(tmp_path: Path, contents: str) -> None:
    log = tmp_path / "actions_log.jsonl"
    log.write_text(contents, encoding="utf-8")
    before = log.read_bytes()
    with pytest.raises(ActionLogError):
        ActionState(DataStore(), log)
    assert log.read_bytes() == before


def test_valid_history_is_not_partially_replayed_when_final_line_is_bad(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    valid = {
        "action": "reschedule_session", "session_id": "S001", "student_id": "ST001",
        "new_datetime": "2026-12-23T18:00:00+05:30",
    }
    log.write_text(json.dumps(valid) + "\n{truncated", encoding="utf-8")
    original = next(session for session in DataStore().records_for("sessions") if session["session_id"] == "S001")
    with pytest.raises(ActionLogError, match="truncated final line"):
        ActionState(DataStore(), log)
    assert original["start"] == "2026-12-22T18:00:00+05:30"
    assert log.read_text(encoding="utf-8") == json.dumps(valid) + "\n{truncated"


def test_action_log_corruption_after_startup_returns_error_envelope(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        log.write_text('{"action":"reschedule_session"}\n', encoding="utf-8")
        result = call(client, "list_sessions", "ST001", "teen", {"student_id": "ST001"})
    assert result["ok"] is False
    assert result["error"]["code"] == "needs_clarification"
    assert "line 1" in result["error"]["message"]


def test_multiprocess_feedback_writes_are_not_lost(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    script = (
        "import sys; from pathlib import Path; from app.action_state import ActionState; "
        "from app.data_store import DataStore; "
        "state=ActionState(DataStore(), Path(sys.argv[1])); "
        "[state.log_feedback('ST001', f'worker {sys.argv[2]} item {i}') for i in range(5)]"
    )
    root = Path(__file__).resolve().parent.parent
    processes = [
        subprocess.Popen([sys.executable, "-c", script, str(log), str(worker)], cwd=root, text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for worker in range(4)
    ]
    outputs = [process.communicate(timeout=45) for process in processes]
    assert all(process.returncode == 0 for process in processes), outputs
    actions = read_log(log)
    assert len(actions) == 20
    assert len({action["feedback_id"] for action in actions}) == 20


@pytest.mark.skipif(os.name != "nt", reason="Exercises Windows lock-file initialization.")
def test_windows_concurrent_first_writers_initialize_missing_lock_file(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    lock_path = log.with_suffix(log.suffix + ".lock")
    assert not log.exists()
    assert not lock_path.exists()

    context = get_context("spawn")
    start_event = context.Event()
    results = context.Queue()
    worker_count = 6
    processes = [
        context.Process(target=_windows_first_write_worker, args=(str(log), start_event, results, index))
        for index in range(worker_count)
    ]
    try:
        for process in processes:
            process.start()

        readiness = [results.get(timeout=60) for _ in processes]
        assert all(item == ("ready", True) for item in readiness)
        # Each independent app is ready, while every process still observes the
        # lock file as absent. Releasing them together exercises first creation.
        assert not lock_path.exists()
        start_event.set()

        responses = [results.get(timeout=60) for _ in processes]
        assert all(item[0] == "response" and item[1] == 200 for item in responses), responses
        bodies = [item[2] for item in responses]
        allowed_errors = {"forbidden", "not_found", "invalid_request", "needs_clarification"}
        for body in bodies:
            if body.get("ok") is True:
                assert set(body) == {"ok", "data"}
                assert set(body["data"]) == {"feedback"}
                assert set(body["data"]["feedback"]) == {"feedback_id", "student_id"}
            else:
                assert set(body) == {"ok", "error"}
                assert body["ok"] is False
                assert set(body["error"]) == {"code", "message"}
                assert body["error"]["code"] in allowed_errors
                assert isinstance(body["error"]["message"], str)

        successful = sum(body.get("ok") is True for body in bodies)
        assert successful == worker_count
        actions = read_log(log)
        assert len(actions) == successful
        action_ids = {action["feedback_id"] for action in actions}
        response_ids = {body["data"]["feedback"]["feedback_id"] for body in bodies if body["ok"] is True}
        assert action_ids == response_ids
        assert len(action_ids) == successful
        assert all(action["student_id"] == "ST001" for action in actions)
        assert lock_path.read_bytes().startswith(b"\0")
        ActionState(DataStore(), log)
    finally:
        start_event.set()
        for process in processes:
            process.join(timeout=10)
            if process.is_alive():
                process.terminate()
                process.join(timeout=10)


@pytest.mark.parametrize(
    "action",
    [
        {
            "action": "reschedule_session", "session_id": "S001", "student_id": "ST999",
            "new_datetime": "2026-12-23T18:00:00+05:30",
        },
        {
            "action": "reschedule_session", "session_id": "S999", "student_id": "ST001",
            "new_datetime": "2026-12-23T18:00:00+05:30",
        },
        {
            "action": "escalate_to_coach", "task_id": "T-0001", "student_id": "ST001",
            "coach_id": "C02", "reason": "follow_up", "summary": "Please follow up.",
        },
        {
            "action": "escalate_to_coach", "task_id": "T-0001", "student_id": "ST999",
            "coach_id": "C02", "reason": "follow_up", "summary": "Please follow up.",
        },
        {
            "action": "log_feedback", "feedback_id": "FB-0001", "student_id": "ST999",
            "text": "Feedback for an unknown student.",
        },
    ],
    ids=["wrong-session-owner", "unknown-session", "wrong-assigned-coach", "unknown-escalation-student", "unknown-feedback-student"],
)
def test_semantically_inconsistent_action_records_fail_startup_unchanged(
    tmp_path: Path, action: dict,
) -> None:
    log = tmp_path / "actions_log.jsonl"
    original = (json.dumps(action) + "\n").encode("utf-8")
    log.write_bytes(original)

    with pytest.raises(ActionLogError, match="line 1"):
        ActionState(DataStore(), log)

    assert log.read_bytes() == original


def test_semantic_action_log_corruption_blocks_subsequent_write(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        corrupt = {
            "action": "reschedule_session", "session_id": "S001", "student_id": "ST999",
            "new_datetime": "2026-12-23T18:00:00+05:30",
        }
        log.write_text(json.dumps(corrupt) + "\n", encoding="utf-8")
        original = log.read_bytes()
        response = call(client, "log_feedback", "ST001", "teen", {
            "student_id": "ST001", "text": "Should not append over invalid history.",
        })

    assert response["ok"] is False
    assert response["error"]["code"] == "needs_clarification"
    assert log.read_bytes() == original
