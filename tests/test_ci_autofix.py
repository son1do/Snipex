from __future__ import annotations

from pathlib import Path

from scripts.ci_autofix import (
    count_changed_lines,
    extract_json_payload,
    is_allowed_path,
    validate_edits,
)


def test_ci_autofix_path_guards():
    assert is_allowed_path("snipex/annotations.py") is True
    assert is_allowed_path("snipex/ui/editor.py") is True
    assert is_allowed_path("tests/test_annotations.py") is True
    assert is_allowed_path("main.py") is True

    # Forbidden or non-source paths
    assert is_allowed_path(".env") is False
    assert is_allowed_path(".env.local") is False
    assert is_allowed_path(".github/workflows/ci.yml") is False
    assert is_allowed_path("scripts/ci_autofix.py") is False
    assert is_allowed_path("requirements.txt") is False
    assert is_allowed_path("Snipex.spec") is False
    assert is_allowed_path("build_exe.ps1") is False
    assert is_allowed_path("../outside.py") is False
    assert is_allowed_path("snipex/../../evil.py") is False
    assert is_allowed_path("snipex/data.json") is False


def test_ci_autofix_change_volume_and_validation(tmp_path: Path):
    (tmp_path / "snipex").mkdir()
    target = tmp_path / "snipex" / "sample.py"
    target.write_text("x = 1\ny = 2\n", encoding="utf-8")

    ok, msg, edits = validate_edits(
        [{"path": "snipex/sample.py", "content": "x = 10\ny = 2\n"}],
        repo_root=tmp_path,
    )
    assert ok is True, msg
    assert len(edits) == 1
    assert count_changed_lines("x = 1\ny = 2\n", "x = 10\ny = 2\n") == 1

    # Reject too many changed lines
    big_content = "\n".join(f"v_{i} = {i}" for i in range(250)) + "\n"
    ok_big, reason_big, _ = validate_edits(
        [{"path": "snipex/sample.py", "content": big_content}],
        repo_root=tmp_path,
        max_lines=50,
    )
    assert ok_big is False
    assert "limit" in reason_big

    # Reject disallowed path
    ok_bad, reason_bad, _ = validate_edits(
        [{"path": ".github/workflows/ci.yml", "content": "bad"}],
        repo_root=tmp_path,
    )
    assert ok_bad is False
    assert "Disallowed" in reason_bad


def test_ci_autofix_extract_json_payload():
    fenced = 'Here is the fix:\n```json\n{"reason": "fix typo", "commit_message": "fix typo", "edits": []}\n```'
    data = extract_json_payload(fenced)
    assert data["reason"] == "fix typo"
    assert data["commit_message"] == "fix typo"
