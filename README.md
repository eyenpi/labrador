# Labrador

Labrador follows the frontier AI labs and their key people. It stores what they publish and turns it into scored insights for two teams at an investment fund. It is built one step at a time.

## Step 1: fetch

Fetch reads every channel on a timer and stores each published thing once, with its text, its source, when it was published and when we first saw it. It is the only part that talks to a source. Later steps read the stored items.

Built so far: the eight tables, the seed command, one run of fetch, the connector for web articles from a feed, and the status command.

## Commands

`./check` runs the tests against a throwaway PostgreSQL in Docker. It needs Docker and [uv](https://docs.astral.sh/uv/). It exits with 0 when every test passed, and with an error code when a test failed or no test ran.

The program is one command with four parts.

| Command | What it does |
|---|---|
| `uv run labrador migrate` | Applies the migration files that have not been applied |
| `uv run labrador seed <folder>` | Fills `org`, `person`, `affiliation` and `channel` from four CSV files, once |
| `uv run labrador fetch` | One run. It polls every channel that is due |
| `uv run labrador status` | Prints the version that is running and the open problems |

They read two names from the environment. `DATABASE_URL` is the address of the database. `LABRADOR_SETTINGS` is the path of a settings file, which `fetch` and `status` need.

## Where things are

| Place | What it holds |
|---|---|
| `src/labrador/migrations/` | The tables. A table changes only through a new file here |
| `src/labrador/settings.py` | Every number fetch uses, with its default |
| `settings/` | One file for each environment, with the settings it changes |
| `src/labrador/http.py` | The request rules: which hosts, the size cap and the time cap, the tries, robots |
| `src/labrador/run.py` | One run: the lock, which channels are due, the polls, the write |
| `src/labrador/connectors/` | The connectors. `web.py` reads articles. `web_feed.py` lists them from a feed, `web_sitemap.py` from a sitemap and `web_listing.py` from a listing page |
| `src/labrador/connectors/` | The connectors. `web.py` reads articles, and `web_feed.py` lists them from a feed |
| `src/labrador/connectors/page.py` | Watched pages. A change in a page's text is an item that holds the lines added and removed |
| `src/labrador/connectors/openalex.py` | Papers by lab and by author from OpenAlex. When OpenAlex has no abstract, it asks arXiv. `OPENALEX_KEY` is optional |
| `src/labrador/connectors/github.py` | Reads the repositories of an org or a person on GitHub by last push, then their releases. It needs `GITHUB_TOKEN` |
| `src/labrador/connectors/huggingface.py` | Hugging Face: the newest models of each organisation, with their model cards |
| `src/labrador/article.py` | Reading an article page, and the tries when one can't be read |
| `tests/` | The tests. Every page and answer in them is made up |

## Rules

The repository holds code only. Fetched text, seed rows, keys and copies of the database stay out of it.
