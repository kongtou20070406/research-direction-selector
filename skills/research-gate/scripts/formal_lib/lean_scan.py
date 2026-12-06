"""Single canonical Lean 4 comment/string/bypass-token scanner shared by `formal_check.py` and `program.py`."""

from __future__ import annotations

import re
import sys
from typing import Any

sys.dont_write_bytecode = True

STANDARD_LEAN_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})

_LEAN_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|--[^\n]*|/-')
_LEAN_COMMENT_RE = re.compile(r"/-|-/")
_LEAN_DECL_RE = re.compile(r"\b(?:theorem|lemma|def|example)\s+([A-Za-z_][\w'.]*)")
_LEAN_THM_RE = re.compile(r"\b(?:theorem|lemma)\s+([A-Za-z_][\w'.]*)")
_LEAN_AXIOM_RE = re.compile(r"\baxiom\s+([A-Za-z_][\w'.]*)")
_LEAN_BYPASS_RE = re.compile(
    r"\b(sorry|sorryAx|admit|native_decide)\b"
    r"|@\[\s*(implemented_by|extern)\b[^\]]*\]"
    r"|\b(unsafe)\s+(?:def|theorem|lemma|abbrev)\b"
)
_LEAN_AXIOMS_LINE_RE = re.compile(r"'([^']+)' depends on axioms: \[([^\]]*)\]")
_LEAN_TRIVIAL_TRUE_RE = re.compile(
    r"\b(?:theorem|lemma)\s+([A-Za-z_][\w'.]*)(?:(?!:=).)*:\s*True\s*:=", re.S
)
_LEAN_CODE_SYM_RE = re.compile(r"@code_symbol:\s*([A-Za-z_][\w.]*)")
_LEAN_CODE_CONST_RE = re.compile(
    r"@code_const:\s*([A-Za-z_][\w.]*)\s*=\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
)
_LEAN_SCOPE_TOKEN_RE = re.compile(
    r"\b(namespace|section|end)\s+([A-Za-z_][\w'.]*)"
    r"|\b(section|end)\b"
    r"|\b(?:theorem|lemma)\s+([A-Za-z_][\w'.]*)"
)


def strip_lean_comments_and_strings(raw: str) -> tuple[str, int]:
    """Replace Lean comments/strings with spaces while preserving exact newlines; return `(cleaned, unclosed_depth)`."""
    depth = 0
    cursor = 0
    parts: list[str] = []
    while match := (_LEAN_COMMENT_RE if depth else _LEAN_TOKEN_RE).search(raw, cursor):
        segment = raw[cursor : match.start()]
        parts.append(re.sub(r"[^\n]", " ", segment) if depth else segment)
        tok = match.group(0)
        if tok == "/-":
            depth += 1
            parts.append("  ")
        elif tok == "-/" and depth:
            depth -= 1
            parts.append("  ")
        else:
            parts.append(re.sub(r"[^\n]", " ", tok))
        cursor = match.end()
    tail = raw[cursor:]
    parts.append(re.sub(r"[^\n]", " ", tail) if depth else tail)
    return "".join(parts), depth


def qualified_lean_theorems(cleaned: str) -> list[str]:
    """Extract theorem/lemma names qualified by enclosing `namespace` blocks."""
    ns_stack: list[tuple[str, bool]] = []  # (name, is_namespace)
    theorems: list[str] = []
    for m in _LEAN_SCOPE_TOKEN_RE.finditer(cleaned):
        if m.group(1):
            kw, ident = m.group(1), m.group(2)
            if kw == "namespace":
                for part in ident.split("."):
                    ns_stack.append((part, True))
            elif kw == "section":
                ns_stack.append((ident, False))
            elif kw == "end":
                for _ in ident.split("."):
                    if ns_stack:
                        ns_stack.pop()
        elif m.group(3):
            kw = m.group(3)
            if kw == "section":
                ns_stack.append(("", False))
            elif kw == "end" and ns_stack:
                ns_stack.pop()
        elif m.group(4):
            thm = m.group(4)
            prefix = ".".join(n for n, is_ns in ns_stack if is_ns and n)
            theorems.append(f"{prefix}.{thm}" if prefix else thm)
    return theorems


_qualified_lean_theorems = qualified_lean_theorems


def scan_lean_source(raw: str) -> dict[str, Any]:
    """Scan Lean 4 source text for declarations, bypass tokens, axioms, trivial `: True`, and `@code_*` bindings."""
    code_symbols: list[str] = []
    for sym in _LEAN_CODE_SYM_RE.findall(raw):
        if sym not in code_symbols:
            code_symbols.append(sym)
    code_constants: dict[str, float] = {}
    for cname, cval in _LEAN_CODE_CONST_RE.findall(raw):
        code_constants.setdefault(cname, float(cval))

    cleaned, unclosed_depth = strip_lean_comments_and_strings(raw)
    if unclosed_depth:
        return {
            "cleaned": cleaned,
            "unclosed_depth": unclosed_depth,
            "declarations": [],
            "theorems": [],
            "bypasses": [],
            "axioms": [],
            "trivial_true": [],
            "code_symbols": code_symbols,
            "code_constants": code_constants,
        }

    decls = _LEAN_DECL_RE.findall(cleaned)
    thms = qualified_lean_theorems(cleaned)
    bypasses = [
        {
            "line": cleaned.count("\n", 0, m.start()) + 1,
            "token": m.group(1) or m.group(2) or m.group(3) or m.group(0),
        }
        for m in _LEAN_BYPASS_RE.finditer(cleaned)
    ]
    axioms = [
        {
            "line": cleaned.count("\n", 0, m.start()) + 1,
            "name": m.group(1),
        }
        for m in _LEAN_AXIOM_RE.finditer(cleaned)
    ]
    trivial_true = [
        {
            "line": cleaned.count("\n", 0, m.start()) + 1,
            "name": m.group(1),
        }
        for m in _LEAN_TRIVIAL_TRUE_RE.finditer(cleaned)
    ]
    return {
        "cleaned": cleaned,
        "unclosed_depth": 0,
        "declarations": decls,
        "theorems": thms,
        "bypasses": bypasses,
        "axioms": axioms,
        "trivial_true": trivial_true,
        "code_symbols": code_symbols,
        "code_constants": code_constants,
    }
