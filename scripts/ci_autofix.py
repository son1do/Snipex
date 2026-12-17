from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

ALLOWED_PREFIXES = ("snipex/", "tests/")
ALLOWED_EXACT_FILES = {"main.py"}
ALLOWED_EXTENSIONS = {".py"}
FORBIDDEN_PATTERNS = (
    re.compile(r"(^|/)\.env($|\.)"),
    re.compile(r"(^|/)\.git(/|$)"),
    re.compile(r"(^|/)\.github(/|$)"),
    re.compile(r"(^|/)scripts(/|$)"),
    re.compile(r"(^|/)requirements.*\.txt$"),
    re.compile(r"(^|/)Snipex\.spec$"),
    re.compile(r"(^|/)build_exe\.ps1$"),
)

MAX_CHANGED_FILES = int(os.environ.get("AUTOFIX_MAX_FILES", "5"))
MAX_CHANGED_LINES = int(os.environ.get("AUTOFIX_MAX_LINES", "200"))
MAX_ROUNDS = 2


def normalize_rel_path(rel_path: str) -> str:
    return rel_path.replace("\\", "/").lstrip("./")


def is_allowed_path(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path)
    if not norm or norm.startswith("/") or ".." in Path(norm).parts:
        return False
    for pat in FORBIDDEN_PATTERNS:
        if pat.search(norm):
            return False
    if norm in ALLOWED_EXACT_FILES:
        return True
    if Path(norm).suffix.lower() not in ALLOWED_EXTENSIONS:
        return False
    return any(norm.startswith(prefix) for prefix in ALLOWED_PREFIXES)


def count_changed_lines(old_text: str, new_text: str) -> int:
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    common_prefix = 0
    for a, b in zip(old_lines, new_lines):
        if a == b:
            common_prefix += 1
        else:
            break
    old_rem = old_lines[common_prefix:]
    new_rem = new_lines[common_prefix:]
    common_suffix = 0
    for a, b in zip(reversed(old_rem), reversed(new_rem)):
        if a == b:
            common_suffix += 1
        else:
            break
    changed_old = len(old_rem) - common_suffix
    changed_new = len(new_rem) - common_suffix
    return max(changed_old, changed_new)


def validate_edits(
    edits: list[dict[str, str]],
    repo_root: Path = REPO_ROOT,
    max_files: int = MAX_CHANGED_FILES,
    max_lines: int = MAX_CHANGED_LINES,
) -> tuple[bool, str, list[tuple[str, str]]]:
    if not edits:
        return False, "No edits proposed by Gemini.", []
    if len(edits) > max_files:
        return False, f"Too many files modified ({len(edits)} > {max_files}).", []

    total_lines = 0
    validated: list[tuple[str, str]] = []
    seen: set[str] = set()

    for entry in edits:
        rel = normalize_rel_path(str(entry.get("path", "")))
        content = entry.get("content")
        if not isinstance(content, str):
            return False, f"Invalid content for {rel}.", []
        if rel in seen:
            return False, f"Duplicate edit for {rel}.", []
        seen.add(rel)

        if not is_allowed_path(rel):
            return False, f"Disallowed path: {rel}", []

        target = (repo_root / rel).resolve()
        try:
            target.relative_to(repo_root.resolve())
        except ValueError:
            return False, f"Path escapes repository root: {rel}", []

        old_text = target.read_text(encoding="utf-8") if target.exists() else ""
        total_lines += count_changed_lines(old_text, content)
        if total_lines > max_lines:
            return False, f"Total changed lines exceeded limit ({total_lines} > {max_lines}).", []

        validated.append((rel, content))

    return True, "ok", validated


def extract_json_payload(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence_match:
        text = fence_match.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("No JSON object found in model output.")
    return json.loads(text[start : end + 1])


def write_github_output(values: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with open(out_path, "a", encoding="utf-8") as fh:
        for key, val in values.items():
            clean = str(val).replace("\r", " ").replace("\n", " ").strip()
            fh.write(f"{key}={clean}\n")


def run_verification() -> tuple[bool, str, list[str]]:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    checks = [
        ("compileall", [sys.executable, "-m", "compileall", "-q", "snipex", "main.py", "tests"]),
        ("pytest", [sys.executable, "-m", "pytest", "-q"]),
    ]
    passed: list[str] = []
    for name, cmd in checks:
        proc = subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True)
        if proc.returncode != 0:
            log = (proc.stdout + "\n" + proc.stderr).strip()
            return False, f"[{name} failed]\n{log[-6000:]}", passed
        passed.append(name)
    return True, "", passed


def rollback_working_tree() -> None:
    subprocess.run(["git", "checkout", "--", "."], cwd=REPO_ROOT, check=False)


def collect_context_files(error_log: str) -> str:
    referenced: list[str] = []
    for match in re.findall(r"(?:snipex|tests)[\\/][A-Za-z0-9_\\/.-]+\.py", error_log):
        rel = normalize_rel_path(match)
        if is_allowed_path(rel) and rel not in referenced and (REPO_ROOT / rel).exists():
            referenced.append(rel)
    chunks: list[str] = []
    for rel in referenced[:6]:
        content = (REPO_ROOT / rel).read_text(encoding="utf-8")
        chunks.append(f"### FILE: {rel}\n```python\n{content[:16000]}\n```")
    return "\n\n".join(chunks)


def request_gemini_fix(error_log: str, round_idx: int, previous_feedback: str) -> dict[str, Any]:
    from google import genai  # imported lazily so unit tests run without google-genai

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set.")

    preferred = os.environ.get("GEMINI_MODEL", "").strip()
    models = list(
        dict.fromkeys(
            m for m in (preferred, "gemini-4-hydrogen", "gemini-4-neon", "gemini-3.5-flash-lite") if m
        )
    )

    context_block = collect_context_files(error_log)
    prompt = (
        "You are an automated CI repair engineer for the Snipex Python 3.12 desktop app.\n"
        "Fix the root cause of the failing CI checks with minimal, surgical edits.\n"
        "Rules:\n"
        "- Only edit files under `snipex/` or `tests/` or `main.py`.\n"
        f"- Edit at most {MAX_CHANGED_FILES} files and {MAX_CHANGED_LINES} total changed lines.\n"
        "- Return ONLY valid JSON with keys: `reason` (string), `commit_message` (imperative English 1-liner), "
        "`edits` (array of `{ \"path\": \"...\", \"content\": \"<full updated file content>\" }`).\n\n"
        f"Round: {round_idx}/{MAX_ROUNDS}\n"
        f"{('Previous round feedback: ' + previous_feedback + chr(10)) if previous_feedback else ''}\n"
        f"CI Error Log:\n```\n{error_log}\n```\n\n"
        f"Relevant Files:\n{context_block}\n"
    )

    client = genai.Client(api_key=api_key)
    last_exc: Exception | None = None
    for model in models:
        try:
            interaction = client.interactions.create(model=model, input=prompt, store=False)
            return extract_json_payload(interaction.output_text or "")
        except Exception as exc:
            last_exc = exc
            print(f"::warning::Gemini model {model} failed: {exc}")
    raise RuntimeError(f"All Gemini models failed: {last_exc}")


def main() -> int:
    ok, error_log, passed = run_verification()
    if ok:
        print("All verification checks already pass; nothing to auto-fix.")
        write_github_output({"fixed": "false", "verified_steps": ", ".join(passed)})
        return 0

    feedback = ""
    for round_idx in range(1, MAX_ROUNDS + 1):
        print(f"--- Auto-Fix Round {round_idx}/{MAX_ROUNDS} ---")
        try:
            proposal = request_gemini_fix(error_log, round_idx, feedback)
        except Exception as exc:
            write_github_output({"fixed": "false", "failure_summary": str(exc)})
            return 1

        edits = proposal.get("edits", [])
        valid, msg, validated = validate_edits(edits)
        if not valid:
            feedback = f"Guard rejected previous patch: {msg}"
            print(f"::warning::{feedback}")
            continue

        for rel, content in validated:
            target = REPO_ROOT / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        ok_after, new_err, passed_after = run_verification()
        if ok_after:
            touched = ", ".join(rel for rel, _ in validated)
            commit_msg = str(proposal.get("commit_message", "fix failing CI checks")).strip()
            reason = str(proposal.get("reason", "Repaired failing CI verification checks.")).strip()
            write_github_output(
                {
                    "fixed": "true",
                    "commit_message": commit_msg,
                    "reason": reason,
                    "touched_files": touched,
                    "verified_steps": ", ".join(passed_after),
                }
            )
            print(f"Auto-fix succeeded on round {round_idx}: {touched}")
            return 0

        rollback_working_tree()
        error_log = new_err
        feedback = f"Round {round_idx} patch failed verification and was rolled back."
        print(f"::warning::{feedback}")

    write_github_output(
        {
            "fixed": "false",
            "failure_summary": feedback or "Verification failed after maximum auto-fix rounds.",
        }
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
