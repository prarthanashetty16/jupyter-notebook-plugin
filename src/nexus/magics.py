"""``%nexus`` line magic: status, explain, suggestions, apply (text only; never runs or edits a cell)."""

from __future__ import annotations

import logging
from typing import Any

from IPython.core.magic import Magics, line_magic, magics_class

from nexus.session import NexusSession

log = logging.getLogger("nexus")
USAGE = "usage: %nexus [status | on | off | verbose on|off | explain | suggestions | apply <n> | optimize | rule enable|disable <name> | tier 0|1|2]"


@magics_class
class NexusMagics(Magics):
    def __init__(self, shell: Any, session: NexusSession) -> None:
        super().__init__(shell)
        self._session = session

    def _dispatch(self, words: list[str]) -> str | None:
        s = self._session
        if not words or words == ["status"]:
            return s.status()
        if words in (["on"], ["off"]):
            s.enabled = words[0] == "on"
            return s.status()
        if len(words) == 2 and words[0] == "tier" and words[1] in ("0", "1", "2"):
            return s.set_tier(int(words[1]))
        if len(words) == 2 and words[0] == "verbose" and words[1] in ("on", "off"):
            s.verbose = words[1] == "on"
            return s.status()
        if words == ["explain"]:
            return s.explain()
        if words == ["suggestions"]:
            return s.show_suggestions(self.shell.user_ns)
        if words == ["optimize"]:
            return s.optimize_last_cell()
        if len(words) == 3 and words[0] == "rule" and words[1] in ("enable", "disable"):
            return s.set_rule(words[2], words[1] == "enable")
        return USAGE

    @line_magic
    def nexus(self, line: str) -> None:
        """Control NEXUS: ``%nexus status``, ``on|off``, ``verbose on|off``, ``explain``,
        ``suggestions``, ``apply <n>`` (prints the modified source; nothing is executed),
        ``optimize``, ``rule enable|disable <name>`` (opt in to a rule that is off by default)."""
        words = line.split()
        s = self._session
        try:
            if len(words) == 2 and words[0] == "apply" and words[1].isdigit():
                print(s.apply(int(words[1])))
            else:
                print(self._dispatch(words))
        except Exception:
            log.debug("nexus: magic failed", exc_info=True)
            print("[nexus] could not complete that command")
