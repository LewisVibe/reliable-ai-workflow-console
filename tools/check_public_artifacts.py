"""Reject secrets, private paths, and unsafe lifecycle state in public evidence."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_ROOTS = ("docs", "examples", "reports")
PUBLIC_FILES = ("README.md", "SECURITY.md", ".env.example")
TEXT_SUFFIXES = {".css", ".env", ".html", ".js", ".json", ".md", ".mjs", ".txt"}

FORBIDDEN_PATTERNS = {
    "Windows user profile path": re.compile(r"(?i)\b[a-z]:[\\/]+users[\\/]+"),
    "private workspace path": re.compile(r"(?i)\be:[\\/]+upwork\b"),
    "OpenAI-style API key": re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    "GitHub token": re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]{20,}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "literal bearer credential": re.compile(
        r"(?i)\bBearer\s+(?!<|synthetic\b|\$)[A-Za-z0-9._~-]{16,}\b"
    ),
}
EMAIL_PATTERN = re.compile(
    r"(?i)\b[A-Z0-9._%+-]+@([A-Z0-9.-]+\.[A-Z]{2,})\b"
)
FICTIONAL_EMAIL_DOMAINS = {"example.com", "example.invalid"}


def public_paths() -> list[Path]:
    paths = [REPO_ROOT / name for name in PUBLIC_FILES]
    for root_name in PUBLIC_ROOTS:
        root = REPO_ROOT / root_name
        if root.exists():
            paths.extend(path for path in root.rglob("*") if path.is_file())
    return sorted(set(paths))


def scan_text(path: Path, text: str) -> list[str]:
    violations: list[str] = []
    for label, pattern in FORBIDDEN_PATTERNS.items():
        if pattern.search(text):
            violations.append(f"{path.relative_to(REPO_ROOT)}: {label}")
    for match in EMAIL_PATTERN.finditer(text):
        domain = match.group(1).lower()
        if domain not in FICTIONAL_EMAIL_DOMAINS:
            violations.append(
                f"{path.relative_to(REPO_ROOT)}: non-fictional email domain {domain}"
            )
    return violations


def check_workflow() -> list[str]:
    path = REPO_ROOT / "examples" / "n8n-relayops-intake.json"
    workflow = json.loads(path.read_text(encoding="utf-8"))
    violations: list[str] = []
    if workflow.get("active") is not False:
        violations.append(f"{path.relative_to(REPO_ROOT)}: workflow is active")
    if workflow.get("triggerCount") != 2:
        violations.append(
            f"{path.relative_to(REPO_ROOT)}: triggerCount must remain 2"
        )
    if "credentials" in workflow:
        violations.append(
            f"{path.relative_to(REPO_ROOT)}: top-level credentials are present"
        )
    return violations


def check_report() -> list[str]:
    path = REPO_ROOT / "reports" / "n8n-relayops-e2e.json"
    if not path.exists():
        return [f"{path.relative_to(REPO_ROOT)}: evidence report is missing"]
    report = json.loads(path.read_text(encoding="utf-8"))
    violations: list[str] = []
    if report.get("summary", {}).get("success") is not True:
        violations.append(
            f"{path.relative_to(REPO_ROOT)}: end-to-end summary is not successful"
        )
    if report.get("runtime", {}).get("external_actions_enabled") is not False:
        violations.append(
            f"{path.relative_to(REPO_ROOT)}: external actions were not disabled"
        )
    required_lifecycle = {
        "checked_in_initially_inactive",
        "imported_inactive",
        "imported_version_pinned",
        "owner_mapping_present",
        "temporarily_published",
        "published_version_matches",
        "published_webhooks_present",
        "both_webhooks_registered",
        "final_export_inactive",
        "checked_in_final_inactive",
    }
    lifecycle = report.get("lifecycle", {})
    for field in required_lifecycle:
        if lifecycle.get(field) is not True:
            violations.append(
                f"{path.relative_to(REPO_ROOT)}: lifecycle check {field} did not pass"
            )
    return violations


def scan_public_artifacts() -> list[str]:
    violations: list[str] = []
    for path in public_paths():
        raw = path.read_bytes()
        if path.suffix.lower() in TEXT_SUFFIXES or path.name == ".env.example":
            violations.extend(scan_text(path, raw.decode("utf-8", errors="replace")))
        else:
            lowered = raw.lower()
            for marker in (b"c:\\users\\", b"c:/users/", b"e:\\upwork", b"e:/upwork"):
                if marker in lowered:
                    violations.append(
                        f"{path.relative_to(REPO_ROOT)}: private path bytes"
                    )
                    break
    violations.extend(check_workflow())
    violations.extend(check_report())
    return sorted(set(violations))


def main() -> int:
    violations = scan_public_artifacts()
    if violations:
        print("Public artifact check failed:")
        for violation in violations:
            print(f"- {violation}")
        return 1
    print("Public artifact check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
