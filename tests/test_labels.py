"""The labels of step 2: a model's answers about items, which measure the filter."""

import json
from datetime import timedelta
from decimal import Decimal

from anthropic.types.messages import MessageBatchIndividualResponse

from labrador import labels
from labrador.filter import run
from labrador.questions import NAMES
from labrador.settings import Settings
from tests.made_up import NOON, Clock, add_case, add_channel, count
from tests.made_up_jev import KEPT, OFF_TOPIC, ROUTINE, Jev
from tests.test_filter_run import add_item

QUICK = Settings(jev_retry_seconds=0)


def answer(information=True, investment=False, ai_team=False, yes=(), adds=None):
    data = {"information": information, "investment_wants": investment, "ai_team_wants": ai_team,
            "signs": {name: name in yes for name in NAMES}}
    if adds is not None:
        data["repeat_adds_fact"] = adds
    return data


class Batches:
    """A made-up Message Batches API. Each result is built with the library's own model, so it has the real shape."""

    def __init__(self, answers=None, running=0):
        self.answers = answers or {}
        self.sent = []
        # How many times a batch is asked about before it has ended.
        self.running = running

    def create(self, requests):
        self.sent.append(requests)
        return f"msgbatch_{len(self.sent):02d}"

    def ended(self, batch_id):
        if self.running:
            self.running -= 1
            return False
        return True

    def results(self, batch_id):
        for request in self.sent[int(batch_id.split("_")[1]) - 1]:
            given = self.answers.get(int(request["custom_id"]), answer())
            if given == "error":
                result = {"type": "errored", "error": {"type": "error", "error": {"type": "api_error", "message": "Made up."}}}
            else:
                result = {"type": "succeeded", "message": {
                    "id": "msg_made_up", "type": "message", "role": "assistant", "model": request["params"]["model"],
                    "content": [{"type": "thinking", "thinking": "", "signature": "made-up"},
                                {"type": "text", "text": json.dumps(given)}],
                    "stop_reason": "end_turn", "stop_sequence": None,
                    "usage": {"input_tokens": 3000, "output_tokens": 500, "cache_creation_input_tokens": 0,
                              "cache_read_input_tokens": 1000},
                }}
            yield MessageBatchIndividualResponse.model_validate({"custom_id": request["custom_id"], "result": result})


def lab(db, n=6, connector="web"):
    channel = add_channel(db, connector, f"https://lab.example/{connector}.xml", "feed" if connector == "web" else None)
    return [add_item(db, channel, f"{connector}:{i}", f"{connector} post {i}", published=NOON - timedelta(days=i)) for i in range(n)]


def test_the_truth_holds_the_known_events_the_events_of_the_cases_and_the_noise(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    known = add_item(db, web, "https://lab.example/news/office", "Office")
    event = add_item(db, web, "https://lab.example/news/essay", "Essay")
    noise = add_item(db, web, "https://lab.example/news/party", "Party")
    db.execute("INSERT INTO known_item (list, event, title, primary_address) VALUES"
               " ('engineering', 'A1', 'Office', 'https://www.lab.example/news/office/'),"
               " ('investment', '2', 'Not held', 'https://lab.example/news/elsewhere')")
    add_case(db, 1, NOON - timedelta(days=9), NOON, (web, "https://lab.example/news/essay"))

    lines = labels.truth(dsn, ["https://lab.example/news/party", "https://lab.example/news/missing"], clock=Clock())

    rows = {r["item_id"]: r for r in db.execute("SELECT * FROM label")}
    assert (rows[known]["source"], rows[known]["ai_team_wants"], rows[known]["investment_wants"]) == ("known event", True, None)
    assert (rows[event]["source"], rows[event]["investment_wants"]) == ("known event", True)
    assert (rows[noise]["source"], rows[noise]["information"], rows[noise]["investment_wants"]) == ("noise by hand", False, False)
    assert lines == [
        "Known events held: 1 of 2. Not held: investment 2.",
        "Events of the cases held: 1 of 1.",
        "Noise items held: 1 of 2. Not held: https://lab.example/news/missing.",
    ]
    # Loading again replaces, and adds nothing.
    labels.truth(dsn, ["https://lab.example/news/party"], clock=Clock())
    assert count(db, "label") == 3


def test_noise_is_named_by_its_key_and_an_item_with_nothing_to_read_is_left_out(dsn, db):
    openalex = add_channel(db, "openalex", "A123")
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    paper = add_item(db, openalex, "doi:10.5281/zenodo.1", "A proof about primes")
    add_item(db, web, "https://lab.example/news/filing", None, text=None)
    db.execute("INSERT INTO known_item (list, event, title, primary_address) VALUES"
               " ('investment', '17', 'A filing', 'https://lab.example/news/filing')")
    lines = labels.truth(dsn, ["doi:10.5281/zenodo.1"], clock=Clock())
    assert db.execute("SELECT item_id, source FROM label").fetchall() == [{"item_id": paper, "source": "noise by hand"}]
    assert lines[0] == "Known events held: 1 of 1. Held with nothing to read, so left out: investment 17."


def test_the_tuning_set_is_drawn_evenly_across_connectors_and_the_same_every_time(dsn, db):
    lab(db, 30, "web")
    lab(db, 30, "github")
    lab(db, 3, "x")
    settings = Settings(label_tuning=20)
    with db.cursor() as c:
        first = labels.draw(c, settings, "tuning")
        second = labels.draw(c, settings, "tuning")
    assert first == second and len(first) == 20
    by = db.execute(
        "SELECT c.connector, count(*) AS n FROM sighting s JOIN channel c ON c.id = s.channel_id"
        " WHERE s.item_id = ANY(%s) GROUP BY 1 ORDER BY 1", (first,)
    ).fetchall()
    # X has only 3, so the other two share the rest.
    assert {r["connector"]: r["n"] for r in by} == {"github": 9, "web": 8, "x": 3}


def test_each_item_goes_to_the_labeller_once_with_what_jev_reads_and_the_eleven_questions(dsn, db):
    items = lab(db, 3)
    batches = Batches({items[0]: answer(investment=True, yes=("done", "first_hand")), items[1]: "error"})
    settings = Settings(label_tuning=3)

    lines = labels.label(dsn, settings, "tuning", batches=batches, clock=Clock())

    request = batches.sent[0][0]["params"]
    assert request["model"] == "claude-opus-5-5"
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert "unplanned: Does it report something that did not go to plan" in request["system"][0]["text"]
    item = json.loads(request["messages"][0]["content"])
    assert set(item) == {"title", "address", "text"}
    row = db.execute("SELECT * FROM label WHERE item_id = %s", (items[0],)).fetchone()
    assert (row["source"], row["item_set"], row["investment_wants"], row["ai_team_wants"], row["model"]) == (
        "claude opus", "tuning", True, False, "claude-opus-5-5")
    assert row["signs"]["done"] is True and row["signs"]["unplanned"] is False
    assert lines == [
        "tuning: 3 items sent to claude-opus-5-5 in batch msgbatch_01.",
        "tuning: 2 labelled, 1 failed, the first: api_error: Made up. Send those again with --again.",
        # Usage as the API counts it, for the two that came back: 2 x 3,000 new input tokens at $4 a million,
        # 2 x 1,000 read from the cache at a twentieth of that, 2 x 500 output at $20. A request that failed
        # has no usage. (0.024 + 0.0004 + 0.02) / 2 = 0.0222.
        "Tokens: 6000 input, 0 written to the cache, 2000 read from it, 1000 output. About $0.0222 at half price.",
    ]
    # The one that failed has no answer. It is sent again only when asked.
    assert labels.label(dsn, settings, "tuning", batches=batches, clock=Clock()) == [
        "tuning: 1 items were sent and have no answer. Read their batch with --batch, or send them again with --again."]
    batches.answers[items[1]] = answer()
    labels.label(dsn, settings, "tuning", batches=batches, clock=Clock(), again=True)
    assert [int(r["custom_id"]) for r in batches.sent[1]] == [items[1]]
    assert labels.label(dsn, settings, "tuning", batches=batches, clock=Clock()) == ["tuning: all 3 items are labelled."]


def test_a_set_is_drawn_once_and_new_instructions_label_it_again(dsn, db, monkeypatch):
    items = lab(db, 4)
    batches = Batches()
    settings = Settings(label_tuning=2)
    labels.label(dsn, settings, "tuning", batches=batches, clock=Clock())
    first = sorted(int(r["custom_id"]) for r in batches.sent[0])
    # Items fetched later do not join a set that was drawn.
    lab(db, 5, "github")
    assert labels.label(dsn, settings, "tuning", batches=batches, clock=Clock()) == ["tuning: all 2 items are labelled."]
    # New instructions: the labels under the old ones go, and the same items are labelled again.
    monkeypatch.setattr(labels, "PROMPT_VERSION", labels.PROMPT_VERSION + 1)
    lines = labels.label(dsn, settings, "tuning", batches=batches, clock=Clock())
    assert lines[0] == "tuning: 2 labels made under earlier instructions removed."
    assert sorted(int(r["custom_id"]) for r in batches.sent[1]) == first
    assert db.execute("SELECT DISTINCT prompt FROM label").fetchall() == [{"prompt": labels.PROMPT_VERSION}]


def test_a_batch_still_running_says_how_to_read_it_later(dsn, db):
    lab(db, 2)
    batches = Batches(running=100)
    settings = Settings(label_tuning=2, label_wait_minutes=1, label_poll_seconds=30)
    clock = Clock()
    said = []
    lines = labels.label(dsn, settings, "tuning", batches=batches, clock=clock, say=said.append)
    # The batch's id is said at once, before the wait.
    assert said[0] == "tuning: 2 items sent to claude-opus-5-5 in batch msgbatch_01."
    assert lines[-1] == "Batch msgbatch_01 is still running. Read it later with: label tuning --batch msgbatch_01"
    assert sum(clock.sleeps) <= 60
    assert db.execute("SELECT count(*) AS n FROM label WHERE labelled_at IS NULL").fetchone()["n"] == 2
    # Sending again while it runs would pay twice.
    assert "were sent and have no answer" in labels.label(dsn, settings, "tuning", batches=batches, clock=clock)[0]
    batches.running = 0
    labels.label(dsn, settings, "tuning", batches=batches, clock=clock, batch_id="msgbatch_01")
    assert db.execute("SELECT count(*) AS n FROM label WHERE labelled_at IS NOT NULL").fetchone()["n"] == 2
    assert len(batches.sent) == 1
    # Reading the batch again labels nothing twice.
    assert labels.label(dsn, settings, "tuning", batches=batches, clock=clock, batch_id="msgbatch_01")[0] == "tuning: 0 labelled."


def test_a_repeat_is_labelled_with_its_first_item(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    words = " ".join(f"word{n}" for n in range(40))
    first = add_item(db, web, "a", "First", text=words, published=NOON - timedelta(days=3))
    again = add_item(db, web, "b", "Again", text=words, published=NOON - timedelta(days=1))
    run(dsn, QUICK, key="k", transport=Jev().transport, clock=Clock())
    batches = Batches({again: answer(adds=False)})
    labels.label(dsn, Settings(label_repeats=5), "repeats", batches=batches, clock=Clock())
    sent = json.loads(batches.sent[0][0]["params"]["messages"][0]["content"])
    assert sent["first_item"]["title"] == "First" and sent["title"] == "Again"
    assert "repeat_adds_fact" in batches.sent[0][0]["params"]["output_config"]["format"]["schema"]["required"]
    row = db.execute("SELECT * FROM label").fetchone()
    assert (row["item_id"], row["item_set"], row["repeat_adds_fact"]) == (again, "repeats", False)


def test_the_labeller_s_own_test_names_what_it_got_wrong(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    known = add_item(db, web, "https://lab.example/news/office", "Office")
    tool = add_item(db, web, "https://lab.example/news/tool", "Tool")
    noise = add_item(db, web, "https://lab.example/news/party", "Party")
    db.execute("INSERT INTO known_item (list, event, title, primary_address) VALUES"
               " ('investment', '1', 'Office', 'https://lab.example/news/office'),"
               " ('engineering', 'A1', 'Tool', 'https://lab.example/news/tool')")
    labels.truth(dsn, ["https://lab.example/news/party"], clock=Clock())
    # A known event wanted by either team is right, whichever list it came from.
    batches = Batches({known: answer(investment=False, ai_team=False), tool: answer(ai_team=True),
                       noise: answer(information=False)})
    labels.label(dsn, Settings(), "test", batches=batches, clock=Clock())
    assert labels.test_report(dsn, Settings()) == [
        "The labeller's own test: 1 wrong of 3. More than 2 wrong means its instructions are fixed first.",
        f"  item {known}, Office: a known event, and the labeller wants it for neither team.",
    ]


def test_the_tuning_table_shows_for_each_bar_what_is_kept_and_which_wanted_items_are_lost(dsn, db):
    items = lab(db, 4)
    web = db.execute("SELECT id FROM channel").fetchone()["id"]
    words = " ".join(f"word{n}" for n in range(40))
    first = add_item(db, web, "copy-a", "A copy", text=words, published=NOON - timedelta(days=9))
    again = add_item(db, web, "copy-b", "The copy again", text=words, published=NOON - timedelta(days=8))
    items += [first, again]
    jev = Jev()
    jev.put("web post 0", KEPT)                                   # sum 2.89
    jev.put("web post 1", {**ROUTINE, "first_hand": 0.95})        # sum 0.9 + 0.95 + 4 x 0.01 = 1.89
    jev.put("web post 2", ROUTINE)                                # sum 1.13
    jev.put("web post 3", OFF_TOPIC)
    run(dsn, QUICK, key="k", transport=jev.transport, clock=Clock())
    # A wanted repeat is never lost: it reaches step 3 through its first item.
    batches = Batches({items[0]: answer(investment=True), items[1]: answer(ai_team=True), items[2]: answer(),
                       items[3]: answer(information=False), first: answer(), again: answer(investment=True)})
    labels.label(dsn, Settings(label_tuning=6), "tuning", batches=batches, clock=Clock())

    table = labels.bars(dsn, Settings(label_tuning=6), "tuning")

    assert "keep_from 1.75: 3 of 6 kept (50%), 0 of 3 wanted lost" in table
    assert f"keep_from 2.00: 2 of 6 kept (33%), 1 of 3 wanted lost: item {items[1]} (1.89)" in table
    assert f"keep_from 3.00: 0 of 6 kept (0%), 2 of 3 wanted lost: item {items[1]} (1.89), item {items[0]} (2.89)" in table


# The instructions' text, by version. A change to the file without a new version would mix labels
# made under two sets of instructions. Raise PROMPT_VERSION, then add its line here.
SEEN = {2: "c12ec06aad9997fc545be94cf8720b49fa2543c35287f73875ec5a8ae0596169"}


def test_a_change_to_the_labeller_s_instructions_comes_with_a_new_version():
    import hashlib

    from labrador.questions import FILE

    # The instructions hold the questions, so a change to either is a change to the instructions.
    assert SEEN.get(labels.PROMPT_VERSION) == hashlib.sha256(labels.PROMPT.read_bytes() + FILE.read_bytes()).hexdigest()


def test_label_from_the_command_line_needs_anthropic_s_key(dsn, monkeypatch, tmp_path, capsys):
    from labrador.cli import main

    settings = tmp_path / "s.toml"
    settings.write_text("")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", str(settings))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["label", "tuning"]) == 1
    assert "there is no ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert main(["label", "report"]) == 0
    assert "The labeller's own test: 0 wrong of 0." in capsys.readouterr().out


def test_the_numbers_weight_each_half_of_the_check_set_by_its_pile(dsn, db):
    items = lab(db, 10)
    jev = Jev()
    for i in range(10):
        jev.put(f"web post {i}", KEPT if i < 4 else ROUTINE)
    run(dsn, QUICK, key="k", transport=jev.transport, clock=Clock())

    def labelled(number, wanted):
        db.execute("INSERT INTO label (item_id, source, item_set, information, investment_wants, ai_team_wants, signs,"
                   " labelled_at, prompt) VALUES (%s, 'claude opus', 'check', true, %s, false, %s, now(), %s)",
                   (number, wanted, json.dumps({n: n == "done" for n in NAMES}), labels.PROMPT_VERSION))

    # Two of the four kept items are labelled, one wanted. Two of the six routine ones, one wanted.
    labelled(items[0], True), labelled(items[1], False)
    labelled(items[4], True), labelled(items[5], False)

    lines = labels.numbers(dsn, Settings())

    assert lines[0] == "Check set: 2 of 4 kept items and 2 of 6 dropped or routine items labelled. 10 items in all."
    # About 4 x 1/2 = 2 wanted kept, and 6 x 1/2 = 3 wanted lost: 40%. Pooling the two halves would say 50%.
    assert lines[1].startswith("Recall: 40% (95%: ") and lines[1].endswith("Wanted items: about 2 kept and 3 lost.")
    assert f"  item {items[4]}, web, web post 4: routine: done (sum 1.14; Jev's signs from 0.5: states fact, about ai, done)" in lines
    assert "Precision, the kept items that are wanted: 1 of 2, 50% (95%: 9% to 91%)" in lines
    assert "Share of all items kept: 4 of 10, 40% (95%: 17% to 69%)" in lines


def test_recall_s_interval_holds_when_no_wanted_item_turns_up_among_the_dropped(dsn, db):
    items = lab(db, 10)
    jev = Jev()
    for i in range(10):
        jev.put(f"web post {i}", KEPT if i < 4 else {**ROUTINE, "done": 0.6})
    run(dsn, QUICK, key="k", transport=jev.transport, clock=Clock())
    for number, wanted in ((items[0], True), (items[1], True), (items[4], False), (items[5], False)):
        db.execute("INSERT INTO label (item_id, source, item_set, information, investment_wants, ai_team_wants, signs,"
                   " labelled_at, prompt) VALUES (%s, 'claude opus', 'check', true, %s, false, %s, now(), %s)",
                   (number, wanted, json.dumps({n: n == "done" for n in NAMES}), labels.PROMPT_VERSION))
    lines = labels.numbers(dsn, Settings())
    recall = lines[1]
    # No wanted item among 2 of 6 dropped does not show that none was lost.
    assert recall.startswith("Recall: 100% (95%: ") and "100% to 100%" not in recall
    # An answer of exactly 0.6 falls in one band, 0.6 to 0.8.
    done = next(line for line in lines if line.startswith("  done: "))
    assert "0.4-0.6: 0/0" in done and "0.6-0.8: 2/2" in done


def test_a_connector_with_nothing_sampled_in_a_half_says_so(dsn, db):
    items = lab(db, 4)
    github = lab(db, 2, "github")
    jev = Jev()
    for i in range(2):
        jev.put(f"github post {i}", ROUTINE)
    run(dsn, QUICK, key="k", transport=jev.transport, clock=Clock())
    db.execute("INSERT INTO label (item_id, source, item_set, information, investment_wants, ai_team_wants, signs,"
               " labelled_at, prompt) VALUES (%s, 'claude opus', 'check', true, true, false, %s, now(), %s)",
               (items[0], json.dumps({n: False for n in NAMES}), labels.PROMPT_VERSION))
    lines = labels.numbers(dsn, Settings())
    assert "  github: not known, nothing sampled from what it dropped" in lines


def test_only_answers_under_the_current_instructions_are_counted(dsn, db):
    items = lab(db, 4)
    run(dsn, QUICK, key="k", transport=Jev().transport, clock=Clock())
    signs = json.dumps({n: False for n in NAMES})
    for item_set in ("check", "tuning"):
        # One answered, one sent and still waiting, one answered under earlier instructions.
        db.execute("INSERT INTO label (item_id, source, item_set, information, investment_wants, ai_team_wants, signs,"
                   " labelled_at, prompt) VALUES (%s, 'claude opus', %s, true, true, false, %s, now(), %s)",
                   (items[0], item_set, signs, labels.PROMPT_VERSION))
        db.execute("INSERT INTO label (item_id, source, item_set, prompt) VALUES (%s, 'claude opus', %s, %s)",
                   (items[1], item_set, labels.PROMPT_VERSION))
        db.execute("INSERT INTO label (item_id, source, item_set, information, investment_wants, ai_team_wants, signs,"
                   " labelled_at, prompt) VALUES (%s, 'claude opus', %s, true, false, false, %s, now(), %s)",
                   (items[2], item_set, signs, labels.PROMPT_VERSION - 1))
    assert labels.numbers(dsn, Settings())[0] == (
        "Check set: 1 of 4 kept items and 0 of 0 dropped or routine items labelled. 4 items in all.")
    assert labels.bars(dsn, Settings(), "tuning")[0] == "On the tuning set, 1 items, 1 of them wanted."
