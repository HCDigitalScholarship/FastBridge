"""Unit tests for lemmatize() itself, on the dictionary ("morpheus") path.
lemmatize() walks the text, reads [1.2]-style location markers, numbers poetry
lines, cleans each word, looks up its lemma, and crosswalks that lemma to its
Bridge dictionary Head Word. These tests cover only the dictionary path
(format="MORPHEUS"), which never loads Stanza or CLTK.

Same idea as test_lemmatize.py: fake the heavy imports before importing the
module. On top of that we inject a fake `{language}_morpheus_conversion` module
so we control the lemma->Head Word crosswalk. No production code changes, and
nothing reaches the network.

The CSV columns are the Bridge ontology plus a Crosswalk flag and the diagnostic
data that the UI also shows:
    Head Word, Location, Section, Counter, Orthographic Form, Crosswalk,
    Suggested Lemma, Confidence, CLTK, Stanza, Logeion, CLTK Logeion, Stanza Logeion
Head Word is the resolved lemma in the chosen output form (Bridge Head Word by
default, or the plain morpheus lemma), Orthographic Form is the original word,
and Crosswalk is "FAILED" when a resolved lemma had no Bridge Head Word. Rather
than match full rows (the Logeion URLs make that brittle), these tests parse the
CSV and assert the meaningful columns.
"""
import csv
import importlib
import io
import re
import sys
import types
from unittest import mock

import pytest

# Heavy / framework modules imported at the top of lemmatize.py.
_FAKE_MODULES = [
    "stanza",
    "cltk", "cltk.lemmatize", "cltk.lemmatize.lat", "cltk.lemmatize.grc",
    "cltk.utils", "cltk.data", "cltk.data.fetch",
    "fastapi", "fastapi.templating", "fastapi.responses",
    "starlette", "starlette.responses", "starlette.concurrency",
    # Faked so the Bridge-gloss lookup imports a stub instead of hitting Mongo;
    # iterating the mock cursor fails cleanly, so glosses come back empty here.
    "mongo_connection",
]
_TARGET = "routers.ToolsApp.lemmatize"

# The exact marker regex the route compiles (see lemmatizing_handler in lemmatize.py).
MARKER_RE = re.compile(r'\[[0-9]+(\_|\.?[0-9]+)*\]')

EXPECTED_HEADER = [
    "Head Word", "Location", "Section", "Counter", "Orthographic Form",
    "Bridge Gloss", "Crosswalk", "Suggested Lemma", "Confidence",
    "CLTK", "Stanza", "Logeion", "CLTK Logeion", "Stanza Logeion",
]


def parse_csv(text):
    """Parse the CSV string into (header, list-of-dict-rows)."""
    reader = csv.reader(io.StringIO(text))
    all_rows = [r for r in reader if r]
    header = all_rows[0]
    rows = [dict(zip(header, r)) for r in all_rows[1:]]
    return header, rows


@pytest.fixture(scope="module")
def lemmatize_mod():
    saved = {name: sys.modules.get(name) for name in _FAKE_MODULES + [_TARGET]}
    for name in _FAKE_MODULES:
        sys.modules[name] = mock.MagicMock()
    sys.modules.pop(_TARGET, None)
    try:
        yield importlib.import_module(_TARGET)
    finally:
        for name, original in saved.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


@pytest.fixture
def run_lemmatize(lemmatize_mod):
    """Call lemmatize() with a controllable fake conversion dict and return the CSV text.
    Injects a fake routers.ToolsApp.<language>_morpheus_conversion module (so the real data
    file is never loaded) and restores sys.modules afterwards.
    """
    def _run(text, *, language="Latin", lemma_lex=None, conversion=None,
             fmt="MORPHEUS", poetry=False, location="", headword_form="Bridge"):
        modname = f"routers.ToolsApp.{language}_morpheus_conversion"
        fake = types.ModuleType(modname)
        fake.conversion_dict = conversion or {}
        saved = sys.modules.get(modname)
        sys.modules[modname] = fake
        try:
            return lemmatize_mod.lemmatize(
                text, location, MARKER_RE, language, lemma_lex or {}, fmt, poetry,
                headword_form,
            )
        finally:
            if saved is None:
                sys.modules.pop(modname, None)
            else:
                sys.modules[modname] = saved
    return _run


def test_header_matches_ontology_plus_diagnostics(run_lemmatize):
    header, _ = parse_csv(run_lemmatize("amo", lemma_lex={"amo": "amo"},
                                        conversion={"amo": "AMO"}))
    assert header == EXPECTED_HEADER


def test_dictionary_hit_and_miss(run_lemmatize):
    _, rows = parse_csv(run_lemmatize("amo ignotum", lemma_lex={"amo": "amo"},
                                      conversion={"amo": "AMO"}))
    hit, miss = rows
    # Resolved word: crosswalked Head Word, lemma recorded, no failure flag.
    assert hit["Head Word"] == "AMO"
    assert hit["Orthographic Form"] == "amo"
    assert hit["Suggested Lemma"] == "amo"
    assert hit["Crosswalk"] == ""
    assert hit["Logeion"] == "https://logeion.uchicago.edu/amo"
    # Not in the lexicon -> NONE, no lemma, no link.
    assert miss["Head Word"] == "NONE"
    assert miss["Orthographic Form"] == "ignotum"
    assert miss["Suggested Lemma"] == ""
    assert miss["Crosswalk"] == ""
    assert miss["Logeion"] == ""


def test_crosswalk_maps_lemma_to_head_word(run_lemmatize):
    _, rows = parse_csv(run_lemmatize("amo", lemma_lex={"amo": "amo"},
                                      conversion={"amo": "AMO"}))
    assert rows[0]["Head Word"] == "AMO"
    assert rows[0]["Crosswalk"] == ""


def test_crosswalk_failure_is_flagged(run_lemmatize):
    # Lemma resolves, but it has no Bridge Head Word in the (empty) conversion
    # table: keep the raw lemma in Head Word and flag the row for a manual headword.
    _, rows = parse_csv(run_lemmatize("amo", lemma_lex={"amo": "amo"}, conversion={}))
    assert rows[0]["Head Word"] == "amo"
    assert rows[0]["Suggested Lemma"] == "amo"
    assert rows[0]["Crosswalk"] == "FAILED"


def test_morpheus_output_form_keeps_plain_lemma(run_lemmatize):
    # With the Morpheus output form, Head Word is the plain lemma, NOT the Bridge
    # Head Word, even though the crosswalk still succeeds (so no FAILED flag).
    _, rows = parse_csv(run_lemmatize("amo", lemma_lex={"amo": "amo"},
                                      conversion={"amo": "AMO"},
                                      headword_form="Morpheus lemma"))
    assert rows[0]["Head Word"] == "amo"
    assert rows[0]["Suggested Lemma"] == "amo"
    assert rows[0]["Crosswalk"] == ""


def test_location_markers_set_location_and_section(run_lemmatize):
    _, rows = parse_csv(run_lemmatize(
        "[1] amo [2] puella",
        lemma_lex={"amo": "amo", "puella": "puella"},
        conversion={"amo": "AMO", "puella": "PVELLA"}))
    assert (rows[0]["Head Word"], rows[0]["Location"], rows[0]["Section"],
            rows[0]["Counter"]) == ("AMO", "1", "1", "1")
    assert (rows[1]["Head Word"], rows[1]["Location"], rows[1]["Section"],
            rows[1]["Counter"]) == ("PVELLA", "2", "2", "2")


def test_marker_attached_to_word_is_stripped_but_form_keeps_original(run_lemmatize):
    # "[1]amo" -> marker stripped before lookup, but Orthographic Form keeps the raw token
    _, rows = parse_csv(run_lemmatize("[1]amo", lemma_lex={"amo": "amo"},
                                      conversion={"amo": "AMO"}))
    assert rows[0]["Head Word"] == "AMO"
    assert rows[0]["Orthographic Form"] == "[1]amo"
    assert (rows[0]["Location"], rows[0]["Section"], rows[0]["Counter"]) == ("1", "1", "1")


def test_poetry_mode_numbers_each_line(run_lemmatize):
    _, rows = parse_csv(run_lemmatize(
        "amo\npuella",
        lemma_lex={"amo": "amo", "puella": "puella"},
        conversion={"amo": "AMO", "puella": "PVELLA"},
        poetry=True))
    assert [r["Head Word"] for r in rows] == ["AMO", "PVELLA"]
    assert [r["Location"] for r in rows] == ["1", "2"]


def test_counter_increments_per_emitted_row(run_lemmatize):
    _, rows = parse_csv(run_lemmatize("amo amo amo", lemma_lex={"amo": "amo"},
                                      conversion={"amo": "AMO"}))
    assert [r["Counter"] for r in rows] == ["1", "2", "3"]
    assert all(r["Head Word"] == "AMO" for r in rows)


def test_greek_preserves_accents_for_lookup(run_lemmatize):
    # The Greek branch only runs depunctuate() (no strip_accents/lower), so it looks up
    # the accented form. A Latin run would strip it to "λογος" and miss this key.
    _, rows = parse_csv(run_lemmatize("λόγος", language="Greek",
                                      lemma_lex={"λόγος": "logos"},
                                      conversion={"logos": "LOGOS"}))
    assert rows[0]["Head Word"] == "LOGOS"
    assert rows[0]["Orthographic Form"] == "λόγος"
    assert rows[0]["Suggested Lemma"] == "logos"