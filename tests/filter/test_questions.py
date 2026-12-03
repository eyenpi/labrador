import hashlib

import pytest

from labrador.filter.questions import FILE, load

# The eleven questions of the page "Step 2: filter", in its order and its words.
PAGE = {
    "states_fact": "Does it state at least one specific fact: something that happened, was decided or was measured?",
    "about_ai": "Is it about AI research, models, products, companies, or the people who work on them?",
    "joke_or_banter": "Is it a joke, a meme, banter or a personal remark?",
    "promotion": "Is its main purpose to invite the reader to an event, a job, a sign-up or a product page?",
    "pointer_only": "Does it mainly point to a link or another post without saying what is in it?",
    "done": "Does it report something that has already happened or been decided, as opposed to a plan, a hope or a teaser?",
    "first_hand": "Is the author speaking about their own organisation or their own work?",
    "measured": "Does it give a number for something measured or paid: a result, a size, a price, an amount?",
    "names_others": "Does it name an organisation, a product or a person other than the author's own?",
    "changes_terms": "Does it say that what users can do, what they pay, or until when, has changed or will change?",
    "unplanned": "Does it report something that did not go to plan: a delay, a cancellation, a failure, a departure, a reversal?",
}


def test_the_file_asks_the_eleven_questions_of_the_page():
    questions = load()
    assert {name: q.instructions["question"] for name, q in questions.asked.items()} == PAGE
    assert list(questions.asked) == list(PAGE)


def test_each_question_says_what_a_yes_and_a_no_are_with_examples():
    for q in load().asked.values():
        for side in (q.criteria["true"], q.criteria["false"]):
            assert side["what"] and side["examples"]


def test_the_file_has_a_whole_version_number():
    assert isinstance(load().version, int) and load().version >= 1


GOOD = FILE.read_text()


@pytest.mark.parametrize(
    "change",
    [
        lambda text: text.replace('name = "unplanned"', 'name = "surprising"'),
        lambda text: text + '\n[[question]]\nname = "twelfth"\nquestion = "?"\nyes = "y"\nyes_examples = ["a"]\nno = "n"\nno_examples = ["b"]\n',
        lambda text: text.replace("version = ", "versions = "),
    ],
    ids=["a question renamed", "a twelfth question", "no version"],
)
def test_a_file_that_is_not_the_eleven_questions_is_refused(tmp_path, change):
    f = tmp_path / "questions.toml"
    f.write_text(change(GOOD))
    with pytest.raises(ValueError):
        load(f)


# The file's text, by version. A change to the file without a new version would use old answers
# under new words. Raise the version in the file, then add its line here.
SEEN = {2: "a8a84a6c0a7eaab24de0a399308472684e17314103e4ec993c8183e1ac719228"}


def test_a_change_to_the_questions_comes_with_a_new_version():
    assert SEEN.get(load().version) == hashlib.sha256(FILE.read_bytes()).hexdigest()
