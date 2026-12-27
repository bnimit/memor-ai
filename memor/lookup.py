"""Open one recalled memory in full, with the conversation it came from.

Recall is a budgeted summary: each hit is an excerpt, and a distilled memory
says what was concluded without saying why. A *ref*, printed with every hit,
is how an agent asks for the rest of that one hit instead of searching again.
"""
from __future__ import annotations

import json
import re

#: One page of the opened text, in characters (roughly 2,000 tokens).
PAGE_CHARS = 8000
#: How much of each neighbouring message or source is shown. Each carries its
#: own ref, so a longer one can be opened in turn.
_NEIGHBOUR_CHARS = 600
_SOURCE_CHARS = 300
_MAX_SOURCES = 6
DEFAULT_AROUND = 2
MAX_AROUND = 20

_SESSION_TAIL = 8


def ref_for(artifact_id: str) -> str:
    """The short form of an artifact id that recall prints.

    The *end* of the session id is kept, because the start does not identify
    one: Codex's begin ``rollout-2026-``, jcode's ``session_``.
    """
    head, sep, leaf = artifact_id.rpartition(":")
    return f"{head[-_SESSION_TAIL:]}{sep}{leaf}"


def _clean(ref) -> str:
    """Accept a ref with whatever punctuation the model copied along with it."""
    text = str(ref or "").strip().strip("[]`\"'<>").strip()
    return re.sub(r"^ref\s*[:=]\s*", "", text, flags=re.I)


def _matches(store, ref: str) -> list:
    row = store.db.execute("SELECT * FROM artifacts WHERE id=?", (ref,)).fetchone()
    if row:
        return [row]
    head, sep, _ = ref.rpartition(":")
    if not sep or len(head) < _SESSION_TAIL:
        return []  # too little to identify anything; ":57" ends many ids
    return store.db.execute(
        "SELECT * FROM artifacts WHERE id IN "
        "(SELECT id FROM artifacts WHERE substr(id, -?)=? LIMIT 6)",
        (len(ref), ref)).fetchall()


def _session_prefix(art) -> str:
    sid = str(art.meta.get("session_id") or "")
    if sid and art.id.startswith(sid + ":"):
        return sid + ":"
    return art.id.rpartition(":")[0] + ":"


def _neighbours(store, art, around: int) -> tuple[list, list]:
    """The stored messages just before and after ``art`` in its session."""
    prefix = _session_prefix(art)
    if around <= 0 or prefix == ":":
        return [], []
    # A range on the primary key, so this does not scan the store. ";" is the
    # character after ":".
    rows = store.db.execute(
        "SELECT * FROM artifacts WHERE id >= ? AND id < ? AND kind=? AND project=?",
        (prefix, prefix[:-1] + ";", art.kind, art.project)).fetchall()
    # A retired message is still part of its conversation. A retired document
    # chunk is an old version of the text.
    arts = [store._row_to_artifact(r) for r in rows
            if art.kind == "session_chunk" or r["active"] or r["id"] == art.id]
    arts = [a for a in arts if a.meta.get("path") == art.meta.get("path")]
    arts.sort(key=lambda a: (a.meta.get("ord") or 0, a.created_at))
    at = next(i for i, a in enumerate(arts) if a.id == art.id)
    return arts[max(0, at - around):at], arts[at + 1:at + 1 + around]


def _sources(store, art) -> list:
    """What a memory was made from, closest wording first."""
    ids = art.meta.get("promoted_from") or [r["dst_id"] for r in store.db.execute(
        "SELECT dst_id FROM edges WHERE src_id=? AND type='derived_from'", (art.id,))]
    rows = store.db.execute(
        "SELECT * FROM artifacts WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(ids),)).fetchall()
    arts = [store._row_to_artifact(r) for r in rows]
    # A distiller links every memory of a session to all the messages it read,
    # so the order is what points at the relevant one.
    words = set(re.findall(r"\w{3,}", art.text.lower()))
    arts.sort(key=lambda a: -len(words & set(re.findall(r"\w{3,}", a.text.lower()))))
    return arts


def _entry(art, limit: int, query: str = "") -> str:
    from memor.recall import _format_timestamp, excerpt

    who = art.meta.get("role") or art.meta.get("mem_type") or art.kind
    return (f"[{who}] {_format_timestamp(art.created_at)} | ref: {ref_for(art.id)}\n"
            f"{excerpt(art.text, query, limit)}\n")


def _conversation(store, art, around: int, middle: str) -> list[str]:
    before, after = _neighbours(store, art, around)
    if not before and not after:
        return []
    return ["## Around it", "",
            *(_entry(a, _NEIGHBOUR_CHARS) for a in before),
            middle,
            *(_entry(a, _NEIGHBOUR_CHARS) for a in after)]


def open_ref(store, ref: str, *, around: int = DEFAULT_AROUND, offset: int = 0) -> str:
    """The full text behind ``ref`` and its context, as text for the model."""
    from memor.recall import _format_timestamp

    ref = _clean(ref)
    rows = _matches(store, ref)
    if not rows:
        return (f"memor: nothing stored under ref {ref}. Copy the ref exactly as "
                "memor_recall printed it, or search again.")
    if len(rows) > 1:
        return (f"memor: ref {ref} matches more than one memory. Call again with one "
                "of these full ids: " + ", ".join(r["id"] for r in rows) + ".")
    row, art = rows[0], store._row_to_artifact(rows[0])
    around = max(0, min(around, MAX_AROUND))
    offset = max(0, offset)
    if offset and offset >= len(art.text):
        return f"memor: ref {ref} is {len(art.text)} characters long; offset {offset} is past its end."

    facts = [art.meta.get("mem_type") or art.meta.get("role") or art.kind,
             f"project {art.project}"]
    if art.meta.get("session_id"):
        facts.append(f"session {art.meta['session_id']}")
    if art.meta.get("path"):
        facts.append(str(art.meta["path"]))
    facts += [_format_timestamp(art.created_at), f"ref: {ref_for(art.id)}"]
    lines = [" | ".join(facts)]
    if row["superseded_by"]:
        lines.append(f"Replaced by ref: {ref_for(row['superseded_by'])}")
    elif not row["active"]:
        lines.append("Retired: recall no longer returns this.")
    newer = store.active_disputers(art.id)
    if newer:
        lines.append("A newer memory may contradict this: "
                     + ", ".join(f"ref: {ref_for(i)}" for i in newer))

    end = offset + PAGE_CHARS
    lines += ["", art.text[offset:end], ""]
    if end < len(art.text):
        lines.append(f"[characters {offset}-{end} of {len(art.text)}; "
                     f"call again with offset={end} for more]\n")
    if offset or around == 0:
        return "\n".join(lines).rstrip()  # a later page, or context not wanted

    if art.kind != "memory":
        lines += _conversation(store, art, around, "[the message above]\n")
        return "\n".join(lines).rstrip()

    sources = _sources(store, art)
    if len(sources) == 1 and sources[0].kind == "session_chunk":
        same = sources[0].text == art.text
        middle = ("[the message above]\n" if same
                  else _entry(sources[0], _NEIGHBOUR_CHARS, art.text))
        lines += _conversation(store, sources[0], around, middle) or (
            [] if same else ["## Made from", "", middle])
    elif sources:
        lines += ["## Made from (closest first)", "",
                  *(_entry(a, _SOURCE_CHARS, art.text) for a in sources[:_MAX_SOURCES])]
        if len(sources) > _MAX_SOURCES:
            lines.append(f"...and {len(sources) - _MAX_SOURCES} more.")
    return "\n".join(lines).rstrip()
