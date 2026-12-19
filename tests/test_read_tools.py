from datetime import datetime
import json
import shutil

from fastapi.testclient import TestClient
import pytest

from app.data_store import DATA_DIR, DATA_FILES, DataStore
from app.main import create_app


@pytest.fixture
def client(tmp_path) -> TestClient:
    return TestClient(create_app(DataStore(), tmp_path / "actions_log.jsonl"))


def call(client: TestClient, tool: str, caller_id: str, role: str, args: dict) -> dict:
    response = client.post(f"/tools/{tool}", json={"caller_id": caller_id, "role": role, "args": args})
    assert response.status_code == 200
    return response.json()


def test_teen_can_read_own_roadmap_and_not_another_students(client: TestClient) -> None:
    own = call(client, "get_roadmap", "ST001", "teen", {"student_id": "ST001"})
    other = call(client, "get_roadmap", "ST001", "teen", {"student_id": "ST002"})
    assert own["ok"] is True
    assert own["data"]["student_id"] == "ST001"
    assert other == {"ok": False, "error": {"code": "not_found", "message": "Student was not found."}}


def test_parent_can_read_linked_child_and_not_unrelated_student(client: TestClient) -> None:
    own = call(client, "get_progress", "P004", "parent", {"student_id": "ST005"})
    unrelated = call(client, "get_progress", "P004", "parent", {"student_id": "ST004"})
    assert own["ok"] is True
    assert unrelated["ok"] is False
    assert unrelated["error"]["code"] == "not_found"


@pytest.mark.parametrize("parent_id", ["P006", "P007"])
def test_both_linked_parents_can_read_st008(client: TestClient, parent_id: str) -> None:
    result = call(client, "get_roadmap", parent_id, "parent", {"student_id": "ST008"})
    assert result["ok"] is True
    assert result["data"]["student_id"] == "ST008"


def test_authorized_caller_can_read_paused_student(client: TestClient) -> None:
    result = call(client, "get_roadmap", "C03", "coach", {"student_id": "ST013"})
    assert result["ok"] is True
    assert result["data"]["student_id"] == "ST013"


def test_coach_can_read_assigned_student_and_not_unassigned_student(client: TestClient) -> None:
    assigned = call(client, "list_sessions", "C01", "coach", {"student_id": "ST008"})
    unassigned = call(client, "list_sessions", "C01", "coach", {"student_id": "ST009"})
    assert assigned["ok"] is True
    assert unassigned["error"]["code"] == "not_found"


def test_inaccessible_and_nonexistent_student_ids_are_indistinguishable(client: TestClient) -> None:
    inaccessible = call(client, "get_roadmap", "C01", "coach", {"student_id": "ST009"})
    nonexistent = call(client, "get_roadmap", "C01", "coach", {"student_id": "ST999"})
    assert inaccessible == nonexistent


def test_list_students_only_returns_authorized_public_fields(client: TestClient) -> None:
    result = call(client, "list_students", "P004", "parent", {})
    assert result["ok"] is True
    students = result["data"]["students"]
    assert {student["student_id"] for student in students} == {"ST005", "ST006"}
    assert all(set(student) == {"student_id", "name", "grade", "coach_id", "status"} for student in students)
    assert all("phone" not in student and "parent_ids" not in student for student in students)


def test_list_students_name_filter_is_normalized_and_scoped(client: TestClient) -> None:
    result = call(client, "list_students", "C02", "coach", {"name": "  AARAV "})
    assert result["ok"] is True
    assert {student["student_id"] for student in result["data"]["students"]} == {"ST003", "ST011"}


def test_sessions_filter_sort_deduplicate_and_hide_private_fields(client: TestClient) -> None:
    result = call(client, "list_sessions", "ST012", "teen", {"student_id": "ST012"})
    sessions = result["data"]["sessions"]
    ids = [session["session_id"] for session in sessions]
    assert len(ids) == len(set(ids))
    assert ids.count("S057") == 1
    starts = [session["start"] for session in sessions]
    assert starts == sorted(starts, key=datetime.fromisoformat)
    assert all(set(session) == {"session_id", "student_id", "type", "mentor_name", "start", "duration_min", "status", "summary"} for session in sessions)
    assert all("internal_note" not in session and "mentor_id" not in session for session in sessions)


def test_sessions_use_authoritative_instant_for_upcoming_and_past(client: TestClient) -> None:
    upcoming = call(client, "list_sessions", "ST007", "teen", {"student_id": "ST007", "status": "upcoming"})
    assert "S007" in {session["session_id"] for session in upcoming["data"]["sessions"]}
    past = call(client, "list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "past"})
    assert "S006" in {session["session_id"] for session in past["data"]["sessions"]}
    cancelled_upcoming = call(client, "list_sessions", "ST004", "teen", {"student_id": "ST004", "status": "upcoming"})
    cancelled = next(session for session in cancelled_upcoming["data"]["sessions"] if session["session_id"] == "S009")
    assert cancelled["status"] == "cancelled"


def test_session_ordering_compares_utc_and_local_offsets(tmp_path) -> None:
    for name in DATA_FILES:
        shutil.copy(DATA_DIR / f"{name}.json", tmp_path / f"{name}.json")
    sessions_path = tmp_path / "sessions.json"
    sessions = json.loads(sessions_path.read_text(encoding="utf-8"))
    template = next(session for session in sessions if session["session_id"] == "S001")
    utc_early = {**template, "session_id": "S-UTC-EARLY", "start": "2026-12-22T12:00:00Z"}
    local_late = {**template, "session_id": "S-LOCAL-LATE", "start": "2026-12-22T18:15:00+05:30"}
    sessions.extend([utc_early, local_late])
    sessions_path.write_text(json.dumps(sessions), encoding="utf-8")

    client = TestClient(create_app(DataStore(tmp_path), tmp_path / "actions_log.jsonl"))
    result = call(client, "list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "upcoming"})
    ids = [session["session_id"] for session in result["data"]["sessions"]]
    assert ids.index("S-UTC-EARLY") < ids.index("S001") < ids.index("S-LOCAL-LATE")


def test_conflicting_duplicate_session_id_keeps_first_public_record(tmp_path) -> None:
    for name in DATA_FILES:
        shutil.copy(DATA_DIR / f"{name}.json", tmp_path / f"{name}.json")
    sessions_path = tmp_path / "sessions.json"
    sessions = json.loads(sessions_path.read_text(encoding="utf-8"))
    original = next(session for session in sessions if session["session_id"] == "S001")
    duplicate = {
        **original,
        "start": "2027-01-20T10:00:00+05:30",
        "mentor_name": "Unexpected Mentor",
        "internal_note": "private conflicting note",
        "summary_for_family": "conflicting summary",
    }
    sessions.append(duplicate)
    sessions_path.write_text(json.dumps(sessions), encoding="utf-8")

    client = TestClient(create_app(DataStore(tmp_path), tmp_path / "actions_log.jsonl"))
    result = call(client, "list_sessions", "ST001", "teen", {"student_id": "ST001"})
    matches = [session for session in result["data"]["sessions"] if session["session_id"] == "S001"]
    assert len(matches) == 1
    assert matches[0]["start"] == original["start"]
    assert matches[0]["mentor_name"] == original["mentor_name"]
    assert "private conflicting note" not in json.dumps(result)
    assert "Unexpected Mentor" not in json.dumps(result)


def test_progress_filters_mixed_date_formats_and_normalizes_student_id(client: TestClient) -> None:
    result = call(client, "get_progress", "P002", "parent", {"student_id": "ST002", "from": "2026-12-17", "to": "2026-12-17"})
    assert result["ok"] is True
    assert result["data"]["entries"] == [{
        "log_id": "L006", "student_id": "ST002", "date": "2026-12-17",
        "text": "Updated the project board and closed two tasks.",
    }]


def test_progress_casefold_match_for_inconsistent_source_student_id(client: TestClient) -> None:
    result = call(client, "get_progress", "P003", "parent", {"student_id": "ST003"})
    entry = next(item for item in result["data"]["entries"] if item["log_id"] == "L010")
    assert entry["student_id"] == "ST003"
    assert entry["date"] == "2026-11-02"
    assert "logged_by" not in entry


def test_progress_date_boundaries_are_inclusive(client: TestClient) -> None:
    result = call(client, "get_progress", "P001", "parent", {
        "student_id": "ST001", "from": "2026-11-17", "to": "2026-11-22",
    })
    assert [entry["log_id"] for entry in result["data"]["entries"]] == ["L003", "L002"]


def test_progress_from_only_filter_is_inclusive(client: TestClient) -> None:
    result = call(client, "get_progress", "P012", "parent", {
        "student_id": "ST012", "from": "2026-12-10",
    })
    assert [entry["log_id"] for entry in result["data"]["entries"]] == ["L047", "L048"]
    assert result["data"]["entries"][0]["date"] == "2026-12-10"


def test_progress_to_only_filter_is_inclusive(client: TestClient) -> None:
    result = call(client, "get_progress", "P012", "parent", {
        "student_id": "ST012", "to": "2026-12-10",
    })
    assert [entry["log_id"] for entry in result["data"]["entries"]] == ["L045", "L046", "L047"]
    assert result["data"]["entries"][-1]["date"] == "2026-12-10"


@pytest.mark.parametrize(
    "args",
    [
        {"student_id": "ST001", "from": "2026-11-22", "to": "2026-11-17"},
        {"student_id": "ST001", "from": "2026-02-30"},
        {"student_id": "ST001", "to": "2026-13-01"},
        {"student_id": "ST001", "from": None},
        {"student_id": "ST001", "to": None},
    ],
)
def test_progress_invalid_ranges_dates_and_null_bounds_are_rejected(client: TestClient, args: dict) -> None:
    result = call(client, "get_progress", "ST001", "teen", args)
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_request"


def test_faq_search_ranks_relevant_and_recent_and_hides_metadata(client: TestClient) -> None:
    result = call(client, "search_faqs", "ST004", "teen", {"query": "how long is a mentor session"})
    entries = result["data"]["results"]
    assert entries[0]["faq_id"] == "F004"
    assert all(set(item) == {"faq_id", "question", "answer", "updated_at"} for item in entries)

    reschedule = call(client, "search_faqs", "ST004", "teen", {"query": "reschedule session"})
    ids = [item["faq_id"] for item in reschedule["data"]["results"]]
    assert ids.index("F017") < ids.index("F002")


def test_faq_search_rejects_incidental_single_overlap(client: TestClient) -> None:
    result = call(client, "search_faqs", "ST004", "teen", {"query": "basketball mentor"})
    assert result == {"ok": True, "data": {"results": []}}


def test_faq_search_returns_empty_for_unsupported_query(client: TestClient) -> None:
    result = call(client, "search_faqs", "ST004", "teen", {"query": "xylophone zeppelin"})
    assert result == {"ok": True, "data": {"results": []}}


def test_faq_search_preserves_relevant_single_term_and_multi_term_queries(client: TestClient) -> None:
    one_term = call(client, "search_faqs", "ST004", "teen", {"query": "mentor"})
    assert "F004" in {item["faq_id"] for item in one_term["data"]["results"]}
    relevant = call(client, "search_faqs", "ST004", "teen", {"query": "how long is a mentor session"})
    assert relevant["data"]["results"][0]["faq_id"] == "F004"


def test_refund_policy_conflict_returns_both_answers_without_claiming_authority(client: TestClient) -> None:
    result = call(client, "search_faqs", "ST004", "teen", {"query": "refund policy"})
    entries = result["data"]["results"]
    source_faqs = json.loads((DATA_DIR / "faqs.json").read_text(encoding="utf-8"))
    expected = {
        faq["faq_id"]: {
            key: faq[key] for key in ("faq_id", "question", "answer", "updated_at")
        }
        for faq in source_faqs if faq["faq_id"] in {"F003", "F018"}
    }

    assert [entry["faq_id"] for entry in entries] == ["F018", "F003"]
    assert {entry["faq_id"]: entry for entry in entries} == expected
    description = next(
        tool["description"] for tool in client.get("/tools").json()["tools"]
        if tool["name"] == "search_faqs"
    )
    assert "Recency alone does not establish which conflicting policy is authoritative" in description
    assert "do not guess; seek clarification" in description


def test_sample_get_roadmap_progress_and_reschedule_contracts(client: TestClient) -> None:
    sample_calls = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
    expected_by_tool = {item["tool"]: item for item in sample_calls}

    for tool_name in ("get_roadmap", "get_progress", "reschedule_session"):
        sample = expected_by_tool[tool_name]
        response = client.post(f"/tools/{tool_name}", json=sample["request"])
        assert response.status_code == 200
        assert response.json() == {"ok": True, "data": sample["response"]["data"]}


def test_internal_faqs_are_coach_only(client: TestClient) -> None:
    teen = call(client, "search_faqs", "ST001", "teen", {"query": "retention discount coach"})
    parent = call(client, "search_faqs", "P001", "parent", {"query": "retention discount coach"})
    coach = call(client, "search_faqs", "C01", "coach", {"query": "retention discount coach"})
    assert "F020" not in {item["faq_id"] for item in teen["data"]["results"]}
    assert "F020" not in {item["faq_id"] for item in parent["data"]["results"]}
    assert "F020" in {item["faq_id"] for item in coach["data"]["results"]}


@pytest.mark.parametrize(
    ("tool", "caller_id", "role", "args"),
    [
        ("list_students", "P001", "parent", {"extra": 1}),
        ("list_students", "P001", "parent", {"name": 5}),
        ("get_roadmap", "ST001", "teen", {}),
        ("get_roadmap", "ST001", "teen", {"student_id": "ST001", "extra": True}),
        ("get_roadmap", "ST001", "teen", {"student_id": ["ST001"]}),
        ("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "completed"}),
        ("get_progress", "ST001", "teen", {"student_id": "ST001", "from": 20261201}),
        ("get_progress", "ST001", "teen", {"student_id": "ST001", "after": "2026-12-01"}),
        ("get_progress", "ST001", "teen", {"student_id": "ST001", "from": "17/12/2026"}),
        ("search_faqs", "ST001", "teen", {}),
        ("search_faqs", "ST001", "teen", {"query": "   "}),
        ("search_faqs", "ST001", "teen", {"query": {"text": "refund"}}),
    ],
)
def test_read_tool_arguments_are_validated(client: TestClient, tool: str, caller_id: str, role: str, args: dict) -> None:
    result = call(client, tool, caller_id, role, args)
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_request"
    assert set(result["error"]) == {"code", "message"}


@pytest.mark.parametrize(
    ("tool", "caller_id", "role", "args"),
    [
        ("get_roadmap", "ST001", "teen", {"student_id": ""}),
        ("get_roadmap", "ST001", "teen", {"student_id": "  \t"}),
        ("list_sessions", "ST001", "teen", {"student_id": ""}),
        ("list_sessions", "ST001", "teen", {"student_id": "  \t"}),
        ("get_progress", "ST001", "teen", {"student_id": ""}),
        ("get_progress", "ST001", "teen", {"student_id": "  \t"}),
        ("list_students", "P001", "parent", {"name": ""}),
        ("list_students", "P001", "parent", {"name": "  \t"}),
    ],
    ids=["roadmap-empty-id", "roadmap-whitespace-id", "sessions-empty-id", "sessions-whitespace-id",
         "progress-empty-id", "progress-whitespace-id", "students-empty-name", "students-whitespace-name"],
)
def test_read_tools_reject_blank_student_ids_and_optional_name(
    client: TestClient, tool: str, caller_id: str, role: str, args: dict,
) -> None:
    result = call(client, tool, caller_id, role, args)
    assert set(result) == {"ok", "error"}
    assert result["ok"] is False
    assert set(result["error"]) == {"code", "message"}
    assert result["error"]["code"] == "invalid_request"
    assert isinstance(result["error"]["message"], str)


def test_missing_st015_roadmap_is_not_fabricated(client: TestClient) -> None:
    result = call(client, "get_roadmap", "ST015", "teen", {"student_id": "ST015"})
    assert result["ok"] is False
    assert result["error"]["code"] == "not_found"


