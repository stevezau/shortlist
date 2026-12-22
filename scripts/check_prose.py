"""Flag the mechanical AI-writing tells in text users read.

Usage: python scripts/check_prose.py [paths...]   (no paths: the default set below)

Covers README, the docs site, the Docker Hub and Unraid descriptions, and the SPA's source (comments
excluded). Catches only what a regex can: dashes used as punctuation and a short list of padding words.
The rest of `.claude/rules/writing.md` needs a reader.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_GLOBS = [
    "README.md",
    "CONTRIBUTING.md",
    ".github/dockerhub-overview.md",
    "ca_profile.xml",
    "unraid-templates/*.xml",
    "docs/**/*.md",
    "docs/_includes/*.html",
    "docs/_layouts/*.html",
    "docs/_data/*.yml",
    "docs/llms.txt",
    "web/src/**/*.ts",
    "web/src/**/*.tsx",
]
SKIP_NAMES = {"api-schema.d.ts"}
SKIP_SUFFIXES = (".test.ts", ".test.tsx")

# A lone em dash is the SPA's empty-value placeholder (`value ?? "—"`), not punctuation.
PLACEHOLDER_DASH = re.compile(r"""(["'`>]\s*)\u2014+(\s*["'`<])""")
# ...or the whole of a JSX text line.
PLACEHOLDER_LINE = re.compile(r"^\s*\u2014+\s*$")
DASH = re.compile(r"[\u2014\u2013]| -- ")
PADDING = re.compile(
    r"\b(genuinely|seamless(?:ly)?|effortless(?:ly)?|quietly|worth knowing|it'?s important to note)\b",
    re.IGNORECASE,
)
FENCE = re.compile(r"^\s*(```|~~~)")


def _strip_ts_comments(text: str) -> str:
    """Blank out // and /* */ comments, keeping line numbers. Strings containing // survive well enough."""
    text = re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.DOTALL)
    return re.sub(r"(^|[^:\"'`])//[^\n]*", r"\1", text)


def _lines(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    if path.suffix in {".ts", ".tsx"}:
        text = _strip_ts_comments(text)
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


def check(path: Path) -> list[str]:
    problems = []
    for number, line in enumerate(_lines(path), start=1):
        bare = "" if PLACEHOLDER_LINE.match(line) else PLACEHOLDER_DASH.sub(r"\1\2", line)
        if DASH.search(bare):
            problems.append(f"{number}: dash used as punctuation")
        for match in PADDING.finditer(line):
            problems.append(f"{number}: padding word '{match.group()}'")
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
