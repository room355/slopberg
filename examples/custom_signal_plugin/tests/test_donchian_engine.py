"""Conformance test showing how external Slopberg signal plugins verify themselves in CI."""

from __future__ import annotations

import unittest

from donchian_example.engine import create_engine
from slopberg.providers.demo import DemoProvider
from slopberg.sdk import verify_engine


class TestDonchianPluginConformance(unittest.TestCase):
    def test_donchian_breakout_passes_full_slopberg_conformance_suite(self) -> None:
        report = verify_engine(DemoProvider(), create_engine(), sample_sessions=8)
        self.assertTrue(report.passed, msg=str([c.to_dict() for c in report.checks if not c.passed]))


if __name__ == "__main__":
    unittest.main()
