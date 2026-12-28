"""Flag the mechanical AI-writing tells in text users read.

Usage: python scripts/check_prose.py [paths...]   (no paths: the default set below)

Covers README, the changelog, the docs site, the Docker Hub and Unraid descriptions, the SPA's source (comments
excluded) and the string literals in the Python package (docstrings and log messages excluded). Catches only
what a regex can: dashes used as punctuation, the padding words writing.md lists and the few glossary words with
one agreed replacement.
The rest of `.claude/rules/writing.md` needs a reader.
"""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_GLOBS = [
    "README.md",
    "CONTRIBUTING.md",
    "CHANGELOG.md",
    ".github/dockerhub-overview.md",
    "ca_profile.xml",
    "unraid-templates/*.xml",
    "docs/**/*.md",
    "docs/404.html",
    "docs/_includes/*.html",
    "docs/_layouts/*.html",
    "docs/_data/*.yml",
    "docs/llms.txt",
    "web/src/**/*.ts",
    "web/src/**/*.tsx",
    "shortlist/**/*.py",
]
# Their strings are prompts a model reads, not text shown to people, and the prompts use dashes.
PROMPT_FILES = frozenset(
    {"shortlist/engine/clients/search.py", "shortlist/engine/curator/base.py", "shortlist/engine/picking/taste.py"}
)
SKIP_NAMES = {"api-schema.d.ts"}
SKIP_SUFFIXES = (".test.ts", ".test.tsx")

# A lone em dash is the SPA's empty-value placeholder (`value ?? "—"`), not punctuation.
PLACEHOLDER_DASH = re.compile(r"""(["'`>]\s*)\u2014+(\s*["'`<])""")
# ...or the whole of a JSX text line.
PLACEHOLDER_LINE = re.compile(r"^\s*\u2014+\s*$")
DASH = re.compile(r"[\u2014\u2013]| -- ")
PADDING = re.compile(
    r"\b(genuinely|deliberately|simply|quietly|seamless(?:ly)?|robust(?:ly)?|effortless(?:ly)?|powerful"
    r"|worth knowing|it'?s important to note|under the hood|out of the box|the best part)\b",
    re.IGNORECASE,
)
# Glossary words with one agreed replacement: "share filter" and "person" (writing.md).
BANNED = re.compile(r"\b(privacy filters?|viewers?)\b", re.IGNORECASE)
FENCE = re.compile(r"^\s*(```|~~~)")
SCRIPT_BLOCK = re.compile(r"(<script\b[^>]*>)(.*?)(</script\b[^>]*>)", re.DOTALL | re.IGNORECASE)
# The empty-value placeholder as a Python string: the dash alone, or after a label's colon.
PY_PLACEHOLDER = re.compile(r"\s*:?\s*\u2014+\s*")


def _strip_ts_comments(text: str) -> str:
    """Blank out // and /* */ comments, keeping line numbers. Strings containing // survive well enough."""
    text = re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.DOTALL)
    return re.sub(r"(^|[^:\"'`])//[^\n]*", r"\1", text)


def _lines(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    if path.suffix in {".ts", ".tsx"}:
        text = _strip_ts_comments(text)
    if path.suffix in {".md", ".html"}:
        text = SCRIPT_BLOCK.sub(lambda m: m[1] + _strip_ts_comments(m[2]) + m[3], text)
    if path.suffix == ".md":
        out, fenced = [], False
        for line in text.splitlines():
            if FENCE.match(line):
                fenced = not fenced
                out.append("")
            else:
                out.append("" if fenced else re.sub(r"`[^`]*`", "", line))
        return out
    return text.splitlines()


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.as_posix()


def _is_logger_call(node: ast.AST) -> bool:
    """`logger.info(...)`, and chains such as `logger.opt(...).warning(...)`."""
    if not isinstance(node, ast.Call):
        return False
    target: ast.expr = node.func
    while isinstance(target, (ast.Attribute, ast.Call)):
        target = target.value if isinstance(target, ast.Attribute) else target.func
    return isinstance(target, ast.Name) and target.id == "logger"


def _python_strings(path: Path) -> list[tuple[int, str, bool]]:
    """(line, text, sits between two f-string values) for each string literal that could reach a person."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    unread: set[int] = set()
    between: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                unread.add(id(first.value))
        elif _is_logger_call(node):
            unread.update(id(child) for child in ast.walk(node))
        elif isinstance(node, ast.JoinedStr):
            between.update(id(part) for part in node.values[1:-1])
    return [
        (node.lineno, node.value, id(node) in between)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in unread
    ]


def _problems(number: int, line: str, has_dash: bool) -> list[str]:
    dashes = [f"{number}: dash used as punctuation"] if has_dash else []
    padding = [f"{number}: padding word '{match.group()}'" for match in PADDING.finditer(line)]
    banned = [f"{number}: '{match.group()}' is not in the glossary" for match in BANNED.finditer(line)]
    return dashes + padding + banned


def _check_python(path: Path) -> list[str]:
    dashes_allowed = _relative(path) in PROMPT_FILES
    problems = []
    for number, text, between_values in sorted(_python_strings(path)):
        placeholder = not between_values and PY_PLACEHOLDER.fullmatch(text)
        problems += _problems(number, text, bool(DASH.search(text)) and not (dashes_allowed or placeholder))
    return problems


def check(path: Path) -> list[str]:
    if path.suffix == ".py":
        return _check_python(path)
    problems = []
    for number, line in enumerate(_lines(path), start=1):
        bare = "" if PLACEHOLDER_LINE.match(line) else PLACEHOLDER_DASH.sub(r"\1\2", line)
        problems += _problems(number, line, bool(DASH.search(bare)))
    return problems


def files(args: list[str]) -> list[Path]:
    if args:
        return [Path(a).resolve() for a in args]
    found: set[Path] = set()
    for pattern in DEFAULT_GLOBS:
        found.update(ROOT.glob(pattern))
    return sorted(p for p in found if p.is_file() and p.name not in SKIP_NAMES and not p.name.endswith(SKIP_SUFFIXES))


def main(argv: list[str]) -> int:
    failed = 0
    for path in files(argv):
        for problem in check(path):
            print(f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}:{problem}")
            failed += 1
    if failed:
        print(f"\n{failed} problem(s). See .claude/rules/writing.md.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
