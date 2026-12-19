# Student Support Tools

A FastAPI backend implementing eight tools for a student support system. The service reads the supplied JSON datasets and stores stateful actions separately; it does not use an LLM, frontend, external messaging, or production database.

## Run locally

From the repository root, in Windows PowerShell with Python 3.13:

```powershell
py -3.13 -m venv .venv
& .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```

- API documentation: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- Tool catalogue: [http://127.0.0.1:8000/tools](http://127.0.0.1:8000/tools)
- Tests: `python -m pytest`
- Compilation check: `python -m compileall -q app`

## What I found in the data

- There are 15 students, 15 parents and 3 coaches. Parent links include siblings ST005/ST006 under P004, and two parents P006/P007 linked to ST008.
- ST015 has no roadmap. ST013 is paused. ST011's supplied name is formatted as ` aarav khanna` with a leading space and lowercase letters.
- Sessions include duplicate ID S057, both `Z` and numeric-offset timestamps, scheduled S006 in the past, and cancelled S009 in the future. `meta.json` sets the authoritative time to `2026-12-21T10:00:00+05:30`.
- Progress dates use both `YYYY-MM-DD` and `DD/MM/YYYY`; L010 refers to `st003` in lowercase.
- FAQs include audience restrictions and conflicting policies: F002/F017 give different rescheduling limits, while F003/F018 give different refund terms.

## Assumptions and decisions

- Teens can access themselves, parents their linked students, and coaches their assigned students. Inaccessible student/session targets return `not_found` to avoid revealing whether they exist.
- Missing roadmaps and unsupported FAQ questions are not fabricated. Internal FAQs are available only to coaches. Conflicting FAQ answers are returned with their dates; the newest entry is not assumed authoritative.
- Sessions are deduplicated by ID, retaining the first source record. Upcoming/past uses start time relative to `meta.now`; future cancelled sessions remain listed with cancelled status. Progress dates are normalized and date bounds are inclusive.
- Rescheduling requires an eligible scheduled session that has not started, a timezone-aware future time, and no overlap with another non-cancelled session for that student. No notice-period or monthly limit is applied because the supplied FAQ policies conflict.
- Reschedules, escalations and feedback are stored in `actions_log.jsonl`; reset clears that history without changing source JSON. Persisted records are validated and invalid history fails closed.
- Log replacement uses a flushed, synced temporary file and atomic replacement. The containing directory is not synced, so sudden power-loss durability is not guaranteed.

## Verification

`python -m pytest`: **143 passed** (one dependency deprecation warning). `python -m compileall -q app`: passed.
