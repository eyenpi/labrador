"""The fund's positions, read from holdings.csv. Step 3 shows a run the positions of each fund's
newest document that was public at the run's time."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from labrador.cli import main
from labrador.register.seed import SeedError, holdings

HEADER = "fund,document,kind,data_as_of,public_from,public_from_source,rank,name,isin,ticker,exchange,security_type,weight_pct,source\n"
# Made up, in the shape of the real file: a report lists every position and has no rank, a factsheet its
# top ten with a rank. A name OpenFIGI did not map has no ticker, exchange or ISIN.
ROWS = (
    'Fund One,Halbjahresbericht,full,2026-06-30,2026-08-04T15:07:24Z,"Last-Modified, read by hand",,Chip Maker Inc,US0000000001,CHIP,US,Common Stock,4.14,https://funds.example/report.pdf\n'
    'Fund One,Halbjahresbericht,full,2026-06-30,2026-08-04T15:07:24Z,"Last-Modified, read by hand",,Private Rocket Co,,,,,1.2,https://funds.example/report.pdf\n'
    'Fund One,"Factsheet, top ten",top ten,2026-10-30,2026-11-06T15:12:20Z,"Last-Modified, read by hand",1,Chip Maker Inc,US0000000001,CHIP,US,ADR,9.8,https://funds.example/factsheet.pdf\n'
)


def write(folder, rows):
    (folder / "holdings.csv").write_text(HEADER + rows)
    return folder


def test_each_position_is_loaded_with_the_time_its_document_became_public(db, dsn, tmp_path):
    counts = holdings(dsn, write(tmp_path, ROWS))

    assert counts == {("Fund One", "Halbjahresbericht", date(2026, 6, 30)): 2,
                      ("Fund One", "Factsheet, top ten", date(2026, 10, 30)): 1}
    rows = db.execute(
        "SELECT fund, document, kind, data_as_of, public_at, rank, name, isin, ticker, exchange, security_type,"
        " weight_pct, address FROM holding ORDER BY id"
    ).fetchall()
    assert [tuple(r.values()) for r in rows] == [
        ("Fund One", "Halbjahresbericht", "full", date(2026, 6, 30), datetime(2026, 8, 4, 15, 7, 24, tzinfo=timezone.utc),
         None, "Chip Maker Inc", "US0000000001", "CHIP", "US", "Common Stock", Decimal("4.14"), "https://funds.example/report.pdf"),
        ("Fund One", "Halbjahresbericht", "full", date(2026, 6, 30), datetime(2026, 8, 4, 15, 7, 24, tzinfo=timezone.utc),
         None, "Private Rocket Co", None, None, None, None, Decimal("1.2"), "https://funds.example/report.pdf"),
        ("Fund One", "Factsheet, top ten", "top ten", date(2026, 10, 30), datetime(2026, 11, 6, 15, 12, 20, tzinfo=timezone.utc),
         1, "Chip Maker Inc", "US0000000001", "CHIP", "US", "ADR", Decimal("9.8"), "https://funds.example/factsheet.pdf"),
    ]


def test_loading_again_replaces_what_the_table_held(db, dsn, tmp_path):
    holdings(dsn, write(tmp_path, ROWS))
    holdings(dsn, write(tmp_path, ROWS.splitlines(keepends=True)[2]))

    assert db.execute("SELECT count(*) AS n FROM holding").fetchone()["n"] == 1


@pytest.mark.parametrize(
    "row, said",
    [
        ("Fund One,Report,full,2026-06-30,last summer,read,,Chip Maker Inc,,CHIP,US,,4.1,https://funds.example/r.pdf\n", "line 2"),
        ("Fund One,Report,whole,2026-06-30,2026-08-04T15:07:24Z,read,,Chip Maker Inc,,CHIP,US,,4.1,https://funds.example/r.pdf\n", "line 2"),
        # A time with no zone could be any of them.
        ("Fund One,Report,full,2026-06-30,2026-08-04T15:07:24,read,,Chip Maker Inc,,CHIP,US,,4.1,https://funds.example/r.pdf\n", "line 2"),
    ],
)
def test_a_row_that_does_not_fit_is_refused_with_its_line_and_the_table_is_left_as_it_was(db, dsn, tmp_path, row, said):
    holdings(dsn, write(tmp_path, ROWS))

    with pytest.raises(SeedError, match=said):
        holdings(dsn, write(tmp_path, row))

    assert db.execute("SELECT count(*) AS n FROM holding").fetchone()["n"] == 3


def test_the_command_prints_the_count_of_each_document(dsn, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", dsn)

    assert main(["holdings", str(write(tmp_path, ROWS))]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "Fund One, Halbjahresbericht of 2026-06-30: 2 positions",
        "Fund One, Factsheet, top ten of 2026-10-30: 1 positions",
    ]
