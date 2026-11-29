"""``%nexus`` line magic and ``%%nexus`` cell magic (text only; never runs or edits a cell)."""

from __future__ import annotations

import logging
from typing import Any

from IPython.core.magic import Magics, cell_magic, line_magic, magics_class

from nexus.session import NexusSession

log = logging.getLogger("nexus")
USAGE = "usage: %nexus [status | on | off | verbose on|off | ui on|off | dashboard | explain | suggestions | apply <n> | optimize | candidate | approve [insert] | trigger ... | rule enable|disable <name> | tier 0|1|2 | help]"

HELP = """\
NEXUS predicts a cell's peak RAM and time BEFORE it runs (every cell is analysed automatically).

  %%nexus                      first line of a cell: analyse it WITHOUT running it
  %nexus status                on/off, tier, budget, triggers, optimization state
  %nexus on | off              enable / disable automatic analysis
  %nexus verbose on|off        full report for every analysed cell
  %nexus ui on|off             rich HTML card or plain text
  %nexus explain | dashboard   last analysed cell (text) / dashboard with session history
  %nexus suggestions           rule-based alternatives, each re-estimated (nothing is run)
  %nexus apply <n>             print suggestion n's modified source (nothing is run)
  %nexus optimize              AI alternative for the last analysed cell via Ollama (validated)
  %nexus candidate             lifecycle state of the AI candidate (READY / FAILED / STALE)
  %nexus approve [insert]      release an eligible AI candidate: print it (insert: also put
                               it in a NEW cell below); it is NEVER executed by NEXUS
  %nexus trigger               show when an optimization opportunity is surfaced
  %nexus trigger high|warn|unknown|stats on|off
  %nexus trigger ram 500MB | time 10s | ram off | time off | off | reset
  %nexus rule enable|disable <name>
  %nexus tier 0|1|2            Tier 1 is the default; Tier 2 (dry runs) is experimental"""


@magics_class
class NexusMagics(Magics):
    def __init__(self, shell: Any, session: NexusSession) -> None:
        super().__init__(shell)
        self._session = session

    def _dispatch(self, words: list[str]) -> str | None:  # noqa: C901
        s = self._session
        if not words or words == ["status"]:
            return "\n".join([s.status(), s.triggers.describe(), s.optimization_status()])
        if words in (["on"], ["off"]):
            s.enabled = words[0] == "on"
            return s.status()
        if len(words) == 2 and words[0] == "tier" and words[1] in ("0", "1", "2"):
            return s.set_tier(int(words[1]))
        if len(words) == 2 and words[0] == "verbose" and words[1] in ("on", "off"):
            s.verbose = words[1] == "on"
            return s.status()
        if len(words) == 2 and words[0] == "ui" and words[1] in ("on", "off"):
            s.rich_ui = words[1] == "on"
            return f"[nexus] rich UI {'on' if s.rich_ui else 'off'}"
        if len(words) == 3 and words[0] == "rule" and words[1] in ("enable", "disable"):
            return s.set_rule(words[2], words[1] == "enable")
        if words == ["approve", "insert"]:
            return s.approve(insert=True)
        if words[0] == "trigger":
            if len(words) == 1:
                return s.triggers.describe()
            try:
                s.triggers = s.triggers.updated(words[1:])
            except ValueError as exc:
                return f"[nexus] {exc}"
            return s.triggers.describe()
        if len(words) == 1:
            simple = {
                "help": lambda: HELP,
                "explain": s.explain,
                "suggestions": lambda: s.show_suggestions(self.shell.user_ns),
                "optimize": s.optimize_last_cell,
                "candidate": s.optimization_status,
                "approve": s.approve,
                "dashboard": lambda: (
                    s._display_or_print(s.explain(), s.dashboard()._repr_html_()),
                    None,
                )[1],
            }
            if words[0] in simple:
                return simple[words[0]]()
        return USAGE

    @line_magic
    def nexus(self, line: str) -> None:
        """Control NEXUS; ``%nexus help`` lists the commands. Nothing here runs or edits a cell."""
        words = line.split()
        s = self._session
        try:
            if len(words) == 2 and words[0] == "apply" and words[1].isdigit():
                print(s.apply(int(words[1])))
            else:
                out = self._dispatch(words)
                if out is not None:
                    print(out)
        except Exception:
            log.debug("nexus: magic failed", exc_info=True)
            print("[nexus] could not complete that command")

    @cell_magic("nexus")
    def nexus_cell(self, line: str, cell: str) -> None:
        """``%%nexus``: analyse the cell body before execution and do NOT run it.

        This is the pre-execution check for a cell you suspect is expensive: NEXUS shows the
        prediction, risk and any optimization opportunity, and ``%nexus optimize`` /
        ``%nexus suggestions`` then target this body. Remove the ``%%nexus`` line to run it.
        """
        try:
            self._session.preview(cell)
            print("[nexus] preview only: this cell was NOT executed")
        except Exception:
            log.debug("nexus: preview magic failed", exc_info=True)
            print("[nexus] could not analyse this cell")
