"""The chat page's own logic. The agents behind it are tested in test_agents.py."""
from agents.auth import AGENTS
from ui.chat import EXAMPLES, NO_STEPS, error_text, render_steps


def test_every_agent_has_three_examples():
    assert set(EXAMPLES) == set(AGENTS)
    assert all(len(v) == 3 for v in EXAMPLES.values())


def test_steps_show_sql_and_searches():
    text = render_steps([("query_records", {"sql": "select 1"}), ("search_docs", {"query": "warranty"})])
    assert "```sql\nselect 1\n```" in text and "`warranty`" in text


def test_steps_cannot_break_out_of_the_code_block():
    text = render_steps([("query_records", {"sql": "select 1 ``` # injected"})])
    assert text.count("```") == 2


def test_empty_steps():
    assert render_steps([]) == NO_STEPS
    assert "thinking" in render_steps([], working=True)


def test_error_text_is_short():
    assert len(error_text(RuntimeError("x" * 5000))) < 400
