"""The glossary: the dbt words this tool's own output uses, defined once.

Measured, both persona rounds. "compile / run / test / build never related to
each other" was 5/5 in round 2 and the top change request; `materialized`
undefined 4/5 then 3/3; `staging` read as a deploy environment; `{{ }}`
unexplained 5/5 in round 1; 3/5 could not tell whether a failing check holds a
write back or reports it afterwards.

Several tests here are written against the *checking* logic as well as the
data, because a loop over a list is only a test while the list has entries in
it: `test_the_jargon_check_catches_a_definition_that_leans_on_a_banned_word`
and its sibling below exist so that the jargon sweep is known to be able to
fail, rather than assumed to.
"""

import re

import pytest
from tests.unit.passes.test_plain_register import JARGON

from dbtw.core.teach import (
    ADD_TERMS,
    COMMANDS,
    GIT_TERMS,
    GLOSSARY,
    GUIDE_TERMS,
    RUN_TERMS,
    Term,
    terms_in,
)


def _by_name() -> dict[str, Term]:
    return {term.name: term for term in GLOSSARY}


def _names(text: str) -> list[str]:
    return [term.name for term in terms_in(text)]


def _mentions(text: str, word: str) -> bool:
    """`word` as a whole word, so a definition that only contains "rebuild"
    does not read as one that relates itself to `build`."""
    return re.search(rf"\b{re.escape(word)}\b", text) is not None


# --- the four commands, told apart from each other


def test_the_four_commands_are_defined_and_related_to_each_other():
    """5/5 personas asked for this and it is the top unmet request: each of
    the four is defined, and each says how it relates to the others, because
    knowing what `run` does without knowing how it differs from `build` was
    the actual failure.

    Each assertion names a word that does not occur in the checked term's own
    name, so none of them can pass on the term's self-reference alone.
    """
    by_name = _by_name()
    for command in ("dbt compile", "dbt run", "dbt test", "dbt build"):
        assert command in by_name, command

    assert _mentions(by_name["dbt compile"].plain, "run")
    assert _mentions(by_name["dbt run"].plain, "compile")
    assert _mentions(by_name["dbt run"].plain, "build")
    assert _mentions(by_name["dbt test"].plain, "build")
    assert _mentions(by_name["dbt build"].plain, "run")
    assert _mentions(by_name["dbt build"].plain, "test")


# The ordering claim, pinned by what the definition must *say* rather than by
# what it may not. A blacklist cannot carry this fact: a blind review rewrote
# `dbt test` to "it reads tables that have not been written yet: it tells you
# a table would hold bad data after the check runs" -- the exact reversal 3/5
# personas got wrong -- and every test passed, because the word "after" was
# still in the string and no banned word had been used.
#
# `have|has|... already ... written` and not a bare search for "already": the
# verb has to sit directly against it, so "have *not* already been written"
# does not match either.
#
# And the subject is anchored to the tables, because the phrase alone is not
# the claim. A blind review moved it onto the .yml files -- "the checks
# declared in the .yml files beside your models, which have already been
# written ... the checks are evaluated first and only the models that pass are
# written, so bad data never lands" -- which reverses the ordering outright
# while satisfying an unanchored pattern, using no banned word, and keeping
# "after" in the string. What has to be already written is the TABLE the check
# reads.
_ALREADY_WRITTEN = re.compile(
    r"\btables?\s+that\s+(?:have|has|had|are|were)\s+already\s+(?:been\s+)?written\b",
    re.IGNORECASE,
)
_CANNOT_UNDO = re.compile(
    r"\b(?:cannot|can ?not|can't|could not|does not|do not|will not|never)\s+"
    r"(?:\w+\s+){0,2}undo\b",
    re.IGNORECASE,
)


def test_a_test_is_described_as_reporting_not_blocking():
    """3/5 could not tell whether a failing check stops the write. It does
    not: it evaluates when separately invoked, after the write.

    This is the one sentence on the branch carrying that fact, so it is
    pinned by what it states, not only by what it avoids. What the positive
    assertions buy: the mechanism cannot be removed or reversed in place
    while incidental words survive. What they do not buy, and no regex over
    prose can: a definition that states the mechanism correctly and then
    contradicts it in a further sentence. `_HOLDS_BACK` below is the cheap
    half of that, and the `before` check is one phrasing of it, not the
    class.
    """
    (test_term,) = [term for term in GLOSSARY if term.name == "dbt test"]
    plain = test_term.plain
    assert _ALREADY_WRITTEN.search(plain), plain
    assert _CANNOT_UNDO.search(plain), plain
    assert _mentions(plain, "after")
    # Nothing in a true description of this command needs to put the check
    # ahead of the write, so the word is refused here rather than reasoned
    # about. One phrasing closed, not the class -- see the docstring.
    assert "before" not in plain.lower(), plain


def test_the_ordering_check_rejects_the_reversal_it_exists_to_catch():
    """The reversal a blind review found surviving, verbatim, beside the
    affirmative form it replaced. A check matching both would be no check,
    and this is where that is proven rather than assumed."""
    reversed_claim = (
        "it reads tables that have not been written yet: it tells you a table "
        "would hold bad data after the check runs, and it cannot undo the write."
    )
    truthful = (
        "it reads tables that have already been written: it tells you a table "
        "contains bad data after that data is in it, and it cannot undo the write."
    )
    assert _ALREADY_WRITTEN.search(truthful)
    assert not _ALREADY_WRITTEN.search(reversed_claim)
    # The negation cannot be smuggled in beside the word the check looks for.
    assert not _ALREADY_WRITTEN.search("tables that have not already been written")
    # Nor can the phrase be relocated onto something else that is already
    # written. A second blind review reversed the ordering outright while
    # satisfying the unanchored form of this check: it hung "already been
    # written" on the .yml files, used no banned word, and left "after" in the
    # string. What has to be already written is the table the check reads.
    assert not _ALREADY_WRITTEN.search(
        "the checks declared in the .yml files beside your models, which have "
        "already been written, and reports which ones failed. The checks are "
        "evaluated first and only the models that pass are written, so bad data "
        "never lands."
    )
    assert _CANNOT_UNDO.search(truthful)
    assert not _CANNOT_UNDO.search("and a failing check can undo the write")


# Stems, not the four plural forms the brief listed: "it does not stop the
# write" would pass a check for "stops" while saying the thing the check
# exists to forbid. Swept over the whole glossary rather than `dbt test`
# alone, because the constraint is that no wording *anywhere* may imply a
# check holds a write back.
#
# `hold` and `keep` are here because a blind review got both past the first
# list -- "a failure holds the write back", "it keeps the bad rows out" --
# and `hold` is the stem this sweep's own test is named after. They are
# deliberately over-broad: they also refuse "a table holds bad data" and
# "dbt keeps no data of its own", which are true sentences. That is the
# trade taken on purpose. An over-broad stem costs a rewording, caught at
# the moment the definition is written; a missing one costs a wrong fact
# shipped to the reader who cannot check it. Five definitions were reworded
# to take it.
_HOLDS_BACK = re.compile(
    r"\b(stop|prevent|block|reject|refuse|halt|abort|hold|keep|forbid|deny|veto|guard)\w*",
    re.IGNORECASE,
)


def test_no_definition_says_a_check_holds_a_write_back():
    # A loop rather than a parametrize: an empty glossary would make a
    # parametrized sweep *skip*, which is one line in a summary of hundreds.
    assert GUIDE_TERMS, "an empty glossary passes this loop without checking anything"
    for term in GUIDE_TERMS:
        found = _HOLDS_BACK.findall(term.plain)
        assert not found, f"{term.name} says {found}"


def test_the_holds_back_check_is_able_to_fail():
    """The sweep above is a regex over prose: if it matched nothing it would
    pass for every glossary, including one that said the wrong thing."""
    assert _HOLDS_BACK.findall("a failing check prevents the write")
    assert _HOLDS_BACK.findall("it will stop the model being written")
    # The two paraphrases a blind review found surviving the first stem list.
    assert _HOLDS_BACK.findall("a failure holds the write back until you fix it")
    assert _HOLDS_BACK.findall("it keeps the bad rows out")
    # The brief's four exact words, proven subsumed here rather than
    # re-asserted against the glossary, where the sweep already covers them
    # and a second loop could never fail on its own.
    for forbidden in ("stops", "prevents", "blocks", "rejects"):
        assert _HOLDS_BACK.findall(f"a failing check {forbidden} the write"), forbidden
    assert not _HOLDS_BACK.findall("it reports what it found afterwards")


# --- the words the walkthroughs recorded as unreadable


@pytest.mark.parametrize("name", ["materialized", "staging", "{{ }}", "incremental"])
def test_the_words_the_personas_could_not_read_are_defined(name: str):
    assert name in {term.name for term in GLOSSARY}


# The denial has to attach an indefinite article to the thing being denied:
# "not *a* deployment environment" is a denial of the category, while "not
# *the* production environment" is a denial of one environment and leaves
# staging as another -- which is the misreading. A blind review got the looser
# form ("The staging environment, not the production environment.") past the
# first version of this.
#
# The residual limit, which no regex closes: "not a production environment,
# but the staging one" would still pass. What is pinned is that the sentence
# denies the category, not that nothing elsewhere in the definition re-asserts
# it.
_DENIES_THE_CATEGORY = re.compile(r"\b(?:not|never)\s+an?\s+[^.]{0,30}\benvironment\b")


def test_staging_is_not_defined_as_an_environment():
    """A backend engineer read it as staging-vs-production and finished the
    walk still wrong about it. Asserting the word `environment` appears is
    not enough on its own -- "the staging environment" contains it too -- so
    the denial has to be the thing that is pinned."""
    (staging,) = [term for term in GLOSSARY if term.name == "staging"]
    assert _mentions(staging.plain, "layer")
    assert _DENIES_THE_CATEGORY.search(staging.plain), staging.plain


def test_the_environment_denial_check_is_able_to_fail():
    assert _DENIES_THE_CATEGORY.search("A layer of models, not a deployment environment.")
    # Verbatim, the looser form a blind review got past the first version.
    assert not _DENIES_THE_CATEGORY.search(
        "The staging environment, not the production environment."
    )
    assert not _DENIES_THE_CATEGORY.search("The environment models are deployed into.")


def test_every_jargon_word_is_defined_by_exactly_one_term():
    """The two lists are one decision seen from both sides: JARGON is the
    words the plain register may not use, and the glossary is where those
    same words get said properly. A word banned from one register and
    defined in neither is a word the reader has no way to look up.

    `terms_in` rather than a name comparison, because that is how a surface
    will actually find the definition for a word it printed -- and it also
    catches two terms claiming one spelling, which would render the same
    word twice.
    """
    # Content, not just emptiness: a loop over an emptied JARGON would pass
    # having checked nothing, and `assert JARGON` is a statement pyright can
    # already see is always true. This fails either way, and it also fails if
    # the evidence list is quietly narrowed.
    assert "materialized" in JARGON, "the evidence list no longer holds the words this covers"
    for word in JARGON:
        found = terms_in(word)
        assert len(found) == 1, f"{word!r} resolves to {[t.name for t in found]}"


def test_every_term_carries_a_definition_that_is_not_just_its_own_name():
    assert GUIDE_TERMS
    for term in GUIDE_TERMS:
        assert term.plain.strip(), f"{term.name} has no definition"
        assert term.plain.strip() != term.name, f"{term.name} defines itself as itself"


# A definition is rendered on its own, in a list whose membership is different
# on every surface: the report defines eight of these and names none of the
# four commands, and a screen may define one. So no definition may point at a
# neighbouring entry or at a place on the page -- the entry it points at is
# very often not there. Caught in review on the real report, where Jinja read
# "the templating language *those* double curly brackets belong to" beside a
# glossary that did not list the brackets, because that report contains none.
_POINTS_AT_A_NEIGHBOUR = re.compile(
    r"\b(above|below|those|the previous|the next|listed here|shown here)\b", re.IGNORECASE
)


def test_no_definition_points_at_another_entry_or_at_the_page():
    assert GUIDE_TERMS, "an empty glossary passes this loop without checking anything"
    for term in GUIDE_TERMS:
        found = _POINTS_AT_A_NEIGHBOUR.findall(term.plain)
        assert not found, f"{term.name} points at {found}, which its surface may not be showing"


def test_the_pointing_check_is_able_to_fail():
    assert _POINTS_AT_A_NEIGHBOUR.findall("the language those double brackets belong to")
    assert _POINTS_AT_A_NEIGHBOUR.findall("as defined above")
    assert not _POINTS_AT_A_NEIGHBOUR.findall("the double curly brackets in a model file")


def test_no_two_terms_share_a_name():
    names = [term.name for term in GUIDE_TERMS]
    assert len(set(names)) == len(names), names


# --- the jargon sweep, and proof that the sweep can fail


def _jargon_in(term: Term) -> list[str]:
    """The banned words `term`'s definition leans on.

    Lowercased on both sides, matching `test_plain_register._jargon_in`: a
    definition opening with "Materialized ..." leans on the word just as much
    as one that spells it in lower case, and the self-reference a term is
    allowed is the same self-reference either way.
    """
    plain = term.plain.lower()
    return [word for word in JARGON if word != term.name.lower() and word in plain]


def test_every_definition_avoids_the_jargon_list():
    """The plain register is measured against the same word list the
    Decision plain register is. A definition that needs a second definition
    has not defined anything."""
    assert GUIDE_TERMS, "an empty glossary passes this loop without checking anything"
    for term in GUIDE_TERMS:
        found = _jargon_in(term)
        assert not found, f"{term.name} leans on {found}"


def test_the_jargon_check_catches_a_definition_that_leans_on_a_banned_word():
    """The sweep above only ever runs over definitions written to pass it, so
    it has never been seen to fail. This is the case where it must."""
    planted = Term(name="a word", plain="the rows are stored in the warehouse as a table")
    assert _jargon_in(planted) == ["warehouse"]


def test_the_jargon_check_exempts_a_term_naming_itself_and_nothing_else():
    """Defining "warehouse" necessarily says "warehouse". Defining it does
    not license saying "staging"."""
    assert _jargon_in(Term(name="warehouse", plain="the warehouse the SQL runs in")) == []
    assert _jargon_in(Term(name="warehouse", plain="the staging warehouse")) == ["staging"]


# --- terms_in


def test_terms_in_finds_only_the_terms_a_string_uses():
    """Exact, not a membership check: a `terms_in` that returned the whole
    glossary would satisfy "materialized is in there" and is precisely the
    round-1 behaviour the walkthroughs found does not work."""
    # One assertion, not two: the membership check this replaced -- `"dbt
    # build" not in _names(...)` -- is a logical consequence of the exact list
    # above it, and no implementation can fail one while passing the other.
    assert _names("this model is materialized as a table") == ["model", "materialized"]


def test_terms_in_finds_a_term_by_the_spelling_it_actually_appears_as():
    """`{{ }}` is never written that way in a model file, and `ref()` is
    written `ref(`. A term whose name is not its spelling is found by the
    spelling or it is never found at all."""
    assert _names("the body reads {{ source('raw', 'orders') }}") == ["{{ }}", "source()"]


def test_terms_in_is_case_insensitive():
    """The report writes "Incremental models" at the start of a sentence and
    "dbt Jinja" mid-sentence. Same word, same definition."""
    assert _names("Incremental models remain deferred") == ["incremental", "model"]
    assert _names("so the body runs as dbt Jinja") == ["Jinja"]


def test_terms_in_returns_each_term_once():
    assert _names("staging models live in the staging folder") == ["staging", "model"]


def test_terms_in_orders_terms_by_where_they_first_appear():
    """A surface defines a word where the reader meets it, so the order is
    the text's, not the glossary's and not the alphabet's. Both directions of
    one pair are asserted: glossary order would put compile first in both,
    and alphabetical order would put build first in both."""
    assert _names("run dbt build after dbt compile") == ["dbt build", "dbt compile"]
    assert _names("dbt compile first, then dbt build") == ["dbt compile", "dbt build"]


# The brief's `test_terms_in_is_stable_in_order` -- `_names(text) ==
# _names(text)` -- is not written here. Every pure function passes it, so no
# mutation of `terms_in` can make it fail; the content it was reaching for is
# what the test above pins, against the two orderings it could have been.


def test_terms_in_finds_nothing_in_text_that_uses_none_of_the_words():
    assert terms_in("") == ()
    assert terms_in("the rows already in the table stay where they are") == ()


def test_no_term_is_named_a_word_that_occurs_inside_other_words():
    """`terms_in` matches on plain substrings and has no word boundaries, on
    purpose -- `materialized` has to be found inside `materialized='table'`,
    and `ref(` inside a rewritten body. So this is a property of the
    *glossary*, not of the matcher: it is safe only because every term is
    named with a prefix (`dbt run`) or punctuation (`ref(`, `{{`) that does
    not recur inside ordinary words. A term named `run` or `test` or `build`
    would be found in every string below.

    The limit, stated so nobody reads more into this than it says: substring
    matching does return `incremental` for "incrementally", `Jinja` for
    "Jinja2" and `staging` for "restaging". Those are the same word or a
    near-enough one, so they are wanted; a bare `run` inside "rerun" is a
    different word, and that is what the naming rule refuses. `model` is the
    one term named with a bare word, and it is found inside "models", which
    is the same word.
    """
    assert _names("rerun the staging models") == ["staging", "model"]
    assert _names("a nightly job that is still running") == []
    assert _names("the team builds and tests every night") == []


def test_no_term_s_spelling_is_hidden_inside_another_s():
    """What makes matching each term independently correct. Two terms whose
    spellings nest -- a `test` beside `dbt test` -- would both match one
    occurrence, and the reader would be handed two definitions for one word
    with nothing saying which is meant. `terms_in` does not resolve that, so
    the glossary may not create it.
    """
    spellings = [(term, spelling.lower()) for term in GUIDE_TERMS for spelling in term.spellings]
    for term_a, a in spellings:
        for term_b, b in spellings:
            if term_a.name == term_b.name:
                continue
            assert a not in b, f"{term_a.name}'s {a!r} hides inside {term_b.name}'s {b!r}"


def test_the_commands_are_all_glossary_terms():
    """Both surfaces name these four and neither defines them: the glossary
    does, wherever it is rendered, by matching the word on the page. A command
    spelled even slightly differently here would be named by the walk's last
    screen and the report's closing section and defined by neither.
    """
    names = {term.name for term in GLOSSARY}

    assert set(COMMANDS) <= names, f"named but never defined: {sorted(set(COMMANDS) - names)}"


def test_the_commands_are_the_four_dbt_commands():
    """Pinned rather than read back from the constant: every other assertion
    about this list takes its expectation from the list itself, which holds
    for any subset and any order.
    """
    assert COMMANDS == ("dbt compile", "dbt run", "dbt test", "dbt build")


def test_model_is_defined_as_a_saved_select_and_not_a_machine_learning_model():
    """The plain register says "model" on almost every screen. A persona who
    has never used dbt read it as a machine-learning model, and the glossary
    had no entry to correct that."""
    by_name = _by_name()
    assert "model" in by_name
    plain = by_name["model"].plain
    assert "SELECT" in plain
    assert _mentions(plain, "file")
    assert _mentions(plain, "table") and _mentions(plain, "view")
    assert re.search(r"\bnot an?\s+[^.]{0,30}machine learning\b", plain), plain


def test_terms_in_finds_model_where_the_plain_register_says_it():
    assert _names("A model here does the work") == ["model"]


# --- the git words of the guide


def test_the_git_words_are_defined_for_the_guide() -> None:
    """Spec 8.2. "main" is not a term: the default branch name differs per team,
    so a page shows the real name as project data."""
    assert [term.name for term in GIT_TERMS] == ["branch", "commit", "push", "pull request"]
    assert GUIDE_TERMS == (*GLOSSARY, *GIT_TERMS, *RUN_TERMS, *ADD_TERMS)
    assert "main" not in {term.name for term in GUIDE_TERMS}


def test_the_git_words_are_not_dbt_words() -> None:
    """The report defines dbt words only. A column named
    branch_id in a converted script must not draw a git definition there."""
    assert {term.name for term in GIT_TERMS}.isdisjoint(term.name for term in GLOSSARY)
    assert _names("select branch_id, pushed_at from raw.commits") == []


def test_terms_in_finds_the_git_words_in_the_guide_glossary() -> None:
    found = terms_in("Push your branch, then open a pull request.", GUIDE_TERMS)
    assert [term.name for term in found] == ["push", "branch", "pull request"]
    assert [t.name for t in terms_in("You committed the files.", GUIDE_TERMS)] == ["commit"]


def test_each_git_definition_names_the_team_or_the_branch() -> None:
    """A definition must relate the word to the person's own work, not only to git."""
    for term in GIT_TERMS:
        plain = term.plain.lower()
        assert "team" in plain or "branch" in plain, term.name


# --- the run words of the guide


def test_the_run_words_are_guide_only() -> None:
    """The report does not define "development area"."""
    assert [term.name for term in RUN_TERMS] == ["development area"]
    assert {term.name for term in RUN_TERMS}.isdisjoint(term.name for term in GLOSSARY)
    assert _names("dbt can connect to your development area.") == []


def test_development_area_says_the_dashboards_do_not_read_it() -> None:
    (area,) = RUN_TERMS
    plain = area.plain.lower()
    assert "schema" in plain
    assert "dashboards" in plain and "do not read" in plain
    found = terms_in("Build it in your development area.", GUIDE_TERMS)
    assert [term.name for term in found] == ["development area"]


# --- the add-job words of the guide


def test_the_add_words_are_guide_only() -> None:
    """A converted script with a column named seed or grain must not draw a
    definition in the report."""
    assert {term.name for term in ADD_TERMS}.isdisjoint(term.name for term in GLOSSARY)
    assert _names("select grain, seed_id, reuse_flag from raw.crops") == []


def test_terms_in_finds_the_add_words_in_the_guide_glossary() -> None:
    found = terms_in("A data test on the primary key of a seed.", GUIDE_TERMS)
    assert [term.name for term in found] == ["data test", "primary key", "seed"]
    # The bare words are not the terms: "key" is inside unique_key.
    found = terms_in("The unique_key of the model.", GUIDE_TERMS)
    assert [term.name for term in found] == ["unique_key", "model"]


def test_data_test_names_both_kinds_of_test_file_in_two_sentences():
    """Persona round (5/5): the add job writes a key test as a .sql file, so a
    definition that says "written in a .yml file" is false for that file."""
    (term,) = (t for t in GUIDE_TERMS if t.name == "data test")
    assert ".yml file" in term.plain
    assert ".sql file" in term.plain
    assert len(re.findall(r"[.!?](?:\s|$)", term.plain)) <= 2, term.plain


# --- persona round 2: the meanings that people bring to a word (R12)
#
# Two of five personas had a strong earlier meaning for a word: a warehouse
# engineer and a backend engineer. A definition that only says what the word
# is lets that earlier meaning stand. Each check below pins the sentence that
# denies the earlier meaning, not only a word in it.


def _sentence_with(plain: str, pattern: str) -> str | None:
    """The first sentence of `plain` that matches `pattern`."""
    for sentence in re.split(r"(?<=[.!?])\s+", plain):
        if re.search(pattern, sentence, re.IGNORECASE):
            return sentence
    return None


def _guide_term(name: str) -> Term:
    (term,) = (t for t in GUIDE_TERMS if t.name == name)
    return term


def test_staging_denies_the_landing_meaning_of_a_warehouse_engineer() -> None:
    """To a warehouse engineer, staging is where loaded raw data lands. Here it
    is models that read the raw data, which another tool loaded."""
    plain = _guide_term("staging").plain
    denial = _sentence_with(plain, r"\braw data\b")
    assert denial is not None, plain
    assert re.search(r"\bnot\b", denial), denial
    assert re.search(r"\bread\b", plain), plain


def test_primary_key_says_the_database_does_not_enforce_it() -> None:
    """A database person reads a primary key as a constraint that the database
    enforces. In dbt a test checks the rows after the build."""
    plain = _guide_term("primary key").plain
    denial = _sentence_with(plain, r"\benforce\b")
    assert denial is not None, plain
    assert re.search(r"\b(?:not|no)\b", denial), denial
    assert re.search(r"\btest\b[^.]*\bafter\b[^.]*\bbuild\b", denial), denial


def test_dbt_build_says_it_writes_unlike_a_build_in_other_tools() -> None:
    """In other tools a build writes no data. dbt build writes tables and views
    in the database. Persona round 3: 4 of 5 did not know what a "compiler" or
    a "database project" is, so the contrast names neither."""
    plain = _guide_term("dbt build").plain
    contrast = _sentence_with(plain, r"\bother tools\b")
    assert contrast is not None, plain
    assert re.search(r"\bno data\b", contrast), contrast
    assert re.search(r"(?i)\bwrites each table and view in the database\b", plain), plain
    assert not re.search(r"\bcompiler\b", plain), plain


def test_branch_is_a_line_of_changes_from_the_main_branch_not_a_copy() -> None:
    """A backend engineer: a branch is not a copy of the project. It is a line
    of saved changes that starts from the main branch of the team."""
    plain = _guide_term("branch").plain
    assert "copy" not in plain.lower(), plain
    assert re.search(r"\bstarts from the main branch of your team\b", plain), plain
    pull_request = _guide_term("pull request").plain
    assert "copy" not in pull_request.lower(), pull_request
    assert "main branch of your team" in pull_request, pull_request


def test_ref_names_a_table_or_a_view() -> None:
    """A model makes a table or a view (persona round 2, R13)."""
    first = re.split(r"(?<=[.!?])\s+", _guide_term("ref()").plain)[0]
    assert "table or view" in first, first


def test_one_word_for_one_meaning_in_the_terms() -> None:
    """The copy check of `test_copy` holds "area" and "job" to one meaning. The
    hover texts are on the same pages, so the same check covers them."""
    for term in GUIDE_TERMS:
        bare = re.sub(r"development area", "", term.plain, flags=re.IGNORECASE)
        assert not re.search(r"\bareas?\b", bare, re.IGNORECASE), term.name
        assert not re.search(r"\bjobs?\b", term.plain, re.IGNORECASE), term.name


# --- persona round 3: one name for a data test, and no word left undefined
#
# T11 (2 of 5): "dbt test", "the unique and not_null tests of dbt" and "data
# test" read as three things. A data test is the check; the build command and
# the test command run it. "run" as a dbt word: 4 of 5 did not know it.


def test_the_definitions_name_the_check_a_data_test_and_nothing_else() -> None:
    for term in GUIDE_TERMS:
        assert not re.search(r"\btests? of dbt\b", term.plain), term.name
        assert "evaluates the checks" not in term.plain.lower(), term.name
    assert "data test" in _guide_term("dbt test").plain


def test_data_test_says_that_the_build_and_the_test_command_run_it() -> None:
    """Page 21 said a test runs after each build. Page 10 said you start it.
    Both are true, and the definition of the thing says so once."""
    plain = _guide_term("data test").plain
    build = _sentence_with(plain, r"\bbuild command\b")
    assert build is not None, plain
    assert re.search(r"\bafter\b[^.]*\bwrites\b", build), build
    test = _sentence_with(plain, r"\btest command\b")
    assert test is not None, plain
    assert re.search(r"\btest command runs only the data tests\b", test), test


def test_dbt_build_says_what_the_run_command_does_where_it_names_it() -> None:
    """The sentence that names the run command says that it is the write, and
    the sentence that names the test command says that it is the data tests."""
    plain = _guide_term("dbt build").plain
    assert "work of run" not in plain, plain
    run = _sentence_with(plain, r"\brun command\b")
    assert run is not None, plain
    assert re.search(r"(?i)\bwrites\b[^.]*\blike the run command\b", run), run
    test = _sentence_with(plain, r"\btest command\b")
    assert test is not None, plain
    assert re.search(r"\bdata tests like the test command\b", test), test
    assert "data test" in plain, plain


def test_dbt_build_is_two_short_sentences_with_no_though_clause() -> None:
    """Persona round 4, U9 (3 of 5): "though a build in other tools writes no
    data" read badly. Two sentences: what the command does, then the contrast."""
    plain = _guide_term("dbt build").plain
    sentences = re.split(r"(?<=[.!?])\s+", plain)
    assert len(sentences) == 2, sentences
    assert all(len(s.split()) <= 25 for s in sentences), sentences
    assert "though" not in plain, plain
    assert re.search(r"\bafter each write\b", sentences[0]), sentences[0]
    assert re.search(r"\bother tools\b", sentences[1]), sentences[1]


def test_materialized_says_that_a_view_stores_no_rows() -> None:
    """Persona round 4, U13: to an Oracle engineer, a MATERIALIZED VIEW stores
    rows, so "materialized as view" read as the opposite of what it is."""
    plain = _guide_term("materialized").plain
    view = _sentence_with(plain, r"`view`")
    assert view is not None, plain
    assert re.search(r"\bstores no rows\b", view), view
    runs = _sentence_with(plain, r"\beach time\b")
    assert runs is not None, plain
    pattern = r"\bdatabase runs\b[^.]*\bSELECT\b[^.]*\beach time a query reads\b"
    assert re.search(pattern, runs), runs


def test_model_names_no_setting_that_it_does_not_explain() -> None:
    """4 of 5: "One setting tells dbt to create nothing for a model" was not
    understood. The setting has no name on the page."""
    plain = _by_name()["model"].plain
    assert "create nothing" not in plain, plain
    assert "one setting" not in plain.lower(), plain


# --- persona round 7: two terms say only what is true


def _sentences(plain: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", plain)


def test_ref_does_not_say_that_the_name_follows_a_rename() -> None:
    """Y4 (2 of 5): "If you rename a model, dbt uses the new table name" is not
    true. The name inside ref() names the model, and a rename of the model
    breaks it. dbt puts in the table name of the model in each schema where it
    builds, so a change of the schema or the alias needs no change in the
    models that call it."""
    plain = _guide_term("ref()").plain
    assert not re.search(r"\brenam", plain, re.IGNORECASE), plain
    where = _sentence_with(plain, r"\byour own schema\b")
    assert where is not None, plain
    assert re.search(r"\bproduction schema\b", where), where
    assert re.search(r"\btable name of the model\b", where), where
    change = _sentence_with(plain, r"\balias\b")
    assert change is not None, plain
    assert re.search(r"\bschema or the alias of the model\b", change), change
    assert re.search(r"\bno change in the models that call it\b", change), change
    # The two sentences follow each other: the second says what the first gives.
    sentences = _sentences(plain)
    assert sentences.index(change) == sentences.index(where) + 1


def test_staging_says_a_clean_copy_from_the_tool_keeps_the_columns_as_they_are() -> None:
    """Y7 (2 of 5): page 4 said that staging models rename columns and
    correct types, and the clean copy from the tool does neither. The term
    says that a staging model can do it, and that the clean copy selects the
    columns as they are, so the team can add these changes later."""
    plain = _guide_term("staging").plain
    assert not re.search(r"\bThese models rename columns\b", plain), plain
    can = _sentence_with(plain, r"\brename columns\b")
    assert can is not None, plain
    assert re.search(r"\bcan rename columns and correct types\b", can), can
    copy_ = _sentence_with(plain, r"\bclean copy\b")
    assert copy_ is not None, plain
    assert re.search(r"\bfrom the tool\b", copy_), copy_
    assert re.search(r"\bcolumns as they are\b", copy_), copy_
    assert re.search(r"\badd these changes later\b", copy_), copy_
    sentences = _sentences(plain)
    assert sentences.index(copy_) == sentences.index(can) + 1
