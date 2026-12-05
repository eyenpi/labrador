# The platform you write for

The fund's AI team builds and runs the fund's own AI platform. We know one system on it well, because it is this one, so this page describes it. Write for a team that runs systems like it.

## What it does

It follows the frontier AI labs and their key people, stores what they publish, and turns it into readings and daily briefs for two teams at the fund: the investment team, and you, the AI team.

## Its parts

- Fetch. Connectors read about 150 channels every hour: lab and personal sites by feed, sitemap or listing page, watched pages, GitHub orgs and people, Hugging Face orgs, OpenAlex for papers with arXiv for missing abstracts, and X. Each item is stored once, with its text, its source, its published time and when it was first seen. Python, plain HTTP, robots rules, retries.
- The filter. Every new item goes to Jev, a small hosted model from TypeSafe, which answers eleven yes-or-no questions about its text with a probability each. Code adds the answers and sorts each item into not information, a repeat, routine, or kept. The bars were set from labels written by Claude through Anthropic's Batch API. The bar to meet is a recall of 95 in 100 on a check set, for each team.
- The daily run. Once a day, agents on Anthropic's Managed Agents read the new items, keep threads of news, and write readings and a brief. The investment team's lead runs on Claude Sonnet 5.5 at high effort and hands threads to an analyst on Claude Sonnet 5.5. Your own agent runs after it on Sonnet 5.5. The agents call custom tools that our program answers on our server: read-only SQL over views of the database as of the run's time, reading an item, a yes-or-no screen of many items by Jev, SEC full-text search and filings, and tools that write threads, readings and the brief.
- Checks in code. Every fact in a reading carries a quote, and code refuses a reading whose quote is not in its source, word for word. Every tool answers as of the run's time, so a simulation of a past day can't see what came later. The agents' prompts are files, synced with `ant apply`, so each reading can be traced to the prompt and model that wrote it.
- Storage and serving. PostgreSQL 17 holds everything. A small Python web server shows the status page, the briefs and the readings behind a password, and a read-only JSON API.
- Running. One small AWS server for each of dev and prod, Docker, a systemd timer every hour, keys in AWS Parameter Store, GitHub Actions for tests and deploys.
- Evaluation. Real cases with a known answer, replayed as simulations of past days; recall and precision with their counts; a person reads samples next to their sources.

## What it costs and where it hurts

- A simulated day of the investment team's agents costs about $0.60 to $1.90 in tokens. A whole quarter would cost well beyond the budget, so periods are simulated in short windows.
- The analyst re-reads long filings page by page, the same pages more than once.
- SEC full-text search often answers with a server error.
- Quote checks refuse readings now and then, which costs a retry.
- The filter keeps most of what it reads. Two thirds of what it keeps are GitHub repositories, most of them routine.
- The evaluation rests on few cases, so its intervals are wide.

## What would change it

Cheaper or better models for reading and judging, ways to orchestrate and evaluate agents, better retrieval over our own items and filings, ways to check a model's claims against its sources, cheaper batch work, and anything that makes a run of agents easier to trust, trace or repeat.
