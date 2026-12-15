"""Exact identifiers in a query: the one thing lexical search is sure about.

Dense similarity is the relevance gate, and lexical search only ran once dense
had found something, so that a generic question could not OR-match off-topic
words. That also meant an exact identifier -- ``resolve_project``,
``0e102a2``, ``memor/daemon.py``, ``ERR_CONN_RESET`` -- was never looked up
when the static embedding scored its document under the floor, which is the
case lexical search exists for.

Identifiers are safe to search on their own where words are not: they are
written on purpose, and a document containing one verbatim is about it. So
when the dense channel is empty, the retriever searches for these alone, as
phrases, and the store keeps only the ones rare enough to discriminate.
"""
from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"[A-Za-z0-9_./:\-]+")
_SNAKE_RE = re.compile(r"[A-Za-z0-9]_[A-Za-z0-9]")
_CAMEL_RE = re.compile(r"[a-z][A-Z]")
_JOINED_RE = re.compile(r"[A-Za-z0-9](?:[./]|::)[A-Za-z0-9]")
#: A commit or object hash: hex with both a digit and a letter, 7+ long.
_HASH_RE = re.compile(r"^(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}$")
#: An error or rule code: a short capital prefix and three or more digits.
_CODE_RE = re.compile(r"^[A-Z]{1,4}[0-9]{3,}$")
_FLAG_RE = re.compile(r"^--?[A-Za-z][A-Za-z0-9-]+$")


def _is_identifier(tok: str) -> bool:
    if _SNAKE_RE.search(tok) or _CAMEL_RE.search(tok) or _FLAG_RE.match(tok):
        return True
    # Not every letters-and-digits token: argon2, sha256 and python3 are
    # names, as loose as words. Hashes and codes point at one thing.
    if _HASH_RE.match(tok) or _CODE_RE.match(tok):
        return True
    if _JOINED_RE.search(tok):
        # Dotted or path-like, but not an abbreviation such as "e.g" or a
        # bare number such as "3.5": some part must be a real word.
        parts = re.findall(r"[A-Za-z0-9]+", tok)
        return any(len(p) >= 3 and re.search(r"[A-Za-z]", p) for p in parts)
    return False


def identifier_phrases(query: str) -> list[str]:
    """FTS5 phrase queries for the identifiers in ``query``, in order, unique.

    The FTS tokenizer splits on punctuation, so ``resolve_project`` is indexed
    as the adjacent words ``resolve project``; a phrase query asks for exactly
    that adjacency.
    """
    out: list[str] = []
    for raw in _TOKEN_RE.findall(query):
        tok = raw.strip(".:/-")
        if raw.startswith("-"):
            tok = raw.rstrip(".:/")
        if not tok or not _is_identifier(tok):
            continue
        words = re.findall(r"[a-z0-9]+", tok.lower())
        if not words:
            continue
        phrase = '"' + " ".join(words) + '"'
        if phrase not in out:
            out.append(phrase)
    return out
