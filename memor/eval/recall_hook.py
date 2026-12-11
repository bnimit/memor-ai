"""The UserPromptSubmit hook the memory eval registers, pointed at one store.

The memory arm of ``memory_outcome.py`` has to serve recall the way a user's
install does, from a store that holds nothing but the session it was seeded
with. Production's hook cannot do that: it talks to the sidecar behind
``~/.memor/hook.sock``, which serves the user's real store, so the arm would
recall the developer's whole history and the experiment would measure that.

This calls the same ``handle_request`` the sidecar calls, with the store passed
in, so query routing, the similarity floor, the token budget, formatting and
the recall_log row are all production's. Two things production reads from the
user's config are switched off, because either would make the arm silently not
be the arm:

* **The proxy skip.** If the user's config marks Claude as proxied and their
  proxy recorded a recall in the last hour, the hook steps aside and injects
  nothing. Here there is no proxy in the path, by construction.
* **The recall holdout.** With Track A's holdout running, a share of recalls is
  withheld at random. In an eval run that would be an arm assigning itself to
  the control.

Each call appends what it injected to ``MEMOR_EVAL_RECALL_LOG``, so a run can be
checked afterwards: did recall fire, and did the lesson reach the model? A
treatment run where neither happened is a broken experiment, not a result.

Run it as ``python -P -m memor.eval.recall_hook``. ``-P`` keeps the working
directory off ``sys.path``: the hook runs inside the task's checkout, and that
checkout's ``memor`` is the code under test, possibly broken on purpose.
"""
from __future__ import annotations

import json
import os
import sys
import time

DB_ENV = "MEMOR_EVAL_DB"
LOG_ENV = "MEMOR_EVAL_RECALL_LOG"


def serve(request: dict, db_path: str, *, embedder=None) -> tuple[dict, dict]:
    """(hook response, log record) for one prompt, against ``db_path`` only."""
    from memor import hook_server
    from memor.recall_experiment import ENV_VAR as HOLDOUT_ENV

    kwargs = {"db_path": db_path}
    if embedder is not None:
        kwargs["embedder"] = embedder
    # Both overrides are undone afterwards. The hook process exits anyway, but
    # a caller in the same interpreter (the tests) must get back what it had.
    saved_env = os.environ.get(HOLDOUT_ENV)
    saved_check = hook_server._proxy_is_serving_recall
    # The holdout fraction is read per call, and the environment beats
    # ~/.memor/config.json.
    os.environ[HOLDOUT_ENV] = "0"
    hook_server._proxy_is_serving_recall = lambda *a, **k: False
    started = time.monotonic()
    try:
        response = hook_server.handle_request(request, **kwargs)
    finally:
        hook_server._proxy_is_serving_recall = saved_check
        if saved_env is None:
            os.environ.pop(HOLDOUT_ENV, None)
        else:
            os.environ[HOLDOUT_ENV] = saved_env
    hso = response.get("hookSpecificOutput") or {}
    context = hso.get("additionalContext") or response.get("additionalContext") or ""
    record = {
        "session_id": request.get("session_id", ""),
        "cwd": request.get("cwd", ""),
        "prompt_chars": len(request.get("prompt") or ""),
        "context": context,
        "context_chars": len(context),
        "recalled": context.lstrip().startswith("## Recalled Memories"),
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
    }
    return response, record


def main() -> int:
    db_path = os.environ.get(DB_ENV, "")
    if not db_path:
        print(f"{DB_ENV} is not set", file=sys.stderr)
        return 1
    try:
        request = json.load(sys.stdin)
    except (json.JSONDecodeError, EOFError):
        return 1
    response, record = serve(request, db_path)
    log_path = os.environ.get(LOG_ENV)
    if log_path:
        with open(log_path, "a") as fh:
            fh.write(json.dumps(record) + "\n")
    from memor.hook_server import detect_agent, serialize_hook_stdout

    print(serialize_hook_stdout(detect_agent(request), response))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
