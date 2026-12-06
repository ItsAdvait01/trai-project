"""Unified diff parsing, validation, and extraction from AI responses."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK_HEADER_RE = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$"
)
_CODE_FENCE_RE = re.compile(
    r"```(?:diff|patch|udiff)?\s*\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)


@dataclass
class PatchValidationResult:
    """Validation result for a unified diff."""

    valid: bool
    reason: str = ""
    touched_files: list[str] = field(default_factory=list)
    hunk_count: int = 0


def normalize_patch(patch_text: str) -> str:
    """Normalize line endings to LF and ensure trailing newline if non-empty."""
    normalized = patch_text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.strip() == "":
        return ""
    if not normalized.endswith("\n"):
        normalized += "\n"
    return normalized


def _strip_diff_prefix(path_token: str) -> str:
    token = path_token.strip().split("\t")[0].strip()
    if token in {"/dev/null", "dev/null"}:
        return "/dev/null"
    if token.startswith("a/") or token.startswith("b/"):
        return token[2:]
    return token


class PatchValidator:
    """Validates unified diff syntax and hunk line accounting."""

    @staticmethod
    def validate(patch_text: str, *, allow_empty: bool = False) -> PatchValidationResult:
        text = normalize_patch(patch_text)
        if not text:
            if allow_empty:
                return PatchValidationResult(valid=True, reason="Empty patch allowed")
            return PatchValidationResult(valid=False, reason="Patch is empty")

        lines = text.splitlines()
        i = 0
        file_headers = 0
        hunk_count = 0
        touched: list[str] = []

        while i < len(lines):
            line = lines[i]
            if line.startswith("diff --git "):
                i += 1
                continue
            if line.startswith(
                (
                    "index ",
                    "new file mode ",
                    "deleted file mode ",
                    "old mode ",
                    "new mode ",
                    "similarity index ",
                    "rename from ",
                    "rename to ",
                    "Binary files ",
                )
            ):
                i += 1
                continue

            if line.startswith("--- "):
                if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
                    return PatchValidationResult(
                        valid=False,
                        reason=f"Missing '+++' header after '---' at line {i + 1}",
                    )
                old_path = _strip_diff_prefix(line[4:])
                new_path = _strip_diff_prefix(lines[i + 1][4:])
                target = new_path if new_path != "/dev/null" else old_path
                if target != "/dev/null" and target not in touched:
                    touched.append(target)
                file_headers += 1
                i += 2

                # Expect at least one hunk for this file unless empty mode-only diff
                file_hunks = 0
                while i < len(lines):
                    cur = lines[i]
                    if cur.startswith("diff --git ") or cur.startswith("--- "):
                        break
                    if cur.startswith("@@ "):
                        match = _HUNK_HEADER_RE.match(cur)
                        if not match:
                            return PatchValidationResult(
                                valid=False,
                                reason=f"Malformed hunk header at line {i + 1}: {cur!r}",
                            )
                        old_expected = int(match.group(2)) if match.group(2) is not None else 1
                        new_expected = int(match.group(4)) if match.group(4) is not None else 1
                        i += 1
                        old_seen = 0
                        new_seen = 0
                        while i < len(lines) and (old_seen < old_expected or new_seen < new_expected):
                            hline = lines[i]
                            if hline.startswith(("--- ", "+++ ", "diff --git ", "@@ ")):
                                return PatchValidationResult(
                                    valid=False,
                                    reason=(
                                        f"Truncated hunk before line {i + 1}: "
                                        f"expected -{old_expected}/+{new_expected}, "
                                        f"got -{old_seen}/+{new_seen}"
                                    ),
                                )
                            if hline == r"\ No newline at end of file":
                                i += 1
                                continue
                            if hline.startswith(" "):
                                old_seen += 1
                                new_seen += 1
                            elif hline.startswith("-"):
                                old_seen += 1
                            elif hline.startswith("+"):
                                new_seen += 1
                            elif hline == "":
                                # Some serializers strip trailing space on empty context lines
                                old_seen += 1
                                new_seen += 1
                            else:
                                return PatchValidationResult(
                                    valid=False,
                                    reason=f"Invalid diff line prefix at line {i + 1}: {hline!r}",
                                )
                            i += 1

                        # Consume optional no-newline marker right after hunk
                        if i < len(lines) and lines[i] == r"\ No newline at end of file":
                            i += 1

                        if old_seen != old_expected or new_seen != new_expected:
                            return PatchValidationResult(
                                valid=False,
                                reason=(
                                    f"Hunk line count mismatch: expected -{old_expected}/+{new_expected}, "
                                    f"got -{old_seen}/+{new_seen}"
                                ),
                            )
                        hunk_count += 1
                        file_hunks += 1
                    elif cur.strip() == "":
                        i += 1
                    else:
                        return PatchValidationResult(
                            valid=False,
                            reason=f"Unexpected line outside hunk at line {i + 1}: {cur!r}",
                        )
                if file_hunks == 0:
                    return PatchValidationResult(
                        valid=False,
                        reason=f"File diff for {target!r} contains no hunks",
                    )
                continue

            if line.strip() == "":
                i += 1
                continue

            return PatchValidationResult(
                valid=False,
                reason=f"Unexpected top-level line {i + 1}: {line!r}",
            )

        if file_headers == 0 or hunk_count == 0:
            return PatchValidationResult(
                valid=False,
                reason="No valid file headers or hunks found in diff",
            )

        return PatchValidationResult(
            valid=True,
            reason="Valid unified diff",
            touched_files=touched,
            hunk_count=hunk_count,
        )


class DiffExtractor:
    """Extracts and validates a unified diff from raw AI model output."""

    @classmethod
    def extract(cls, raw_response: str) -> tuple[str | None, PatchValidationResult]:
        if not raw_response or not raw_response.strip():
            return None, PatchValidationResult(valid=False, reason="Empty model response")

        candidates: list[str] = []

        # 1. Look inside fenced code blocks first
        for match in _CODE_FENCE_RE.finditer(raw_response):
            block = match.group(1)
            if "--- " in block and "+++ " in block:
                candidates.append(block)

        # 2. Fallback: extract from first `diff --git` or `--- ` line in raw text
        if not candidates:
            lines = raw_response.replace("\r\n", "\n").splitlines()
            start_idx: int | None = None
            for idx, line in enumerate(lines):
                if line.startswith("diff --git ") or (
                    line.startswith("--- ")
                    and idx + 1 < len(lines)
                    and lines[idx + 1].startswith("+++ ")
                ):
                    start_idx = idx
                    break
            if start_idx is not None:
                candidates.append("\n".join(lines[start_idx:]))

        if not candidates:
            return None, PatchValidationResult(
                valid=False,
                reason="No unified diff markers ('--- '/'+++ ') found in response",
            )

        last_result = PatchValidationResult(valid=False, reason="Malformed diff")
        for candidate in candidates:
            normalized = normalize_patch(candidate)
            result = PatchValidator.validate(normalized, allow_empty=False)
            if result.valid:
                return normalized, result
            last_result = result

        return None, last_result


def touched_files_from_diff(patch_text: str) -> list[str]:
    """Return ordered unique relative paths touched by a unified diff."""
    result = PatchValidator.validate(patch_text, allow_empty=True)
    return result.touched_files


def extract_added_lines_by_file(patch_text: str) -> dict[str, list[str]]:
    """Return added lines (without leading '+') keyed by file path."""
    text = normalize_patch(patch_text)
    if not text:
        return {}

    added: dict[str, list[str]] = {}
    current_file: str | None = None
    in_hunk = False

    for line in text.splitlines():
        if line.startswith("+++ "):
            target = _strip_diff_prefix(line[4:])
            current_file = None if target == "/dev/null" else target
            in_hunk = False
            if current_file and current_file not in added:
                added[current_file] = []
        elif line.startswith("--- ") or line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@ "):
            in_hunk = True
        elif in_hunk and current_file is not None and line.startswith("+") and not line.startswith("+++"):
            added[current_file].append(line[1:])

    return added
