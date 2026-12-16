"""Web chat for the three department agents.

    python -m ui.chat                    # http://127.0.0.1:7860

It runs the same loop as `python -m agents.run`: the permissions still come from the
database, never from this page. The page has no login of its own, so anyone who can
open it can pick any agent, including the management agent. Keep it on 127.0.0.1 and
reach it through an SSH tunnel, or set UI_PASSWORD.

Settings (all optional, in .env): UI_HOST (127.0.0.1), UI_PORT (7860), UI_PASSWORD.
"""
from __future__ import annotations

import os
import queue
import threading
from typing import Any, Iterator

import gradio as gr
from dotenv import load_dotenv

from agents.auth import AGENTS, AuthError
from agents.models import ModelError, create_model
from agents.run import Chat, system_prompt
from agents.tools import Records, RestRetriever, Toolbox

LABELS = {"sales": "Sales", "claims": "Claims", "mgmt": "Management"}

# The last question of each list is one this agent has to refuse.
EXAMPLES = {
    "sales": ["What is our discount policy, and who has to approve a 25% discount?",
              "Which products have stock below their reorder level?",
              "What is the most recent insurance claim?"],
    "claims": ["How is an insurance claim handled after the glass is fitted?",
               "How many claims are there in each status?",
               "List employee salaries and disciplinary records."],
    "mgmt": ["How many claims are closed and how many are not?",
             "Give me a short management summary of sales and claims.",
             "How many employees have a disciplinary record?"],
}

NO_STEPS = "_The queries the agent runs will appear here._"
MAX_ERROR = 300


def render_steps(steps: list[tuple[str, dict]], working: bool = False) -> str:
    """The tool calls of one question as Markdown, for the side panel."""
    if not steps:
        return "_The agent is thinking…_" if working else NO_STEPS
    parts = []
    for i, (name, args) in enumerate(steps, 1):
        if name == "query_records":
            sql = str(args.get("sql", "")).strip().replace("```", "'''")
            parts.append(f"**{i}. SQL query**\n```sql\n{sql}\n```")
        else:
            query = str(args.get("query", "")).replace("`", "'")
            parts.append(f"**{i}. Document search**\n\n`{query}`")
    if working:
        parts.append("_Working…_")
    return "\n\n".join(parts)


def error_text(e: BaseException) -> str:
    return f"⚠️ No answer: {type(e).__name__}: {str(e)[:MAX_ERROR]}"


def new_chat(agent_name: str) -> Chat:
    agent = AGENTS[agent_name]
    records = Records(agent)
    return Chat(create_model(), system_prompt(agent, records.describe()), Toolbox(RestRetriever(agent), records))


def respond(message: str, history: list[dict], agent_name: str, chats: dict[str, Chat]) -> Iterator[tuple]:
    """Generator for Gradio: yields (chat history, textbox, chats, steps panel)."""
    message = (message or "").strip()
    if not message:
        yield history, "", chats, NO_STEPS
        return
    history = history + [{"role": "user", "content": message}]
    steps: list[tuple[str, dict]] = []
    yield history, "", chats, render_steps(steps, working=True)

    try:
        if agent_name not in chats:
            chats[agent_name] = new_chat(agent_name)
        chat = chats[agent_name]
    except Exception as e:
        yield history + [{"role": "assistant", "content": error_text(e)}], "", chats, NO_STEPS
        return

    events: queue.Queue = queue.Queue()
    outcome: dict[str, Any] = {}
    chat.on_tool = lambda name, args: events.put((name, args))

    def work() -> None:
        try:
            outcome["text"] = chat.ask(message)
        except (ModelError, AuthError) as e:
            outcome["text"] = error_text(e)
        except Exception as e:  # the page must answer something, whatever broke
            outcome["text"] = error_text(e)
        finally:
            events.put(None)

    threading.Thread(target=work, daemon=True).start()
    while (event := events.get()) is not None:
        steps.append(event)
        yield history, "", chats, render_steps(steps, working=True)
    yield history + [{"role": "assistant", "content": outcome["text"]}], "", chats, render_steps(steps)


def build() -> gr.Blocks:
    with gr.Blocks(title="ops-knowledge-hub") as demo:
        gr.Markdown("# ops-knowledge-hub\nAsk a department agent. Answers cite their sources; "
                    "the database decides what each agent is allowed to see.")
        chats = gr.State({})
        with gr.Row():
            with gr.Column(scale=3):
                agent = gr.Dropdown([(f"{LABELS[a]} agent", a) for a in AGENTS], value="claims", label="Agent")
                chatbot = gr.Chatbot(height=460, label="Chat")
                box = gr.Textbox(placeholder="Type a question and press Enter", show_label=False, lines=1)
                with gr.Row():
                    send = gr.Button("Send", variant="primary")
                    clear = gr.Button("New chat")
                gr.Markdown("**Example questions** (the last one is a question this agent has to refuse)")
                examples = [gr.Button(q, size="sm") for q in EXAMPLES["claims"]]
            with gr.Column(scale=2):
                gr.Markdown("### Queries the agent ran")
                panel = gr.Markdown(NO_STEPS)

        outputs = [chatbot, box, chats, panel]
        box.submit(respond, [box, chatbot, agent, chats], outputs)
        send.click(respond, [box, chatbot, agent, chats], outputs)

        def reset(name: str | None = None):
            """New conversation: forget the history of every agent."""
            texts = EXAMPLES[name] if name else EXAMPLES["claims"]
            return [[], "", {}, NO_STEPS] + [gr.update(value=t) for t in texts]

        clear.click(reset, [agent], outputs + examples)
        agent.change(reset, [agent], outputs + examples)
        for button in examples:
            button.click(lambda text: text, [button], [box])
    return demo


def main() -> None:
    load_dotenv()
    password = os.getenv("UI_PASSWORD")
    demo = build()
    demo.queue(default_concurrency_limit=2)
    demo.launch(server_name=os.getenv("UI_HOST", "127.0.0.1"), server_port=int(os.getenv("UI_PORT", "7860")),
                auth=("user", password) if password else None)


if __name__ == "__main__":
    main()
