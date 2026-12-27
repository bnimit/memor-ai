from __future__ import annotations
import json, re, sqlite3, struct, sys
from pathlib import Path
import sqlite_vec
from memor.types import Artifact, Scope, SessionUsage

def _serialize(v: list[float]) -> bytes:
    return struct.pack("%sf" % len(v), *v)


def _scope_where(scope: Scope, alias: str = "a") -> tuple[str, list]:
    """SQL condition and parameters for "this artifact row is in scope".

    One definition for every search path, so the dense, lexical and key
    channels cannot disagree about what a project, window, kind or exclusion
    means. ``alias`` names the ``artifacts`` row in the caller's query.
    """
    from memor.types import GLOBAL_PROJECT
    a = alias
    clauses = [f"{a}.active = 1"]
    params: list = []
    if scope.project is not None:
        clauses.append(f"({a}.project = ? OR {a}.project = ?)")
        params += [scope.project, GLOBAL_PROJECT]
    if scope.since is not None:
        clauses.append(f"{a}.created_at >= ?")
        params.append(scope.since)
    if scope.until is not None:
        clauses.append(f"{a}.created_at <= ?")
        params.append(scope.until)
    if scope.kinds is not None:
        clauses.append(f"{a}.kind IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(list(scope.kinds)))
    if scope.exclude_ids:
        clauses.append(f"{a}.id NOT IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(scope.exclude_ids)))
    if scope.exclude_session:
        clauses.append(
            f"COALESCE(json_extract({a}.meta, '$.session_id'), '') != ?")
        params.append(scope.exclude_session)
    return " AND ".join(clauses), params

def read_dim(db_path: str, default: int) -> int:
    """Read the embedding dimension a database was built with.

    Opening a store with the wrong dim trips the dim check, so anything that
    attaches to an existing database has to ask it first.

    Does not create the database file if it is missing (read-only attach).
    """
    path = Path(db_path)
    if not path.exists():
        return default
    try:
        # URI read-only so a missing/corrupt path cannot create a new empty DB.
        db = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT value FROM meta WHERE key='dim'").fetchone()
        db.close()
        if row:
            return int(row["value"])
    except Exception:
        pass
    return default

#: Compressed requests an agent needs before its saving rate is reported as a
#: rate. Below this a single payload is worth several percentage points.
MIN_AGENT_SAMPLE = 30

#: Score for an artifact with no usable evidence either way. The retriever
#: defaults missing ids to the same value, so an unknown artifact and an
#: untrustworthy one are ranked identically — neither rewarded nor punished.
NEUTRAL_QUALITY = 0.5


def _empty_path_stats() -> dict:
    """Zeroed savings stats for a path with no rows in a bucket.

    Present rather than omitted so a caller can render a bucket without
    checking which of the two paths carried traffic that period.
    """
    return {"tokens_before": 0, "tokens_after": 0, "tokens_saved": 0,
            "requests": 0, "pct_saved": 0.0}


def clamp_quality(score: float | None) -> float:
    """Force a quality score into [0, 1].

    The retrieval score is a weighted sum whose other terms are all normalized
    to [0, 1], so quality has to be too. An unbounded value does not merely
    tilt the ranking, it replaces it: at w_qual=0.10, a score of 5.0 out-weighs
    a *perfect* relevance match at w_sim=0.50.
    """
    if score is None:
        return NEUTRAL_QUALITY
    return min(1.0, max(0.0, float(score)))


def quality_from_counts(recall_count, use_count, negative_count) -> float:
    """Laplace-smoothed use rate, or the neutral prior if the counts are unsound.

    An artifact cannot be used, or rejected, more often than it was recalled.
    When that invariant is violated the counters carry no information about the
    artifact — only about the bug that wrote them — so the honest answer is the
    prior rather than a number derived from corrupt input.
    """
    rc = int(recall_count or 0)
    uc = int(use_count or 0)
    nc = int(negative_count or 0)
    if rc <= 0 or uc > rc or nc > rc or uc < 0 or nc < 0:
        return NEUTRAL_QUALITY
    return clamp_quality((uc - nc + 1) / (rc + 2))


def _choose_chunk_size(active_count: int) -> int:
    if active_count < 1000:
        return 64
    if active_count < 10000:
        return 256
    if active_count < 100000:
        return 512
    return 1024


def _model_label(value) -> str | None:
    """A model id fit for the ledger, or None when there is none to record."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:200] or None

class SqliteStore:
    #: Cap on the memoised document-frequency table. Vocabulary is unbounded
    #: in principle; the terms that matter are the few hundred common ones.
    _DF_CACHE_MAX = 2000

    def __init__(self, path: str, dim: int):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._connect(path, dim)
        self._init_schema()
        self._check_dim(dim)
        self._migrate_fts()
        self._migrate_quality_decay()
        self._migrate_negative_count()
        self._migrate_quality_range()
        self._migrate_attribute_unknown_savings()
        self._migrate_cache_creation_tokens()
        self._migrate_experiment_arm()
        self._migrate_savings_model()
        self._migrate_ledger_key()
        self._migrate_dedupe_hook_savings()
        self._migrate_recall_agent()
        self._migrate_recall_conversation()
        self._migrate_repair_impossible_counts()
        self._migrate_key_vectors()
        self._migrate_disputes_and_validity()

    def _connect(self, path: str, dim: int) -> None:
        self.path = path
        self.dim = dim
        self._df_cache: dict[str, int] = {}
        self._corpus_size_cache: int | None = None
        # The daemon ingests continuously against this same file while the proxy
        # writes to it from the request path. Python's 5s default was not enough
        # under real load — 356 "database is locked" errors in one session, each
        # of which discarded a completed compression.
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30.0)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.row_factory = sqlite3.Row
        self.db.enable_load_extension(True)
        sqlite_vec.load(self.db)
        self.db.enable_load_extension(False)

    def another_connection(self) -> "SqliteStore":
        """The same store over a connection of its own, for use on another thread.

        One connection shared between threads is not isolated: a query on one
        can reset a cursor another is still reading, which ends in an error or
        in the wrong rows. The schema is already in place, so this skips the
        migrations and costs only the open.
        """
        other = object.__new__(type(self))
        other._connect(self.path, self.dim)
        return other

    def _init_schema(self):
        self.db.executescript(f"""
        CREATE TABLE IF NOT EXISTS artifacts(
          id TEXT PRIMARY KEY, kind TEXT, project TEXT, source TEXT,
          text TEXT, token_count INTEGER, created_at REAL, meta TEXT,
          active INTEGER DEFAULT 1, superseded_by TEXT);
        CREATE TABLE IF NOT EXISTS edges(
          src_id TEXT, dst_id TEXT, type TEXT,
          PRIMARY KEY(src_id, dst_id, type));
        CREATE INDEX IF NOT EXISTS idx_art_project ON artifacts(project, active);
        CREATE VIRTUAL TABLE IF NOT EXISTS vec_artifacts USING vec0(
          embedding float[{self.dim}]);
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_artifacts USING fts5(
          id UNINDEXED, text, tokenize='porter unicode61');
        CREATE TABLE IF NOT EXISTS eval_runs(
          id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL, config TEXT, metrics TEXT);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS memory_quality(
          artifact_id TEXT PRIMARY KEY,
          recall_count INTEGER DEFAULT 0,
          use_count INTEGER DEFAULT 0,
          negative_count INTEGER DEFAULT 0,
          last_recalled REAL,
          quality_score REAL DEFAULT 0.5,
          last_decayed_at REAL,
          validity REAL DEFAULT 1.0);
        CREATE TABLE IF NOT EXISTS disputes(
          disputed_id TEXT NOT NULL,
          disputer_id TEXT NOT NULL,
          created_at REAL NOT NULL,
          affirmations INTEGER NOT NULL DEFAULT 0,
          dormant INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(disputed_id, disputer_id));
        CREATE INDEX IF NOT EXISTS idx_disputes_disputed ON disputes(disputed_id);
        CREATE INDEX IF NOT EXISTS idx_disputes_disputer ON disputes(disputer_id);
        CREATE TABLE IF NOT EXISTS recall_log(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          timestamp REAL, project TEXT, query_preview TEXT,
          hits_count INTEGER, top_score REAL, tokens_injected INTEGER,
          latency_ms REAL, status TEXT, session_id TEXT);
        CREATE TABLE IF NOT EXISTS recall_experiment(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          timestamp REAL NOT NULL, arm TEXT NOT NULL,
          agent TEXT, project TEXT, session_id TEXT, conversation_key TEXT,
          query_preview TEXT, hits_count INTEGER, tokens_offered INTEGER);
        CREATE INDEX IF NOT EXISTS idx_recall_exp_session
          ON recall_experiment(session_id, timestamp);
        CREATE TABLE IF NOT EXISTS recall_outcomes(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          recall_id INTEGER NOT NULL,
          artifact_id TEXT NOT NULL,
          outcome TEXT NOT NULL DEFAULT 'pending',
          evidence TEXT,
          created_at REAL,
          resolved_at REAL,
          UNIQUE(recall_id, artifact_id));
        CREATE INDEX IF NOT EXISTS idx_outcome_artifact ON recall_outcomes(artifact_id);
        CREATE INDEX IF NOT EXISTS idx_outcome_recall ON recall_outcomes(recall_id, outcome);
        CREATE TABLE IF NOT EXISTS session_stats(
          session_id TEXT PRIMARY KEY,
          project TEXT NOT NULL,
          turn_count INTEGER NOT NULL DEFAULT 0,
          total_input_tokens INTEGER NOT NULL DEFAULT 0,
          total_cache_read_tokens INTEGER NOT NULL DEFAULT 0,
          total_cache_create_tokens INTEGER NOT NULL DEFAULT 0,
          total_output_tokens INTEGER NOT NULL DEFAULT 0,
          tool_call_count INTEGER NOT NULL DEFAULT 0,
          recall_turn_count INTEGER NOT NULL DEFAULT 0,
          first_turn_at REAL,
          last_turn_at REAL,
          updated_at REAL NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_session_stats_project ON session_stats(project);
        CREATE TABLE IF NOT EXISTS turn_metrics(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          session_id TEXT NOT NULL,
          project TEXT NOT NULL,
          turn_idx INTEGER NOT NULL,
          user_timestamp REAL,
          tool_call_count INTEGER DEFAULT 0,
          had_recall INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_turn_metrics_session ON turn_metrics(session_id);
        CREATE TABLE IF NOT EXISTS key_vectors(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          memory_id TEXT NOT NULL,
          key_type TEXT NOT NULL,
          key_text TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_key_mem ON key_vectors(memory_id);
        CREATE VIRTUAL TABLE IF NOT EXISTS vec_keys USING vec0(embedding float[{self.dim}]);
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_keys USING fts5(
          key_id UNINDEXED, key_text, tokenize='porter unicode61');
        CREATE TABLE IF NOT EXISTS proxy_savings(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          timestamp REAL,
          agent TEXT,
          provider TEXT,
          session_id TEXT,
          tokens_before INTEGER,
          tokens_after INTEGER,
          content_types TEXT,
          passthrough INTEGER DEFAULT 0,
          upstream_input_tokens INTEGER,
          upstream_cache_read_tokens INTEGER,
          upstream_output_tokens INTEGER,
          upstream_cache_creation_tokens INTEGER,
          ledger_key TEXT
        );
        CREATE TABLE IF NOT EXISTS ccr_blobs(
          id TEXT PRIMARY KEY,
          text TEXT NOT NULL,
          content_type TEXT,
          byte_len INTEGER,
          created_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_ccr_created ON ccr_blobs(created_at);
        """)
        self.db.commit()

    def _check_dim(self, dim: int):
        row = self.db.execute("SELECT value FROM meta WHERE key='dim'").fetchone()
        if row is None:
            self.db.execute("INSERT INTO meta(key, value) VALUES('dim', ?)", (str(dim),))
            self.db.commit()
        elif int(row["value"]) != dim:
            raise SystemExit(
                f"Embedding dimension mismatch: database was created with dim={row['value']} "
                f"but current embedder has dim={dim}. Use the same embedder or re-ingest."
            )

    def _migrate_quality_decay(self):
        """Add last_decayed_at column to memory_quality if missing."""
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(memory_quality)").fetchall()]
        if "last_decayed_at" not in cols:
            try:
                self.db.execute("ALTER TABLE memory_quality ADD COLUMN last_decayed_at REAL")
                self.db.commit()
            except Exception:
                pass

    def _migrate_negative_count(self):
        """Add negative_count column to memory_quality if missing."""
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(memory_quality)").fetchall()]
        if "negative_count" not in cols:
            try:
                self.db.execute(
                    "ALTER TABLE memory_quality ADD COLUMN negative_count INTEGER DEFAULT 0")
                self.db.commit()
            except Exception:
                pass

    def _migrate_quality_range(self):
        """Rewrite quality scores that fall outside [0, 1].

        Databases written before the range was enforced hold scores as high as
        157, because the counters feeding them could exceed the recall count.
        Recomputing from the counts also restores the neutral prior wherever
        those counts are self-contradictory. Read-side clamping already keeps
        such a database safe; this makes the stored values honest as well.
        """
        try:
            rows = self.db.execute(
                "SELECT artifact_id, recall_count, use_count, negative_count "
                "FROM memory_quality WHERE quality_score < 0 OR quality_score > 1"
            ).fetchall()
        except sqlite3.Error:
            return
        if not rows:
            return
        try:
            for row in rows:
                self.db.execute(
                    "UPDATE memory_quality SET quality_score=? WHERE artifact_id=?",
                    (round(quality_from_counts(row["recall_count"], row["use_count"],
                                               row["negative_count"]), 3),
                     row["artifact_id"]))
            self.db.commit()
        except sqlite3.Error:
            pass

    def _migrate_attribute_unknown_savings(self):
        """Relabel ledger rows written before the proxy could identify its caller.

        A proxy never observes who dialled it, only what the request carries.
        Until path prefixes and the x-agent header existed, every row landed
        under "unknown" -- 534 of them on the development machine, all on the
        anthropic protocol, inside one two-day window that closes minutes after
        per-agent routing shipped. Those rows are not a live blind spot, they
        are a fossil, and they render as an agent tile claiming a 75.9% saving
        off twenty requests.

        The relabel reuses the proxy's own inference rule rather than a second
        guess: where the config names exactly one enabled agent on a protocol,
        the attribution is unambiguous. Where it names none or several,
        "unknown" is the honest answer and the rows are left alone.
        """
        try:
            providers = [
                r["provider"] for r in self.db.execute(
                    "SELECT DISTINCT provider FROM proxy_savings WHERE agent='unknown'"
                ).fetchall() if r["provider"]
            ]
        except sqlite3.Error:
            return
        if not providers:
            return
        try:
            from memor.proxy.upstream import infer_agent_from_config
        except Exception:
            return
        for provider in providers:
            try:
                agent = infer_agent_from_config(provider)
            except Exception:
                continue
            if not agent or agent == "unknown":
                continue
            try:
                self.db.execute(
                    "UPDATE proxy_savings SET agent=? WHERE agent='unknown' AND provider=?",
                    (agent, provider))
                self.db.commit()
            except sqlite3.Error:
                pass

    def _migrate_recall_conversation(self):
        """Add conversation_key to recall_log if missing.

        The proxy and the episode meter share no session identifier, so recalls
        served by the proxy could not be attributed to the episodes they
        belonged to. This column carries a key both sides derive independently.
        """
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(recall_log)").fetchall()]
        if "conversation_key" not in cols:
            try:
                self.db.execute("ALTER TABLE recall_log ADD COLUMN conversation_key TEXT")
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_recall_conversation "
                    "ON recall_log(conversation_key)")
                self.db.commit()
            except Exception:
                pass

    def _migrate_repair_impossible_counts(self):
        """Clear use/rejection counts that exceed the recalls that produced them.

        The old analyzer attributed usage by time window over a mutable
        ``last_recalled`` column, so a long session credited every artifact in
        the project. One row here reached 2,180 uses and 1,770 rejections
        against 40 recalls -- numbers that describe the bug, not the memory.

        ``recall_count`` is kept: it came from a single increment per recall and
        is sound. The fabricated columns reset to zero and the score returns to
        the neutral prior, which reads honestly as "recalled this often, no
        verdict either way". Scoring these as (0 uses / 40 recalls) would be a
        near-zero penalty for memories nobody has judged yet.
        """
        try:
            rows = self.db.execute(
                "SELECT artifact_id, recall_count FROM memory_quality "
                "WHERE use_count > recall_count OR negative_count > recall_count"
            ).fetchall()
        except sqlite3.Error:
            return
        if not rows:
            return
        try:
            for row in rows:
                self.db.execute(
                    "UPDATE memory_quality SET use_count=0, negative_count=0, "
                    "quality_score=? WHERE artifact_id=?",
                    (NEUTRAL_QUALITY, row["artifact_id"]))
            self.db.commit()
        except sqlite3.Error:
            pass

    def _migrate_cache_creation_tokens(self):
        """Add upstream_cache_creation_tokens to ledgers that predate it.

        Without it, a request that busted the prompt cache is indistinguishable
        from one that never used caching: both report a cache read of zero. The
        distinction is the whole question compression has to answer, since
        rewriting a cached prefix converts cheap cache reads into full-price
        cache writes.
        """
        cols = [r[1] for r in self.db.execute(
            "PRAGMA table_info(proxy_savings)").fetchall()]
        if "upstream_cache_creation_tokens" not in cols:
            try:
                self.db.execute(
                    "ALTER TABLE proxy_savings "
                    "ADD COLUMN upstream_cache_creation_tokens INTEGER")
                self.db.commit()
            except sqlite3.Error:
                pass

    def _migrate_experiment_arm(self):
        """Add the holdout arm to ledgers that predate the experiment.

        NULL has to stay distinguishable from the compressed arm. A row written
        before the holdout existed is not evidence about it, and counting those
        as treatment would compare years of ordinary traffic against a handful
        of controls and call the difference an effect.
        """
        cols = [r[1] for r in self.db.execute(
            "PRAGMA table_info(proxy_savings)").fetchall()]
        if "experiment_arm" not in cols:
            try:
                self.db.execute(
                    "ALTER TABLE proxy_savings ADD COLUMN experiment_arm TEXT")
                self.db.commit()
            except sqlite3.Error:
                pass

    def _migrate_savings_model(self):
        """Add the model a saving was made against.

        A token saved is worth what the model it was sent to charges for it,
        and prices differ more than tenfold across models. Without the model a
        dollar figure can only be one flat guess. NULL means "not recorded":
        rows from before this column are priced at the dashboard's flat rate,
        never assigned a model after the fact.
        """
        cols = [r[1] for r in self.db.execute(
            "PRAGMA table_info(proxy_savings)").fetchall()]
        if "model" not in cols:
            try:
                self.db.execute("ALTER TABLE proxy_savings ADD COLUMN model TEXT")
                self.db.commit()
            except sqlite3.Error:
                pass

    def _migrate_ledger_key(self):
        """Add idempotency key so hook retries do not inflate savings.

        PostToolUse can fire more than once for the same tool result. Without a
        unique key those retries land as separate ledger rows and the hero
        counts the same saving three to seven times.

        The unique index lives here, not in ``_init_schema``. On an existing DB
        ``CREATE TABLE IF NOT EXISTS`` is a no-op, so putting the index in the
        schema script tried to index a column that only this migration adds.
        """
        cols = [r[1] for r in self.db.execute(
            "PRAGMA table_info(proxy_savings)").fetchall()]
        if "ledger_key" not in cols:
            try:
                self.db.execute(
                    "ALTER TABLE proxy_savings ADD COLUMN ledger_key TEXT")
                self.db.commit()
            except sqlite3.Error:
                pass
        try:
            self.db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_proxy_savings_ledger_key "
                "ON proxy_savings(ledger_key) WHERE ledger_key IS NOT NULL")
            self.db.commit()
        except sqlite3.Error:
            pass

    def _migrate_dedupe_hook_savings(self):
        """One-shot collapse of duplicate hook rows written before ledger_key.

        Fingerprint is (agent, session, before, after, second). That matches the
        observed failure mode — identical rows stamped in the same second —
        without collapsing two real compressions of the same size minutes apart.
        """
        row = self.db.execute(
            "SELECT value FROM meta WHERE key='hook_ledger_deduped'").fetchone()
        if row is not None:
            return
        try:
            self.db.execute("""
                DELETE FROM proxy_savings
                WHERE provider = 'hook'
                  AND id NOT IN (
                    SELECT MIN(id) FROM proxy_savings
                    WHERE provider = 'hook'
                    GROUP BY agent,
                             IFNULL(session_id, ''),
                             tokens_before,
                             tokens_after,
                             CAST(timestamp AS INTEGER)
                  )
            """)
            self.db.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('hook_ledger_deduped', '1')")
            self.db.commit()
        except sqlite3.Error:
            pass

    def _migrate_recall_agent(self):
        """Add agent column to recall_log if missing."""
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(recall_log)").fetchall()]
        if "agent" not in cols:
            try:
                self.db.execute("ALTER TABLE recall_log ADD COLUMN agent TEXT DEFAULT 'claude'")
                self.db.commit()
            except Exception:
                pass

    def _migrate_key_vectors(self):
        """Create key_vectors/vec_keys/fts_keys on DBs created before Project 1.
        _init_schema already creates them for new DBs; this is a no-op then."""
        self.db.executescript(f"""
        CREATE TABLE IF NOT EXISTS key_vectors(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          memory_id TEXT NOT NULL, key_type TEXT NOT NULL, key_text TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_key_mem ON key_vectors(memory_id);
        CREATE VIRTUAL TABLE IF NOT EXISTS vec_keys USING vec0(embedding float[{self.dim}]);
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_keys USING fts5(
          key_id UNINDEXED, key_text, tokenize='porter unicode61');
        """)
        self.db.commit()

    def _migrate_disputes_and_validity(self):
        """Soft temporal disputes + derived validity (idempotent on orphans).

        Earlier shelved work left empty ``disputes`` / ``validity`` on some
        machines. CREATE IF NOT EXISTS and ADD COLUMN only-if-missing keep those
        opens safe.
        """
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS disputes(
              disputed_id TEXT NOT NULL,
              disputer_id TEXT NOT NULL,
              created_at REAL NOT NULL,
              affirmations INTEGER NOT NULL DEFAULT 0,
              dormant INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY(disputed_id, disputer_id));
            CREATE INDEX IF NOT EXISTS idx_disputes_disputed ON disputes(disputed_id);
            CREATE INDEX IF NOT EXISTS idx_disputes_disputer ON disputes(disputer_id);
        """)
        self.db.commit()
        cols = [r[1] for r in self.db.execute(
            "PRAGMA table_info(memory_quality)").fetchall()]
        if "validity" not in cols:
            try:
                self.db.execute(
                    "ALTER TABLE memory_quality ADD COLUMN validity REAL DEFAULT 1.0")
                self.db.commit()
            except sqlite3.Error:
                pass

    def add_dispute(self, disputed_id: str, disputer_id: str,
                    created_at: float | None = None) -> bool:
        """Insert a dispute edge. Returns True if a new row was written."""
        import time as _time
        if disputed_id == disputer_id:
            return False
        ts = _time.time() if created_at is None else created_at
        cur = self.db.execute(
            "INSERT OR IGNORE INTO disputes"
            "(disputed_id, disputer_id, created_at, affirmations, dormant) "
            "VALUES(?,?,?,0,0)",
            (disputed_id, disputer_id, ts),
        )
        self.db.commit()
        return cur.rowcount > 0

    def active_disputers(self, disputed_id: str, *, _seen: set[str] | None = None) -> list[str]:
        """Disputer ids that still count against ``disputed_id``.

        A disputer is inactive when its row is dormant or the disputer is itself
        actively disputed (transitivity). ``_seen`` breaks cycles.
        """
        seen = _seen if _seen is not None else set()
        if disputed_id in seen:
            return []
        seen.add(disputed_id)
        rows = self.db.execute(
            "SELECT disputer_id FROM disputes "
            "WHERE disputed_id=? AND dormant=0",
            (disputed_id,),
        ).fetchall()
        active: list[str] = []
        for r in rows:
            mid = r["disputer_id"]
            # If M is itself disputed by someone active, M does not count.
            if self.active_disputers(mid, _seen=seen):
                continue
            active.append(mid)
        return active

    def recompute_validity(self, artifact_id: str) -> float:
        """Derive validity from active disputers; persist on memory_quality."""
        from memor.supersession import validity_from_active_count
        n = len(self.active_disputers(artifact_id))
        val = validity_from_active_count(n)
        self.db.execute(
            "INSERT INTO memory_quality(artifact_id, recall_count, use_count, "
            "negative_count, quality_score, validity) VALUES(?,0,0,0,?,?) "
            "ON CONFLICT(artifact_id) DO UPDATE SET validity=excluded.validity",
            (artifact_id, NEUTRAL_QUALITY, val),
        )
        self.db.commit()
        return val

    def get_validity(self, artifact_id: str) -> float:
        row = self.db.execute(
            "SELECT validity FROM memory_quality WHERE artifact_id=?",
            (artifact_id,),
        ).fetchone()
        if row is None or row["validity"] is None:
            return 1.0
        return float(row["validity"])

    def get_quality_and_validity(
        self, artifact_ids: list[str]
    ) -> dict[str, tuple[float, float]]:
        """Batch quality + validity; missing ids → (neutral, 1.0)."""
        ids = list(artifact_ids)
        if not ids:
            return {}
        qmarks = ",".join("?" * len(ids))
        rows = self.db.execute(
            f"SELECT artifact_id, quality_score, validity FROM memory_quality "
            f"WHERE artifact_id IN ({qmarks})",
            ids,
        ).fetchall()
        out = {
            r["artifact_id"]: (
                clamp_quality(r["quality_score"]),
                1.0 if r["validity"] is None else float(r["validity"]),
            )
            for r in rows
        }
        for aid in ids:
            out.setdefault(aid, (NEUTRAL_QUALITY, 1.0))
        return out

    def affirm_dispute_on_use(self, artifact_id: str) -> None:
        """Bump affirmations on the newest active dispute; dormancy at threshold."""
        from memor.supersession import AFFIRMATION_DORMANT_AT
        row = self.db.execute(
            "SELECT disputer_id, affirmations FROM disputes "
            "WHERE disputed_id=? AND dormant=0 "
            "ORDER BY created_at DESC LIMIT 1",
            (artifact_id,),
        ).fetchone()
        if row is None:
            return
        new_aff = int(row["affirmations"] or 0) + 1
        dormant = 1 if new_aff >= AFFIRMATION_DORMANT_AT else 0
        self.db.execute(
            "UPDATE disputes SET affirmations=?, dormant=? "
            "WHERE disputed_id=? AND disputer_id=?",
            (new_aff, dormant, artifact_id, row["disputer_id"]),
        )
        self.db.commit()
        self.recompute_validity(artifact_id)

    def _migrate_fts(self):
        """One-time backfill of the FTS index for databases created before
        lexical search existed. Runs only when artifacts exist but the index is
        empty, so it's a no-op on every subsequent open."""
        has_artifacts = self.db.execute("SELECT 1 FROM artifacts LIMIT 1").fetchone()
        if not has_artifacts:
            return
        has_fts = self.db.execute("SELECT 1 FROM fts_artifacts LIMIT 1").fetchone()
        if has_fts:
            return
        self.rebuild_fts()

    def artifact_ids_present(self, ids: list[str]) -> set[str]:
        """Return the subset of ``ids`` that already exist in the artifacts table.

        Used by ingest to skip re-embedding content-hashed chunks that have not
        changed. Batching matters: a long Claude transcript can produce hundreds
        of ids, and a per-id EXISTS round-trip was part of what kept the daemon
        pegged at high CPU.
        """
        if not ids:
            return set()
        found: set[str] = set()
        # SQLite caps variables; chunk large id lists.
        chunk = 500
        for i in range(0, len(ids), chunk):
            part = ids[i:i + chunk]
            qmarks = ",".join("?" * len(part))
            rows = self.db.execute(
                f"SELECT id FROM artifacts WHERE id IN ({qmarks})", part
            ).fetchall()
            found.update(r["id"] if hasattr(r, "keys") else r[0] for r in rows)
        return found

    def correct_late_dates(self, artifacts: list[Artifact]) -> int:
        """Move stored artifacts back to an earlier date their source states.

        Codex and jcode chunks were once stamped with the file's mtime, so a
        months-old message ranked as new. Ingest skips ids it already holds,
        which would leave those dates wrong for good. Only ever moves a date
        earlier: the mtime fallback is always the later of the two, so it can
        never overwrite a real timestamp.
        """
        cur = self.db.executemany(
            "UPDATE artifacts SET created_at=? WHERE id=? AND created_at > ?",
            [(a.created_at, a.id, a.created_at + 1.0)
             for a in artifacts if a.created_at > 0])
        self.db.commit()
        return cur.rowcount

    def add_artifacts(self, artifacts: list[Artifact], vectors: list[list[float]]) -> None:
        cur = self.db.cursor()
        for a, v in zip(artifacts, vectors):
            # INSERT OR REPLACE deletes the old row and inserts a new one, which
            # assigns a *new* rowid. The vec index is keyed by rowid with no
            # foreign key, so the previous embedding was orphaned and left
            # behind: re-ingesting the same session grew vec_artifacts without
            # bound, and a reused rowid then collided with a stale vector and
            # failed the primary key, losing the whole batch. Clearing the old
            # rowid's vector before the write keeps the two tables in step.
            old = cur.execute("SELECT rowid FROM artifacts WHERE id=?", (a.id,)).fetchone()
            if old:
                cur.execute("DELETE FROM vec_artifacts WHERE rowid=?", (old[0],))
            cur.execute(
              "INSERT OR REPLACE INTO artifacts(id,kind,project,source,text,token_count,created_at,meta,active,superseded_by)"
              " VALUES(?,?,?,?,?,?,?,?,1,NULL)",
              (a.id, a.kind, a.project, a.source, a.text, a.token_count, a.created_at, json.dumps(a.meta)))
            rowid = cur.execute("SELECT rowid FROM artifacts WHERE id=?", (a.id,)).fetchone()[0]
            # A rowid freed by an earlier delete can be handed to this artifact
            # while a stale embedding still occupies it, so clear by the rowid
            # actually being written rather than trusting the lookup above.
            cur.execute("DELETE FROM vec_artifacts WHERE rowid=?", (rowid,))
            cur.execute("INSERT INTO vec_artifacts(rowid, embedding) VALUES(?,?)",
                        (rowid, _serialize(v)))
            cur.execute("DELETE FROM fts_artifacts WHERE id=?", (a.id,))
            cur.execute("INSERT INTO fts_artifacts(id, text) VALUES(?,?)", (a.id, a.text))
        self.db.commit()

    def add_edge(self, src_id: str, dst_id: str, type: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO edges(src_id,dst_id,type) VALUES(?,?,?)",
                        (src_id, dst_id, type))
        self.db.commit()

    def _row_to_artifact(self, r) -> Artifact:
        return Artifact(id=r["id"], kind=r["kind"], project=r["project"], source=r["source"],
                        text=r["text"], token_count=r["token_count"], created_at=r["created_at"],
                        meta=json.loads(r["meta"]))

    # sqlite-vec caps the KNN `k` parameter at this value.
    _VEC_KNN_LIMIT = 4096

    def _nearest_in_scope(self, vec_table: str, vector: list[float], want: int,
                          eligible, scan, key) -> list[tuple[float, object]]:
        """The ``want`` nearest vectors that pass a scope, exactly.

        ``vec0`` can only answer "nearest N across the whole table", and the
        scope is applied afterwards. Taking a fixed N and filtering, as this
        store used to, asks "which of the global nearest N are mine": a project
        sharing the store with a larger or closer one got fewer than ``want``,
        and could get none at all, so adding unrelated projects changed this
        one's results.

        The first ``want`` eligible rows of the global ranking *are* the scoped
        top ``want``: nothing eligible can sit closer without appearing first.
        So the global pass is exact whenever it yields enough, or whenever it
        returned the whole table. Otherwise it is widened, and past sqlite-vec's
        KNN cap the answer comes from an exact scan over the eligible rows only,
        whose cost is the size of the scope rather than of the store.

        ``eligible(rowids)`` returns the in-scope rows among those vector
        rowids, each carrying a ``vrid`` column; ``scan(blob, want)`` returns
        in-scope rows ordered by a ``distance`` column; ``key(row)`` names the
        result a row counts towards, for tables with several vectors per result.
        Returns ``(l2_distance, row)`` pairs, nearest first.
        """
        if want <= 0:
            return []
        blob = _serialize(vector)
        fetch = min(max(want * 20, 200), self._VEC_KNN_LIMIT)
        while True:
            knn = self.db.execute(
                f"SELECT rowid, distance FROM {vec_table} "
                "WHERE embedding MATCH ? AND k = ?", (blob, fetch)).fetchall()
            dist = {r[0]: float(r[1]) for r in knn}
            rows = eligible(list(dist)) if dist else []
            ranked = sorted(((dist[r["vrid"]], r) for r in rows), key=lambda t: t[0])
            if len(knn) < fetch or len({key(r) for _, r in ranked}) >= want:
                return ranked
            if fetch >= self._VEC_KNN_LIMIT:
                break
            fetch = min(fetch * 4, self._VEC_KNN_LIMIT)
        return [(float(r["distance"]), r) for r in scan(blob, want)]

    def search(self, vector: list[float], scope: Scope, k: int) -> list[tuple[Artifact, float]]:
        """Nearest artifacts in scope, as ``(artifact, cosine)`` best first.

        Every scope condition, kind included, is applied before the top k is
        taken. Filtering kind after a slice asks "of the global top k, which
        are of this kind", which for a minority kind is usually none.
        """
        from memor.retrieve.similarity import l2_to_cosine
        where, params = _scope_where(scope)

        def eligible(rowids):
            return self.db.execute(f"""
              SELECT a.*, a.rowid AS vrid FROM artifacts a
              WHERE a.rowid IN (SELECT value FROM json_each(?)) AND {where}
            """, (json.dumps(rowids), *params)).fetchall()

        def scan(blob, want):
            return self.db.execute(f"""
              SELECT a.*, vec_distance_l2(v.embedding, ?) AS distance
              FROM artifacts a JOIN vec_artifacts v ON v.rowid = a.rowid
              WHERE {where}
              ORDER BY distance ASC LIMIT ?
            """, (blob, *params, want)).fetchall()

        ranked = self._nearest_in_scope(
            "vec_artifacts", vector, k, eligible, scan, key=lambda r: r["id"])
        return [(self._row_to_artifact(r), l2_to_cosine(d)) for d, r in ranked[:k]]

    def vectors_for(self, artifact_ids: list[str]) -> dict[str, list[float]]:
        """Embeddings for the given artifacts, for redundancy-aware selection.

        Joins through ``artifacts.rowid``, which is what vec_artifacts is keyed
        on. Returns whatever it can: a missing vector costs a candidate its
        redundancy check, not its place in the ranking.
        """
        ids = list(artifact_ids)
        if not ids:
            return {}
        out: dict[str, list[float]] = {}
        marks = ",".join("?" * len(ids))
        try:
            rows = self.db.execute(
                f"SELECT a.id AS id, v.embedding AS embedding "
                f"FROM artifacts a JOIN vec_artifacts v ON v.rowid = a.rowid "
                f"WHERE a.id IN ({marks})", ids).fetchall()
        except sqlite3.Error:
            return {}
        for row in rows:
            blob = row["embedding"]
            if not blob:
                continue
            try:
                out[row["id"]] = list(struct.unpack("%sf" % (len(blob) // 4), blob))
            except (struct.error, TypeError):
                continue
        return out

    def rebuild_fts(self) -> int:
        """Backfill the FTS index from the artifacts table. Idempotent — used to
        index databases created before lexical search existed. Returns the row
        count indexed."""
        cur = self.db.cursor()
        cur.execute("DELETE FROM fts_artifacts")
        cur.execute("INSERT INTO fts_artifacts(id, text) SELECT id, text FROM artifacts")
        n = self.db.execute("SELECT COUNT(*) AS c FROM fts_artifacts").fetchone()["c"]
        self.db.commit()
        return n

    def rebuild_vec_index(self, embedder, vacuum: bool = True) -> dict:
        import time as _time
        start = _time.time()
        chunk_count_before = self.db.execute(
            "SELECT COUNT(*) as c FROM vec_artifacts_chunks").fetchone()["c"]

        rows = self.db.execute(
            "SELECT id, text, rowid FROM artifacts WHERE active=1"
        ).fetchall()
        texts = [r["text"] for r in rows]
        rowids = [r["rowid"] for r in rows]

        if texts:
            vectors = embedder.embed(texts)
        else:
            vectors = []

        self.db.execute("DROP TABLE IF EXISTS vec_artifacts")
        chunk_size = _choose_chunk_size(len(rows))
        self.db.execute(
            f"CREATE VIRTUAL TABLE vec_artifacts USING vec0("
            f"embedding float[{self.dim}], chunk_size={chunk_size})")

        cur = self.db.cursor()
        for rowid, vec in zip(rowids, vectors):
            cur.execute("INSERT INTO vec_artifacts(rowid, embedding) VALUES(?,?)",
                        (rowid, _serialize(vec)))
        self.db.commit()

        if vacuum:
            self.db.execute("VACUUM")

        chunk_count_after = self.db.execute(
            "SELECT COUNT(*) as c FROM vec_artifacts_chunks").fetchone()["c"]
        elapsed = round((_time.time() - start) * 1000, 1)

        return {
            "before_chunks": chunk_count_before,
            "after_chunks": chunk_count_after,
            "vectors_reindexed": len(rows),
            "chunk_size": chunk_size,
            "duration_ms": elapsed,
        }

    #: A term matching more than this share of the corpus contributes almost no
    #: ranking signal and costs a great deal: OR-combining "the", which matches
    #: 91% of a real 28,682-artifact store, forces BM25 to score nearly every
    #: document to return eight. Swept against real queries, every ceiling from
    #: 90% down to 40% returned byte-identical top-8; 30% started changing
    #: results, so 50% sits in the middle of the safe range rather than at its
    #: edge.
    _LEXICAL_DF_CEILING = 0.50

    #: Below this the corpus is too small for document frequency to mean
    #: anything, and the scan is fast regardless.
    _LEXICAL_MIN_CORPUS = 500

    def _selective_terms(self, terms: list[str]) -> list[str]:
        """Drop terms so common they only add work.

        Never returns empty: a query made entirely of common words still has to
        match on something, and a silent no-op is worse than a slow query.

        Document frequencies are cached per term. Measured without the cache
        the lookups cost as much as the ranking they save -- 76.1 ms before,
        74.8 ms after, which is not a fix -- because each one is itself an FTS
        MATCH over the same index. Cached, the cost falls to a dict hit on
        every repeat of a common word, which is what common words are.
        """
        total = self._corpus_size()
        if total is None:
            return terms
        if total < self._LEXICAL_MIN_CORPUS:
            return terms

        ceiling = total * self._LEXICAL_DF_CEILING
        kept = []
        for term in terms:
            count = self._document_frequency(term)
            if count is None:
                kept.append(term)  # unparseable for FTS; let the main query decide
                continue
            if count <= ceiling:
                kept.append(term)
        return kept or terms

    def _document_frequency(self, term: str) -> int | None:
        """How many indexed artifacts contain this term, memoised.

        The cache is per-connection and never invalidated. Document frequency
        moves slowly relative to a process lifetime, and the value is only used
        to decide whether a term is worth searching on -- being a few hundred
        documents out of date cannot change that verdict for a term anywhere
        near the threshold.
        """
        cached = self._df_cache.get(term)
        if cached is not None:
            return cached
        try:
            count = self.db.execute(
                "SELECT COUNT(*) c FROM fts_artifacts WHERE fts_artifacts MATCH ?",
                (term,)).fetchone()["c"]
        except sqlite3.Error:
            return None
        if len(self._df_cache) < self._DF_CACHE_MAX:
            self._df_cache[term] = count
        return count

    def _corpus_size(self) -> int | None:
        """Indexed artifact count, memoised.

        ``COUNT(*)`` over an FTS5 table is a full scan, so asking once per
        query put the cost back that dropping common terms had removed. Like
        the term frequencies this only decides whether a term is worth
        searching, so a slightly stale count cannot change the outcome.
        """
        if self._corpus_size_cache is None:
            try:
                self._corpus_size_cache = self.db.execute(
                    "SELECT COUNT(*) c FROM fts_artifacts").fetchone()["c"]
            except sqlite3.Error:
                return None
        return self._corpus_size_cache

    def search_lexical(self, query: str, scope: Scope, k: int) -> list[tuple[Artifact, float]]:
        """Lexical BM25 search over artifact text via FTS5. Returns
        (artifact, bm25_score) ordered best-first (lower bm25 = better match).
        Terms are OR-combined so partial matches still surface — the dense
        channel handles semantics, this channel recovers exact terms.

        Terms matching most of the corpus are dropped first. They carry almost
        no BM25 signal and dominate the cost, because OR pulls their entire
        posting list into the ranking. On a real store this was the single
        largest component of recall latency: 167 ms of a 296 ms query.
        """
        terms = re.findall(r"[A-Za-z0-9_]+", query.lower())
        if not terms:
            return []
        match = " OR ".join(self._selective_terms(terms))
        return self._lexical_match(match, scope, k)

    #: An identifier found in more than this share of the corpus no longer
    #: picks anything out (``README.md``, ``main.py``), so it is not searched.
    _IDENTIFIER_DF_SHARE = 0.01
    #: Floor for that ceiling, so a young store can still match an identifier
    #: that a handful of its documents share.
    _IDENTIFIER_DF_MIN = 25

    def search_identifiers(self, query: str, scope: Scope, k: int) -> list[tuple[Artifact, float]]:
        """Artifacts containing a rare identifier from ``query`` verbatim.

        The lexical channel for when dense similarity found nothing: see
        :mod:`memor.retrieve.identifiers`. Plain words are never searched here.
        """
        from memor.retrieve.identifiers import identifier_phrases
        phrases = identifier_phrases(query)
        if not phrases:
            return []
        total = self._corpus_size() or 0
        ceiling = max(self._IDENTIFIER_DF_MIN, total * self._IDENTIFIER_DF_SHARE)
        rare = []
        for phrase in phrases:
            df = self._document_frequency(phrase)
            if df and df <= ceiling:
                rare.append(phrase)
        if not rare:
            return []
        return self._lexical_match(" OR ".join(rare), scope, k)

    def _lexical_match(self, match: str, scope: Scope, k: int) -> list[tuple[Artifact, float]]:
        """Run an FTS5 MATCH expression within scope, best BM25 first."""
        where, params = _scope_where(scope)
        rows = self.db.execute(f"""
          SELECT a.*, bm25(fts_artifacts) AS bm25_rank
          FROM fts_artifacts f JOIN artifacts a ON a.id = f.id
          WHERE fts_artifacts MATCH ? AND {where}
          ORDER BY bm25_rank ASC LIMIT ?
        """, (match, *params, k)).fetchall()
        return [(self._row_to_artifact(r), float(r["bm25_rank"])) for r in rows]

    def add_keys(self, memory_id: str, keys: list[tuple[str, str]],
                 vectors: list[list[float]]) -> None:
        cur = self.db.cursor()
        for (ktype, ktext), v in zip(keys, vectors):
            cur.execute(
                "INSERT INTO key_vectors(memory_id, key_type, key_text) VALUES(?,?,?)",
                (memory_id, ktype, ktext))
            kid = cur.lastrowid
            cur.execute("INSERT INTO vec_keys(rowid, embedding) VALUES(?,?)",
                        (kid, _serialize(v)))
            cur.execute("INSERT INTO fts_keys(key_id, key_text) VALUES(?,?)",
                        (kid, ktext))
        self.db.commit()

    def _key_candidates(self, vector: list[float], scope: Scope, want: int,
                        extra: str = "") -> list[tuple[str, float]]:
        """Nearest memories by key vector within scope: ``(memory_id, cosine)``.

        A memory has several keys, so ``want`` counts distinct memories and
        each keeps its best key. ``extra`` is an additional SQL condition on
        ``key_vectors kv``.
        """
        from memor.retrieve.similarity import l2_to_cosine
        where, params = _scope_where(scope)

        def eligible(rowids):
            return self.db.execute(f"""
              SELECT kv.memory_id AS mid, kv.id AS vrid
              FROM key_vectors kv JOIN artifacts a ON a.id = kv.memory_id
              WHERE kv.id IN (SELECT value FROM json_each(?)) AND {where} {extra}
            """, (json.dumps(rowids), *params)).fetchall()

        def scan(blob, n):
            return self.db.execute(f"""
              SELECT kv.memory_id AS mid,
                     MIN(vec_distance_l2(v.embedding, ?)) AS distance
              FROM key_vectors kv JOIN artifacts a ON a.id = kv.memory_id
              JOIN vec_keys v ON v.rowid = kv.id
              WHERE {where} {extra}
              GROUP BY kv.memory_id ORDER BY distance ASC LIMIT ?
            """, (blob, *params, n)).fetchall()

        ranked = self._nearest_in_scope(
            "vec_keys", vector, want, eligible, scan, key=lambda r: r["mid"])
        best: dict[str, float] = {}
        for d, r in ranked:  # nearest first, so the first key seen is the best
            best.setdefault(r["mid"], l2_to_cosine(d))
        return list(best.items())[:want]

    def search_keys(self, vector: list[float], scope: Scope, k: int) -> list[tuple[str, float]]:
        return self._key_candidates(vector, scope, k)

    def search_keys_lexical(self, query: str, scope: Scope, k: int) -> list[tuple[str, float]]:
        """Lexical BM25 over key_text via fts_keys, resolved to memory_ids (best
        bm25 per memory). Mirrors search_lexical but for the key surface."""
        terms = re.findall(r"[A-Za-z0-9_]+", query.lower())
        if not terms:
            return []
        match = " OR ".join(terms)
        where, params = _scope_where(scope)
        rows = self.db.execute(f"""
          SELECT kv.memory_id AS mid, bm25(fts_keys) AS rank
          FROM fts_keys f JOIN key_vectors kv ON kv.id = f.key_id
          JOIN artifacts a ON a.id = kv.memory_id
          WHERE fts_keys MATCH ? AND {where}
          ORDER BY rank ASC
        """, (match, *params)).fetchall()
        best: dict[str, float] = {}
        for r in rows:
            mid = r["mid"]
            if mid not in best or r["rank"] < best[mid]:  # lower bm25 = better
                best[mid] = r["rank"]
        ranked = sorted(best.items(), key=lambda kv: kv[1])  # ascending bm25
        return ranked[:k]

    def delete_keys(self, memory_id: str) -> None:
        rows = self.db.execute(
            "SELECT id FROM key_vectors WHERE memory_id=?", (memory_id,)).fetchall()
        for r in rows:
            self.db.execute("DELETE FROM vec_keys WHERE rowid=?", (r["id"],))
            self.db.execute("DELETE FROM fts_keys WHERE key_id=?", (r["id"],))
        self.db.execute("DELETE FROM key_vectors WHERE memory_id=?", (memory_id,))
        self.db.commit()

    def count_keys(self) -> int:
        return self.db.execute("SELECT COUNT(*) AS c FROM key_vectors").fetchone()["c"]

    def find_similar_fact(self, vector: list[float], project: str,
                          threshold: float = 0.92) -> str | None:
        """An active memory in ``project`` whose fact key is at least
        ``threshold`` cosine to ``vector``, or None."""
        hits = self._key_candidates(vector, Scope(project=project), 1,
                                    extra="AND kv.key_type = 'fact'")
        if hits and hits[0][1] >= threshold:
            return hits[0][0]
        return None

    def neighbors(self, ids: list[str], types: list[str], hops: int = 1) -> list[Artifact]:
        qmarks_ids = ",".join("?" * len(ids))
        qmarks_types = ",".join("?" * len(types))
        rows = self.db.execute(f"""
          WITH RECURSIVE walk(id, depth) AS (
            SELECT dst_id, 1 FROM edges
              WHERE src_id IN ({qmarks_ids}) AND type IN ({qmarks_types})
            UNION
            SELECT e.dst_id, w.depth+1 FROM edges e JOIN walk w ON e.src_id = w.id
              WHERE w.depth < ? AND e.type IN ({qmarks_types})
          )
          SELECT DISTINCT a.* FROM artifacts a JOIN walk ON a.id = walk.id
          WHERE a.active = 1
        """, (*ids, *types, hops, *types)).fetchall()
        return [self._row_to_artifact(r) for r in rows]

    def _deactivate_artifact(self, artifact_id: str) -> None:
        row = self.db.execute(
            "SELECT rowid FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
        if row:
            self.db.execute("DELETE FROM vec_artifacts WHERE rowid=?", (row[0],))
            self.db.execute("DELETE FROM fts_artifacts WHERE id=?", (artifact_id,))

    def deactivate(self, artifact_id: str, superseded_by: str) -> None:
        self._deactivate_artifact(artifact_id)
        self.db.execute("UPDATE artifacts SET active=0, superseded_by=? WHERE id=?",
                        (superseded_by, artifact_id))
        self.add_edge(superseded_by, artifact_id, "supersedes")

    def recent(self, scope: Scope, k: int) -> list[Artifact]:
        """Return the k most recent active artifacts matching scope, ordered by created_at DESC."""
        rows = self.db.execute("""
          SELECT * FROM artifacts WHERE active = 1
            AND (? IS NULL OR project = ?)
            AND (? IS NULL OR created_at >= ?)
            AND (? IS NULL OR created_at <= ?)
          ORDER BY created_at DESC LIMIT ?
        """, (scope.project, scope.project, scope.since, scope.since,
              scope.until, scope.until, k)).fetchall()
        return [self._row_to_artifact(r) for r in rows]

    def save_eval_run(self, config: dict, metrics: dict) -> int:
        import time
        cur = self.db.execute("INSERT INTO eval_runs(created_at, config, metrics) VALUES(?,?,?)",
                              (time.time(), json.dumps(config), json.dumps(metrics)))
        self.db.commit()
        return cur.lastrowid

    def get_latest_eval(self, eval_type: str = "counterfactual") -> dict | None:
        row = self.db.execute(
            "SELECT * FROM eval_runs WHERE json_extract(config, '$.type') = ? "
            "ORDER BY created_at DESC LIMIT 1", (eval_type,)).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "config": json.loads(row["config"]),
            "metrics": json.loads(row["metrics"]),
        }

    def log_recall(self, project: str, query_preview: str, hits_count: int,
                   top_score: float, tokens_injected: int, latency_ms: float,
                   status: str, session_id: str = "",
                   agent: str = "claude", conversation_key: str = "") -> int | None:
        import time as _time
        cur = self.db.execute(
            "INSERT INTO recall_log(timestamp,project,query_preview,hits_count,"
            "top_score,tokens_injected,latency_ms,status,session_id,agent,"
            "conversation_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (_time.time(), project, query_preview[:100], hits_count, top_score,
             tokens_injected, latency_ms, status, session_id, agent,
             conversation_key))
        self.db.commit()
        return cur.lastrowid

    def log_recall_experiment(self, *, arm: str, project: str, query_preview: str,
                              hits_count: int, tokens_offered: int,
                              session_id: str = "", agent: str = "claude",
                              conversation_key: str = "") -> bool:
        """Record one prompt's arm in the recall holdout. Never raises.

        Kept apart from ``recall_log`` on purpose: see ``memor.recall_experiment``.
        ``tokens_offered`` is what recall had ready to inject, which for the
        withheld arm is what it *would* have cost. Returns False when the row
        could not be written, so a caller can decline to withhold a recall it
        cannot account for.
        """
        import time as _time
        try:
            self.db.execute(
                "INSERT INTO recall_experiment(timestamp,arm,agent,project,session_id,"
                "conversation_key,query_preview,hits_count,tokens_offered) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (_time.time(), arm, agent, project, session_id or "",
                 conversation_key or "", query_preview[:100], hits_count,
                 tokens_offered))
            self.db.commit()
            return True
        except sqlite3.Error:
            return False

    def load_recall_experiment(self) -> list[dict]:
        """Every holdout row, oldest first. Empty when the experiment never ran."""
        try:
            rows = self.db.execute(
                "SELECT timestamp, arm, agent, project, session_id, conversation_key, "
                "query_preview, hits_count, tokens_offered FROM recall_experiment "
                "ORDER BY timestamp").fetchall()
        except sqlite3.Error:
            return []
        return [dict(r) for r in rows]

    def record_recall_candidates(self, recall_id: int | None,
                                 artifact_ids: list[str]) -> None:
        """Note which artifacts a recall returned, pending a verdict.

        This is the row the old design lacked. Without it, "was this memory
        used" had to be answered by asking which artifacts were recalled
        *around the same time*, and ``last_recalled`` is a single mutable
        column — so on a session running for days the answer was "every
        artifact in the project". One artifact ended up credited with 2,180
        uses against 40 recalls.

        Never raises: this sits on the recall hot path.
        """
        if not recall_id or not artifact_ids:
            return
        import time as _time
        now = _time.time()
        try:
            self.db.executemany(
                "INSERT OR IGNORE INTO recall_outcomes"
                "(recall_id, artifact_id, outcome, created_at) VALUES(?,?,'pending',?)",
                [(recall_id, aid, now) for aid in artifact_ids])
            self.db.commit()
        except sqlite3.Error:
            pass

    def pending_outcomes(self, recall_ids: list[int]) -> list[dict]:
        """Artifacts awaiting a verdict for the given recalls."""
        if not recall_ids:
            return []
        qmarks = ",".join("?" * len(recall_ids))
        rows = self.db.execute(
            f"SELECT recall_id, artifact_id FROM recall_outcomes "
            f"WHERE outcome='pending' AND recall_id IN ({qmarks})", recall_ids).fetchall()
        return [{"recall_id": r["recall_id"], "artifact_id": r["artifact_id"]} for r in rows]

    def resolve_outcomes(self, verdicts: list[tuple[int, str, str, str]]) -> int:
        """Settle pending verdicts as (recall_id, artifact_id, outcome, evidence).

        Only pending rows are touched, so re-analysing a session cannot inflate
        anything — the idempotence the counter-incrementing design never had.
        """
        if not verdicts:
            return 0
        import time as _time
        now = _time.time()
        try:
            cur = self.db.executemany(
                "UPDATE recall_outcomes SET outcome=?, evidence=?, resolved_at=? "
                "WHERE recall_id=? AND artifact_id=? AND outcome='pending'",
                [(outcome, evidence, now, rid, aid)
                 for rid, aid, outcome, evidence in verdicts])
            self.db.commit()
        except sqlite3.Error:
            return 0
        affected = sorted({aid for _, aid, _, _ in verdicts})
        self.recompute_quality_from_outcomes(affected)
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else len(verdicts)

    def recompute_quality_from_outcomes(self, artifact_ids: list[str]) -> None:
        """Rebuild the counters as a view over the outcome ledger.

        Deriving rather than incrementing is what makes the invariant hold by
        construction: an artifact cannot be used more often than it was
        returned, because both numbers are counted from the same rows.
        """
        for aid in artifact_ids:
            try:
                row = self.db.execute(
                    "SELECT COUNT(*) AS returned,"
                    " SUM(outcome != 'pending') AS judged,"
                    " SUM(outcome='used') AS used,"
                    " SUM(outcome='rejected') AS rejected"
                    " FROM recall_outcomes WHERE artifact_id=?", (aid,)).fetchone()
            except sqlite3.Error:
                continue
            if not row or not row["returned"]:
                continue
            recalled = row["returned"]
            judged = row["judged"] or 0
            used = row["used"] or 0
            rejected = row["rejected"] or 0
            # Score off evidence, not exposure. Dividing by every appearance
            # would punish a memory for being retrieved before anyone had
            # looked at whether it helped — an unjudged memory knows nothing
            # about itself, so it gets the prior rather than a near-zero score.
            score = (quality_from_counts(judged, used, rejected) if judged
                     else NEUTRAL_QUALITY)
            try:
                self.db.execute(
                    "INSERT INTO memory_quality(artifact_id, recall_count, use_count,"
                    " negative_count, quality_score) VALUES(?,?,?,?,?)"
                    " ON CONFLICT(artifact_id) DO UPDATE SET"
                    "  recall_count=excluded.recall_count,"
                    "  use_count=excluded.use_count,"
                    "  negative_count=excluded.negative_count,"
                    "  quality_score=excluded.quality_score",
                    (aid, recalled, used, rejected, round(score, 3)))
            except sqlite3.Error:
                continue
        self.db.commit()

    def get_recall_stats(self) -> dict:
        r = self.db.execute("""
            SELECT COUNT(*) as total,
                   SUM(tokens_injected) as tokens,
                   AVG(latency_ms) as avg_latency,
                   SUM(CASE WHEN hits_count > 0 THEN 1 ELSE 0 END) as with_hits
            FROM recall_log
        """).fetchone()
        total = r["total"] or 0
        # A mean is the wrong summary for latency: one 135-second outlier in
        # this store drags the average to 1,254 ms while the median recall
        # takes 176 ms. Percentiles describe what a user actually waits for.
        latencies = [
            row["latency_ms"] for row in self.db.execute(
                "SELECT latency_ms FROM recall_log "
                "WHERE latency_ms IS NOT NULL AND status='ok' "
                "ORDER BY latency_ms")
        ]

        def _pct(fraction: float) -> float:
            if not latencies:
                return 0.0
            index = min(len(latencies) - 1, int(len(latencies) * fraction))
            return round(latencies[index], 1)

        return {
            "total_recalls": total,
            "total_tokens": r["tokens"] or 0,
            "avg_latency_ms": round(r["avg_latency"] or 0, 1),
            "p50_latency_ms": _pct(0.50),
            "p90_latency_ms": _pct(0.90),
            "hit_rate": round((r["with_hits"] or 0) / total, 3) if total > 0 else 0,
        }

    def get_project_stats(self) -> list[dict]:
        rows = self.db.execute("""
            SELECT project,
                   COUNT(*) as recalls,
                   SUM(tokens_injected) as tokens,
                   AVG(CASE WHEN hits_count > 0 THEN top_score END) as avg_score,
                   SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) as ok_count,
                   SUM(CASE WHEN status='no_hits' THEN 1 ELSE 0 END) as no_hits_count,
                   SUM(CASE WHEN status='extractive_only' THEN 1 ELSE 0 END) as extractive_count
            FROM recall_log
            GROUP BY project
            ORDER BY recalls DESC
        """).fetchall()
        return [dict(r) for r in rows]

    def get_agent_breakdown(self) -> list[dict]:
        rows = self.db.execute("""
            SELECT COALESCE(agent, 'claude') as agent,
                   COUNT(*) as recalls,
                   SUM(CASE WHEN hits_count > 0 THEN 1 ELSE 0 END) as hits,
                   AVG(latency_ms) as avg_latency
            FROM recall_log
            GROUP BY COALESCE(agent, 'claude')
            ORDER BY recalls DESC
        """).fetchall()
        return [dict(r) for r in rows]

    def get_recent_recalls(
        self,
        limit: int = 50,
        project: str | None = None,
        agent: str | None = None,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list = []
        if project:
            clauses.append("project=?")
            params.append(project)
        if agent:
            clauses.append("COALESCE(agent, 'claude')=?")
            params.append(agent)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        rows = self.db.execute(
            f"SELECT * FROM recall_log{where} ORDER BY timestamp DESC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def get_recall_trend(self, days: int = 30, agent: str | None = None) -> list[dict]:
        clauses = ["timestamp >= unixepoch('now', ? || ' days')"]
        params: list = [f"-{days}"]
        if agent:
            clauses.append("COALESCE(agent, 'claude')=?")
            params.append(agent)
        where = " AND ".join(clauses)
        rows = self.db.execute(
            f"""
            SELECT date(timestamp, 'unixepoch', 'localtime') as day,
                   COUNT(*) as recalls,
                   SUM(CASE WHEN hits_count > 0 THEN 1 ELSE 0 END) as hits,
                   SUM(tokens_injected) as tokens,
                   AVG(CASE WHEN hits_count > 0 THEN top_score END) as avg_score
            FROM recall_log
            WHERE {where}
            GROUP BY day ORDER BY day
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def get_agent_stats(self, agent: str) -> dict:
        """Recall + proxy stats for a single agent desk pane."""
        row = self.db.execute(
            """
            SELECT COUNT(*) as recalls,
                   SUM(CASE WHEN hits_count > 0 THEN 1 ELSE 0 END) as hits,
                   AVG(latency_ms) as avg_latency,
                   SUM(tokens_injected) as tokens_injected
            FROM recall_log
            WHERE COALESCE(agent, 'claude')=?
            """,
            (agent,),
        ).fetchone()
        recalls = row["recalls"] or 0
        hits = row["hits"] or 0
        proxy_rows = self.get_proxy_savings_by_agent(days=30)
        proxy = next((p for p in proxy_rows if p.get("agent") == agent), None)
        return {
            "agent": agent,
            "recalls": recalls,
            "hits": hits,
            "hit_rate": round(hits / recalls, 3) if recalls else 0.0,
            "avg_latency_ms": round(row["avg_latency"] or 0, 1),
            "tokens_injected": row["tokens_injected"] or 0,
            "proxy": proxy,
        }

    def get_agent_contribution(self, agent: str) -> dict:
        """What an agent *wrote* into the store, as opposed to what it read.

        The desk panes only ever showed consumption -- recalls, hit rate,
        latency -- which cannot distinguish an agent that feeds the shared layer
        from one that only draws on it. That distinction is the product: Codex
        served 38 recalls while contributing nothing for months, and no panel on
        the dashboard could have shown it.

        ``meta.agent`` is the ingest-side label and ``source`` is the older one;
        Claude's chunks predate the meta field and carry ``source='claude_code'``,
        so both are consulted rather than migrating 24k rows.
        """
        aliases = {"claude": ("claude", "claude_code")}
        names = aliases.get(agent, (agent,))
        placeholders = ",".join("?" for _ in names)
        row = self.db.execute(
            f"""
            SELECT COUNT(*) AS chunks,
                   SUM(token_count) AS tokens,
                   COUNT(DISTINCT project) AS projects,
                   MAX(created_at) AS last_seen
            FROM artifacts
            WHERE active=1
              AND COALESCE(json_extract(meta, '$.agent'), source) IN ({placeholders})
            """,
            names,
        ).fetchone()
        projects = [
            dict(r)
            for r in self.db.execute(
                f"""
                SELECT project, COUNT(*) AS chunks, SUM(token_count) AS tokens
                FROM artifacts
                WHERE active=1
                  AND COALESCE(json_extract(meta, '$.agent'), source)
                      IN ({placeholders})
                GROUP BY project
                ORDER BY chunks DESC
                LIMIT 10
                """,
                names,
            ).fetchall()
        ]
        return {
            "chunks": row["chunks"] or 0,
            "tokens": row["tokens"] or 0,
            "projects": row["projects"] or 0,
            "last_seen": row["last_seen"] or 0,
            "by_project": projects,
        }

    def record_recall(self, artifact_ids: list[str]) -> None:
        import time as _time
        now = _time.time()
        for aid in artifact_ids:
            self.db.execute("""
                INSERT INTO memory_quality(artifact_id, recall_count, use_count, last_recalled, quality_score)
                VALUES(?, 1, 0, ?, 0.5)
                ON CONFLICT(artifact_id) DO UPDATE SET
                  recall_count = recall_count + 1,
                  last_recalled = ?
            """, (aid, now, now))
        self.db.commit()

    def record_usage(self, artifact_ids: list[str]) -> None:
        for aid in artifact_ids:
            self.db.execute("""
                UPDATE memory_quality SET use_count = use_count + 1 WHERE artifact_id = ?
            """, (aid,))
        self.db.commit()
        self._recompute_quality(artifact_ids)
        for aid in artifact_ids:
            try:
                self.affirm_dispute_on_use(aid)
            except Exception:
                pass

    def record_negative(self, artifact_ids: list[str]) -> None:
        for aid in artifact_ids:
            self.db.execute("""
                INSERT INTO memory_quality(artifact_id, recall_count, use_count, negative_count, quality_score)
                VALUES(?, 0, 0, 1, 0.5)
                ON CONFLICT(artifact_id) DO UPDATE SET
                  negative_count = negative_count + 1
            """, (aid,))
        self.db.commit()
        self._recompute_quality(artifact_ids)

    def _recompute_quality(self, artifact_ids: list[str]) -> None:
        for aid in artifact_ids:
            row = self.db.execute(
                "SELECT recall_count, use_count, negative_count FROM memory_quality WHERE artifact_id=?",
                (aid,)).fetchone()
            if row:
                score = quality_from_counts(
                    row["recall_count"], row["use_count"], row["negative_count"])
                self.db.execute(
                    "UPDATE memory_quality SET quality_score=? WHERE artifact_id=?",
                    (round(score, 3), aid))
        self.db.commit()

    def get_quality_score(self, artifact_id: str) -> float:
        row = self.db.execute(
            "SELECT quality_score FROM memory_quality WHERE artifact_id=?",
            (artifact_id,)).fetchone()
        return clamp_quality(row["quality_score"]) if row else NEUTRAL_QUALITY

    def get_quality_scores(self, artifact_ids: list[str]) -> dict[str, float]:
        """Batch form of get_quality_score: one query for the whole candidate
        set (callers default missing ids to 0.5). Keeps the widened retrieval
        pool off the N+1-query path on the per-prompt hot path.

        Values are clamped on the way out as well as on the way in: a database
        written by an older build may hold out-of-range scores, and the ranking
        term must stay inside its weight budget without waiting for a migration.
        """
        ids = list(artifact_ids)
        if not ids:
            return {}
        qmarks = ",".join("?" * len(ids))
        rows = self.db.execute(
            f"SELECT artifact_id, quality_score FROM memory_quality "
            f"WHERE artifact_id IN ({qmarks})", ids).fetchall()
        return {r["artifact_id"]: clamp_quality(r["quality_score"]) for r in rows}

    def get_stale_memories(self, days: int = 30) -> list[str]:
        import time as _time
        cutoff = _time.time() - (days * 86400)
        rows = self.db.execute("""
            SELECT a.id FROM artifacts a
            LEFT JOIN memory_quality q ON a.id = q.artifact_id
            WHERE a.kind = 'memory' AND a.active = 1
              AND (q.artifact_id IS NULL OR q.last_recalled IS NULL OR q.last_recalled < ?)
              AND a.created_at < ?
        """, (cutoff, cutoff)).fetchall()
        return [r["id"] for r in rows]

    def decay_quality(self, stale_days: int = 14, factor: float = 0.5,
                      deactivate_floor: float = 0.03) -> int:
        """Halve quality_score for memories not recalled in stale_days.

        Only decays each memory once per stale_days interval (tracked via
        last_decayed_at). If ``MEMOR_TYPE_HALFLIFE`` is on, ``stale_days`` is
        replaced per memory by its type half-life so durable decisions are not
        decayed on the same clock as raw extracts.
        """
        import json as _json
        import time as _time
        from memor.supersession import half_life_days, type_halflife_enabled
        from memor.types import Artifact

        now = _time.time()
        use_halflife = type_halflife_enabled()

        if not use_halflife:
            recall_cutoff = now - (stale_days * 86400)
            decay_cutoff = now - (stale_days * 86400)
            rows = self.db.execute("""
                SELECT q.artifact_id, q.quality_score
                FROM memory_quality q
                JOIN artifacts a ON a.id = q.artifact_id
                WHERE a.kind = 'memory' AND a.active = 1
                  AND (q.last_recalled IS NULL OR q.last_recalled < ?)
                  AND (q.last_decayed_at IS NULL OR q.last_decayed_at < ?)
            """, (recall_cutoff, decay_cutoff)).fetchall()
            decayed = 0
            for r in rows:
                new_score = round(r["quality_score"] * factor, 4)
                if new_score < deactivate_floor:
                    self._deactivate_artifact(r["artifact_id"])
                    self.db.execute("UPDATE artifacts SET active=0 WHERE id=?",
                                    (r["artifact_id"],))
                self.db.execute(
                    "UPDATE memory_quality SET quality_score=?, last_decayed_at=? "
                    "WHERE artifact_id=?",
                    (new_score, now, r["artifact_id"]))
                decayed += 1
            self.db.commit()
            return decayed

        rows = self.db.execute("""
            SELECT q.artifact_id, q.quality_score, q.last_recalled, q.last_decayed_at,
                   a.kind, a.meta, a.created_at, a.project, a.source, a.text,
                   a.token_count
            FROM memory_quality q
            JOIN artifacts a ON a.id = q.artifact_id
            WHERE a.kind = 'memory' AND a.active = 1
        """).fetchall()
        decayed = 0
        for r in rows:
            try:
                meta = _json.loads(r["meta"] or "{}")
            except Exception:
                meta = {}
            art = Artifact(
                id=r["artifact_id"], kind=r["kind"], project=r["project"],
                source=r["source"] or "", text=r["text"] or "",
                token_count=r["token_count"] or 1,
                created_at=r["created_at"] or 0.0, meta=meta,
            )
            hl = half_life_days(art)
            recall_cutoff = now - (hl * 86400)
            decay_cutoff = now - (hl * 86400)
            last_recalled = r["last_recalled"]
            last_decayed = r["last_decayed_at"]
            if last_recalled is not None and last_recalled >= recall_cutoff:
                continue
            if last_decayed is not None and last_decayed >= decay_cutoff:
                continue
            new_score = round(r["quality_score"] * factor, 4)
            if new_score < deactivate_floor:
                self._deactivate_artifact(r["artifact_id"])
                self.db.execute("UPDATE artifacts SET active=0 WHERE id=?",
                                (r["artifact_id"],))
            self.db.execute(
                "UPDATE memory_quality SET quality_score=?, last_decayed_at=? "
                "WHERE artifact_id=?",
                (new_score, now, r["artifact_id"]))
            decayed += 1
        self.db.commit()
        return decayed

    def deactivate_stale(self, days: int = 30) -> int:
        ids = self.get_stale_memories(days)
        for aid in ids:
            self._deactivate_artifact(aid)
            self.db.execute("UPDATE artifacts SET active=0 WHERE id=?", (aid,))
        self.db.commit()
        return len(ids)

    def get_efficiency_stats(self, context_window: int = 200_000) -> dict:
        sessions = self.db.execute("""
            SELECT session_id,
                   COUNT(*) as prompts,
                   SUM(tokens_injected) as total_injected,
                   SUM(CASE WHEN hits_count > 0 THEN 1 ELSE 0 END) as prompts_with_hits,
                   AVG(CASE WHEN hits_count > 0 THEN top_score END) as avg_quality,
                   MIN(timestamp) as first_recall,
                   MAX(timestamp) as last_recall
            FROM recall_log
            WHERE session_id != ''
            GROUP BY session_id
            ORDER BY last_recall DESC
            LIMIT 50
        """).fetchall()
        session_list = []
        for s in sessions:
            injected = s["total_injected"] or 0
            prompts = s["prompts"] or 1
            coverage = (s["prompts_with_hits"] or 0) / prompts
            overhead_pct = round(injected / context_window * 100, 2)
            session_list.append({
                "session_id": s["session_id"],
                "prompts": prompts,
                "tokens_injected": injected,
                "overhead_pct": overhead_pct,
                "coverage": round(coverage, 3),
                "avg_quality": round(s["avg_quality"] or 0, 3),
                "first_recall": s["first_recall"],
                "last_recall": s["last_recall"],
            })

        totals = self.db.execute("""
            SELECT COUNT(*) as total_recalls,
                   SUM(tokens_injected) as total_injected,
                   SUM(CASE WHEN hits_count > 0 THEN 1 ELSE 0 END) as with_hits,
                   AVG(CASE WHEN hits_count > 0 THEN top_score END) as avg_quality,
                   COUNT(DISTINCT session_id) as session_count
            FROM recall_log WHERE session_id != ''
        """).fetchone()
        total_recalls = totals["total_recalls"] or 0
        total_injected = totals["total_injected"] or 0
        session_count = totals["session_count"] or 1
        avg_per_session = round(total_injected / session_count) if session_count else 0
        return {
            "context_window": context_window,
            "total_sessions": totals["session_count"] or 0,
            "total_recalls": total_recalls,
            "total_tokens_injected": total_injected,
            "avg_tokens_per_session": avg_per_session,
            "avg_overhead_pct": round(avg_per_session / context_window * 100, 2),
            "coverage": round((totals["with_hits"] or 0) / total_recalls, 3) if total_recalls else 0,
            "avg_quality": round(totals["avg_quality"] or 0, 3),
            # Median, not mean: one multi-second outlier moves the average by
            # hundreds of milliseconds and describes nobody's actual wait. Served
            # here as well as from /api/summary because the Efficiency panel that
            # renders it now lives on a pane that does not load the summary.
            "p50_latency_ms": self.get_recall_stats().get("p50_latency_ms", 0.0),
            "sessions": session_list,
        }

    def upsert_session_stats(self, usage: SessionUsage) -> None:
        import time
        self.db.execute("""
            INSERT INTO session_stats(
                session_id, project, turn_count,
                total_input_tokens, total_cache_read_tokens, total_cache_create_tokens,
                total_output_tokens, tool_call_count, recall_turn_count,
                first_turn_at, last_turn_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                project=excluded.project,
                turn_count=excluded.turn_count,
                total_input_tokens=excluded.total_input_tokens,
                total_cache_read_tokens=excluded.total_cache_read_tokens,
                total_cache_create_tokens=excluded.total_cache_create_tokens,
                total_output_tokens=excluded.total_output_tokens,
                tool_call_count=excluded.tool_call_count,
                recall_turn_count=excluded.recall_turn_count,
                first_turn_at=excluded.first_turn_at,
                last_turn_at=excluded.last_turn_at,
                updated_at=excluded.updated_at
        """, (
            usage.session_id, usage.project, usage.turn_count,
            usage.total_input_tokens, usage.total_cache_read_tokens,
            usage.total_cache_create_tokens, usage.total_output_tokens,
            usage.tool_call_count, usage.recall_turn_count,
            usage.first_turn_at, usage.last_turn_at, time.time(),
        ))
        self.db.commit()

    def get_session_efficiency(self) -> dict:
        rows = self.db.execute("""
            SELECT * FROM session_stats WHERE turn_count > 0
            ORDER BY last_turn_at DESC
        """).fetchall()
        if not rows:
            return {
                "avg_input_per_turn": 0, "avg_input_per_turn_with_recall": 0,
                "avg_input_per_turn_without_recall": 0, "efficiency_gain_pct": 0,
                "total_sessions": 0, "sessions_with_recall": 0,
                "sessions_without_recall": 0,
                "avg_tool_calls_with_recall": 0, "avg_tool_calls_without_recall": 0,
                "sessions": [],
            }

        with_recall = [r for r in rows if r["recall_turn_count"] > 0]
        without_recall = [r for r in rows if r["recall_turn_count"] == 0]

        def avg_input(session_rows):
            total_input = sum(r["total_input_tokens"] for r in session_rows)
            total_turns = sum(r["turn_count"] for r in session_rows)
            return round(total_input / total_turns) if total_turns > 0 else 0

        def avg_tools(session_rows):
            total_tools = sum(r["tool_call_count"] for r in session_rows)
            total_turns = sum(r["turn_count"] for r in session_rows)
            return round(total_tools / total_turns, 1) if total_turns > 0 else 0

        avg_with = avg_input(with_recall)
        avg_without = avg_input(without_recall)
        gain = round((1 - avg_with / avg_without) * 100, 1) if avg_without > 0 else 0

        sessions = []
        for r in rows[:50]:
            turns = r["turn_count"]
            sessions.append({
                "session_id": r["session_id"],
                "project": r["project"],
                "turn_count": turns,
                "total_input_tokens": r["total_input_tokens"],
                "total_output_tokens": r["total_output_tokens"],
                "tool_call_count": r["tool_call_count"],
                "recall_turn_count": r["recall_turn_count"],
                "avg_input_per_turn": round(r["total_input_tokens"] / turns) if turns else 0,
                "has_recall": r["recall_turn_count"] > 0,
                "last_turn_at": r["last_turn_at"],
            })

        return {
            "avg_input_per_turn": avg_input(rows),
            "avg_input_per_turn_with_recall": avg_with,
            "avg_input_per_turn_without_recall": avg_without,
            "efficiency_gain_pct": gain,
            "total_sessions": len(rows),
            "sessions_with_recall": len(with_recall),
            "sessions_without_recall": len(without_recall),
            "avg_tool_calls_with_recall": avg_tools(with_recall),
            "avg_tool_calls_without_recall": avg_tools(without_recall),
            "sessions": sessions,
        }

    def save_turn_metrics(self, session_id: str, project: str, metrics: list) -> None:
        """Persist per-turn tool call metrics. Idempotent — deletes old metrics
        for the session first."""
        self.db.execute("DELETE FROM turn_metrics WHERE session_id=?", (session_id,))
        for m in metrics:
            self.db.execute(
                "INSERT INTO turn_metrics(session_id, project, turn_idx, "
                "user_timestamp, tool_call_count, had_recall) VALUES(?,?,?,?,?,?)",
                (session_id, project, m.turn_idx, m.user_timestamp,
                 m.tool_call_count, 1 if m.had_recall else 0))
        self.db.commit()

    def get_token_roi(self, project: str | None = None) -> dict:
        """Compute tool-call ROI: avg tool calls per turn with vs without recall."""
        where = "WHERE 1=1"
        params: list = []
        if project:
            where += " AND project = ?"
            params.append(project)

        row = self.db.execute(f"""
            SELECT
              COUNT(CASE WHEN had_recall = 1 THEN 1 END) AS turns_with,
              COUNT(CASE WHEN had_recall = 0 THEN 1 END) AS turns_without,
              AVG(CASE WHEN had_recall = 1 THEN tool_call_count END) AS avg_with,
              AVG(CASE WHEN had_recall = 0 THEN tool_call_count END) AS avg_without
            FROM turn_metrics {where}
        """, params).fetchone()

        turns_with = row["turns_with"] or 0
        turns_without = row["turns_without"] or 0
        avg_with = round(row["avg_with"] or 0, 2)
        avg_without = round(row["avg_without"] or 0, 2)
        reduction = round((1 - avg_with / avg_without) * 100, 1) if avg_without > 0 else 0

        return {
            "turns_with_recall": turns_with,
            "turns_without_recall": turns_without,
            "avg_tools_with_recall": avg_with,
            "avg_tools_without_recall": avg_without,
            "tool_call_reduction_pct": reduction,
        }

    def get_roi_trend(self, project: str | None = None,
                      days: int = 30) -> list[dict]:
        where = "WHERE user_timestamp > 0"
        params: list = []
        if project:
            where += " AND project = ?"
            params.append(project)

        rows = self.db.execute(f"""
            SELECT date(user_timestamp, 'unixepoch', 'localtime') AS day,
                   AVG(CASE WHEN had_recall = 1 THEN tool_call_count END) AS avg_with,
                   AVG(CASE WHEN had_recall = 0 THEN tool_call_count END) AS avg_without,
                   COUNT(CASE WHEN had_recall = 1 THEN 1 END) AS turns_with,
                   COUNT(CASE WHEN had_recall = 0 THEN 1 END) AS turns_without,
                   COUNT(*) AS turns_total
            FROM turn_metrics {where}
            GROUP BY day
            HAVING turns_with > 0 AND turns_without > 0
            ORDER BY day
        """, params).fetchall()

        result = []
        for r in rows:
            avg_w = round(r["avg_with"], 2)
            avg_wo = round(r["avg_without"], 2)
            reduction = round((1 - avg_w / avg_wo) * 100, 1) if avg_wo > 0 else 0
            result.append({
                "day": r["day"],
                "avg_with": avg_w,
                "avg_without": avg_wo,
                "reduction_pct": reduction,
                "turns_with": r["turns_with"],
                "turns_without": r["turns_without"],
                "turns_total": r["turns_total"],
            })
        return result

    def get_onboarding_status(self) -> str:
        chunks = self.db.execute(
            "SELECT COUNT(*) as c FROM artifacts WHERE kind='session_chunk' AND active=1"
        ).fetchone()["c"]
        if chunks == 0:
            return "no_data"
        mems = self.db.execute(
            "SELECT COUNT(*) as c FROM artifacts WHERE kind='memory' AND active=1"
        ).fetchone()["c"]
        if mems == 0:
            return "ingesting"
        llm_mems = self.db.execute("""
            SELECT COUNT(*) as c FROM artifacts
            WHERE kind='memory' AND active=1
              AND json_extract(meta, '$.mem_type') IN ('decision','lesson','snippet','bugfix')
        """).fetchone()["c"]
        if llm_mems > 0:
            return "full"
        return "extractive"

    def record_proxy_savings(self, row: dict) -> int | None:
        """Append a savings row. Never raises — this is bookkeeping.

        It runs on the proxy's request path while the daemon writes to the same
        file. A lock here used to propagate out of the pipeline and trip the
        shim's fail-open, so a metrics write failing discarded the compression
        that had already succeeded. Losing a ledger row costs a statistic;
        losing the rewrite costs the user tokens.

        When ``ledger_key`` is set, a second write with the same key is a no-op
        and returns the existing row id (hook retries).
        """
        content_types_json = json.dumps(row.get("content_types", {}))
        ledger_key = row.get("ledger_key") or None
        try:
            if ledger_key:
                existing = self.db.execute(
                    "SELECT id FROM proxy_savings WHERE ledger_key=?",
                    (ledger_key,),
                ).fetchone()
                if existing is not None:
                    return int(existing["id"])
            cur = self.db.execute(
                "INSERT INTO proxy_savings(timestamp, agent, provider, session_id, "
                "tokens_before, tokens_after, content_types, passthrough, "
                "upstream_input_tokens, upstream_cache_read_tokens, "
                "upstream_output_tokens, upstream_cache_creation_tokens, "
                "experiment_arm, ledger_key, model) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (row.get("timestamp"), row.get("agent"), row.get("provider"),
                 row.get("session_id"), row.get("tokens_before"), row.get("tokens_after"),
                 content_types_json, row.get("passthrough", 0),
                 row.get("upstream_input_tokens"), row.get("upstream_cache_read_tokens"),
                 row.get("upstream_output_tokens"),
                 row.get("upstream_cache_creation_tokens"),
                 row.get("experiment_arm"), ledger_key, _model_label(row.get("model"))))
            self.db.commit()
            return cur.lastrowid
        except sqlite3.IntegrityError:
            # Racing writers with the same ledger_key: treat as already recorded.
            if ledger_key:
                existing = self.db.execute(
                    "SELECT id FROM proxy_savings WHERE ledger_key=?",
                    (ledger_key,),
                ).fetchone()
                if existing is not None:
                    return int(existing["id"])
            return None
        except sqlite3.Error as exc:
            print(f"[memor] savings ledger write skipped: {exc}", file=sys.stderr)
            return None

    def update_proxy_usage(self, row_id: int | None, usage: dict) -> None:
        """Fill in upstream token counts once a streamed response has ended.

        Streaming forced the ledger row to be written before the provider had
        reported anything, so the usage columns were hardcoded to None and
        stayed that way for every real request. The row is written first (so a
        dropped connection still records that compression happened) and
        completed here. Never raises: this is bookkeeping.
        """
        if row_id is None or not usage:
            return
        fields = [k for k in (
            "upstream_input_tokens", "upstream_cache_read_tokens",
            "upstream_cache_creation_tokens", "upstream_output_tokens",
        ) if usage.get(k) is not None]
        if not fields:
            return
        assignments = ", ".join(f"{f}=?" for f in fields)
        try:
            self.db.execute(
                f"UPDATE proxy_savings SET {assignments} WHERE id=?",
                [usage[f] for f in fields] + [row_id])
            self.db.commit()
        except sqlite3.Error as exc:
            print(f"[memor] usage ledger update skipped: {exc}", file=sys.stderr)

    def get_proxy_savings_summary(
        self, days: int | None = 30, agent: str | None = None
    ) -> dict:
        """Realized proxy savings over a window, passthroughs excluded.

        Passthrough rows carry ``tokens_before == tokens_after``: the request
        held nothing compressible and was forwarded untouched. Counting them in
        the denominator makes the headline percentage a function of traffic mix
        rather than of the compressor, and the real ledger is ~86% passthrough,
        which drags a genuine 83.7% rate down to 8.1%. The per-day series
        already filtered them out, so the hero percentage and the equity curve
        below it were computed from different populations.

        Coverage is reported alongside rather than folded in, so a low
        compressible share stays visible instead of being disguised as a weak
        compressor. ``days=None`` reports lifetime.

        The two write paths are also split out. A hook rewrite happens before
        the payload enters the transcript, so it carries no cache-invalidation
        risk; a proxy rewrite may hit an already-cached prefix. ``format_report``
        has always kept them apart for that reason, and this endpoint fed a
        blended figure to the dashboard hero.
        """
        import time as _time
        clauses: list[str] = []
        params: list = []
        if days is not None:
            clauses.append("timestamp >= ?")
            params.append(_time.time() - (days * 86400))
        if agent:
            clauses.append("agent=?")
            params.append(agent)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        row = self.db.execute(
            f"""
            SELECT SUM(CASE WHEN passthrough=0 THEN tokens_before ELSE 0 END)
                       AS tokens_before,
                   SUM(CASE WHEN passthrough=0 THEN tokens_after ELSE 0 END)
                       AS tokens_after,
                   SUM(CASE WHEN passthrough=0 THEN 1 ELSE 0 END) AS compressed,
                   SUM(CASE WHEN passthrough=0 AND provider='hook'
                            THEN tokens_before - tokens_after ELSE 0 END) AS hook_saved,
                   SUM(CASE WHEN passthrough=0 AND provider<>'hook'
                            THEN tokens_before - tokens_after ELSE 0 END) AS proxy_saved,
                   COUNT(*) AS requests
            FROM proxy_savings{where}
            """,
            params,
        ).fetchone()
        tokens_before = row["tokens_before"] or 0
        tokens_after = row["tokens_after"] or 0
        requests = row["requests"] or 0
        compressed = row["compressed"] or 0
        pct_saved = (1 - tokens_after / tokens_before) * 100 if tokens_before else 0.0
        coverage = (compressed / requests * 100) if requests else 0.0
        return {
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
            "tokens_saved": max(0, tokens_before - tokens_after),
            "pct_saved": round(pct_saved, 1),
            "requests": requests,
            "compressed_requests": compressed,
            "coverage_pct": round(coverage, 1),
            "hook_saved": max(0, row["hook_saved"] or 0),
            "proxy_saved": max(0, row["proxy_saved"] or 0),
        }

    def get_proxy_savings_series(self, days: int = 30, agent: str | None = None) -> list[dict]:
        """Daily proxy savings with cumulative tokens saved (equity-curve style)."""
        import time as _time
        cutoff = _time.time() - (days * 86400)
        clauses = ["timestamp >= ?", "passthrough = 0"]
        params: list = [cutoff]
        if agent:
            clauses.append("agent=?")
            params.append(agent)
        where = " AND ".join(clauses)
        rows = self.db.execute(
            f"""
            SELECT date(timestamp, 'unixepoch', 'localtime') as day,
                   SUM(tokens_before) as tokens_before,
                   SUM(tokens_after) as tokens_after
            FROM proxy_savings
            WHERE {where}
            GROUP BY day
            ORDER BY day
            """,
            params,
        ).fetchall()
        series: list[dict] = []
        cum = 0
        for row in rows:
            before = row["tokens_before"] or 0
            after = row["tokens_after"] or 0
            saved = max(0, before - after)
            cum += saved
            series.append({
                "day": row["day"],
                "tokens_before": before,
                "tokens_after": after,
                "tokens_saved": saved,
                "cumulative_saved": cum,
            })
        return series

    def get_savings_by_period(self, days: int = 90) -> dict:
        """Token savings bucketed by day, week and month, hook path apart from proxy.

        The two paths must not be blended. A hook rewrite happens once, before
        the payload enters the transcript, so it carries no cache risk and
        routinely saves 80-95% of a small payload. A proxy rewrite edits
        conversation history, which is mostly things the compressor must not
        touch, so it saves under 1% of a very large one.

        Reported as one number, a shift in traffic mix reads as a change in
        performance: the development ledger shows 95.8% over one day and 0.8%
        over thirty from the *same* rows, purely because the long window is
        dominated by 284M proxied tokens. Splitting them is the only way the
        figure means anything.
        """
        import time as _time

        cutoff = _time.time() - (days * 86400)
        buckets = {
            "daily": "%Y-%m-%d",
            "weekly": "%Y-W%W",
            "monthly": "%Y-%m",
        }
        out: dict[str, list] = {}
        for name, fmt in buckets.items():
            rows = self.db.execute(
                f"""
                SELECT strftime('{fmt}', timestamp, 'unixepoch', 'localtime') AS bucket,
                       CASE WHEN provider = 'hook' THEN 'hook' ELSE 'proxy' END AS path,
                       SUM(tokens_before) AS tokens_before,
                       SUM(tokens_after)  AS tokens_after,
                       COUNT(*)           AS requests
                FROM proxy_savings
                WHERE timestamp >= ? AND passthrough = 0
                GROUP BY bucket, path
                ORDER BY bucket
                """,
                (cutoff,),
            ).fetchall()

            merged: dict[str, dict] = {}
            for row in rows:
                bucket = row["bucket"]
                if bucket is None:
                    continue
                entry = merged.setdefault(bucket, {
                    "bucket": bucket,
                    "hook": _empty_path_stats(),
                    "proxy": _empty_path_stats(),
                })
                before = row["tokens_before"] or 0
                after = row["tokens_after"] or 0
                saved = max(0, before - after)
                entry[row["path"]] = {
                    "tokens_before": before,
                    "tokens_after": after,
                    "tokens_saved": saved,
                    "requests": row["requests"] or 0,
                    "pct_saved": round(saved / before * 100, 1) if before else 0.0,
                }
            out[name] = [merged[k] for k in sorted(merged)]
        return out

    def get_savings_by_model(
        self, *, bucket: str | None = None, since: float | None = None
    ) -> list[dict]:
        """Tokens saved per model, optionally per time bucket.

        ``bucket`` is a strftime format (local time); None aggregates over the
        whole window. Passthrough rows are excluded, as everywhere else the
        ledger is summed. ``model`` is None for rows written before the column
        existed: the dashboard prices those at the user's flat rate rather than
        guessing which model they were.
        """
        bucket_sql = (
            "strftime(?, timestamp, 'unixepoch', 'localtime')" if bucket else "NULL"
        )
        params: list = [bucket] if bucket else []
        where = "passthrough = 0"
        if since is not None:
            where += " AND timestamp >= ?"
            params.append(since)
        try:
            rows = self.db.execute(
                f"""
                SELECT {bucket_sql} AS bucket,
                       NULLIF(model, '') AS model,
                       SUM(MAX(tokens_before - tokens_after, 0)) AS tokens_saved,
                       COUNT(*) AS requests
                FROM proxy_savings
                WHERE {where}
                GROUP BY bucket, NULLIF(model, '')
                ORDER BY bucket
                """,
                params,
            ).fetchall()
        except sqlite3.Error:
            return []
        return [
            {
                "bucket": r["bucket"],
                "model": r["model"],
                "tokens_saved": int(r["tokens_saved"] or 0),
                "requests": int(r["requests"] or 0),
            }
            for r in rows
        ]

    def get_proxy_savings_by_agent(self, days: int = 30) -> list[dict]:
        import time as _time
        cutoff = _time.time() - (days * 86400)
        rows = self.db.execute("""
            SELECT agent,
                   SUM(CASE WHEN passthrough = 0 THEN tokens_before ELSE 0 END) as tokens_before,
                   SUM(CASE WHEN passthrough = 0 THEN tokens_after ELSE 0 END) as tokens_after,
                   SUM(CASE WHEN passthrough = 0 THEN 1 ELSE 0 END) as requests,
                   SUM(CASE WHEN passthrough = 1 THEN 1 ELSE 0 END) as passthrough_requests
            FROM proxy_savings
            WHERE timestamp >= ?
            GROUP BY agent
            ORDER BY tokens_before DESC
        """, (cutoff,)).fetchall()
        result = []
        for row in rows:
            tokens_before = row["tokens_before"] or 0
            tokens_after = row["tokens_after"] or 0
            if tokens_before > 0:
                pct_saved = (1 - tokens_after / tokens_before) * 100
            else:
                pct_saved = 0.0
            requests = row["requests"] or 0
            result.append({
                "agent": row["agent"],
                "tokens_before": tokens_before,
                "tokens_after": tokens_after,
                "pct_saved": round(pct_saved, 1),
                "requests": requests,
                "passthrough_requests": row["passthrough_requests"] or 0,
                # A ratio over a handful of requests is not a rate. One
                # unusually compressible payload moves it by several points,
                # which is how twenty requests came to be displayed as a
                # headline 75.9%. Callers show the totals and withhold the
                # percentage when this is set.
                "low_sample": requests < MIN_AGENT_SAMPLE,
            })
        return result

    def ccr_put(self, blob_id: str, text: str, content_type: str, created_at: float) -> None:
        byte_len = len(text.encode("utf-8"))
        self.db.execute(
            "INSERT OR REPLACE INTO ccr_blobs(id, text, content_type, byte_len, created_at) "
            "VALUES(?,?,?,?,?)",
            (blob_id, text, content_type, byte_len, created_at))
        self.db.commit()

    def ccr_get(self, blob_id: str) -> str | None:
        row = self.db.execute("SELECT text FROM ccr_blobs WHERE id=?", (blob_id,)).fetchone()
        return row["text"] if row else None

    def ccr_evict(self, ttl_seconds: int, max_bytes: int) -> int:
        import time as _time
        now = _time.time()
        cutoff = now - ttl_seconds
        expired = self.db.execute(
            "SELECT id FROM ccr_blobs WHERE created_at < ?", (cutoff,)).fetchall()
        evicted = len(expired)
        for r in expired:
            self.db.execute("DELETE FROM ccr_blobs WHERE id=?", (r["id"],))
        rows = self.db.execute(
            "SELECT id, byte_len FROM ccr_blobs ORDER BY created_at ASC").fetchall()
        total_bytes = sum(r["byte_len"] for r in rows)
        while total_bytes > max_bytes and rows:
            oldest = rows.pop(0)
            self.db.execute("DELETE FROM ccr_blobs WHERE id=?", (oldest["id"],))
            total_bytes -= oldest["byte_len"]
            evicted += 1
        self.db.commit()
        return evicted
