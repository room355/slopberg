"""Public repository hygiene gate blocking machine-specific paths, secrets, and OS bindings."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "dist", "build", "local"}
TEXT_SUFFIXES = {".py", ".md", ".toml", ".yml", ".yaml", ".json", ".txt", ".js", ".css", ".html", ""}


def _build_public_hygiene_patterns() -> tuple[tuple[str, re.Pattern[str]], ...]:
    # Strictly generic open-source hygiene rules (no private literals embedded in the public repo).
    specs = (
        ("macos_home_path", r"/" + "Users" + r"/[A-Za-z0-9._-]+"),
        ("linux_home_path", r"/" + "home" + r"/[A-Za-z0-9._-]+/"),
        ("windows_home_path", r"[A-Za-z]:\\" + "Users" + r"\\[A-Za-z0-9._-]+"),
        ("external_volume_path", r"/" + "Volumes" + r"/[A-Za-z0-9._-]+"),
        ("macos_launch_agent", "Launch" + "Agents"),
        ("private_tailscale_host", r"\.tail[a-z0-9-]+\." + "ts" + r"\.net"),
        ("apple_relay_email", "privaterelay" + r"\.appleid\.com"),
        ("openai_secret_key", r"\b" + "sk-" + r"[A-Za-z0-9_-]{20,}\b"),
        ("github_token", r"\b" + "ghp_" + r"[A-Za-z0-9]{20,}\b"),
    )
    return tuple((label, re.compile(pattern, re.IGNORECASE)) for label, pattern in specs)


class PublicHygieneGateTests(unittest.TestCase):
    def test_repository_contains_no_machine_paths_or_secrets(self) -> None:
        patterns = _build_public_hygiene_patterns()
        violations: list[str] = []
        scanned = 0

        for path in sorted(REPO_ROOT.rglob("*")):
            if path.is_dir():
                continue
            rel_path = path.relative_to(REPO_ROOT)
            if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel_path.parts):
                continue
            if path.suffix not in TEXT_SUFFIXES and path.name != "LICENSE":
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            scanned += 1
            rel = rel_path.as_posix()
            for lineno, line in enumerate(content.splitlines(), start=1):
                for label, regex in patterns:
                    if regex.search(line):
                        violations.append(f"{rel}:{lineno} [{label}] -> {line.strip()[:120]}")

        self.assertGreater(scanned, 15, "Hygiene gate scanned unexpectedly few files")
        self.assertEqual(violations, [], "Public hygiene gate failed:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
