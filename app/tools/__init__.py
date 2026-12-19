"""Public descriptions and argument schemas for every tool."""


def _nonblank_string(**constraints: object) -> dict[str, object]:
    """Describe a string that must contain at least one non-whitespace character."""
    return {"type": "string", "minLength": 1, "pattern": r"\S", **constraints}


TOOLS = [
    {
        "name": "list_students",
        "description": "List students this authenticated teen, parent, or coach may access. Use optional name to narrow that authorized list; this does not search all students. Omit name to list all authorized students. Contact details are not returned.",
        "parameters": {
            "type": "object",
            "properties": {"name": _nonblank_string(description="Optional student name filter.")},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": "Retrieve one authorized student's roadmap, including goals and milestones. Requires student_id. A missing roadmap is not inferred; ask for clarification if the student or goal is ambiguous.",
        "parameters": {
            "type": "object",
            "properties": {"student_id": _nonblank_string()},
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": "List sessions for one authorized student. Requires student_id; optionally set status to upcoming or past. Upcoming/past classification compares each session's start time with the authoritative timestamp in meta.now. Future cancelled sessions are still included in upcoming results and retain status 'cancelled'. Results are ordered chronologically; internal notes and mentor IDs are omitted. Use the session details returned here before discussing a specific session.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": _nonblank_string(),
                "status": _nonblank_string(enum=["upcoming", "past"]),
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": "Retrieve dated progress entries for one authorized student. Requires student_id. Optional from and to bounds each use ISO YYYY-MM-DD dates and are inclusive. Supply either bound alone to filter from or through that date, or supply both for an inclusive bounded range.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": _nonblank_string(),
                "from": _nonblank_string(format="date", description="Optional inclusive lower bound in YYYY-MM-DD format."),
                "to": _nonblank_string(format="date", description="Optional inclusive upper bound in YYYY-MM-DD format."),
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": "Search program FAQs for an answer to a general policy or programme question. Requires query. Only coaches may see FAQs marked internal; other callers see entries marked for all audiences. Relevant results rank first, with newer results first among equally relevant results. Recency alone does not establish which conflicting policy is authoritative. If policy entries conflict and the conflict is unresolved, do not guess; seek clarification. Results may be empty when the data does not support an answer.",
        "parameters": {
            "type": "object",
            "properties": {"query": _nonblank_string()},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": "Request a new time for a session belonging to a student you are authorized to access. Requires session_id and timezone-aware new_datetime. Only request a change after the caller has clearly asked. Only scheduled sessions that have not started can be rescheduled. The new datetime must include a timezone and be in the future relative to meta.now; it must not overlap another non-cancelled session for the same student. A stale concurrent request may be rejected; fetch fresh session data and reconsider before retrying.",
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": _nonblank_string(),
                "new_datetime": _nonblank_string(format="date-time"),
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": "Create a task for an authorized student's assigned coach when the issue needs coach follow-up. Requires student_id, a concise reason, and a factual summary. This records a task; it does not send a message or guarantee resolution.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": _nonblank_string(),
                "reason": _nonblank_string(),
                "summary": _nonblank_string(),
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": "Record feedback or a complaint for an authorized student. Requires student_id and the caller's feedback text. This records feedback; it does not send it to a person or imply that it has been resolved.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": _nonblank_string(),
                "text": _nonblank_string(),
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES = frozenset(tool["name"] for tool in TOOLS)
