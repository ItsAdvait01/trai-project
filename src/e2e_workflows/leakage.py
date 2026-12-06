"""Spec synthesis, private symbol extraction, and zero-leakage verification."""

from __future__ import annotations

import ast
import re
from typing import Iterable

from e2e_workflows.llm import LLMProvider
from e2e_workflows.models import CandidatePatches, LeakageReport, TaskMode
from e2e_workflows.patches import extract_added_lines_by_file

_DUNDER_ALLOWLIST = frozenset(
    {
        "__init__",
        "__new__",
        "__del__",
        "__repr__",
        "__str__",
        "__bytes__",
        "__format__",
        "__lt__",
        "__le__",
        "__eq__",
        "__ne__",
        "__gt__",
        "__ge__",
        "__hash__",
        "__bool__",
        "__getattr__",
        "__getattribute__",
        "__setattr__",
        "__delattr__",
        "__dir__",
        "__get__",
        "__set__",
        "__delete__",
        "__call__",
        "__len__",
        "__getitem__",
        "__setitem__",
        "__delitem__",
        "__iter__",
        "__next__",
        "__contains__",
        "__enter__",
        "__exit__",
        "__aenter__",
        "__aexit__",
        "__aiter__",
        "__anext__",
        "__await__",
        "__all__",
        "__name__",
        "__main__",
        "__file__",
        "__doc__",
    }
)

_DEF_OR_CLASS_RE = re.compile(r"^\s*(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
_ASSIGN_RE = re.compile(r"^\s*(_[A-Za-z0-9_]+)\s*(?::[^=]+)?=")
_PRIVATE_IDENT_RE = re.compile(r"\b(_[A-Za-z0-9_]{2,})\b")


class SymbolExtractor:
    """Extracts private and internal symbols from gold.patch and test.patch."""

    @staticmethod
    def extract_from_patch(
        patch_text: str,
        *,
        include_test_names: bool = True,
        include_all_gold_defs: bool = False,
    ) -> list[str]:
        """Extract symbols introduced in added lines of a unified diff."""
        by_file = extract_added_lines_by_file(patch_text)
        found: set[str] = set()

        for file_path, lines in by_file.items():
            snippet = "\n".join(lines)
            is_python = file_path.endswith(".py")
            if is_python:
                found.update(
                    SymbolExtractor._extract_ast_symbols(
                        snippet,
                        include_test_names=include_test_names,
                        include_all_defs=include_all_gold_defs,
                    )
                )
            # Always run line-level regex extraction as fallback for hunk fragments
            for line in lines:
                m_def = _DEF_OR_CLASS_RE.match(line)
                if m_def:
                    sym = m_def.group(1)
                    if SymbolExtractor._should_flag(
                        sym,
                        include_test_names=include_test_names,
                        include_all_defs=include_all_gold_defs,
                    ):
                        found.add(sym)
                m_assign = _ASSIGN_RE.match(line)
                if m_assign:
                    sym = m_assign.group(1)
                    if sym not in _DUNDER_ALLOWLIST:
                        found.add(sym)
                for match in _PRIVATE_IDENT_RE.finditer(line):
                    sym = match.group(1)
                    if sym not in _DUNDER_ALLOWLIST and not sym.startswith("__"):
                        found.add(sym)

        return sorted(found)

    @staticmethod
    def _should_flag(
        name: str, *, include_test_names: bool, include_all_defs: bool
    ) -> bool:
        if name in _DUNDER_ALLOWLIST:
            return False
        if name.startswith("_"):
            return True
        if include_test_names and (name.startswith("test_") or name.startswith("Test")):
            return True
        if include_all_defs:
            return True
        return False

    @staticmethod
    def _extract_ast_symbols(
        source: str, *, include_test_names: bool, include_all_defs: bool
    ) -> set[str]:
        symbols: set[str] = set()
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return symbols

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if SymbolExtractor._should_flag(
                    node.name,
                    include_test_names=include_test_names,
                    include_all_defs=include_all_defs,
                ):
                    symbols.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                if node.id.startswith("_") and node.id not in _DUNDER_ALLOWLIST:
                    symbols.add(node.id)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
                if node.attr.startswith("_") and node.attr not in _DUNDER_ALLOWLIST:
                    symbols.add(node.attr)
        return symbols


class LeakageChecker:
    """Checks a synthesized specification for zero private symbol leakage."""

    def extract_sensitive_symbols(
        self,
        candidate: CandidatePatches,
        extra_forbidden: Iterable[str] = (),
    ) -> list[str]:
        symbols: set[str] = set(extra_forbidden)
        symbols.update(candidate.forbidden_symbols)
        symbols.update(
            SymbolExtractor.extract_from_patch(
                candidate.gold_patch,
                include_test_names=True,
                include_all_gold_defs=False,
            )
        )
        symbols.update(
            SymbolExtractor.extract_from_patch(
                candidate.test_patch,
                include_test_names=True,
                include_all_gold_defs=False,
            )
        )
        return sorted(s for s in symbols if s and s not in _DUNDER_ALLOWLIST)

    def check(
        self,
        problem_statement: str,
        candidate: CandidatePatches,
        extra_forbidden: Iterable[str] = (),
        scrubbed_count: int = 0,
        scrubbed_symbols: Iterable[str] = (),
    ) -> LeakageReport:
        sensitive = self.extract_sensitive_symbols(candidate, extra_forbidden=extra_forbidden)
        leaked: list[str] = []
        for sym in sensitive:
            pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(sym)}(?![A-Za-z0-9_])")
            if pattern.search(problem_statement):
                leaked.append(sym)

        passed = len(leaked) == 0 and bool(problem_statement.strip())
        if not problem_statement.strip():
            details = "Synthesized problem_statement is empty."
        elif leaked:
            details = f"Detected leaked private/internal symbols: {', '.join(leaked)}"
        else:
            details = f"Zero private symbol leakage across {len(sensitive)} checked symbols."

        return LeakageReport(
            passed=passed,
            extracted_symbols=sensitive,
            leaked_symbols=leaked,
            scrubbed_symbols=sorted(set(scrubbed_symbols)),
            scrubbed_count=scrubbed_count,
            details=details,
        )


class SpecSynthesizer:
    """Synthesizes and scrubs a task specification to eliminate private symbol leakage."""

    def __init__(
        self,
        llm_provider: LLMProvider | None = None,
        leakage_checker: LeakageChecker | None = None,
    ) -> None:
        self.llm_provider = llm_provider
        self.leakage_checker = leakage_checker or LeakageChecker()

    def synthesize_and_scrub(
        self,
        *,
        mode: TaskMode,
        candidate: CandidatePatches,
        extra_forbidden: Iterable[str] = (),
        model_name: str = "default",
    ) -> tuple[str, LeakageReport]:
        """Generate or refine problem_statement, scrub sensitive symbols, and verify."""
        draft = candidate.raw_problem_statement.strip()

        if self.llm_provider is not None and not candidate.preserve_problem_statement:
            sensitive = self.leakage_checker.extract_sensitive_symbols(
                candidate, extra_forbidden=extra_forbidden
            )
            prompt = self._build_synthesis_prompt(mode, candidate, sensitive)
            response = self.llm_provider.generate(prompt=prompt, model=model_name)
            if response.strip():
                draft = response.strip()

        if not draft:
            summary = candidate.candidate_summary.strip() or f"Implement {mode.value} task."
            draft = (
                f"## Task ({mode.value})\n\n"
                f"{summary}\n\n"
                "Implement the required behavior cleanly while preserving all existing functionality."
            )

        scrubbed, scrubbed_count, scrubbed_symbols = self.scrub_text(
            draft,
            self.leakage_checker.extract_sensitive_symbols(
                candidate, extra_forbidden=extra_forbidden
            ),
        )
        report = self.leakage_checker.check(
            scrubbed,
            candidate,
            extra_forbidden=extra_forbidden,
            scrubbed_count=scrubbed_count,
            scrubbed_symbols=scrubbed_symbols,
        )
        return scrubbed, report

    @staticmethod
    def scrub_text(text: str, sensitive_symbols: Iterable[str]) -> tuple[str, int, list[str]]:
        """Remove or redact sensitive private/internal identifiers from text."""
        scrubbed = text
        count = 0
        removed: list[str] = []
        # Replace longer symbols first to avoid partial collisions
        for sym in sorted(set(sensitive_symbols), key=len, reverse=True):
            if not sym:
                continue
            pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(sym)}(?![A-Za-z0-9_])")
            replacement = "[internal helper]" if sym.startswith("_") else "[internal test]"
            scrubbed, n = pattern.subn(replacement, scrubbed)
            if n > 0:
                count += n
                removed.append(sym)
        return scrubbed, count, sorted(removed)

    @staticmethod
    def _build_synthesis_prompt(
        mode: TaskMode, candidate: CandidatePatches, sensitive: list[str]
    ) -> str:
        forbidden_line = ", ".join(sensitive) if sensitive else "(none)"
        return (
            "Synthesize a clear, self-contained engineering problem statement for a coding benchmark task.\n"
            f"Mode: {mode.value}\n"
            f"Candidate summary: {candidate.candidate_summary}\n"
            f"Existing draft: {candidate.raw_problem_statement}\n"
            "STRICT RULE: Do NOT mention any private helper names, internal test names, "
            f"or implementation secrets. Forbidden symbols: {forbidden_line}\n"
            "Describe only the observable behavior, public interfaces, and edge cases."
        )
