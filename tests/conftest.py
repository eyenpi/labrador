import os
import uuid
from contextlib import contextmanager

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from labrador import db as labrador_db

SERVER = os.environ["LABRADOR_TEST_DSN"]


@contextmanager
def database(template=None):
    """A throwaway database, dropped at the end. Yields its address."""
    name = "labrador_" + uuid.uuid4().hex[:12]
    with psycopg.connect(SERVER, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{template}"' if template else ""))
    try:
        yield make_conninfo(SERVER, dbname=name)
    finally:
        with psycopg.connect(SERVER, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture(scope="session")
def template():
    """One database with the migrations applied. Each test gets a copy."""
    with database() as dsn:
        labrador_db.migrate(dsn)
        yield psycopg.conninfo.conninfo_to_dict(dsn)["dbname"]


@pytest.fixture
def dsn(template):
    with database(template) as dsn:
        yield dsn


@pytest.fixture
def blank():
    """A database with nothing in it, not even the tables."""
    with database() as dsn:
        yield dsn


@pytest.fixture
def db(dsn):
    """A connection for the test to read the rows back."""
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        yield conn


# Made-up rows in the shape of the real seed files.
SEED_FILES = {
    "orgs.csv": """name,kind,source,note
Lab One,lab,made up,
Check Co,evaluator,made up,"A note, with a comma"
""",
    "people.csv": """name,why,source,note
Ada Example,leads,made up,
Bo Sample,moved,made up,
""",
    "affiliations.csv": """person,org,from,until,source,note
Ada Example,Lab One,,,from memory,
Bo Sample,Lab One,2026-03,2026-11-03,the events list,
Bo Sample,Check Co,2026-11-05,,the events list,
""",
    "channels.csv": """owner_kind,owner,connector,address,via,only,paused,checked,note
org,Lab One,web,https://lab.example/feed.xml,feed,,no,"2026-11-28, answered 200",
org,Lab One,web,https://lab.example/sitemap.xml,sitemap,/news/ /research/,no,,
org,Lab One,github,org/lab-one,,,yes,,
org,Lab One,x,LabOne,,,no,,
person,Ada Example,openalex,A123,,,no,,
""",
    "known_items.csv": """list,event,title,date,primary_address,other_addresses
investment,1,Lab One opens an office,2026-11-20,https://lab.example/news/office,
investment,2,"Lab One raises money, again",2026-11-02,https://news.example/lab-one-raises,https://lab.example/news/funding https://x.example/LabOne/status/1
engineering,E1,Lab One ships a coding tool,,,
""",
}


@pytest.fixture
def seed_folder(tmp_path):
    for name, text in SEED_FILES.items():
        (tmp_path / name).write_text(text)
    return tmp_path
