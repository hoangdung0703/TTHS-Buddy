"""Static export of the hearing steps for the public landing page: step titles from the state
machine and the procedure note of each step. The landing page is static and anonymous, so it cannot
read these from a session's state; the data is plain code constants, so it is written once to a
JSON file in the frontend and a test (tests/test_trial_steps_export.py) fails when the two drift.

Regenerate from backend/:  python -m app.services.trial_steps_export
"""
from __future__ import annotations

import json
from pathlib import Path

from app.services.trial_procedure_notes import PROCEDURE_NOTES, PROCEDURE_NOTES_REVIEWED
from app.services.trial_state_machine import STEPS

EXPORT_PATH = Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib" / "trialSteps.generated.json"


def build_export() -> dict:
    # Only titles and note texts: the landing page shows no Điều list for the steps.
    return {
        "_generated_by": "backend/app/services/trial_steps_export.py - do not edit by hand",
        "reviewed": PROCEDURE_NOTES_REVIEWED,
        "steps": [{"step": s.number, "title": s.title, "note": PROCEDURE_NOTES[s.number].text} for s in STEPS],
    }


def render_export() -> str:
    return json.dumps(build_export(), ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    EXPORT_PATH.write_text(render_export(), encoding="utf-8")
    print(f"wrote {EXPORT_PATH.name}: {len(STEPS)} steps")
