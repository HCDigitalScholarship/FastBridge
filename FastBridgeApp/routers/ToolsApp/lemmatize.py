"""This router replaces the old Lemmatizer. Will take in a text, as either html text input or as a file.
It will return a lemmatized sheet that will be ready to be sent to the importer once a human has resolved/deleted all the titles that resolved to NONE
"""

from fastapi import APIRouter, Request, File, Form, UploadFile
from fastapi.templating import Jinja2Templates
from fastapi.responses import JSONResponse
from starlette.responses import FileResponse
from starlette.concurrency import run_in_threadpool
import importlib
import os
import tempfile
from pathlib import Path
import re as regex
import unicodedata
import string
from urllib.parse import quote
from typing import Optional

import stanza
import logging
logging.getLogger("stanza").setLevel(logging.WARNING)
logging.getLogger("stanza").setLevel(logging.ERROR)
logging.getLogger("stanza.pipeline").setLevel(logging.ERROR)

from cltk.lemmatize.lat import LatinBackoffLemmatizer
from cltk.lemmatize.grc import GreekBackoffLemmatizer
from cltk.utils import CLTK_DATA_DIR
from cltk.data.fetch import FetchCorpus
router = APIRouter()
router_path = Path.cwd()
templates = Jinja2Templates(directory="templates")

stanza_pipelines = {
    "latin": None,
    "greek": None
}

cltk_lemmatizers = {
    "latin": None,
    "greek": None,
}
# CLTK backoff-lemmatizer corpora, fetched into ~/cltk_data on demand
CLTK_CORPORA = {
    "latin": ("lat", "lat_models_cltk"),
    "greek": ("grc", "grc_models_cltk"),
}

# Logeion dictionary base URL — lemma is appended directly
LOGEION_BASE_URL = "https://logeion.uchicago.edu/"

# Tool prefixes that may be attached to the TITLE column
TOOL_PREFIXES = ("hybrid", "cltk", "stanza", "morpheus")

# Bridge dictionary collections (in the `dictionaries` Mongo database). The
# gloss for a Head Word is the SHORT_DEFINITION field of the doc whose TITLE is
# that Head Word — the same collections the rest of the site reads.
BRIDGE_DICT_COLLECTIONS = {
    "latin": "bridge_latin_dictionary",
    "greek": "bridge_greek_dictionary",
}

# Greek sentence punctuation that string.punctuation does NOT cover.
# Defined via code points to avoid two visually-identical dot characters in
# source: middle dot (U+00B7) and the Greek ano teleia (U+0387). Without
# stripping these, tokens like "Kyros·" never match the lexicon and carry the
# dot into both the lemma and the Logeion URL.
GREEK_PUNCTUATION = chr(0x00B7) + chr(0x0387)


def _ensure_cltk_corpus(language: str):
    """Download the CLTK backoff corpus for `language` if it isn't already
    present. Mirrors the runtime stanza.download() pattern in get_pipeline().
    No-op when the corpus was baked into the image at build time."""
    lang_code, corpus_name = CLTK_CORPORA[language.lower()]
    model_dir = os.path.join(CLTK_DATA_DIR, lang_code, "model", corpus_name)
    if not os.path.isdir(model_dir):
        try:
            FetchCorpus(lang_code).import_corpus(corpus_name)
        except Exception as e:
            print(f"Warning: could not fetch CLTK corpus {corpus_name}: {e}")

# Invariable Latin words — hardcoded ground truth
LATIN_INVARIABLES = {
    "in": "in", "et": "et", "ab": "ab", "ad": "ad", "cum": "cum",
    "de": "de", "ex": "ex", "per": "per", "pro": "pro", "sub": "sub",
    "sed": "sed", "non": "non", "at": "at", "ac": "ac", "aut": "aut",
    "vel": "vel", "nec": "nec", "neque": "neque", "nam": "nam",
    "enim": "enim", "igitur": "igitur", "ergo": "ergo", "tamen": "tamen",
    "autem": "autem", "itaque": "itaque", "ante": "ante", "post": "post",
    "inter": "inter", "super": "super", "contra": "contra", "sine": "sine",
    "ob": "ob", "propter": "propter", "circa": "circa", "trans": "trans",
    "que": "que", "ve": "ve", "ne": "ne",
    "est": "sum", "sunt": "sum", "esse": "sum", "erat": "sum",
    "erant": "sum", "erit": "sum", "erunt": "sum", "fuit": "sum",
    "qui": "qui", "quae": "qui", "quod": "qui", "quem": "qui",
    "quam": "qui", "quo": "qui", "qua": "qui", "quos": "qui",
    "quas": "qui", "quibus": "qui", "cuius": "qui",
    "se": "se", "sibi": "se", "sui": "se",
}

# Invariable Greek words — hardcoded ground truth
GREEK_INVARIABLES = {
    "καί": "καί", "καὶ": "καί",
    "ὁ": "ὁ", "ἡ": "ὁ", "τό": "ὁ", "τόν": "ὁ", "τήν": "ὁ",
    "τοῦ": "ὁ", "τῆς": "ὁ", "τῷ": "ὁ", "τῇ": "ὁ",
    "τούς": "ὁ", "τάς": "ὁ", "τῶν": "ὁ", "τοῖς": "ὁ", "ταῖς": "ὁ",
    "τὸν": "ὁ", "τὴν": "ὁ", "τὸ": "ὁ",
    "ἐν": "ἐν", "εἰς": "εἰς", "ἐκ": "ἐκ", "ἐξ": "ἐκ",
    "ἀπό": "ἀπό", "ἀπὸ": "ἀπό",
    "πρός": "πρός", "πρὸς": "πρός",
    "διά": "διά", "διὰ": "διά",
    "μετά": "μετά", "μετὰ": "μετά",
    "κατά": "κατά", "κατὰ": "κατά",
    "παρά": "παρά", "παρὰ": "παρά",
    "περί": "περί", "περὶ": "περί",
    "ὑπό": "ὑπό", "ὑπὸ": "ὑπό",
    "ἐπί": "ἐπί", "ἐπὶ": "ἐπί",
    "δέ": "δέ", "δὲ": "δέ",
    # elided form: depunctuate() removes the apostrophe in "δ'", leaving a bare δ
    "δ": "δέ",
    "μέν": "μέν", "μὲν": "μέν",
    "οὐ": "οὐ", "οὐκ": "οὐ", "οὐχ": "οὐ",
    "μή": "μή", "μὴ": "μή",
    "γάρ": "γάρ", "γὰρ": "γάρ",
    "ἀλλά": "ἀλλά", "ἀλλὰ": "ἀλλά",
    "ὅτι": "ὅτι",
    "εἰ": "εἰ",
    "ὡς": "ὡς",
    "ἄρα": "ἄρα",
    "οὖν": "οὖν",
    "αὐτός": "αὐτός", "αὐτοῦ": "αὐτός", "αὐτῷ": "αὐτός",
    "αὐτόν": "αὐτός", "αὐτήν": "αὐτός", "αὐτό": "αὐτός",
    "αὐτὸς": "αὐτός", "αὐτὸν": "αὐτός",
}

# Inflected endings that mean CLTK returned the word unchanged
INFLECTED_ENDINGS = (
    "bant", "bat", "batur", "bantur",
    "erunt", "isse", "isset",
    "abant", "abatur",
    "entur", "antur", "itur", "untur",
    "amque", "asque", "osque", "isque",
    "esque", "oque", "aque",
)


def clean_cltk_lemma(lemma: str) -> str:
    return lemma.rstrip("0123456789")


def cltk_lemma_is_inflected(lemma: str, original_word: str) -> bool:
    if lemma != original_word:
        return False
    return any(original_word.endswith(ending) for ending in INFLECTED_ENDINGS)


def split_title(title: str):
    """Split a TITLE column value into (tool, lemma).

    Titles look like "hybrid: amor", "stanza: amor", or "morpheus: amor".
    Some morpheus titles come straight from the conversion dict and have no
    prefix at all, in which case tool is "" and the whole value is the lemma.
    """
    for tool in TOOL_PREFIXES:
        prefix = f"{tool}: "
        if title.startswith(prefix):
            return tool, title[len(prefix):]
    return "", title


def build_logeion_url(lemma: str, language: str = None) -> str:
    """Construct a Logeion dictionary URL for a lemma.

    Cleans the lemma for the link: strips a morpheus homograph suffix like "/1"
    or "/2", and for Latin lowercases and normalizes the dictionary spelling
    (V->u, J->i), so "SVM/1" links to .../sum and "VT/4" to .../ut. Greek is left
    as-is (its accents and capitalization matter to the lexicon) and is
    percent-encoded for the URL."""
    key = regex.sub(r"/\d+$", "", lemma.strip())
    if language and language.lower() == "latin":
        key = key.lower().replace("v", "u").replace("j", "i")
    return LOGEION_BASE_URL + quote(key)


def crosswalk_headword(lemma: str, conversion: dict):
    """Crosswalk a resolved lemma to its Bridge dictionary Head Word via the
    morpheus->Bridge equivalence table (conversion_dict), e.g. 'sum' -> 'SVM/1',
    'duo' -> 'DVO', 'Iapetus' -> 'IAPETVS/N'.

    Proper nouns are keyed capitalized in that table while common words are
    lowercase, so we try a few case variants. Returns (headword, ok); ok=False
    means the lemma has no Bridge Head Word, so the row needs a manual headword
    before it can be imported into the Bridge."""
    if not lemma:
        return "", False
    for key in (lemma, lemma.lower(), lemma.capitalize()):
        if key in conversion:
            return conversion[key], True
    return lemma, False


def build_gloss_map(headwords, language: str):
    """Look up the Bridge gloss (SHORT_DEFINITION) for a set of Bridge Head Words
    (TITLE) from the Bridge dictionary, in ONE query.

    Returns {head_word: gloss}. Returns {} if the dictionary database is
    unreachable (e.g. Mongo is blocked locally) so the lemmatizer still works
    offline — the Bridge Gloss column is simply left blank. NONE head words are
    skipped."""
    wanted = {h for h in headwords if h and h.strip().upper() != "NONE"}
    if not wanted:
        return {}
    dict_name = BRIDGE_DICT_COLLECTIONS.get(language.lower(), BRIDGE_DICT_COLLECTIONS["latin"])
    try:
        # Imported lazily and defensively: the lemmatizer must not hard-depend on
        # a live Mongo, and importing at module load would couple it to one.
        from mongo_connection import dict_db
        collection = dict_db.get_collection(dict_name)
        cursor = collection.find(
            {"TITLE": {"$in": list(wanted)}},
            {"TITLE": 1, "SHORT_DEFINITION": 1, "_id": 0},
        )
        return {doc["TITLE"]: (doc.get("SHORT_DEFINITION") or "")
                for doc in cursor if "TITLE" in doc}
    except Exception as e:
        print(f"WARNING: could not load Bridge glosses ({type(e).__name__}: {e}); "
              f"Bridge Gloss column left blank.")
        return {}


def get_pipeline(language: str):
    global stanza_pipelines
    lang_code = {"latin": "la", "greek": "grc"}.get(language.lower())
    if not lang_code:
        raise ValueError(f"Unsupported language: {language}")
    if stanza_pipelines[language] is None:
        try:
            stanza.download(lang_code, verbose=False)
        except Exception as e:
            print(f"Warning: Stanza model for {lang_code} may already be present. ({e})")
        # No tokenize_no_ssplit here: we now feed Stanza the WHOLE text at once,
        # so we want it to split sentences and lemmatize each word in context.
        stanza_pipelines[language] = stanza.Pipeline(
            lang_code,
            processors="tokenize,mwt,pos,lemma",
        )
    return stanza_pipelines[language]


def get_cltk_lemmatizer(language: str):
    global cltk_lemmatizers
    if language.lower() == "latin" and cltk_lemmatizers["latin"] is None:
        _ensure_cltk_corpus("latin")
        cltk_lemmatizers["latin"] = LatinBackoffLemmatizer()
    if language.lower() == "greek" and cltk_lemmatizers["greek"] is None:
        _ensure_cltk_corpus("greek")
        cltk_lemmatizers["greek"] = GreekBackoffLemmatizer()
    return cltk_lemmatizers.get(language.lower())


# ----------------------------------------------------------------------------
# Ensemble helpers: CLTK + Stanza cross-checked for a confidence signal.
# ----------------------------------------------------------------------------

def _clean_form(word: str, language: str) -> str:
    """Compute the same 'word_clean' key used when iterating the text, so a
    Stanza token can be looked up by the form our loop produces."""
    if language.lower() == "greek":
        return depunctuate(word)
    return depunctuate(strip_accents(word)).lower()


def build_stanza_lemma_map(text: str, language: str):
    """Run Stanza ONCE over the whole text (so every word is lemmatized in
    context, and we don't pay the neural cost per word).

    Returns (mapping, error) where mapping is
        {clean_form: {"lemma": <lemma>, "upos": <POS tag or None>}}
    keyed the same way the main loop keys words, and error is None on success or
    a short string describing a Stanza failure. The error is surfaced to the
    caller so a broken pipeline doesn't silently look like "no lemma found".

    Limitation: the map keys by surface form and keeps the FIRST occurrence, so a
    form that legitimately has two different lemmas in the same text (a true
    homograph) resolves every occurrence to the first one's lemma.
    """
    lang = language.lower()
    mapping = {}
    try:
        pipeline = get_pipeline(lang)
        doc = pipeline(text)
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        print(f"ERROR: Stanza failed on the full text: {error}")
        return mapping, error

    for sent in doc.sentences:
        for w in sent.words:
            if not w.lemma:
                continue
            key = _clean_form(w.text, language)
            if key and key not in mapping:
                mapping[key] = {"lemma": w.lemma, "upos": getattr(w, "upos", None)}
    return mapping, None


def cltk_lemma_for(word_clean: str, language: str, cltk) -> str:
    """CLTK's lemma for a cleaned word, or '' on failure. For Latin, a return
    equal to the (inflected) input counts as a failure."""
    if not cltk:
        return ""
    results = cltk.lemmatize([word_clean])
    if not results:
        return ""
    lemma = clean_cltk_lemma(results[0][1])
    if not lemma:
        return ""
    if language.lower() == "latin" and cltk_lemma_is_inflected(lemma, word_clean):
        return ""
    return lemma


def _normalize_for_compare(lemma: str, language: str) -> str:
    """Loosely normalize a lemma so CLTK and Stanza can be compared without
    spurious disagreements (case, accents, i/j & u/v, trailing digits)."""
    if not lemma:
        return ""
    l = clean_cltk_lemma(lemma.strip())
    l = strip_accents(l).lower()
    if language.lower() == "latin":
        l = l.replace("j", "i").replace("v", "u")
    return l


def resolve_ensemble(word: str, word_clean: str, language: str, cltk, stanza_map: dict):
    """Combine invariables + CLTK + Stanza.

    Returns (lemma, confidence, cltk_lemma, stanza_lemma) where confidence is:
      'high'   — invariable, or CLTK and Stanza agree
      'review' — CLTK and Stanza disagree (best guess chosen; flag for a human)
      'medium' — only one tool resolved it
      'none'   — nothing resolved it
    """
    lang = language.lower()

    # Engine candidates are computed up front so they can be recorded even for
    # invariables (words answered by the hand-built table). CLTK runs per word;
    # Stanza is a free lookup in the precomputed map.
    c = cltk_lemma_for(word_clean, language, cltk)
    entry = stanza_map.get(word_clean)
    s = entry["lemma"] if entry else ""
    s_upos = entry["upos"] if entry else None

    # 1. Authoritative hand-built table. Keep the table's answer at high
    # confidence, but still surface what each engine guessed in the candidates.
    if lang == "latin" and word_clean in LATIN_INVARIABLES:
        return LATIN_INVARIABLES[word_clean], "high", c, s
    if lang == "greek" and word_clean in GREEK_INVARIABLES:
        return GREEK_INVARIABLES[word_clean], "high", c, s

    if c and s:
        if _normalize_for_compare(c, language) == _normalize_for_compare(s, language):
            return c, "high", c, s
        # Disagreement: prefer Stanza for proper nouns (where CLTK is weakest).
        # Use Stanza's own POS tag when available; fall back to capitalization.
        is_proper = (s_upos == "PROPN") if s_upos else word[:1].isupper()
        chosen = s if is_proper else c
        return chosen, "review", c, s
    if c:
        return c, "medium", c, ""
    if s:
        return s, "medium", "", s
    return "NONE", "none", "", ""


@router.get("/")
def lemma_index(request: Request):
    context = {"request": request}
    return templates.TemplateResponse("lemmatize.html", context)


@router.post("/")
async def lemmatizing_handler(
    request: Request,
    format: str = Form(...),
    language: str = Form(...),
    poetry: str = Form(...),
    resulting_filename: str = Form("tempfile"),
    headword_form: str = Form("Bridge"),
    text: str = Form(""),
    file: Optional[UploadFile] = File(None)
):
    lemma_lex = importlib.import_module(f'routers.ToolsApp.{language}_lemmata').LEMMATA
    poetry = poetry == 'Yes'
    resulting_filename += ".csv"
    work_file = tempfile.NamedTemporaryFile(suffix='.csv', dir='/tmp', delete=False)

    with work_file as outputfile:
        location = ""
        print(resulting_filename)
        print(outputfile.name)

        uploaded_bytes = file.file.read() if file is not None else b''
        marker_re = regex.compile(r'\[[0-9]+(\_|\.?[0-9]+)*\]')

        if text and uploaded_bytes != b'':
            return "Please choose just one input method."

        if text:
            source = text
        elif uploaded_bytes:
            source = uploaded_bytes.decode("utf-8")
        else:
            return "Please enter or upload text."

        # Stanza/CLTK inference is CPU-bound; run it off the event loop so a
        # single request can't stall other concurrent requests on this worker.
        csv_output = await run_in_threadpool(
            lemmatize, source, location, marker_re, language, lemma_lex, format, poetry, headword_form
        )
        outputfile.write('﻿'.encode('utf-8'))
        outputfile.write(csv_output.encode('utf-8'))

        return FileResponse(f'{outputfile.name}', media_type='application/octet-stream', filename=resulting_filename)


@router.post("/json")
async def lemmatizing_json_handler(
    request: Request,
    format: str = Form(...),
    language: str = Form(...),
    poetry: str = Form(...),
    resulting_filename: str = Form("tempfile"),
    headword_form: str = Form("Bridge"),
    text: str = Form(""),
    file: Optional[UploadFile] = File(None),
):
    """Same processing as the CSV endpoint, but returns display 'segments' as
    JSON so the frontend can render the text either as running paragraphs or as
    a table, with a per-word confidence. The CSV endpoint is left untouched."""
    lemma_lex = importlib.import_module(f'routers.ToolsApp.{language}_lemmata').LEMMATA
    poetry_bool = poetry == 'Yes'
    location = ""
    marker_re = regex.compile(r'\[[0-9]+(\_|\.?[0-9]+)*\]')

    uploaded_bytes = b''
    if file is not None:
        uploaded_bytes = file.file.read()

    if text and uploaded_bytes != b'':
        return JSONResponse({"error": "Please choose just one input method."}, status_code=400)

    if text:
        source = text
    elif uploaded_bytes:
        source = uploaded_bytes.decode("utf-8")
    else:
        return JSONResponse({"error": "Please enter or upload text."}, status_code=400)

    annotated = await run_in_threadpool(
        lemmatize_annotate, source, location, marker_re, language, lemma_lex, format, poetry_bool, headword_form
    )
    segments = annotated["segments"]

    word_segments = [s for s in segments if s["t"] == "w"]
    none_count = sum(1 for s in word_segments if s["none"])
    review_count = sum(1 for s in word_segments if s.get("conf") == "review")

    payload = {
        "language": language,
        "format": format,
        "count": len(word_segments),
        "none_count": none_count,
        "review_count": review_count,
        "segments": segments,
    }
    if annotated.get("stanza_error"):
        payload["warning"] = (
            "The neural model (Stanza) failed, so results rely on CLTK only: "
            + annotated["stanza_error"]
        )
    return JSONResponse(payload)


def strip_accents(s: str):
    return ''.join(c for c in unicodedata.normalize('NFD', s) if unicodedata.category(c) != 'Mn')


def depunctuate(text: str):
    """Remove ASCII punctuation plus Greek sentence punctuation (middle dot /
    ano teleia) that string.punctuation misses."""
    return regex.sub(f"[{string.punctuation}{GREEK_PUNCTUATION}]", "", text)


def lemmatize_annotate(text, location, marker_re, language, lemma_lex, format, poetry, headword_form="Bridge", include_gloss=False):
    """Core lemmatization loop. Single pass producing two things:

      rows     — one dict per lemmatized token (headword/crosswalk/location/
                 section/running_count/text plus the lemma, confidence, engine
                 candidates and Logeion links). Feeds the CSV via lemmatize().
      segments — the original text broken into ordered pieces that preserve
                 whitespace and line breaks, so the frontend can render the
                 text as paragraphs or as a table, with a per-word confidence.

    For the Hybrid format, CLTK and Stanza are BOTH consulted for every word:
    Stanza runs once over the whole text (context + speed), CLTK runs per word,
    and their agreement drives a confidence level.

    headword_form controls what goes in the Head Word column:
      "Bridge"   — the crosswalked Bridge dictionary Head Word (import-ready)
      "Morpheus" — the plain resolved lemma
    The crosswalk is attempted either way, so the Crosswalk flag stays meaningful.

    Segment shapes:
      {"t": "s", "x": "<whitespace>"}                       literal spacing
      {"t": "b", "loc": "<n>"}                              line break (poetry marker)
      {"t": "x", "x": "<token>"}                            non-lemmatized token (punctuation, etc.)
      {"t": "w", "x", "lemma", "logeion", "none", "loc", "n",
       "conf", ["cltk","stanza" when conf=="review"]}       a lemmatized word
    """
    rows = []
    segments = []
    running_count = 1
    section = 0

    conversion = importlib.import_module(f'routers.ToolsApp.{language}_morpheus_conversion').conversion_dict

    fmt = format.upper()
    is_hybrid = "HYBRID" in fmt
    # "Hybrid (CLTK)" also contains "CLTK"/"STANZA", so the standalone options are
    # only those keywords WITHOUT hybrid.
    is_cltk_only = ("CLTK" in fmt) and not is_hybrid
    is_stanza_only = ("STANZA" in fmt) and not is_hybrid
    use_stanza = is_hybrid or is_stanza_only
    use_cltk = is_hybrid or is_cltk_only

    # Output form for the Head Word column: Bridge Head Word (import-ready) or
    # the plain morpheus lemma. Defaults to Bridge; only an explicit "Morpheus"
    # choice switches it.
    use_bridge_form = "MORPHEUS" not in (headword_form or "").upper()

    # Run Stanza once over the ORIGINAL text (before we insert poetry markers or
    # swap periods for underscores), so it tokenizes and lemmatizes naturally.
    stanza_error = None
    if use_stanza:
        stanza_map, stanza_error = build_stanza_lemma_map(text, language)
    else:
        stanza_map = {}
    cltk = get_cltk_lemmatizer(language) if use_cltk else None

    if poetry:
        lines = text.strip().splitlines()
        numbered_lines = [f"[{i+1}] {line}" for i, line in enumerate(lines)]
        text = " ".join(numbered_lines)

    text = text.replace(".", "_")

    # Split on whitespace but KEEP it, so the original layout can be rebuilt.
    # The word tokens are identical to text.split(), so rows stay unchanged.
    for part in regex.split(r'(\s+)', text):
        if part == "":
            continue
        if part.isspace():
            segments.append({"t": "s", "x": part})
            continue

        word_original = part
        word = part
        match_full = marker_re.fullmatch(word)
        match_start = marker_re.match(word)

        if match_full:
            location = match_full.group()[1:-1]
            section += 1
            segments.append({"t": "b", "loc": location})
            continue
        elif match_start:
            marker = match_start.group()
            location = marker[1:-1]
            section += 1
            segments.append({"t": "b", "loc": location})
            word = word.replace(marker, "")

        word_clean = _clean_form(word, language)

        if not word_clean:
            # Punctuation-only or empty after cleaning — render as plain text.
            segments.append({"t": "x", "x": word})
            continue

        conf = None
        cltk_alt = ""
        stanza_alt = ""

        if is_hybrid:
            lemma, conf, cltk_alt, stanza_alt = resolve_ensemble(word, word_clean, language, cltk, stanza_map)
            resolved_lemma = lemma
            title = f"hybrid: {lemma}"

        elif is_cltk_only:
            c = cltk_lemma_for(word_clean, language, cltk)
            resolved_lemma = c or "NONE"
            cltk_alt = c
            title = f"cltk: {c}" if c else "cltk: NONE"
            conf = "medium" if c else "none"

        elif is_stanza_only:
            entry = stanza_map.get(word_clean)
            s = entry["lemma"] if entry else ""
            resolved_lemma = s or "NONE"
            stanza_alt = s
            title = f"stanza: {s}" if s else "stanza: NONE"
            conf = "medium" if s else "none"

        else:
            resolved_lemma = lemma_lex.get(word_clean, "NONE")
            if word_clean in lemma_lex:
                title = conversion.get(resolved_lemma, f"morpheus: {resolved_lemma}")
            else:
                title = "morpheus: NONE"

        # Crosswalk the resolved lemma to its Bridge dictionary Head Word.
        # Attempted regardless of the chosen output form, so the Crosswalk flag
        # (resolved a lemma but it has no Bridge Head Word) stays meaningful and a
        # human can supply a headword before importing into the Bridge.
        lemma_is_none = resolved_lemma.strip().upper() == "NONE"
        if lemma_is_none:
            bridge_headword = "NONE"
            crosswalk_failed = False
        else:
            bridge_headword, _ok = crosswalk_headword(resolved_lemma, conversion)
            crosswalk_failed = not _ok

        # Head Word column respects the chosen output form.
        if lemma_is_none:
            headword = "NONE"
        elif use_bridge_form:
            headword = bridge_headword
        else:
            headword = resolved_lemma

        # Logeion links. When the two engines disagree (a "review" word) there is
        # no single agreed lemma to link, so the basic Logeion column carries a
        # DISAGREE flag and each engine's own Logeion link is filled in instead.
        # Otherwise the basic column holds the single link and the per-engine
        # Logeion columns stay blank.
        if lemma_is_none:
            lemma_logeion = ""
            cltk_logeion = ""
            stanza_logeion = ""
        elif conf == "review":
            lemma_logeion = "DISAGREE"
            cltk_logeion = build_logeion_url(cltk_alt, language) if cltk_alt else ""
            stanza_logeion = build_logeion_url(stanza_alt, language) if stanza_alt else ""
        else:
            lemma_logeion = build_logeion_url(resolved_lemma, language)
            cltk_logeion = ""
            stanza_logeion = ""

        row = {
            "title": title,
            "headword": headword,
            "crosswalk_failed": crosswalk_failed,
            "location": location,
            "section": section,
            "running_count": running_count,
            "text": word_original,
            "bridge_headword": bridge_headword,
            "gloss": "",
            "lemma": "" if lemma_is_none else resolved_lemma,
            "conf": conf or "",
            "cltk": cltk_alt,
            "stanza": stanza_alt,
            "logeion": lemma_logeion,
            "cltk_logeion": cltk_logeion,
            "stanza_logeion": stanza_logeion,
        }
        rows.append(row)

        _tool, disp_lemma = split_title(title)
        is_none = disp_lemma.strip().upper() == "NONE"
        seg = {
            "t": "w",
            "x": word.strip(string.punctuation + GREEK_PUNCTUATION),
            "lemma": disp_lemma,
            "logeion": None if is_none else build_logeion_url(disp_lemma, language),
            "none": is_none,
            "loc": location,
            "n": running_count,
        }
        if conf:
            seg["conf"] = conf
        if conf == "review":
            # Both candidate lemmas, each with its own Logeion link, so the UI
            # can show both and the reader can look up either and choose.
            seg["cltk"] = cltk_alt
            seg["stanza"] = stanza_alt
            seg["cltk_logeion"] = build_logeion_url(cltk_alt, language) if cltk_alt else None
            seg["stanza_logeion"] = build_logeion_url(stanza_alt, language) if stanza_alt else None
        segments.append(seg)
        running_count += 1

    # Bridge glosses: one batched lookup for every Head Word in the text. Only
    # done when asked (the CSV path), so the on-page display stays fast and never
    # needs Mongo. Keyed by the Bridge Head Word (TITLE) even in Morpheus output
    # form, since the gloss is a property of the Bridge entry.
    if include_gloss:
        gloss_map = build_gloss_map((r["bridge_headword"] for r in rows), language)
        if gloss_map:
            for r in rows:
                r["gloss"] = gloss_map.get(r["bridge_headword"], "")

    return {"rows": rows, "segments": segments, "stanza_error": stanza_error}


def lemmatize_rows(text, location, marker_re, language, lemma_lex, format, poetry, headword_form="Bridge"):
    """Thin wrapper kept for the CSV path — returns just the rows (with Bridge glosses)."""
    return lemmatize_annotate(
        text, location, marker_re, language, lemma_lex, format, poetry,
        headword_form, include_gloss=True,
    )["rows"]


def _csv_field(value) -> str:
    """Quote a CSV field if it contains a comma, quote, or newline (standard
    RFC-4180 escaping). Without this, a word that keeps trailing punctuation
    like "tres," injects a phantom comma and misaligns every later column."""
    s = "" if value is None else str(value)
    if any(ch in s for ch in (",", '"', "\n", "\r")):
        return '"' + s.replace('"', '""') + '"'
    return s


# CSV columns: the revised Bridge ontology, a Crosswalk flag, and the diagnostic
# data (suggested lemma, confidence, both engine candidates, Logeion links).
CSV_HEADER = [
    "Head Word", "Location", "Section", "Counter", "Orthographic Form",
    "Bridge Gloss", "Crosswalk", "Suggested Lemma", "Confidence",
    "CLTK", "Stanza", "Logeion", "CLTK Logeion", "Stanza Logeion",
]


def lemmatize(text, location, marker_re, language, lemma_lex, format, poetry, headword_form="Bridge"):
    """Build the CSV string from lemmatize_rows().

    Column headers match the revised Bridge-database ontology:
        Head Word, Location, Section, Counter, Orthographic Form
    where Head Word is the resolved lemma rendered in the chosen output form
    (Bridge Head Word e.g. IAPETVS/N, or the plain morpheus lemma), and
    Orthographic Form is the original word.

    A Crosswalk column flags a resolved word whose lemma had no Bridge Head Word
    in the morpheus->Bridge equivalence table (conversion_dict); those rows need
    a manual headword before import. The remaining columns carry the diagnostic
    data: the Suggested Lemma, the Confidence level, each engine's candidate
    (CLTK / Stanza), and Logeion dictionary links. Every field is CSV-quoted
    when needed so punctuation can't shift columns."""
    output_lines = [",".join(CSV_HEADER)]
    rows = lemmatize_rows(text, location, marker_re, language, lemma_lex, format, poetry, headword_form)
    for row in rows:
        crosswalk = "FAILED" if row.get("crosswalk_failed") else ""
        fields = [
            row["headword"], row["location"], row["section"],
            row["running_count"], row["text"], row.get("gloss", ""), crosswalk,
            row.get("lemma", ""), row.get("conf", ""),
            row.get("cltk", ""), row.get("stanza", ""),
            row.get("logeion", ""), row.get("cltk_logeion", ""),
            row.get("stanza_logeion", ""),
        ]
        output_lines.append(",".join(_csv_field(f) for f in fields))
    return "\n".join(output_lines) + "\n"