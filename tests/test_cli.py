"""The labrador command, called the way the server calls it."""

import os

import psycopg
import pytest

from labrador.cli import main


@pytest.fixture
def server(blank, monkeypatch, tmp_path):
    """A blank database and a settings file, named in the environment as on the server."""
    settings = tmp_path / "settings.toml"
    settings.write_text("first_poll_days = 7\n")
    monkeypatch.setenv("DATABASE_URL", blank)
    monkeypatch.setenv("LABRADOR_SETTINGS", str(settings))
    monkeypatch.setenv("LABRADOR_COMMIT", "3f2c1ab")


def test_migrate_seed_and_status_from_the_command_line(server, seed_folder, capsys):
    assert main(["migrate"]) == 0
    assert "applied 0001_tables.sql" in capsys.readouterr().out

    assert main(["seed", str(seed_folder)]) == 0
    assert "channel: 5 rows" in capsys.readouterr().out

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("labrador 3f2c1ab")
    assert "5 channels: 3 on, 3 never polled" in out

    # A second seed says why it stops, and ends with an error code.
    assert main(["seed", str(seed_folder)]) == 1
    assert "already has rows" in capsys.readouterr().err


def test_check_from_the_command_line_prints_the_reasons_and_ends_with_an_error_code(server, capsys):
    main(["migrate"])
    capsys.readouterr()

    assert main(["check", "--commit", "0000000"]) == 1

    out = capsys.readouterr().out
    assert out.startswith("labrador 3f2c1ab")
    assert "check: The program runs 3f2c1ab, and the commit that was pushed or shipped is 0000000." in out
    assert "check: No run started by the timer has finished on 0000000 yet." in out
    assert out.rstrip().endswith("check: failed")


def test_known_from_the_command_line_says_how_many_rows_it_loaded(server, seed_folder, capsys):
    main(["migrate"])
    capsys.readouterr()

    assert main(["known", str(seed_folder)]) == 0
    assert capsys.readouterr().out.strip() == "known_item: 3 rows"

    # A file with a row that does not have the header's fields says why it stops.
    with open(seed_folder / "known_items.csv", "a") as f:
        f.write("investment,9,Lab One moves,2026-11-25,https://lab.example/news/move,,one too many\n")
    assert main(["known", str(seed_folder)]) == 1
    assert "known_items.csv, line 5" in capsys.readouterr().err


def test_cases_from_the_command_line_says_how_many_rows_it_loaded(server, seed_folder, capsys):
    main(["migrate"])
    # The events name channels of the register, so the register comes first.
    main(["seed", str(seed_folder)])
    capsys.readouterr()

    assert main(["cases", str(seed_folder)]) == 0
    assert capsys.readouterr().out.splitlines() == ["case: 2 rows", "case_event: 4 rows"]

    # A file that can't be loaded ends with an error code and the line.
    with open(seed_folder / "case_events.csv", "a") as f:
        f.write("9,2026-11-14,the press,,,,An event of no case\n")
    assert main(["cases", str(seed_folder)]) == 1
    assert "case_events.csv, line 6" in capsys.readouterr().err


def test_evaluate_from_the_command_line_prints_the_numbers_in_their_order(server, seed_folder, capsys):
    # With no channel, evaluate reads no feed.
    main(["migrate"])
    main(["known", str(seed_folder)])
    capsys.readouterr()

    assert main(["evaluate"]) == 0

    out = capsys.readouterr().out
    assert [line for line in out.splitlines() if line and not line.startswith(" ")] == [
        # The canonical test first. With no channel, every known item is out of fetch's reach.
        "Pairs of a case and a channel of its events, polled over the case's whole window: 0 of 0",
        "Events of the cases on a source we follow, held with their text and a time inside their window: 0 of 0",
        "Their items with the right time: 0 of 0",
        "Known items that a source we follow lists, found: 0 of 0",
        "Found known items with the right date: 0 of 0",
        "What fetch can't reach, by name. It is no failure:",
        "Known events found: 0 of 3, 0 with the right published date",
        "Feeds over the last 48 hours: 0 entries published, 0 stored",
        "Items added by a second poll of the same window: 0",
        "Gap from published to first seen, on live items",
        "Polls that failed",
        "Items with no text, and items with no published time",
        "Runs over the last 48 hours: 0 started by the timer, 0 by a person",
        "X spend, by our own count: $0.00: $0.00 over 0 polls and $0.00 over 0 look-ups of held posts",
    ]


def test_a_setting_can_be_read_from_the_command_line(server, capsys):
    # The server scripts ask the program for a number, so it is written in one place.
    assert main(["setting", "status_port"]) == 0
    assert capsys.readouterr().out.strip() == "8080"
    assert main(["setting", "first_poll_days"]) == 0
    assert capsys.readouterr().out.strip() == "7.0"

    assert main(["setting", "no_such_setting"]) == 1
    assert "no_such_setting" in capsys.readouterr().err


def test_filter_from_the_command_line_takes_its_key_from_the_environment(server, monkeypatch, capsys):
    import psycopg
    from labrador.cli import main as labrador

    labrador(["migrate"])
    with psycopg.connect(__import__("os").environ["DATABASE_URL"], autocommit=True) as db:
        db.execute("INSERT INTO item (key, address, title, text, first_seen_at, record)"
                   " VALUES ('a', 'https://lab.example/a', 'A post', 'Some text.', now(), '{}')")
        monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
        assert labrador(["filter"]) == 0
        what = db.execute("SELECT what FROM problem WHERE kind = 'jev_key_refused'").fetchone()[0]
    assert what == "there is no TYPESAFE_API_KEY"


def test_filter_from_the_command_line_does_nothing_when_it_is_off(server, tmp_path, monkeypatch, caplog):
    off = tmp_path / "off.toml"
    off.write_text("filter_on = false\n")
    monkeypatch.setenv("LABRADOR_SETTINGS", str(off))
    main(["migrate"])
    with caplog.at_level("INFO", logger="labrador"):
        assert main(["filter"]) == 0
    assert "filter: off in the settings" in caplog.text


def test_filter_on_a_case_from_the_command_line_prints_its_lines_and_fails_when_an_event_was_not_kept(server, capsys):
    main(["migrate"])
    assert main(["filter", "--case", "9"]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "There is no case 9."


@pytest.mark.parametrize("bad", ["late_run_hours = 0.5\n", "first_pol_days = 7\n", "first_poll_days = \n"])
def test_a_setting_the_version_refuses_stops_migrate_before_any_database_change(server, blank, bad, capsys):
    # ship applies the new version's database changes with migrate. A settings file that version
    # would refuse at every run must stop it before the tables change, so the old version still runs.
    with open(os.environ["LABRADOR_SETTINGS"], "w") as f:
        f.write(bad)

    assert main(["migrate"]) == 1
    assert "migrate: the settings" in capsys.readouterr().err
    with psycopg.connect(blank) as conn:
        assert conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone()[0] == 0


def test_a_lookup_from_the_command_line_says_why_it_cant_be_made(server, capsys):
    main(["migrate"])
    capsys.readouterr()

    assert main(["fetch", "--post", "https://x.com/SomeoneElse/status/2113800000000000100"]) == 1
    assert capsys.readouterr().err.strip() == "fetch: No X channel follows SomeoneElse."
