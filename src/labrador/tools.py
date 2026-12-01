"""The custom tools the agents call. Each answers as of the run's time T, in its scope.

A tool's answer is text for the agent. A refusal says what to change, and the agent can ask again.
"""

from dataclasses import dataclass

from labrador import sight


@dataclass(frozen=True)
class Answer:
    text: str
    is_error: bool = False


class Refused(Exception):
    """The call can't be answered as asked. The message says why, for the agent."""


def _query(run, agent, given) -> Answer:
    text, is_error = sight.query(run.agent_dsn, run.id, _text(given, "sql"), run.settings)
    return Answer(text, is_error)


def _text(given, name) -> str:
    value = given.get(name)
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"{name} is missing. It is text.")
    return value


TOOLS = {
    "query": _query,
}


def answer(run, agent: str, tool: str, given: dict) -> Answer:
    handler = TOOLS.get(tool)
    if handler is None:
        return Answer(f"There is no tool named {tool}.", True)
    try:
        return handler(run, agent, given)
    except Refused as refused:
        return Answer(str(refused), True)
