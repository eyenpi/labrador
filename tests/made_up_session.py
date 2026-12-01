"""A made-up Managed Agents session, in place of Anthropic's API, which costs money. Its events are the
SDK's own classes, as the real stream gives them. It plays a script: each step is an event the session
emits, and a tool call waits for nothing, as the real session lets the client answer at any time."""

from datetime import datetime, timezone
from types import SimpleNamespace

import anthropic
import httpx2
from anthropic.types.beta import BetaManagedAgentsSession, BetaManagedAgentsSessionUsage
from anthropic.types.beta.sessions import (
    BetaManagedAgentsAgentCustomToolUseEvent,
    BetaManagedAgentsSessionStatusIdleEvent,
    BetaManagedAgentsSessionThreadCreatedEvent,
    BetaManagedAgentsUserCustomToolResultEvent,
)
from anthropic.types.beta.sessions.beta_managed_agents_session_thread import BetaManagedAgentsSessionThread
from anthropic.types.beta.sessions.beta_managed_agents_session_thread_usage import BetaManagedAgentsSessionThreadUsage

WHEN = datetime(2026, 12, 1, 13, 5, tzinfo=timezone.utc)


def call(n, name, given, thread=None):
    return BetaManagedAgentsAgentCustomToolUseEvent(
        id=f"sevt_call{n}", input=given, name=name, processed_at=WHEN, type="agent.custom_tool_use",
        session_thread_id=thread,
    )


def thread_created(thread, agent_name="analyst"):
    return BetaManagedAgentsSessionThreadCreatedEvent(
        id=f"sevt_{thread}", agent_name=agent_name, processed_at=WHEN, session_thread_id=thread,
        type="session.thread_created",
    )


def idle(n, why, *waiting):
    stop = {"type": why} | ({"event_ids": list(waiting)} if why == "requires_action" else {})
    return BetaManagedAgentsSessionStatusIdleEvent.model_validate(
        {"id": f"sevt_idle{n}", "processed_at": WHEN, "stop_reason": stop, "type": "session.status_idle"})


class Dropped(Exception):
    """A step of the script: the stream drops here. What the session emits while it is down is in its history."""


class Sessions:
    def __init__(self, script, list_cost="210"):
        self.script = list(script)
        self.emitted = []
        self.sent = []
        self.created = []
        self.list_cost = list_cost
        self.events = SimpleNamespace(stream=self._stream, list=self._list, send=self._send)
        self.threads = SimpleNamespace(list=self._threads)

    def create(self, **given):
        self.created.append(given)
        return SimpleNamespace(id=f"sesn_made_up_{len(self.created)}")

    def retrieve(self, session_id):
        # The program reads only the usage. The rest of a real session's shape is not known here yet.
        return BetaManagedAgentsSession.model_construct(
            id=session_id, type="session", status="idle",
            usage=BetaManagedAgentsSessionUsage.model_validate({
                "input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 5000,
                "cache_creation": {"ephemeral_5m_input_tokens": 3000, "ephemeral_1h_input_tokens": 0},
                "active_seconds": 90.0, "list_cost": {"amount": self.list_cost, "currency": "USD"}}),
        )

    def _threads(self, session_id):
        return [BetaManagedAgentsSessionThread.model_construct(
            id="sthr_primary", type="session_thread", session_id=session_id, status="idle",
            agent=SimpleNamespace(name="lead", model=SimpleNamespace(id="claude-opus-5-5")),
            usage=BetaManagedAgentsSessionThreadUsage.model_validate({
                "input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 5000,
                "list_cost": {"amount": self.list_cost, "currency": "USD"}}),
        )]

    def _stream(self, session_id, **_):
        sessions = self

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def __iter__(self):
                while sessions.script:
                    step = sessions.script.pop(0)
                    if step is Dropped:
                        # Whatever comes before the next drop or the end happens while nobody listens.
                        while sessions.script and sessions.script[0] is not Dropped and not _ends(sessions.script[0]):
                            sessions.emitted.append(sessions.script.pop(0))
                        raise anthropic.APIConnectionError(request=httpx2.Request("GET", "https://api.example/stream"))
                    sessions.emitted.append(step)
                    yield step

        return Stream()

    def _list(self, session_id, **_):
        return list(self.emitted)

    def _send(self, session_id, events):
        for event in events:
            self.sent.append(event)
            if event["type"] == "user.custom_tool_result":
                self.emitted.append(BetaManagedAgentsUserCustomToolResultEvent(
                    id=f"sevt_result_{event['custom_tool_use_id']}", type="user.custom_tool_result",
                    custom_tool_use_id=event["custom_tool_use_id"], content=event["content"],
                    is_error=event.get("is_error"), processed_at=WHEN))

    def results(self):
        return [(e["custom_tool_use_id"], e["is_error"]) for e in self.sent if e["type"] == "user.custom_tool_result"]


def _ends(event):
    return event.type == "session.status_idle" and event.stop_reason.type != "requires_action"


def client(script, **kw):
    return SimpleNamespace(beta=SimpleNamespace(sessions=Sessions(script, **kw)))
