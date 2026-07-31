from tools.check_public_artifacts import scan_public_artifacts


def test_public_artifacts_are_sanitized_and_evidence_passed() -> None:
    assert scan_public_artifacts() == []
