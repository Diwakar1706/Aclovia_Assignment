from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
from threading import Barrier

from fastapi.testclient import TestClient

from app.data_store import DATA_DIR, DATA_FILES, DataStore
from app.main import create_app


def make_client(log_path: Path) -> TestClient:
    return TestClient(create_app(DataStore(), log_path))


def call(client: TestClient, tool: str, caller_id: str, role: str, args: dict) -> dict:
    response = client.post(f"/tools/{tool}", json={"caller_id": caller_id, "role": role, "args": args})
    assert response.status_code == 200
    return response.json()


def read_actions(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line]


def test_reset_after_reschedule_restores_original_session_time(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        moved = call(client, "reschedule_session", "ST001", "teen", {
            "session_id": "S001", "new_datetime": "2026-12-23T18:00:00+05:30",
        })
        assert moved["data"]["session"]["start"] == "2026-12-23T18:00:00+05:30"
        reset = client.post("/reset")
        assert reset.json() == {"ok": True, "data": {}}
        sessions = call(client, "list_sessions", "ST001", "teen", {"student_id": "ST001"})
    original = next(item for item in sessions["data"]["sessions"] if item["session_id"] == "S001")
    assert original["start"] == "2026-12-22T18:00:00+05:30"
    assert log.read_text(encoding="utf-8") == ""


def test_reset_clears_escalation_and_feedback_history(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        task = call(client, "escalate_to_coach", "P009", "parent", {
            "student_id": "ST009", "reason": "mentor_change", "summary": "Please review.",
        })
        feedback = call(client, "log_feedback", "ST010", "teen", {
            "student_id": "ST010", "text": "Please improve the workshop.",
        })
        assert task["ok"] and feedback["ok"]
        reset = client.post("/reset")
        next_task = call(client, "escalate_to_coach", "P009", "parent", {
            "student_id": "ST009", "reason": "follow_up", "summary": "Follow up.",
        })
        next_feedback = call(client, "log_feedback", "ST010", "teen", {
            "student_id": "ST010", "text": "A later comment.",
        })
    assert reset.json() == {"ok": True, "data": {}}
    assert next_task["data"]["task"]["task_id"] == "T-0001"
    assert next_feedback["data"]["feedback"]["feedback_id"] == "FB-0001"
    records = read_actions(log)
    assert len(records) == 2
    assert {record["action"] for record in records} == {"escalate_to_coach", "log_feedback"}
    assert "Please review." not in log.read_text(encoding="utf-8")
    assert "Please improve the workshop." not in log.read_text(encoding="utf-8")


def test_reset_works_when_action_log_does_not_exist(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        assert not log.exists()
        response = client.post("/reset")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {}}
    assert log.exists() and log.read_text(encoding="utf-8") == ""


def test_reset_works_with_empty_action_log(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    log.write_text("", encoding="utf-8")
    with make_client(log) as client:
        response = client.post("/reset")
    assert response.json() == {"ok": True, "data": {}}
    assert log.read_text(encoding="utf-8") == ""


def test_reset_leaves_supplied_data_files_unchanged(tmp_path: Path) -> None:
    before = {name: (DATA_DIR / f"{name}.json").read_bytes() for name in DATA_FILES}
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        call(client, "reschedule_session", "ST001", "teen", {
            "session_id": "S001", "new_datetime": "2026-12-23T18:00:00+05:30",
        })
        call(client, "escalate_to_coach", "P009", "parent", {
            "student_id": "ST009", "reason": "mentor_change", "summary": "Please review.",
        })
        call(client, "log_feedback", "ST010", "teen", {
            "student_id": "ST010", "text": "A comment.",
        })
        response = client.post("/reset")
    assert response.json() == {"ok": True, "data": {}}
    assert {name: (DATA_DIR / f"{name}.json").read_bytes() for name in DATA_FILES} == before


def test_concurrent_reset_and_action_preserve_a_valid_serialized_log(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    barrier = Barrier(2)

    def reset_request() -> dict:
        with make_client(log) as client:
            barrier.wait(timeout=10)
            return client.post("/reset").json()

    def action_request() -> dict:
        with make_client(log) as client:
            barrier.wait(timeout=10)
            return call(client, "log_feedback", "ST001", "teen", {
                "student_id": "ST001", "text": "Concurrent feedback.",
            })

    with ThreadPoolExecutor(max_workers=2) as pool:
        reset_future = pool.submit(reset_request)
        action_future = pool.submit(action_request)
        reset_result = reset_future.result()
        action_result = action_future.result()

    assert reset_result == {"ok": True, "data": {}}
    assert action_result["ok"] is True
    actions = read_actions(log)
    assert len(actions) in (0, 1)
    if actions:
        assert actions[0]["action"] == "log_feedback"
        assert actions[0]["text"] == "Concurrent feedback."
    # A fresh state loader validates whichever serialized operation won last.
    restarted = make_client(log)
    restarted.close()


def test_reset_fails_closed_on_corrupt_log_without_clearing_it(tmp_path: Path) -> None:
    log = tmp_path / "actions_log.jsonl"
    with make_client(log) as client:
        corrupted = '{"action":"unknown"}\n'
        log.write_text(corrupted, encoding="utf-8")
        response = client.post("/reset")
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "needs_clarification"
    assert log.read_text(encoding="utf-8") == corrupted
