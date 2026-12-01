"""The agents' files: each custom tool they name is one the program answers, the lead alone keeps threads
and writes the brief, and nothing in them names a company of a case."""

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
