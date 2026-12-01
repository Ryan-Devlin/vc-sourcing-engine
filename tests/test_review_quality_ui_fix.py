"""Screening-routing invariants in filter.py.

The Streamlit dashboard these tests also used to inspect was removed; the
assertions about the screening logic itself are kept unchanged.
"""

import unittest
from pathlib import Path


class ReviewQualityUiFixTests(unittest.TestCase):
    def setUp(self):
        self.filter = Path("filter.py").read_text(encoding="utf-8")

    def test_review_floor_is_enforced(self):
        self.assertIn("review_floor = 25", self.filter)
        self.assertIn("signal_dimensions >= 1", self.filter)

    def test_low_signal_is_not_hard_denied(self):
        # 2026-08-08: there is no more separate "insufficient" limbo bucket
        # -- a low-signal, non-disqualified company is Needs Review, the
        # same as everything else that isn't a factual denial.
        self.assertIn(
            'result.at[index, "routing_bucket"] = "review"',
            self.filter,
        )

    def test_enterprise_rescue_signal_is_still_computed(self):
        self.assertIn("enterprise_rescue_signal", self.filter)

    def test_needs_review_is_not_automatically_positive_training_data(self):
        self.assertNotIn("trusted_human_training_yes", self.filter)
        self.assertNotIn("human_training_basket_no", self.filter)
        self.assertIn('result.at[idx, "training_basket"]', self.filter)

    def test_required_keyword_miss_is_recorded_as_a_screened_out_reason(self):
        # 2026-08-08: a keyword miss no longer hides a company in a separate
        # limbo bucket -- there is none left. It still shows up as a
        # persisted reason for context, but the company remains visible in
        # Needs Review like anything else that isn't a factual denial.
        self.assertIn("missing_required_keywords", self.filter)


if __name__ == "__main__":
    unittest.main()
