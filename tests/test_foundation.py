from fastapi.testclient import TestClient
import pytest

from app.auth import AuthorizationError, can_access_student, require_student_access, resolve_caller
from app.data_store import DataStore
from app.main import create_app
from app.schemas import failure, success
from app.tools import TOOLS


@pytest.fixture
def store() -> DataStore:
    return DataStore()


@pytest.fixture
def client(store: DataStore, tmp_path) -> TestClient:
    return TestClient(create_app(store, tmp_path / "actions_log.jsonl"))


def test_application_starts_and_serves_request(client: TestClient) -> None:
    response = client.post("/tools/list_students", json={"caller_id": "P001", "role": "parent", "args": {}})
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"ok", "data"}
    assert body["ok"] is True
    assert set(body["data"]) == {"students"}
    assert isinstance(body["data"]["students"], list)


def test_success_response_has_exact_envelope() -> None:
    response = success({"items": []})
    assert set(response) == {"ok", "data"}
    assert response["ok"] is True
    assert isinstance(response["data"], dict)


def test_failure_response_has_exact_envelope() -> None:
    response = failure("not_found", "Student was not found.")
    assert set(response) == {"ok", "error"}
    assert response["ok"] is False
    assert set(response["error"]) == {"code", "message"}
    assert response["error"]["code"] == "not_found"
    assert isinstance(response["error"]["message"], str)


def test_get_tools_lists_all_eight_schemas(client: TestClient) -> None:
    response = client.get("/tools")
    assert response.status_code == 200
    tools = response.json()["tools"]
    assert [tool["name"] for tool in tools] == [tool["name"] for tool in TOOLS]
    assert len(tools) == 8
    assert all(isinstance(tool["description"], str) and tool["parameters"]["type"] == "object" for tool in tools)


def test_get_tools_descriptions_and_string_schemas_match_handler_rules(client: TestClient) -> None:
    response = client.get("/tools")
    tools = {tool["name"]: tool for tool in response.json()["tools"]}

    progress = tools["get_progress"]["description"]
    assert "either bound alone" in progress
    assert "both for an inclusive bounded range" in progress
    assert tools["get_progress"]["parameters"]["properties"]["from"]["format"] == "date"
    assert tools["get_progress"]["parameters"]["properties"]["to"]["format"] == "date"

    sessions = tools["list_sessions"]["description"]
    assert "meta.now" in sessions
    assert "Future cancelled sessions are still included" in sessions

    reschedule = tools["reschedule_session"]["description"]
    for phrase in (
        "Only scheduled sessions",
        "that have not started",
        "include a timezone and be in the future",
        "must not overlap another non-cancelled session",
        "A stale concurrent request may be rejected",
        "caller has clearly asked",
    ):
        assert phrase in reschedule

    faq = tools["search_faqs"]["description"]
    assert "Recency alone does not establish" in faq
    assert "do not guess; seek clarification" in faq

    for tool in tools.values():
        schema = tool["parameters"]
        assert schema["additionalProperties"] is False
        for property_schema in schema["properties"].values():
            if property_schema["type"] == "string":
                assert property_schema["minLength"] == 1
                assert property_schema["pattern"] == r"\S"


@pytest.mark.parametrize(
    "body",
    [
        {"role": "parent", "args": {}},
        {"caller_id": "P001", "args": {}},
        {"caller_id": "P001", "role": "parent"},
        {"caller_id": "P001", "role": "parent", "args": None},
        {"caller_id": "P001", "role": "parent", "args": []},
        {"caller_id": 1001, "role": "parent", "args": {}},
        {"caller_id": "P001", "role": "student", "args": {}},
        {"caller_id": "P001", "role": "parent", "args": {}, "unexpected": "value"},
    ],
)
def test_invalid_envelopes_return_consistent_error(client: TestClient, body: dict) -> None:
    response = client.post("/tools/get_roadmap", json=body)
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "invalid_request"


def test_malformed_json_returns_error_envelope(client: TestClient) -> None:
    response = client.post("/tools/list_students", content="{", headers={"content-type": "application/json"})
    body = response.json()
    assert response.status_code == 200
    assert set(body) == {"ok", "error"}
    assert body["ok"] is False
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == "invalid_request"
    assert isinstance(body["error"]["message"], str)


def test_unknown_caller_is_rejected(client: TestClient) -> None:
    response = client.post("/tools/list_students", json={"caller_id": "P999", "role": "parent", "args": {}})
    body = response.json()
    assert set(body) == {"ok", "error"}
    assert body["ok"] is False
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == "forbidden"
    assert isinstance(body["error"]["message"], str)


def test_role_identity_mismatch_is_rejected(client: TestClient) -> None:
    response = client.post("/tools/list_students", json={"caller_id": "P001", "role": "teen", "args": {}})
    assert response.json()["error"]["code"] == "forbidden"


def test_resolve_caller_handles_invalid_role(store: DataStore) -> None:
    with pytest.raises(AuthorizationError) as error:
        resolve_caller(store, "P001", "student")
    assert error.value.code == "forbidden"


def test_unknown_tool_is_invalid_request(client: TestClient) -> None:
    response = client.post("/tools/not_a_tool", json={"caller_id": "P001", "role": "parent", "args": {}})
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("student_id", ["ST005", "ST006"])
def test_parent_p004_can_access_both_children(store: DataStore, student_id: str) -> None:
    caller = resolve_caller(store, "P004", "parent")
    assert can_access_student(caller, student_id)


@pytest.mark.parametrize("parent_id", ["P006", "P007"])
def test_both_parents_can_access_st008(store: DataStore, parent_id: str) -> None:
    caller = resolve_caller(store, parent_id, "parent")
    assert can_access_student(caller, "ST008")


def test_coach_access_scope(store: DataStore) -> None:
    caller = resolve_caller(store, "C01", "coach")
    assert can_access_student(caller, "ST008")
    assert not can_access_student(caller, "ST009")


def test_teen_access_scope(store: DataStore) -> None:
    caller = resolve_caller(store, "ST001", "teen")
    assert can_access_student(caller, "ST001")
    assert not can_access_student(caller, "ST002")


def test_paused_student_remains_accessible(store: DataStore) -> None:
    assert next(row for row in store.records_for("students") if row["student_id"] == "ST013")["status"] == "paused"
    assert can_access_student(resolve_caller(store, "P013", "parent"), "ST013")
    assert can_access_student(resolve_caller(store, "C03", "coach"), "ST013")
    assert can_access_student(resolve_caller(store, "ST013", "teen"), "ST013")


def test_inaccessible_student_uses_not_found(store: DataStore) -> None:
    caller = resolve_caller(store, "C01", "coach")
    with pytest.raises(AuthorizationError) as error:
        require_student_access(caller, "ST009")
    assert error.value.code == "not_found"


def test_dataset_records_are_immutable(store: DataStore) -> None:
    with pytest.raises(TypeError):
        store.records_for("students")[0]["name"] = "changed"  # type: ignore[index]
    with pytest.raises(AttributeError):
        store.records = {}  # type: ignore[misc]
    with pytest.raises(AttributeError):
        store.now = store.now  # type: ignore[misc]


def test_authoritative_time_is_loaded_from_meta(store: DataStore) -> None:
    assert store.now.isoformat() == "2026-12-21T10:00:00+05:30"


def test_dataset_path_is_independent_of_current_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    store = DataStore()
    assert store.records_for("students")[0]["student_id"] == "ST001"
