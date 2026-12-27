from __future__ import annotations
import hashlib, json, re
from datetime import datetime
from pathlib import Path
from memor.types import Artifact, SessionUsage
from memor.tokencount import count_tokens
from memor.redact import redact_text

def _epoch(ts: str) -> float:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()

def record_epoch(rec: dict) -> float:
    """When a transcript record was written, or 0.0 if it does not say.

    Shared by the parsers whose records may lack a timestamp; each falls back
    to the file's mtime, which is right only for the newest record.
    """
    ts = rec.get("timestamp")
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        try:
            return _epoch(ts)
        except ValueError:
            return 0.0
    return 0.0


def _text_of(message: dict) -> str:
    c = message.get("content", "")
    if isinstance(c, str):
        return c
    parts = []
    for block in c:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "\n".join(parts)

def _answered_questions(rec: dict, asked: set[str]) -> str:
    """The user's answers to a question box, as prose.

    Claude Code returns them as the ``tool_result`` of an ``AskUserQuestion``
    call, so a reader that skips tool output loses the most explicit decisions
    a user makes. The structured answers sit beside the message; a dismissed
    box has none and yields nothing.
    """
    content = rec.get("message", {}).get("content")
    if not isinstance(content, list) or not any(
            isinstance(b, dict) and b.get("type") == "tool_result"
            and b.get("tool_use_id") in asked for b in content):
        return ""
    result = rec.get("toolUseResult")
    answers = result.get("answers") if isinstance(result, dict) else None
    if not isinstance(answers, dict):
        return ""
    lines = []
    for question, answer in answers.items():
        if isinstance(answer, list):
            answer = ", ".join(str(a) for a in answer)
        if answer:
            lines.append(f"Question: {question}\nUser's answer: {answer}")
    return "\n".join(lines)


def _queued_prompt(rec: dict) -> str:
    """A prompt the user typed while the agent was working.

    Recorded as an attachment rather than a user turn. Task notifications and
    messages from other agents use the same record type, so only those with a
    human origin (or none, in older versions) count.
    """
    att = rec.get("attachment")
    if (not isinstance(att, dict) or att.get("type") != "queued_command"
            or att.get("commandMode") != "prompt"):
        return ""
    origin = att.get("origin")
    if origin is not None and not (
            isinstance(origin, dict) and origin.get("kind") == "human"):
        return ""
    return _text_of({"content": att.get("prompt") or ""})


_FILLER_STARTS = re.compile(
    r"^(Let me |Now let me |Now I|I'll |I will |Good[,.]|Great[,.]|Perfect[!,.]|Done[!,.]"
    r"|Alright|Sure[,.]|OK[,.]|Moving to |Looking at |Checking )", re.I)
_SKILL_BOILERPLATE = "Base directory for this skill"

_DECISION_RE = re.compile(
    r"(we decided|the approach is|instead of|switched to|chose .+ over|"
    r"trade-?off|architecture:|design decision)", re.I)
_BUGFIX_RE = re.compile(
    r"(the fix is|root cause|the bug was|the issue was|caused by|"
    r"the problem is|this fails because|the error occurs)", re.I)
_LESSON_RE = re.compile(
    r"(always use|never use|never do|important:|note:|pattern:|"
    r"best practice|lesson learned|rule of thumb|should always|should never)", re.I)

#: Harness chatter and agent scaffolding that reached the store in bulk: 150
#: copies of the interrupt marker, and 40-53 copies each of subagent prompt
#: headers from workflow runs. None of it is anything a future session could
#: usefully be reminded of, and repeated verbatim across sessions it crowds the
#: candidate pool by sheer count.
_HARNESS_NOISE_RE = re.compile(
    r"^\s*(?:\[Request interrupted"
    r"|\[Tool use was (?:rejected|cancelled)"
    r"|API Error"
    r"|\[memor:ccr:"
    r"|<local-command-(?:stdout|caveat)"
    r"|Caveat: The messages below were generated"
    r"|\[The user (?:sent|interrupted)"
    r")", re.I)

#: A subagent brief is a prompt written *to* a model, not a record of work done.
#: These arrive identical on every run of a workflow.
_AGENT_BRIEF_RE = re.compile(
    r"^\s*#{1,3}\s+.*\((?:voter|reviewer|verifier|judge|agent)\s*\d+\s*/\s*\d+\)", re.I)

_BASE64_RE = re.compile(r"[A-Za-z0-9+/=]{200,}")
_PERMISSION_RE = re.compile(r"^(Allow |Permission |Do you want to allow |Grant )", re.I)
_PATH_LINE_RE = re.compile(r"^[/~][\w./\-]+$")
_SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)

MIN_SIGNAL_TOKENS = 8
MIN_FILLER_TOKENS = 30
MIN_USER_TOKENS = 6
MIN_CODE_TOKENS = 40
MIN_LONG_TOKENS = 100


def _strip_system_reminders(text: str) -> str:
    """Strip <system-reminder>...</system-reminder> tags and their content."""
    return _SYSTEM_REMINDER_RE.sub("", text)


def _is_file_listing(text: str) -> bool:
    """Return True if text is a pure file listing (multiple lines of just paths)."""
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) < 2:
        return False
    return all(_PATH_LINE_RE.match(l.strip()) for l in lines)


def _signal_score(text: str, role: str, token_count: int) -> float:
    """Return a score > 0 for signal content, 0 for noise."""
    # Hard noise filters
    if token_count < MIN_SIGNAL_TOKENS:
        return 0.0
    if _SKILL_BOILERPLATE in text:
        return 0.0
    if _HARNESS_NOISE_RE.match(text):
        return 0.0
    if _AGENT_BRIEF_RE.match(text):
        return 0.0
    if _BASE64_RE.search(text):
        return 0.0
    if _PERMISSION_RE.match(text):
        return 0.0
    if _is_file_listing(text):
        return 0.0
    if _FILLER_STARTS.match(text) and token_count < MIN_FILLER_TOKENS:
        return 0.0

    score = 0.0

    if role == "user" and token_count >= MIN_USER_TOKENS:
        score += 1.0
    elif role == "assistant":
        if _DECISION_RE.search(text):
            score += 2.0
        if _BUGFIX_RE.search(text):
            score += 2.0
        if _LESSON_RE.search(text):
            score += 2.0
        if "```" in text and token_count >= MIN_CODE_TOKENS:
            score += 1.0
        if score == 0.0 and token_count >= MIN_LONG_TOKENS:
            score += 0.5

    return score


def parse_transcript(path: Path, project: str, *, filter_noise: bool = True) -> list[Artifact]:
    session_id = path.stem
    arts: list[Artifact] = []
    seen_hashes: set[str] = set()
    asked: set[str] = set()
    created_at = path.stat().st_mtime
    # Split on "\n" only: splitlines() also breaks on U+2028 and friends, which
    # are legal unescaped inside a JSON string and would tear the record.
    for i, line in enumerate(path.read_text(errors="replace").split("\n")):
        line = line.strip()
        if not line:
            continue
        # A crash or a live write can leave a torn line. It costs that line,
        # not the session; ids are line numbers, so one completed later is
        # picked up on the next pass.
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        if rec.get("type") == "attachment":
            role = "user"
            text = _queued_prompt(rec).strip()
        elif rec.get("type") in ("user", "assistant"):
            msg = rec.get("message")
            if not isinstance(msg, dict):
                continue
            role = msg.get("role", "")
            content = msg.get("content")
            if isinstance(content, list):
                asked.update(
                    b["id"] for b in content
                    if isinstance(b, dict) and b.get("type") == "tool_use"
                    and b.get("name") == "AskUserQuestion" and b.get("id"))
            text = "\n".join(
                t for t in (_text_of(msg), _answered_questions(rec, asked)) if t
            ).strip()
        else:
            continue
        if not text:
            continue
        text = _strip_system_reminders(text).strip()
        if not text:
            continue
        text, _ = redact_text(text)
        if not text.strip():
            continue
        # Deduplicate by MD5 hash within session
        text_hash = hashlib.md5(text.encode()).hexdigest()
        if text_hash in seen_hashes:
            continue
        seen_hashes.add(text_hash)
        token_count = max(1, count_tokens(text))
        if filter_noise and _signal_score(text, role, token_count) == 0:
            continue
        created_at = record_epoch(rec) or created_at
        arts.append(Artifact(
            id=f"{session_id}:{i}", kind="session_chunk", project=project,
            source="claude_code", text=text, token_count=token_count,
            created_at=created_at,
            meta={"session_id": session_id, "role": role, "ord": i}))
    return arts

def parse_session_usage(path: Path, project: str) -> SessionUsage | None:
    """Extract API token usage from a transcript. Returns None if no assistant turns."""
    session_id = path.stem
    usage = SessionUsage(session_id=session_id, project=project)

    uuids_with_recall: set[str] = set()
    lines = path.read_text().splitlines()

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue

        if rec.get("type") == "attachment":
            att = rec.get("attachment", {})
            if att.get("type") == "hook_additional_context":
                uuids_with_recall.add(rec.get("uuid", ""))

        if rec.get("type") != "assistant":
            continue

        msg = rec.get("message", {})
        msg_usage = msg.get("usage", {})
        if not msg_usage:
            continue

        usage.turn_count += 1
        usage.total_input_tokens += msg_usage.get("input_tokens", 0)
        usage.total_cache_read_tokens += msg_usage.get("cache_read_input_tokens", 0)
        usage.total_cache_create_tokens += msg_usage.get("cache_creation_input_tokens", 0)
        usage.total_output_tokens += msg_usage.get("output_tokens", 0)

        content = msg.get("content", [])
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    usage.tool_call_count += 1

        parent_uuid = rec.get("parentUuid", "")
        if parent_uuid in uuids_with_recall:
            usage.recall_turn_count += 1

        ts = _epoch(rec["timestamp"])
        if usage.first_turn_at == 0.0:
            usage.first_turn_at = ts
        usage.last_turn_at = ts

    return usage if usage.turn_count > 0 else None


def discover_project(transcript_path: Path) -> str:
    return transcript_path.parent.name
