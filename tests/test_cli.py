"""End-to-end CLI and configuration precedence tests."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from slopberg.cli import main
from slopberg.core.config import load_config
from slopberg.core.privacy import PrivacyMode

EXAMPLE_PLUGIN_DIR = Path(__file__).resolve().parents[1] / "examples/custom_signal_plugin/src/donchian_example"


def _run_cli(*argv: str) -> tuple[int, str]:
    """Run CLI in a clean isolated environment/cwd so user config or external sinks can never interfere."""
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SLOPBERG_")}
    buf = StringIO()
    with tempfile.TemporaryDirectory() as isolated_cwd:
        old_cwd = Path.cwd()
        try:
            os.chdir(isolated_cwd)
            with patch.dict(os.environ, clean_env, clear=True), redirect_stdout(buf):
                code = main(argv)
        finally:
            os.chdir(old_cwd)
    return code, buf.getvalue()


class CliAndConfigTests(unittest.TestCase):
    def test_config_precedence_cli_over_env_over_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "slopberg.toml"
            cfg_file.write_text(
                '[general]\nlocale = "zh-CN"\nprivacy_mode = "analytics"\n\n'
                '[signals]\nprimary = "ma-trend-v1"\ncompare = ["value-momentum-v1"]\n',
                encoding="utf-8",
            )
            from_toml = load_config(cfg_file, env={})
            self.assertEqual(from_toml.locale, "zh-CN")
            self.assertEqual(from_toml.privacy_mode, PrivacyMode.ANALYTICS)
            self.assertEqual(from_toml.signals.primary, "ma-trend-v1")

            from_env = load_config(
                cfg_file,
                env={"SLOPBERG_PRIVACY_MODE": "personal", "SLOPBERG_SIGNAL_PRIMARY": "value-momentum-v1"},
            )
            self.assertEqual(from_env.privacy_mode, PrivacyMode.PERSONAL)
            self.assertEqual(from_env.signals.primary, "value-momentum-v1")

            from_cli = load_config(
                cfg_file,
                env={"SLOPBERG_PRIVACY_MODE": "personal"},
                cli_overrides={"privacy_mode": "research"},
            )
            self.assertEqual(from_cli.privacy_mode, PrivacyMode.RESEARCH)

    def test_doctor_and_engines_json(self) -> None:
        code, out = _run_cli("doctor", "--json")
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual(doc["privacy_mode"], "research")
        self.assertIn("value-momentum-v1", doc["discovered_engines"])
        self.assertIn("ma-trend-v1", doc["discovered_engines"])

        code, out = _run_cli("engines", "--plugin-dir", str(EXAMPLE_PLUGIN_DIR), "--json")
        self.assertEqual(code, 0)
        eng = json.loads(out)
        ids = {row["engine_id"] for row in eng["engines"]}
        self.assertIn("donchian-breakout-v1", ids)

    def test_demo_swaps_external_5_factor_engine_and_respects_privacy_and_locale(self) -> None:
        code, out = _run_cli(
            "demo",
            "--plugin-dir",
            str(EXAMPLE_PLUGIN_DIR),
            "--primary",
            "donchian-breakout-v1",
            "--privacy-mode",
            "analytics",
            "--json",
        )
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["board"]["primary_engine_id"], "donchian-breakout-v1")
        self.assertIsNone(data["portfolio"]["total_value"])
        self.assertIn("commodity_etf", data["portfolio"]["asset_class_weights"])

        code, zh_out = _run_cli("demo", "--locale", "zh-CN", "--symbols", "AAPL,SGOV")
        self.assertEqual(code, 0)
        self.assertIn("Slopberg 信号看板", zh_out)

    def test_replay_cli_json_output(self) -> None:
        code, out = _run_cli(
            "replay",
            "--engine",
            "ma-trend-v1",
            "--symbols",
            "AAPL,SPY",
            "--start",
            "2026-06-01",
            "--format",
            "json",
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["engine_id"], "ma-trend-v1")
        self.assertGreater(payload["sessions_checked"], 100)

    def test_notify_cli_idempotent_json_and_zh_locale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "deliveries.sqlite3"
            code1, out1 = _run_cli("notify", "--provider", "demo", "--channel", "stdout", "--state-db", str(db), "--json")
            self.assertEqual(code1, 0)
            p1 = json.loads(out1)
            self.assertEqual(p1["receipt"]["status"], "sent")
            self.assertEqual(p1["digest"]["engine_id"], "value-momentum-v1")

            code2, out2 = _run_cli("notify", "--provider", "demo", "--channel", "stdout", "--state-db", str(db), "--json")
            self.assertEqual(code2, 0)
            p2 = json.loads(out2)
            self.assertEqual(p2["receipt"]["status"], "skipped_duplicate")

            code3, out3 = _run_cli("notify", "--provider", "demo", "--channel", "stdout", "--locale", "zh-CN", "--dry-run", "--json")
            self.assertEqual(code3, 0)
            p3 = json.loads(out3)
            self.assertEqual(p3["receipt"]["status"], "dry_run")
            self.assertEqual(p3["digest"]["locale"], "zh-CN")

    def test_sync_cli_requires_data_dir_and_targets(self) -> None:
        code, _ = _run_cli("sync")
        self.assertEqual(code, 2)
        with tempfile.TemporaryDirectory() as tmp:
            code2, _ = _run_cli("sync", "--data-dir", tmp)
            self.assertEqual(code2, 2)


if __name__ == "__main__":
    unittest.main()
