"""The landing page's static copy of the hearing steps must match the state machine and the
procedure notes (no network, no LLM)."""
from __future__ import annotations

import unittest

from app.services.trial_state_machine import STEPS
from app.services.trial_steps_export import EXPORT_PATH, build_export, render_export


class TrialStepsExportTest(unittest.TestCase):
    def test_frontend_copy_is_up_to_date(self):
        self.assertTrue(EXPORT_PATH.exists(), "run: python -m app.services.trial_steps_export")
        self.assertEqual(EXPORT_PATH.read_text(encoding="utf-8"), render_export(),
                         "stale export, run: python -m app.services.trial_steps_export")

    def test_eleven_steps_in_order_with_state_machine_titles(self):
        steps = build_export()["steps"]
        self.assertEqual([s["step"] for s in steps], list(range(1, 12)))
        self.assertEqual([s["title"] for s in steps], [s.title for s in STEPS])
        self.assertTrue(all(s["note"] for s in steps))

    def test_export_carries_no_article_list(self):
        self.assertTrue(all(set(s) == {"step", "title", "note"} for s in build_export()["steps"]))


if __name__ == "__main__":
    unittest.main()
