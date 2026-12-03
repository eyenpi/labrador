# Labrador

Labrador follows the frontier AI labs and their key people. It stores what they publish and turns it into scored insights for two teams at an investment fund. It is built one step at a time.

## Step 1: fetch

Fetch reads every channel on a timer and stores each published thing once, with its text, its source, when it was published and when we first saw it. It is the only part that talks to a source. Later steps read the stored items.

Built so far: the tables, the seed command, one run of fetch, the seven connectors (web articles, watched pages, OpenAlex, GitHub, Hugging Face, X and the press), the deletion service for X, the problems and the status page, the evaluation, dev and prod on AWS, `ship`, the copy of prod's data into dev, and the month's AWS budget.

## Step 2: filter

The filter gives every item one of four results, with the reason: not information, a repeat of an item we hold, routine, or kept for a careful read in step 3. Nothing is deleted.

Jev, TypeSafe's model, answers eleven yes-or-no questions about an item's text, each with the probability of yes. The questions are in `src/labrador/filter/questions.toml`. Code decides the result: it adds up the answers, compares the sum with the bars in the settings, and finds repeats by comparing items. The filter writes each result once, under the versions of the questions, the model and the settings. When a bar changes, it writes a new result for each item from the stored answers, without asking Jev again.

The filter runs after fetch in the same hourly run. It needs `TYPESAFE_API_KEY`. It is on in dev and prod.

## Step 3: threads and insights

Once a day an agent reads what came in, keeps threads of news about one thing each, and writes readings and the day's report for the investment team. The agents run on Anthropic's Managed Agents: a lead, and an analyst the lead hands a thread to. Their prompts and tools are files in `agents/`, synced to Anthropic with `ant apply`, which writes their ids to `claude-lock.json`. `ant apply` also writes an `origin` block with the organization's and workspace's ids. Take it out before committing the lock: those ids name the account, and `ant` finds them from the key. A test fails while the block is there.

A run has a time T and a scope: live, or one simulation of a past period. Our program answers the agents' tools on our server, and every tool answers as of T. The agent's own SQL runs as the role `labrador_agent`, which can read only the views made for the run. Each fact in a reading has a quote, and code checks that the quote is in a source the run could see at T.

A reading is an alert when the agent asks for one and a company in it leans with a probability of at least `alert_probability`, 0.7, and a large size. Code refuses an alert below that bar. The agents are told to ask only when that company's market has not yet traded on the news.

Built so far: the tables, the holdings, the tools, our side of a session, simulations, the daily timer, the pages of each run, and each case's threads and fact. Prod runs the day at 13:00 UTC.

## The AI team

<<<<<<< HEAD
The AI team is the second reader. After the investment team's session of a run, its own agent, `agents/ai-team.md`, has a session on the same T and scope, with the same first message and tools. It keeps its own threads and writes its own readings and brief, for the people who build the fund's AI platform: what a model, technique, tool or paper is, what was measured, what it would change on the platform, and whether to adopt, try or watch it. The platform it writes for is `src/labrador/insights/platform.md`, sent at the start of each session. A reading is an alert when it says adopt or try with a confidence of at least `ai_alert_confidence`. The agent has a lock of its own, `ai-team-lock.json`, so applying it never moves the investment team's agents.
=======
The AI team is the second reader. After the investment team's session of a run, its own agent, `agents/ai-team.md`, has a session on the same T and scope, with the same first message and tools. It keeps its own threads and writes its own readings and report, for the people who build the fund's AI platform: what a model, technique, tool or paper is, what was measured, what it would change on the platform, and whether to adopt, try or watch it. The platform it writes for is `src/labrador/insights/platform.md`, sent at the start of each session. A reading is an alert when it says adopt or try with a confidence of at least `ai_alert_confidence`. The agent has a lock of its own, `ai-team-lock.json`, so applying it never moves the investment team's agents.
>>>>>>> origin/main

## Contributors

For each lab and person we follow, contributors picks the key contributions of the last `contributors_window_days` from the items their own channels published, and scores each. It is a fixed workflow, not an agent: one request per owner to Anthropic's Batch API with `contributors_model`, and code keeps a contribution only when each quote is in its item. A contribution's score is the mean of three ranks among the run's contributions: the filter's total for its strongest item, how many of our items show it, and on how many kinds of channel. A contributor's score is the sum of its contributions' scores. The hourly service runs it every `contributors_every_days`.

## The press

The press is a connector of fetch, `press`, with one channel owned by an org of the kind `press`: an article is about what it names, never by it. A poll reads GDELT's index files since the last one, a file every quarter hour, and keeps an article that names a lab or a person we follow, or a company a case names. Each kept article is read from its outlet under its robots rules, only from a host that resolves to public addresses. One that can't be read keeps GDELT's title, with the reason. It is on in dev's settings and off in prod's. Turning it on in `connectors_on` makes its org and channel, and its first poll reads the last hour.

## Commands

`./check` runs the tests against a throwaway PostgreSQL in Docker. It needs Docker and [uv](https://docs.astral.sh/uv/). It exits with 0 when every test passed, and with an error code when a test failed or no test ran.

`./check dev` reads the dev environment and changes nothing in it. It fails when dev does not run the commit that was pushed to `main`, when no run started by the timer has finished within the late-run limit, when a channel that is on has never been polled, or when the filter is on, items have waited for it longer than the late-run limit, and Jev has answered no item within that limit. It prints the open problems. It needs the AWS sign-in.

`./check prod` does the same for prod, with the commit of the last ship that worked.

The program is one command.

| Command | What it does |
|---|---|
| `labrador migrate` | Applies the migration files that have not been applied. It reads the settings first, and a setting this version refuses stops it before any database change |
| `labrador seed <folder>` | Fills `org`, `person`, `affiliation` and `channel` from four CSV files, once |
| `labrador known <folder>` | Fills `known_item` from `known_items.csv`, in place of what it held. Only the evaluation reads it. An optional column `out_of_reach` says why fetch can't reach an item, when a person decided so |
| `labrador cases <folder> [--ai]` | Fills `case` and `case_event` from `cases.csv` and `case_events.csv`, in place of what they held. A case is a real thing that happened, with the events that led to it. With `--ai`, the AI team's cases from `ai_cases.csv` and `ai_case_events.csv`, in place of the AI team's only |
| `labrador fetch` | One run. It polls every channel that is due. The timer adds `--timer`. When the setting `run_polls` is `cases`, as on prod until 2 December 2026 and dev until 3 December, it polls no channel the regular way: it makes a poll for a case for each pair of a loaded case and a channel of its events that still waits, until the pair has been polled over the case's whole window. A pair whose poll failed waits as a channel that failed does. One whose poll left an article or a repository to a later try is read again a day later, and after `article_tries` such polls in a row it gives up what is left and says so. A pair on X that the money cut short goes on from the oldest post it reached once there is money. It reads each pair of a period in the setting `periods` and an X account the same way, from the budget `x_periods_budget_usd` alone, one after another with the account that holds the most posts last. A listed company's account has no such pair. A run with nothing left to read asks nothing |
| `labrador fetch --now`, `fetch --channel <channel> ...` | One run that polls every channel that is on, or the channels named by their numbers, due or not. With `run_polls = "cases"`, `--now` reads every pair that waits, due or not |
| `labrador fetch --case <number>` | A poll for a case. The channels of the case's events are read again, as a first poll that starts where the case's window starts. Its rows name the case, so it counts for the case's pairs. It takes only what lies inside the window: what is dated after the end is left to the regular polls, and an item with no date is taken only when the case names it as an event. What it takes is marked as found on a first poll. The channels are left as they were, and no problem is opened or closed. X is read by its full-archive search, from the case's start to its end, and paid from the budget for first polls. Watched pages and listing pages are left alone |
| `labrador filter` | One run of the filter. Every item with no result under the current versions goes to Jev, oldest first, 16 at a time. The filter writes each result as soon as it decides it. A post on X that quotes or links a post by another account is never a repeat, and one that quotes a kept item of another account is kept too, as a reaction to it |
| `labrador filter --case <number>` | The filter on a case: only the items its channels published inside its window. It uses Jev's stored answers, and asks Jev first about an item that has none. It decides again in code, and looks for repeats among the case's items only. It prints each item's result and reason, and whether every event of the case was kept, and writes nothing for the case |
| `labrador label <what>` | The labels that measure the filter, started by hand. `truth` loads the known events, the events of the cases and the noise picked by hand. `test`, `tuning`, `check`, `repeats` and `second` send a set to Anthropic's Batch API, with `ANTHROPIC_API_KEY`. A set is drawn once, and a later run reads a batch that was still running instead of paying again. `--again` sends what got no answer, and `check --new` draws a new check set after the questions or bars changed. `report` prints the labeller's own test and the table of bars, and `numbers` the numbers of the check set |
| `labrador fetch --post <address> ...` | Looks posts on X up by their addresses, each through the X channel of its account, paid from the budget for first polls. What it stores is marked as found on a first poll, and its poll's row says it was a lookup. The channels are left as they were |
| `labrador holdings <folder>` | Fills `holding` from `holdings.csv`, in place of what it held: the fund's positions, each with the time its document became public |
| `labrador day [--at <time>] [--timer]` | One live run of step 3: a session of the lead agent, followed until it ends. T is now, or the time given. It needs `ANTHROPIC_API_KEY`, and `SEC_CONTACT` for the filings. The hourly service runs `day --timer` after fetch and the filter: it starts the run only when it is due, from `day_run_hour` until a live run finishes that day, and opens one problem when no brief exists `brief_late_hours` after the run's hour. `check` fails while the brief is late. `day_run_on` decides whether an environment's day runs. It is on for dev and prod |
| `labrador simulate <start> <end>`, `simulate --resume <simulation>` | Runs step 3 for each day of a past period, in order, at the hour of the setting `day_run_hour`. A day that fails is removed with what it wrote, and `--resume` goes on from it |
| `labrador simulate --serve` | The worker of the simulations asked from the page, where `simulations_from_page` is on, as on dev. It runs the oldest one's next day, the investment team's session and then the AI team's, and goes on until stopped. It lets the live run go first, runs again a day that a restart cut off, and stops a simulation whose day fails, with the reason. The server runs it as the service `labrador-simulations` |
| `labrador simulate <start> <end> --lock trials/claude-lock.json` | The same with a trial pair of agents: the files in `trials/agents/`, applied with `ant apply --lock-file trials/claude-lock.json trials/agents` (take out its `origin` block before committing, as for the main lock). The trial runs in the main lock's environment. Main's agents and the day's live run are not moved |
| `labrador reread <run> <thread> [--lock trials/claude-lock.json] [--question <text>]` | The analyst reads a thread again as a past run had it: at the run's T, in its scope, with the thread's items at the end of that run and without the reading that run wrote. It prints what the analyst wrote, checked, and stores nothing. Two versions of the prompts are compared this way on the same inputs, at about $0.10 to $0.40 a thread. It waits for no run, and is refused while one is going |
| `labrador ask <run> <tool> <input>` | Answers one tool call as a past run would have, at its T and in its scope, with the input as JSON. It writes only a filing it reads, which it stores as a run would: a reading is checked and not stored, and `thread` and `write_brief` are refused. It waits for no run, and is refused while one is going. The checks before any number use it on dev |
| `labrador fetch --channel <channel> ... --between <start> <end>` | Reads the channels over a past window by hand, as a poll for a case reads one, with no case |
| `labrador ai-team <run>`, `ai-team --simulation <simulation>`, `ai-team --timer` | The AI team's session on a run whose investment session finished, or on each finished day of a simulation in order. A session that does not finish is recorded, and what it wrote is removed, so it can run again. The hourly service runs `ai-team --timer` after `day --timer` |
| `labrador contributors --at <time> [--model <model>] [--only org-<id> person-<id> ...]`, `contributors --timer` | One run of contributors, over the window that ends at the time. `--timer` runs all owners, ending now, when `contributors_every_days` have passed since the last run |
| `labrador contributors --proxy <run> [--until <time>]` | The score's check against a proxy that is not among its inputs: how many other owners we follow named each contribution after the window. It prints Spearman's rank correlation and the share named in the top and the bottom quarter of scores, with their counts |
| `labrador contributors --sample <run> [--n 20]`, `ai-team --alerts`, `labrador marked <file>` | A sample of a run's contributions, or every AI team alert, as a CSV for a person to mark yes or no, kept outside the repository. `marked` prints the numbers of a marked file |
| `labrador press --measure <day>` | Reads a day of GDELT's index and counts what the keep rule keeps and why. It stores nothing |
| `labrador mail --after <run>`, `mail --run <run>` | Prints the email of the newest live run after the run given whose reports have a highlight, of either team, no older than `alert_mail_hours`, or of the run given, of any scope: the run, the subject, then the body. The body is each highlight with its calls or its to-do, and the link to the day's reports |
| `labrador mail --problems-after <problem>` | Prints the email of the problems still open whose number is above the one given, when `problem_mail_on`, as on prod: the newest problem's number, the subject, then the body. The server's `labrador-mail` sends both emails to the environment's SNS topic each hour, after the AI team's session, each once |
| `labrador status` | Prints the version that is running and the open problems |
| `labrador evaluate` | Prints the numbers of the evaluation for a person to read. It begins with the canonical test of `docs/steps/cases.md`: the events of the cases held, their items' times, the known items found and their dates, each with the misses named, and what fetch can't reach. The canonical test begins with the pairs of a case and a channel that are done, and why each other one is not. Then one block for each case: what we hold of its events, what its window holds, its events held of those on a source we follow, its pairs done, and whether it can run. With `periods` set, a section says how many pairs of a period and an X account are done, what they spent, and why each other one is not. It reads each feed that is on now, and changes nothing in the database |
| `labrador add-org <name> <kind>`, `add-person <name>` | Adds a lab or an evaluator, or a person to follow |
| `labrador add-channel <owner> <connector> <address>` | Adds a place to fetch for an org or a person. A web channel also takes `--via feed`, `sitemap` or `listing`, and a sitemap takes `--only` with the paths that count |
| `labrador channels` | Lists the channels, each with its number |
| `labrador paths <channel> <path> ...` | Sets the paths that count for a sitemap channel: a folder such as `/news/`, or the start of a name such as `/claude-*`. Its next poll is a first poll, so the old pages it takes in are marked as found on one |
| `labrador pause <channel>`, `resume <channel>` | Stops or starts the polling of a channel, by its number. A channel is never deleted, and its items stay |
| `labrador serve` | Serves the app, behind the password in `STATUS_PASSWORD`: the day's reports at `/`, the past days and the simulations, and for the builders the register, contributors and the status page at `/status`. Step 3's pages are there too: `/day` lists the day's runs, `/day/<run>` is a day's reports, and `/threads/<n>`, `/readings/<n>`, `/items/<n>` and `/sources/<n>` open each thread, reading, item and filing. The same data is JSON under `/api/`, read only |
| `labrador deletions` | Removes each post deleted on X that we hold, within the day, as X's terms ask. It keeps one `post.delete` subscription of X's Activity API for each X account whose id a poll has found, and keeps X's stream of those events open. Coming back after a gap, it asks X for what came since its last line. After a gap of more than a few minutes, it looks up again every held post it did not watch, paid from X's cap for the day, and removes those X no longer gives. It runs until stopped, and ends at once without `X_BEARER_TOKEN`. It is off unless `x_deletions_on` turns it on, by Ali's call of 3 December 2026: Labrador is not a real product, so X's money goes to the polls |
| `labrador setting <name>` | Prints one setting of this environment |
| `labrador check --commit <commit>` | What `./check dev` runs on the server |
| `labrador timer` | Prints when the systemd timer starts a run, from the settings |

It reads two names from the environment. `DATABASE_URL` is the address of the database. `LABRADOR_SETTINGS` is the path of a settings file. On this machine the command is `uv run labrador`. On a server it is `labrador`, which runs the program in Docker with its keys from Parameter Store. `labrador serve` gets only the database's address and the page's password, and no other command gets that password.

## Dev and prod

A push to `main` runs `./check` on GitHub. When it passes, GitHub builds the image of that commit and makes dev run it. The new version reads its settings before it changes the database, so a setting it refuses stops the deploy with the old version still running. The deploy always restarts the timer, which starts a run on the new version at once, and restarts the status page and the deletion service on the new version. The deploy fails unless the program on dev then says it runs that commit.

| Script | What it does |
|---|---|
| `ship` | Sends dev's current version to prod, or `ship <commit>` that commit of `main`. GitHub runs `./check`, tags the image `prod-<commit>`, which the image store keeps, and makes prod run it as a push makes dev run it. It fails unless prod then says it runs that commit, and prints prod's status. Ask first |
| `ship <the commit before>` | Going back. A database change never removes or renames what the version before reads, so that version still runs on the newer tables. `./check` reads each migration and refuses one that drops or renames a table, a column, an index or a constraint, changes a column's type, makes a column NOT NULL, drops a default, adds a rule, or adds a NOT NULL column with no default. It reads the SQL and does not run the version before |
| `copy-prod-to-dev --yes` | Replaces everything in dev's database with a copy of prod's, then applies dev's own newer database changes. Prod is read and not changed. Ask first |
| `infra/bootstrap` | Creates the private bucket for Terraform's state, once |
| `infra/tf shared\|dev\|prod plan\|apply` | Terraform, with one definition in `infra/env` for both environments. `shared` also holds the month's AWS budget, which emails the address in `BUDGET_EMAIL` of the keys file when the spend passes its amount or is forecast to |
| `infra/put-keys <env> NAME ...` | Copies source keys from the keys file on this machine into Parameter Store |
| `infra/put-seed <env>` | Copies the seed rows from this machine into the environment's private bucket |
| `lab <env> <command>` | Runs a labrador command on the environment's server, for example `./lab dev status` or `./lab dev pause 12` |
| `deploy/remote <env> <script>` | Runs a script on the environment's server through Session Manager, and prints what it printed, which Session Manager leaves in the environment's private bucket. The servers have no SSH |

Everything under `infra/` except `plan` changes AWS, so ask first.

Prod is made from the same definition as dev, with `infra/prod.tfvars`. Its GitHub role trusts only runs in the GitHub environment `prod`, which allows `main` only, and the role's name is the environment's secret `PROD_ROLE`. Prod's own settings file turns X on there, with its own budgets. The copy is the one way data crosses: prod's server leaves a dump of its database in prod's bucket under `copy/`, dev's server may read it there, and the bucket removes it after a day.

Both teams' alerts, and on prod each problem that opens, are mailed to the address in `BUDGET_EMAIL` of the keys file, through each environment's SNS topic, `labrador-<env>-alerts`, which AWS sends only after the address confirms. The server sends through its own role, which the program's container can't reach. On prod, an alarm mails the same topic when no channel has been polled for `quiet_hours`, 2, as when the server or its timer is down, and again when polls come back.

## The app

The app has three pages: Today, Past days and Simulations. `/` is the newest live day: the PM report and the dev report side by side. Each team's agent writes its report last in its run, with `write_brief`: a headline, the stories that matter most, at most `report_stories`, each told in plain words on a reading of the run, and the threads to watch. Under each story the page shows its calls (buy or sell, how sure, how big) or its to-do and first step, and its sources, each linked to where it was published. A highlight is a story whose reading is an alert, shown first: for the PMs a call at least `alert_probability` sure with a big impact that the market has not priced yet, for the developers something to adopt or try at least `ai_alert_confidence` sure. A live day with a highlight is emailed: the highlights, and a link to the day's reports at `report_address`. `/day/<run>` is any day, live or of a simulation, with arrows to the day before and after. A brief written before the reports is shown from its readings. `/days` lists the live days, each with both headlines and highlights, and marks the ones emailed. `/sims` lists the simulations and, on dev, has the form that asks for one: a title, a first day and a last day. `/sim/<simulation>` follows one day by day, with both headlines and highlights and the days that would have been emailed, and has its Stop and Run again buttons. A simulation never emails. It starts as if the system had gone live on its first day: no open thread, and the first day reads the day before it. The records are still served for the builders, though no page links to them: `/day` lists every run, `/ai/<run>` is the AI team's brief, `/register`, `/contributors` and `/status`.

The repository holds code only, so it holds no data. The fund gets in through the live link and its password. To run the app on your own machine against your own database:

```bash
docker run -d --name labrador-db -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1:5432:5432 postgres:17-alpine
touch my.toml
export DATABASE_URL=postgresql://postgres@127.0.0.1:5432/postgres LABRADOR_SETTINGS=my.toml
uv run labrador migrate
uv run labrador seed <folder>
uv run labrador fetch --now
STATUS_PASSWORD=<a password of your own> uv run labrador serve
```

The seed folder holds `orgs.csv`, `people.csv`, `affiliations.csv` and `channels.csv`, in the columns of the made-up rows in `tests/conftest.py`. An empty settings file takes every default. Then open `http://localhost:8080`. The filter needs `TYPESAFE_API_KEY`, and the day's run, the AI team and contributors need `ANTHROPIC_API_KEY`.

## The status page

`/status` shows the same list as `labrador status`. A late run and the open problems are in red, at the top. Below them it says how many items wait for the filter, and counts each result of its last run, for each connector.

`/cases` lists every loaded case: its number, title, kind, window, its events held, the items its window holds, its pairs done, and whether it can run. `/cases/<number>` shows one case: its fact, what it must and must not name, each event with what we hold of it and the start of its text, each pair, and every item in its window, newest first, with its time, channel, title, address, the filter's result and the start of its text. Both read the evaluation's own code, so they say what `labrador evaluate` says. Text from a source is shown as text. It is reached over HTTPS through CloudFront, and the server accepts it from CloudFront only.

- `infra/tf dev output status_page` prints its address, and `infra/tf prod output status_page` prod's.
- The browser asks for a name and a password. Any name works. The password is in Parameter Store, and this prints it: `aws ssm get-parameter --profile labrador --with-decryption --name /labrador/dev/STATUS_PASSWORD --query Parameter.Value --output text`

## Where things are

| Place | What it holds |
|---|---|
| `src/labrador/migrations/` | The tables. A table changes only through a new file here |
| `src/labrador/core/settings.py` | Every number fetch uses, with its default |
| `settings/` | One file for each environment, with the settings it changes |
<<<<<<< HEAD
| `src/labrador/fetch/http.py` | The request rules: which hosts, the size cap and the time cap, the tries, robots |
| `src/labrador/fetch/run.py` | One run: the lock, which channels are due, the polls, the write |
| `src/labrador/fetch/connectors/` | The connectors. `web.py` reads articles. `web_feed.py` lists them from a feed, `web_sitemap.py` from a sitemap and `web_listing.py` from a listing page |
| `src/labrador/fetch/connectors/page.py` | Watched pages. A change in a page's text is an item that holds the lines added and removed |
| `src/labrador/fetch/connectors/openalex.py` | Papers by lab and by author from OpenAlex. When OpenAlex has no abstract, it asks arXiv. `OPENALEX_KEY` is optional |
| `src/labrador/fetch/connectors/github.py` | Reads the repositories of an org or a person on GitHub by last push, then their releases. It needs `GITHUB_TOKEN` |
| `src/labrador/fetch/connectors/huggingface.py` | Hugging Face: the newest models of each organisation, with their model cards |
| `src/labrador/fetch/connectors/x.py` | X: an account's original posts since the last one held. It stores only the posts, and nothing else about the account. It needs `X_BEARER_TOKEN`. First polls pay from `x_first_poll_budget_usd` and other polls from `x_daily_cap_usd`. X's prices are settings |
| `src/labrador/fetch/article.py` | Reading an article page, and the tries when one can't be read |
| `src/labrador/filter/` | The filter: what Jev reads, the decision on its answers, and one run with its failures |
| `src/labrador/filter/questions.toml` | The eleven questions Jev is asked, with a version. Raise the version with any change to the file, and Jev is asked about every item again |
| `src/labrador/filter/repeats.py` | Whether an item repeats one we hold, by its links or by its text |
| `src/labrador/filter/jev.py` | The requests to Jev through `typesafe-sdk`, pinned to one version |
| `src/labrador/filter/labels.py` | The labels: the sets, the batches, the labeller's own test, the table of bars and the numbers of the check set |
| `src/labrador/filter/labeller.md` | The labeller's instructions. The eleven questions are added from `questions.toml`. Raise `PROMPT_VERSION` with any change |
| `src/labrador/insights/day.py` | Step 3's run: its time and scope, the first message, the session at Anthropic, and simulations |
| `src/labrador/insights/views.py` | What a run sees: each item's time, the run's views, and the agent's read-only SQL |
| `src/labrador/insights/tools.py` | The tools the agents call, and the check of each quote |
| `src/labrador/insights/ai.py`, `src/labrador/insights/platform.md` | The AI team's run, and the platform it writes for |
| `src/labrador/insights/contributors.py`, `src/labrador/insights/contributors.md` | Contributors: the run, the score and its check, and the instructions sent with each owner's items |
| `src/labrador/fetch/press.py`, `src/labrador/fetch/connectors/press.py` | The press: GDELT's index, the keep rule, and the connector |
| `src/labrador/web/app.py` | The app's pages and the marks |
| `src/labrador/ops/mail.py` | The emails of a run's alerts, both teams', and of the problems that opened, which the server's `labrador-mail` sends |
| `src/labrador/insights/sec.py` | SEC EDGAR: the full-text search, a filing's time of acceptance, its documents |
=======
| `src/labrador/fetch/http.py` | The request rules: which hosts, the size cap and the time cap, the tries, robots |
| `src/labrador/fetch/run.py` | One run: the lock, which channels are due, the polls, the write |
| `src/labrador/fetch/connectors/` | The connectors. `web.py` reads articles. `web_feed.py` lists them from a feed, `web_sitemap.py` from a sitemap and `web_listing.py` from a listing page |
| `src/labrador/fetch/connectors/page.py` | Watched pages. A change in a page's text is an item that holds the lines added and removed |
| `src/labrador/fetch/connectors/openalex.py` | Papers by lab and by author from OpenAlex. When OpenAlex has no abstract, it asks arXiv. `OPENALEX_KEY` is optional |
| `src/labrador/fetch/connectors/github.py` | Reads the repositories of an org or a person on GitHub by last push, then their releases. It needs `GITHUB_TOKEN` |
| `src/labrador/fetch/connectors/huggingface.py` | Hugging Face: the newest models of each organisation, with their model cards |
| `src/labrador/fetch/connectors/x.py` | X: an account's original posts since the last one held. It stores only the posts, and nothing else about the account. It needs `X_BEARER_TOKEN`. First polls pay from `x_first_poll_budget_usd` and other polls from `x_daily_cap_usd`. X's prices are settings |
| `src/labrador/fetch/article.py` | Reading an article page, and the tries when one can't be read |
| `src/labrador/filter/` | The filter: what Jev reads, the decision on its answers, and one run with its failures |
| `src/labrador/filter/questions.toml` | The eleven questions Jev is asked, with a version. Raise the version with any change to the file, and Jev is asked about every item again |
| `src/labrador/filter/repeats.py` | Whether an item repeats one we hold, by its links or by its text |
| `src/labrador/filter/jev.py` | The requests to Jev through `typesafe-sdk`, pinned to one version |
| `src/labrador/filter/labels.py` | The labels: the sets, the batches, the labeller's own test, the table of bars and the numbers of the check set |
| `src/labrador/filter/labeller.md` | The labeller's instructions. The eleven questions are added from `questions.toml`. Raise `PROMPT_VERSION` with any change |
| `src/labrador/insights/day.py` | Step 3's run: its time and scope, the first message, the session at Anthropic, and simulations |
| `src/labrador/insights/views.py` | What a run sees: each item's time, the run's views, and the agent's read-only SQL |
| `src/labrador/insights/tools.py` | The tools the agents call, and the check of each quote |
| `src/labrador/insights/ai.py`, `src/labrador/insights/platform.md` | The AI team's run, and the platform it writes for |
| `src/labrador/insights/contributors.py`, `src/labrador/insights/contributors.md` | Contributors: the run, the score and its check, and the instructions sent with each owner's items |
| `src/labrador/fetch/press.py`, `src/labrador/fetch/connectors/press.py` | The press: GDELT's index, the keep rule, and the connector |
| `src/labrador/web/app.py` | The records' pages: the register, contributors and the AI team's brief |
| `src/labrador/ops/mail.py` | The emails of a run's alerts, both teams', and of the problems that opened, which the server's `labrador-mail` sends |
| `src/labrador/insights/sec.py` | SEC EDGAR: the full-text search, a filing's time of acceptance, its documents |
>>>>>>> origin/main
| `agents/`, `environments/` | The agents' prompts and tools, and the container of their sessions, synced with `ant apply` |
| `tests/` | The tests. Every page and answer in them is made up |
| `infra/` | Terraform for the servers, the databases, the keys and the roles |
| `deploy/` | The scripts that run on a server, and the one that sends them there |
| `.github/workflows/check.yml` | `check` on every push, and the deploy to dev after a push to `main` |
| `.github/workflows/ship.yml` | `ship`: `check`, then the deploy to prod |
| `Dockerfile` | The image the servers run |

## Rules

The repository holds code only. Fetched text, seed rows, keys and copies of the database stay out of it.
