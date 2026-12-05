"""The agents' files: each custom tool they name is one the program answers, the lead alone keeps threads
and writes the brief, and nothing in them names a company of a case."""

import json
import re

import pytest

from labrador.insights.ai import PLATFORM
from labrador.insights.tools import TOOLS
from tests.made_up import ROOT


def tools_of(name):
    text = (ROOT / "agents" / f"{name}.md").read_text()
    return set(re.findall(r"^    name: (\w+)$", text, re.MULTILINE))


def test_each_agent_names_only_tools_the_program_answers():
    analyst = {"query", "read_item", "screen", "search_filings", "read_filing", "write_reading"}
    assert tools_of("analyst") == analyst
    assert tools_of("lead") == analyst | {"thread", "write_brief"}
    assert tools_of("lead") <= set(TOOLS)


def test_the_prompts_name_no_company_of_a_case():
    # The examples in the prompts are ours. The cases test whether the agents find these by themselves.
    names = ["MongoDB", "Meta", "Expedia", "Airbnb", "Booking", "Navan", "Synopsys", "Cadence", "OpenAI", "AMD",
             "Nvidia", "SpaceX", "Anthropic", "Amazon", "Google", "Alphabet", "Broadcom", "Oracle", "CoreWeave",
             "Microsoft", "Salesforce", "ServiceNow", "Snowflake", "DeepSeek", "Huawei", "TSMC", "Micron",
             "CrowdStrike", "Muse", "Desai", "Amodei", "travel", "chip design", "security", "legal", "power"]
    for name in ("lead", "analyst"):
        text = (ROOT / "agents" / f"{name}.md").read_text()
        assert [n for n in names if re.search(rf"\b{re.escape(n)}\b", text, re.IGNORECASE)] == [], name


# The fields of a team's report the program requires, in _write_report of labrador.insights.tools.
REPORT = "headline, stories, watching, instructions, could_not"


def required_of(path, tool) -> list[str]:
    """The fields a tool's input_schema requires at its top level, as the agent's file declares them."""
    tools = re.split(r"^  - type: custom\n", path.read_text().split("\n---\n", 1)[0], flags=re.MULTILINE)
    declared = next(t for t in tools if re.search(rf"^    name: {tool}$", t, re.MULTILINE))
    return re.findall(r"^      required: \[(.*)\]$", declared, re.MULTILINE)


def test_every_team_agent_in_the_repository_declares_the_report_the_program_requires():
    # A trial lead kept the brief of before 3 December 2026, which the program refuses, so its run could not end.
    writers = [p for p in sorted(ROOT.glob("agents/*.md")) + sorted(ROOT.glob("*/agents/*.md"))
               if p.name in ("lead.md", "ai-team.md")]

    assert ROOT / "agents/lead.md" in writers and ROOT / "agents/ai-team.md" in writers
    for path in writers:
        assert required_of(path, "write_brief") == [REPORT], path


def test_the_ai_teams_agent_keeps_its_threads_and_writes_its_brief_with_tools_the_program_answers():
    assert tools_of("ai-team") == {"query", "read_item", "screen", "search_filings", "read_filing", "thread",
                                    "write_reading", "write_brief"}


def test_the_ai_teams_prompt_and_platform_name_nothing_its_cases_must_name():
    # The AI team's cases test whether its agent finds these by itself.
    names = ["Mistral", "Large 4", "Claude Code", "mods", "Qwen", "Qwen-Image"]
    for path in (ROOT / "agents" / "ai-team.md", PLATFORM):
        text = path.read_text()
        assert [n for n in names if re.search(rf"\b{re.escape(n)}\b", text, re.IGNORECASE)] == [], path.name


def test_the_register_agent_reads_and_proposes_with_tools_the_program_answers_for_it():
    from labrador.insights.tools import REGISTER_READS, REGISTER_TOOLS
    assert tools_of("register") == {"query", "read_item", "screen", "propose_change", "write_brief"}
    assert tools_of("register") == set(REGISTER_READS) | set(REGISTER_TOOLS)


@pytest.mark.parametrize("path", ["claude-lock.json", "ai-team-lock.json", "register-lock.json"])
def test_the_committed_lock_names_no_organization_or_workspace(path):
    # ant apply writes them in an "origin" block. They name Ali's account, and the repository can be made
    # public, so the block is taken out before the lock is committed. ant finds them from the key instead.
    if not (ROOT / path).exists():
        pytest.skip(f"{path} is written by the first ant apply of its folder")
    lock = json.loads((ROOT / path).read_text())

    assert "origin" not in lock
    assert not re.search(r"\b(org|wrkspc)_\w+|organization|workspace", json.dumps(lock))


def test_a_runs_agents_are_the_lead_at_the_locks_version_the_analyst_its_roster_names_and_the_environment(tmp_path):
    # The lock is committed with the code, so prod runs the version it was shipped with, and ant apply
    # on another branch changes nothing that runs until its lock is pushed or shipped.
    from types import SimpleNamespace

    from anthropic.types.beta import BetaManagedAgentsAgent

    from labrador.insights import day
    from tests.made_up.session import LEAD

    lock = tmp_path / "claude-lock.json"
    lock.write_text(json.dumps({"version": 1, "resources": {
        "./agents/lead.md": {"kind": "agent", "id": "agent_lead", "version": "3"},
        "./agents/analyst.md": {"kind": "agent", "id": "agent_analyst", "version": "1"},
        "./environments/run.yaml": {"kind": "environment", "id": "env_run"}}}))
    def lead(version, analyst):
        return BetaManagedAgentsAgent.model_validate(LEAD | {
            "version": version, "created_at": "2026-12-01T21:01:00Z", "updated_at": "2026-12-01T21:01:00Z", "metadata": {},
            "multiagent": {"type": "multiagent_20261001", "advisor": {"type": "disabled"}, "workflows": {"type": "disabled"},
                           "subagents": {"type": "enabled", "inline_agents": {"type": "disabled"},
                                         "predefined_agents": [{"type": "agent", "id": "agent_analyst", "version": analyst}]}}})
    # Version 4 was applied after the lock was committed. Without a version, the API gives the latest.
    versions = {3: lead(3, 2), 4: lead(4, 5), None: lead(4, 5)}
    client = SimpleNamespace(beta=SimpleNamespace(agents=SimpleNamespace(
        retrieve=lambda agent_id, version=None: {"agent_lead": versions}[agent_id][version])))

    assert day.agents_now(client, lock) == {
        "lead": {"id": "agent_lead", "version": 3}, "analyst": {"id": "agent_analyst", "version": 2}, "environment": "env_run"}


def test_a_trial_lock_with_agents_alone_runs_in_the_main_locks_environment(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from anthropic.types.beta import BetaManagedAgentsAgent

    from labrador.insights import day
    from tests.made_up.session import LEAD

    main = tmp_path / "claude-lock.json"
    main.write_text(json.dumps({"version": 1, "resources": {"./environments/run.yaml": {"kind": "environment", "id": "env_run"}}}))
    monkeypatch.setattr(day, "LOCK_FILE", main)
    trial = tmp_path / "trial-lock.json"
    trial.write_text(json.dumps({"version": 1, "resources": {
        "./agents/lead.md": {"kind": "agent", "id": "agent_trial_lead", "version": "1"},
        "./agents/analyst.md": {"kind": "agent", "id": "agent_trial_analyst", "version": "1"}}}))
    lead = BetaManagedAgentsAgent.model_validate(LEAD | {
        "id": "agent_trial_lead", "version": 1, "created_at": "2026-12-02T08:00:00Z", "updated_at": "2026-12-02T08:00:00Z",
        "metadata": {}, "multiagent": {"type": "multiagent_20261001", "advisor": {"type": "disabled"}, "workflows": {"type": "disabled"},
                                       "subagents": {"type": "enabled", "inline_agents": {"type": "disabled"},
                                                     "predefined_agents": [{"type": "agent", "id": "agent_trial_analyst", "version": 1}]}}})
    client = SimpleNamespace(beta=SimpleNamespace(agents=SimpleNamespace(retrieve=lambda agent_id, version=None: {"agent_trial_lead": lead}[agent_id])))

    assert day.agents_now(client, trial) == {
        "lead": {"id": "agent_trial_lead", "version": 1}, "analyst": {"id": "agent_trial_analyst", "version": 1},
        "environment": "env_run"}


def test_the_ai_teams_session_runs_its_agent_at_its_locks_version_in_the_main_locks_environment():
    from labrador.insights import ai
    agents = ai.agents_now()
    lock = json.loads((ROOT / "ai-team-lock.json").read_text())["resources"]["./agents/ai-team.md"]
    main = json.loads((ROOT / "claude-lock.json").read_text())["resources"]["./environments/run.yaml"]

    assert (agents["ai"], agents["environment"]) == ({"id": lock["id"], "version": int(lock["version"])}, main["id"])


def test_the_prompts_give_the_alert_bar_the_code_holds():
    # The agents talked themselves out of every alert while the bar was "a sure lean". They are told the
    # number, and it is the setting's default, which code refuses an alert below.
    from labrador.core.settings import Settings

    s = Settings()
    bar = f"probability of {s.alert_probability:g} or more and a size of {' or '.join(s.alert_sizes)}"
    for name in ("lead", "analyst"):
        text = (ROOT / "agents" / f"{name}.md").read_text()
        assert text.count(bar) == 2, name


def test_the_ai_teams_prompt_gives_its_alert_bar_and_asks_for_an_alert_whenever_a_reading_meets_it():
    # On the nine simulated days of 2 December the agent met the bar twice, adopt at 0.75 and try at 0.7, and asked
    # for no alert, while its prompt said alerts are rare. It is told the rule code holds, with the setting's number.
    from labrador.core.settings import Settings

    text = (ROOT / "agents/ai-team.md").read_text()
    bar = f"{Settings().ai_alert_confidence:g}"
    assert f"adopt or try with a confidence of {bar} or more, set alert to true" in text
    assert "Alerts are rare" not in text and "A day with no alert is a normal day" not in text


def test_the_prompts_give_the_report_and_thread_rules_with_the_numbers_code_holds():
    # Ali, 3 December 2026: new news only, a new product never tied to an old thread, and a PM story moves a company.
    from labrador.core.settings import Settings
    s = Settings()
    for name in ("lead", "ai-team"):
        text = (ROOT / "agents" / f"{name}.md").read_text()
        assert f"for {s.thread_days:g} days after its last news" in text, name
        assert f"published in the last {s.report_fresh_days:g} days" in text, name
    assert f"a call {s.report_call_probability:g} sure or more" in (ROOT / "agents" / "lead.md").read_text()


def test_the_leads_prompt_says_every_alert_is_a_highlight_as_code_makes_it():
    # Ali, 5 December 2026: reading 258 was an alert the lead kept from the email, as it rested on one source.
    text = (ROOT / "agents/lead.md").read_text()
    assert "A story whose reading is an alert is a highlight" in text
    assert "is not a highlight" not in text


def test_the_platform_page_names_only_the_models_the_agents_run_on():
    # The AI team's agent reads the page and reasons from it. It said Opus after every agent had moved to Sonnet, and
    # the AI team's reading 120 of 5 December repeated it.
    running = set(re.findall(r"^model: \{id: claude-(\w+)-(\d+)-(\d+)", "".join(
        path.read_text() for path in (ROOT / "agents").glob("*.md")), re.MULTILINE))
    named = set(re.findall(r"\b(Fable|Opus|Sonnet|Haiku) (\d+)\.(\d+)\b", PLATFORM.read_text()))
    assert {(name.lower(), major, minor) for name, major, minor in named} <= running
