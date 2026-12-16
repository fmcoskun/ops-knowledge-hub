"""Chat with one department's agent.

    python -m agents.run --agent claims
    python -m agents.run --agent sales "Which windshields fit a 2019 Fiat Egea?"
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

from agents.auth import AGENTS, Agent, AuthError
from agents.models import Model, ModelError, create_model
from agents.tools import Records, RestRetriever, Toolbox

PROMPTS = Path(__file__).parent / "prompts"
MAX_STEPS = 12


def system_prompt(agent: Agent, views: str, today: date | None = None) -> str:
    shared = (PROMPTS / "shared.md").read_text(encoding="utf-8")
    own = (PROMPTS / f"{agent.name}.md").read_text(encoding="utf-8")
    return shared.format(agent=agent.name, schema=agent.schema, views=views, today=today or date.today()) + "\n" + own


class Chat:
    def __init__(self, model: Model, system: str, toolbox: Toolbox,
                 on_tool: Callable[[str, dict], None] = lambda name, args: None):
        self.model, self.system, self.toolbox, self.on_tool = model, system, toolbox, on_tool
        self.messages: list[Any] = []

    def ask(self, question: str) -> str:
        start = len(self.messages)
        self.messages.append(self.model.question(question))
        try:
            return self._loop()
        except BaseException:
            # A half-finished turn (tool call without result) would make every
            # later request invalid.
            del self.messages[start:]
            raise

    def _loop(self) -> str:
        for _ in range(MAX_STEPS):
            reply = self.model.reply(self.system, self.messages)
            self.messages.append(reply.message)
            if not reply.calls:
                return reply.text
            results = []
            for call in reply.calls:
                self.on_tool(call.name, call.args)
                results.append((call, *self.toolbox.run(call.name, call.args)))
            self.messages.append(self.model.results(results))
        raise ModelError(f"no answer after {MAX_STEPS} steps")


def _show_tool(name: str, args: dict) -> None:
    detail = " ".join(str(args.get("sql") or args.get("query") or "").split())
    print(f"  → {name}: {detail}", file=sys.stderr)


def _turn(chat: Chat, question: str) -> bool:
    try:
        print(chat.ask(question))
        return True
    except (ModelError, AuthError) as e:
        print(f"error: {e}", file=sys.stderr)
        return False


def main() -> int:
    load_dotenv()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", choices=AGENTS, required=True)
    ap.add_argument("question", nargs="?", help="ask once and exit; without it, start a chat")
    args = ap.parse_args()

    agent = AGENTS[args.agent]
    try:
        records = Records(agent)
        chat = Chat(create_model(), system_prompt(agent, records.describe()),
                    Toolbox(RestRetriever(agent), records), _show_tool)
    except Exception as e:
        print(f"could not start: {e}", file=sys.stderr)
        return 1

    if args.question:
        return 0 if _turn(chat, args.question) else 1
    print(f"{agent.name} agent. Empty line or Ctrl+C to quit.")
    try:
        while question := input(f"[{agent.name}] ").strip():
            _turn(chat, question)
    except (EOFError, KeyboardInterrupt):
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
