"""The programs whose plans Shortlist can use, in the order the owner sees them."""

from shortlist.server.services.plans.programs.base import Program
from shortlist.server.services.plans.programs.claude import CLAUDE
from shortlist.server.services.plans.programs.codex import CODEX
from shortlist.server.services.plans.programs.copilot import COPILOT
from shortlist.server.services.plans.programs.google import GOOGLE
from shortlist.server.services.plans.programs.grok import GROK

PROGRAMS: dict[str, Program] = {p.id: p for p in (CODEX, CLAUDE, COPILOT, GROK, GOOGLE)}
