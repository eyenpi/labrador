"""The agents' files: each custom tool they name is one the program answers, the lead alone keeps threads
and writes the brief, and nothing in them names a company of a case."""

import json
import re
from pathlib import Path

from labrador.tools import TOOLS

ROOT = Path(__file__).resolve().parents[1]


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


def test_the_committed_lock_names_no_organization_or_workspace():
    # ant apply writes them in an "origin" block. They name Ali's account, and the repository can be made
    # public, so the block is taken out before the lock is committed. ant finds them from the key instead.
    lock = json.loads((ROOT / "claude-lock.json").read_text())

    assert "origin" not in lock
    assert not re.search(r"\b(org|wrkspc)_\w+|organization|workspace", json.dumps(lock))


def test_a_runs_agents_are_the_leads_latest_version_the_analyst_its_roster_names_and_the_environment(tmp_path):
    from types import SimpleNamespace

    from anthropic.types.beta import BetaManagedAgentsAgent

    from labrador import day
    from tests.made_up_session import LEAD

    lock = tmp_path / "claude-lock.json"
    lock.write_text(json.dumps({"version": 1, "resources": {
        "./agents/lead.md": {"kind": "agent", "id": "agent_lead", "version": "3"},
        "./agents/analyst.md": {"kind": "agent", "id": "agent_analyst", "version": "1"},
        "./environments/run.yaml": {"kind": "environment", "id": "env_run"}}}))
    lead = BetaManagedAgentsAgent.model_validate(LEAD | {
        "created_at": "2026-12-01T21:01:00Z", "updated_at": "2026-12-01T21:01:00Z", "metadata": {},
        "multiagent": {"type": "multiagent_20261001", "advisor": {"type": "disabled"}, "workflows": {"type": "disabled"},
                       "subagents": {"type": "enabled", "inline_agents": {"type": "disabled"},
                                     "predefined_agents": [{"type": "agent", "id": "agent_analyst", "version": 2}]}}})
    client = SimpleNamespace(beta=SimpleNamespace(agents=SimpleNamespace(retrieve=lambda agent_id: {"agent_lead": lead}[agent_id])))

    assert day.agents_now(client, lock) == {
        "lead": {"id": "agent_lead", "version": 3}, "analyst": {"id": "agent_analyst", "version": 2}, "environment": "env_run"}
