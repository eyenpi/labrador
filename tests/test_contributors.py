"""Contributors: for each lab and person, the key contributions of a window ending at a given time, each with
quotes that code found in its items, and a score for each contribution and contributor, with its inputs."""

import json
from datetime import datetime, timedelta, timezone

from anthropic.types.messages import MessageBatchIndividualResponse

from labrador.insights import contributors
from labrador.core.clock import Clock
from labrador.core.settings import Settings
from tests.made_up_day import item

UTC = timezone.utc
AT = datetime(2026, 11, 1, tzinfo=UTC)
DAY = timedelta(days=1)


class Batches:
    """A made-up Message Batches API, answering each owner's request with what the test gives, in the library's
    own shapes."""

    def __init__(self, answers):
        self.answers, self.sent = answers, []

    def create(self, requests):
        self.sent.append(requests)
        return "msgbatch_01"

    def ended(self, batch_id):
        return True

    def results(self, batch_id):
        for request in self.sent[0]:
            given = self.answers.get(request["custom_id"], {"contributions": []})
            yield MessageBatchIndividualResponse.model_validate({"custom_id": request["custom_id"], "result": {
                "type": "succeeded", "message": {
                    "id": "msg_made_up", "type": "message", "role": "assistant", "model": request["params"]["model"],
                    "content": [{"type": "text", "text": json.dumps(given)}], "stop_reason": "end_turn",
                    "stop_sequence": None, "usage": {"input_tokens": 2000, "output_tokens": 300,
                                                     "cache_creation_input_tokens": 0, "cache_read_input_tokens": 1000}}}})


class NoWait(Clock):
    def sleep(self, seconds):
        pass


def channel(db, owner_kind, name, connector, address):
    table = "org" if owner_kind == "org" else "person"
    owner = db.execute(
        f"INSERT INTO {table} (name{', kind' if table == 'org' else ''}) VALUES (%s{', %s' if table == 'org' else ''})"
        f" ON CONFLICT (name) DO UPDATE SET name = {table}.name RETURNING id",
        (name, "lab") if table == "org" else (name,)).fetchone()["id"]
    via = "feed" if connector == "web" else None
    found = db.execute(f"INSERT INTO channel ({table}_id, connector, address, via) VALUES (%s, %s, %s, %s) RETURNING id",
                       (owner, connector, address, via)).fetchone()["id"]
    return owner, found


def contribution(name, *items, kind="model", reader="ai"):
    return {"name": name, "what": f"{name}, in a sentence.", "kind": kind, "why": "It matters.", "reader": reader,
            "items": [{"item": i, "quote": q} for i, q in items]}


def test_a_run_keeps_each_owners_contributions_whose_quotes_pass_and_scores_them_with_their_inputs(db, dsn):
    lab, lab_feed = channel(db, "org", "Lab One", "web", "https://lab.example/feed.xml")
    _, lab_hub = channel(db, "org", "Lab One", "huggingface", "labone")
    ada, ada_x = channel(db, "person", "Ada Example", "x", "ada")
    launch = item(db, "https://lab.example/model", title="Model Two", text="Today we release Model Two, open weights.",
                  published=AT - 10 * DAY, channel=lab_feed)
    weights = item(db, "https://hf.example/labone/model-two", title="labone/model-two", text="Model Two weights.",
                   published=AT - 9 * DAY, channel=lab_hub)
    post = item(db, "https://x.example/ada/1", title=None, text="Model Two is what I worked on all summer.",
                published=AT - 9 * DAY, channel=ada_x)
    later = item(db, "https://lab.example/later", title="Model Three", text="Model Three.", published=AT + DAY,
                 channel=lab_feed)
    batches = Batches({
        f"org-{lab}": {"contributions": [
            contribution("Model Two", (launch, "we release Model Two"), (weights, "Model Two weights")),
            contribution("A made-up claim", (launch, "a sentence that is not there")),
        ]},
        f"person-{ada}": {"contributions": [contribution("Model Two, her work", (post, "what I worked on all summer"),
                                                         kind="move", reader="investment")]},
    })

    run_id = contributors.run(dsn, AT, Settings(), batches, clock=NoWait())

    sent = {r["custom_id"]: r["params"]["messages"][0]["content"] for r in batches.sent[0]}
    assert str(later) not in sent[f"org-{lab}"] and str(launch) in sent[f"org-{lab}"]
    rows = db.execute("SELECT org_id, person_id, name, kind, on_date, items, score, inputs FROM contribution"
                      " ORDER BY id").fetchall()
    assert [(r["org_id"], r["person_id"], r["name"], str(r["on_date"])) for r in rows] == [
        (lab, None, "Model Two", "2026-10-22"), (None, ada, "Model Two, her work", "2026-10-23")]
    assert rows[0]["inputs"]["items"] == 2 and rows[0]["inputs"]["connectors"] == 2
    assert 0 <= rows[0]["score"] <= 1 and rows[0]["score"] > rows[1]["score"]
    run = db.execute("SELECT status, refused, cost FROM contributor_run WHERE id = %s", (run_id,)).fetchone()
    assert (run["status"], run["refused"]) == ("finished", 1) and run["cost"] > 0
    scored = {(r["org_id"], r["person_id"]): r for r in db.execute("SELECT * FROM contributor WHERE run_id = %s", (run_id,))}
    assert scored[(lab, None)]["inputs"]["contributions"] == 1 and scored[(lab, None)]["before"]["items"] == 0


def test_the_proxy_counts_other_owners_naming_a_contribution_after_its_window_and_not_the_owner_itself(db, dsn):
    lab, lab_feed = channel(db, "org", "Lab One", "web", "https://lab.example/feed.xml")
    other, other_feed = channel(db, "org", "Lab Two", "web", "https://two.example/feed.xml")
    launch = item(db, "https://lab.example/model", title="Model Two", text="We release Model Two.",
                  published=AT - 10 * DAY, channel=lab_feed)
    item(db, "https://two.example/a", title="On Model Two", text="We built on Model Two.", published=AT + 3 * DAY,
         channel=other_feed)
    item(db, "https://two.example/b", title="Before", text="Model Two is coming.", published=AT - 3 * DAY, channel=other_feed)
    item(db, "https://lab.example/again", title="Model Two again", text="Model Two, a month on.", published=AT + 5 * DAY,
         channel=lab_feed)
    run_id = contributors.run(dsn, AT, Settings(), Batches({f"org-{lab}": {"contributions": [
        contribution("Model Two", (launch, "We release Model Two"))]}}), clock=NoWait())

    echoes = contributors.proxy(dsn, run_id, until=AT + 30 * DAY)

    assert [(e["name"], e["after"]) for e in echoes] == [("Model Two", 1)]


from tests.test_status_page import page  # noqa: E402,F401, the fixture


def test_the_pages_show_each_contributor_by_score_with_its_inputs_and_each_contribution_with_its_quotes(db, dsn, page):
    lab, lab_feed = channel(db, "org", "Lab One", "web", "https://lab.example/feed.xml")
    launch = item(db, "https://lab.example/model", title="Model Two", text="Today we release Model Two.",
                  published=AT - 10 * DAY, channel=lab_feed)
    contributors.run(dsn, AT, Settings(), Batches({f"org-{lab}": {"contributions": [
        contribution("Model Two", (launch, "we release Model Two"))]}}), clock=NoWait())

    listing, lab_page = page("/contributors").text, page(f"/orgs/{lab}").text

    assert f'<a href="/orgs/{lab}">Lab One</a></td><td>0.5</td><td>1</td><td>1</td><td>0</td>' in listing
    assert "Model Two</strong>, a model, 2026-10-22" in lab_page and "<blockquote>we release Model Two</blockquote>" in lab_page
    assert f'<a href="/items/{launch}">' in lab_page and "From the lab's own channels." in lab_page
    assert page("/api/contributors").json()["contributors"][0]["inputs"] == {"contributions": 1, "items": 1}


def test_a_marked_sample_gives_the_share_judged_key_by_half_of_the_scores(tmp_path):
    from labrador.ops import marks
    path = tmp_path / "sample.csv"
    path.write_text(marks.write([
        {"contribution": "1", "score": "0.9", "key": "yes"}, {"contribution": "2", "score": "0.8", "key": "yes"},
        {"contribution": "3", "score": "0.2", "key": "no"}, {"contribution": "4", "score": "0.1", "key": "yes"},
        {"contribution": "5", "score": "0.5", "key": ""}]))

    assert marks.numbers(path) == ["4 of 5 rows marked.", "Judged key: 3 of 4.",
                                        "Upper half of scores: 2 of 2 key. Lower half: 1 of 2 key."]


def test_a_company_followed_for_a_case_is_no_contributor(db, dsn):
    company, feed = channel(db, "org", "Shop Co", "web", "https://shop.example/feed.xml")
    db.execute("UPDATE org SET kind = 'company' WHERE id = %s", (company,))
    item(db, "https://shop.example/a", title="Shop Co ties up with a lab", published=AT - DAY, channel=feed)
    batches = Batches({})

    contributors.run(dsn, AT, Settings(), batches, clock=NoWait())

    assert batches.sent == [] and db.execute("SELECT count(*) AS n FROM contributor").fetchone()["n"] == 0


def test_a_run_while_a_day_runs_reads_the_item_times_that_run_wrote_and_writes_none_itself(db, dsn):
    from labrador.insights import day
    lab, feed = channel(db, "org", "Lab One", "web", "https://lab.example/feed.xml")
    launch = item(db, "https://lab.example/model", title="Model Two", text="We release Model Two.",
                  published=AT - 10 * DAY, channel=feed)
    db.execute("INSERT INTO item_time (item_id, at, from_what) VALUES (%s, %s, 'its published time')",
               (launch, AT - 10 * DAY))
    late = item(db, "https://lab.example/late", title="Model Three", published=AT - 5 * DAY, channel=feed)
    batches = Batches({})
    held = day._lock(dsn)   # a run of the day is going: it wrote item_time when it began
    try:
        contributors.run(dsn, AT, Settings(), batches, clock=NoWait())
    finally:
        held.close()

    sent = json.loads(batches.sent[0][0]["params"]["messages"][0]["content"])
    assert [i["item"] for i in sent["items"]] == [launch]


def test_a_marked_file_is_counted_on_a_machine_with_no_database(tmp_path, monkeypatch, capsys):
    from labrador.ops import marks
    from labrador.cli import main
    monkeypatch.delenv("DATABASE_URL", raising=False)
    path = tmp_path / "alerts.csv"
    path.write_text(marks.write([{"reading": "1", "useful": "yes"}, {"reading": "2", "useful": "no"}]))

    assert main(["marked", str(path)]) == 0
    assert "Precision of the alerts: 1 useful of 2 (50%)." in capsys.readouterr().out


def test_the_timer_runs_contributors_when_the_newest_full_run_is_older_than_the_setting(db, dsn):
    def full_run(at, status="finished", owners=None):
        db.execute("INSERT INTO contributor_run (at, window_days, model, owners, started_at, status)"
                   " VALUES (%s, 90, 'm', %s, %s, %s)", (at, owners, at, status))

    now = AT + 30 * DAY
    never = contributors.due(dsn, now, Settings())
    full_run(now - 8 * DAY)
    full_run(now - DAY, owners='["org-1"]')   # a sample of the model's measure is no full run
    after_eight_days = contributors.due(dsn, now, Settings())
    full_run(now - 2 * DAY)
    after_two_days = contributors.due(dsn, now, Settings())
    off = contributors.due(dsn, now + 30 * DAY, Settings(contributors_every_days=None))

    assert (never, after_eight_days, after_two_days, off) == (True, True, False, False)
