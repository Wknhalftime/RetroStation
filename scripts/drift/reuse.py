"""Check 3, claimed reuse: a docstring or comment says a function applies another module's rule
or predicate, and the function doesn't use that module (J29 target 2; pilot D2).

A claim reads "X's predicate / rule / test / check / filter" or "same rule as X". X is either
- **code** (``name``, a dotted or snake_case name, CamelCase): the claim holds when the function
  refers to that name; or
- **a phrase** with a capitalised word ("2b's Unmapped page predicate"): the word is looked up in
  backend module names and module docstrings' first lines, and the claim holds when the function
  uses a name from one of those modules or a backend module they import.

SPEC ids ("S2's rule", "C59's rule"), phase labels and lowercase phrases ("the view's rule") name
no code, so they are not checked. A claim whose code name is defined nowhere in backend (a SQL
view, say) is not checked either.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from dataclasses import dataclass, field

from .findings import CheckKind, DriftFinding, Severity, at
from .text import clip
from .tree import Tree

_NOUN = r"(?:predicate|rule|test|check|filter)"
_OWNER = r"``[\w.]+``|`[\w.]+`|[\w.]+"
_CLAIM = re.compile(
    rf"(?P<owner>{_OWNER})'s\s+(?P<mid>(?:[\w-]+\s+){{0,3}}?){_NOUN}\b"
    rf"|\bsame {_NOUN} as (?P<owner2>{_OWNER})(?P<mid2>(?:\s+[A-Z][\w-]*){{0,3}})"
)
_SPEC_ID = re.compile(r"^(?:[A-Z]\d+[a-z]?|AUD-\w+|R\d*[a-z]?(?:-[a-z])?|\d(?:\.\d)?[a-z]?)$")
_CAMEL = re.compile(r"^[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+$")
_PROPER = re.compile(r"^[A-Z][a-z]{3,}$")
# What comes just before a claim that says the function applies the rule, not describes it.
_APPLIED = re.compile(
    r"(?:\(|\b(?:by|per|via|uses?|using|appl(?:y|ies)|reuses?|same as|as)\s+(?:the\s+)?)$"
)


@dataclass
class _Module:
    name: str
    path: str
    tree: ast.Module
    defines: set[str] = field(default_factory=set)
    origins: dict[str, str] = field(default_factory=dict)  # local name -> module it comes from
    imports: set[str] = field(default_factory=set)
    heading: str = ""


def _module_name(path: str) -> str:
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def _index(tree: Tree) -> dict[str, _Module]:
    modules: dict[str, _Module] = {}
    known = {
        _module_name(p) for p in tree.paths() if p.startswith("backend/") and p.endswith(".py")
    }
    for path in sorted(tree.paths()):
        if not (path.startswith("backend/") and path.endswith(".py")):
            continue
        text = tree.read(path)
        if text is None:
            continue
        try:
            parsed = ast.parse(text)
        except SyntaxError:
            continue
        module = _Module(_module_name(path), path, parsed)
        doc = ast.get_docstring(parsed) or ""
        module.heading = doc.strip().splitlines()[0] if doc.strip() else ""
        for node in ast.walk(parsed):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                module.defines.add(node.name)
        for node in parsed.body:
            if isinstance(node, ast.Assign | ast.AnnAssign):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                module.defines.update(t.id for t in targets if isinstance(t, ast.Name))
            elif isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    full = f"{node.module}.{alias.name}"
                    origin = full if full in known else node.module
                    module.origins[alias.asname or alias.name] = origin
                    module.imports.add(origin)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    module.origins[alias.asname or alias.name] = alias.name
                    module.imports.add(alias.name)
        for name in module.defines:
            module.origins.setdefault(name, module.name)
        modules[module.name] = module
    return modules


@dataclass(frozen=True)
class _Claim:
    line: int
    text: str
    code: str | None  # the code name claimed, or None for a phrase
    words: tuple[str, ...]  # a phrase's capitalised words
    applied: bool  # "(X's rule)", "by X's rule": the function says it applies it


def _claims_in(text: str, first_line: int) -> list[_Claim]:
    claims: list[_Claim] = []
    for found in _CLAIM.finditer(text):
        owner = (found.group("owner") or found.group("owner2") or "").strip("`")
        mid = found.group("mid") or found.group("mid2") or ""
        line = first_line + text.count("\n", 0, found.start())
        snippet = text[max(0, found.start() - 60) : found.end() + 20]
        applied = _APPLIED.search(text[max(0, found.start() - 30) : found.start()]) is not None
        if _SPEC_ID.match(owner):
            words = tuple(w for w in mid.split() if _PROPER.match(w))
            if words:
                claims.append(_Claim(line, snippet, None, words, applied))
        elif "_" in owner or "." in owner or _CAMEL.match(owner) or "`" in found.group(0):
            claims.append(_Claim(line, snippet, owner, (), applied))
        else:
            words = tuple(w for w in (owner, *mid.split()) if _PROPER.match(w))
            if words:
                claims.append(_Claim(line, snippet, None, words, applied))
    return claims


def _comments(text: str) -> list[tuple[int, str]]:
    try:
        return [
            (tok.start[0], tok.string)
            for tok in tokenize.generate_tokens(io.StringIO(text).readline)
            if tok.type == tokenize.COMMENT
        ]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return []


Scope = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def _scopes(module: ast.Module) -> list[Scope]:
    return [
        n
        for n in ast.walk(module)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    ]


def _innermost(scopes: list[Scope], line: int) -> Scope | None:
    holding = [s for s in scopes if s.lineno <= line <= (s.end_lineno or s.lineno)]
    return min(holding, key=lambda s: (s.end_lineno or s.lineno) - s.lineno, default=None)


def _refs(scope: Scope) -> tuple[set[str], set[str]]:
    """The names *scope* reads, and the attribute names it reads."""
    names: set[str] = set()
    attrs: set[str] = set()
    for node in ast.walk(scope):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            attrs.add(node.attr)
    return names, attrs


def _called_modules(scope: Scope, module: _Module) -> set[str]:
    """The modules whose functions *scope* calls by name: ``f()`` with f imported or defined in
    the module, and ``alias.f()`` with alias an imported module. Calls on objects resolve to
    nothing, and a type or constant read is not a call."""
    called: set[str] = set()
    for node in ast.walk(scope):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in module.origins:
            called.add(module.origins[func.id])
        elif (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in module.origins
        ):
            called.add(module.origins[func.value.id])
    return called


def _phrase_modules(words: tuple[str, ...], modules: dict[str, _Module]) -> set[str]:
    found: set[str] = set()
    for word in words:
        low = word.lower()
        for module in modules.values():
            stem = module.name.rsplit(".", 1)[-1]
            if low in stem or re.search(rf"\b{re.escape(low)}\b", module.heading.lower()):
                found.add(module.name)
    hops = {imp for m in found for imp in modules[m].imports if imp.startswith("backend")}
    return found | hops


def _uses(origin_modules: set[str], resolved: set[str]) -> bool:
    return any(o == r or o.startswith(r + ".") for o in origin_modules for r in resolved)


def _judge(claim: _Claim, scope: Scope, module: _Module, modules: dict[str, _Module]) -> str | None:
    """Why the claim fails, or None when it holds or names nothing checkable."""
    names, attrs = _refs(scope)
    if claim.code is not None:
        target = claim.code.rsplit(".", 1)[-1]
        definers = sorted(m.path for m in modules.values() if target in m.defines)
        if not definers or target in names or target in attrs:
            return None
        return f"never refers to {target} (defined in {', '.join(definers[:2])})"
    resolved = _phrase_modules(claim.words, modules)
    if not resolved:
        return None
    called = _called_modules(scope, module)
    if _uses(called, resolved):
        return None
    calls = ", ".join(sorted(called - {module.name})) or "no imported function"
    return (
        f"'{' '.join(claim.words)}' resolves to {len(resolved)} backend modules "
        f"({', '.join(sorted(resolved)[:2])}, …); the function calls none of them "
        f"(it calls {calls})"
    )


def claimed_reuse(tree: Tree) -> list[DriftFinding]:
    modules = _index(tree)
    findings: list[DriftFinding] = []
    for module in modules.values():
        text = tree.read(module.path) or ""
        scopes = _scopes(module.tree)
        notes: list[tuple[Scope, int, str]] = []
        for scope in scopes:
            doc = ast.get_docstring(scope, clean=False)
            if doc and scope.body:
                notes.append((scope, scope.body[0].lineno, doc))
        for line, comment in _comments(text):
            holder = _innermost(scopes, line)
            if holder is not None:
                notes.append((holder, line, comment))
        for scope, line, note in notes:
            for claim in _claims_in(note, line):
                why = _judge(claim, scope, module, modules)
                if why is not None:
                    findings.append(
                        DriftFinding(
                            CheckKind.CLAIMED_REUSE,
                            Severity.FLAG if claim.applied else Severity.INFO,
                            at(module.path, claim.line),
                            None,
                            f"{scope.name} claims '{clip(claim.text, 100)}' but {why}.",
                        )
                    )
    return findings
