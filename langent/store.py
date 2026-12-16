"""SQLite is the authority; all commits use an atomic revision check."""
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from .intents import get_fact_write, reminder_intent, fact_keys


def utc():
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
 id TEXT PRIMARY KEY, profile TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
 created TEXT NOT NULL, client_seq INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS turns (
 id TEXT PRIMARY KEY, conversation TEXT NOT NULL REFERENCES conversations(id),
 request_id TEXT NOT NULL, revision INTEGER NOT NULL, user_text TEXT NOT NULL,
 response TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, route TEXT NOT NULL DEFAULT '',
 created TEXT NOT NULL, finished TEXT, latency_ms INTEGER,
 UNIQUE(conversation,request_id), UNIQUE(conversation,revision));
CREATE TABLE IF NOT EXISTS actions (
 id TEXT PRIMARY KEY, turn_id TEXT UNIQUE NOT NULL REFERENCES turns(id),
 conversation TEXT NOT NULL, revision INTEGER NOT NULL, reminder_id TEXT NOT NULL,
 task TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
 created TEXT NOT NULL, finished TEXT);
CREATE TABLE IF NOT EXISTS reminders (
 id TEXT PRIMARY KEY, profile TEXT NOT NULL, conversation TEXT NOT NULL,
 task TEXT NOT NULL, due_at TEXT NOT NULL, display TEXT NOT NULL,
 status TEXT NOT NULL, action_id TEXT NOT NULL, fired_at TEXT);
CREATE TABLE IF NOT EXISTS facts (
 profile TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
 version INTEGER NOT NULL, updated TEXT NOT NULL, turn_id TEXT NOT NULL,
 PRIMARY KEY(profile,key));
CREATE TABLE IF NOT EXISTS fact_history (
 profile TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
 version INTEGER NOT NULL, updated TEXT NOT NULL, turn_id TEXT NOT NULL,
 PRIMARY KEY(profile,key,version));
CREATE TABLE IF NOT EXISTS memory_intents (
 profile TEXT NOT NULL,key TEXT NOT NULL,turn_id TEXT NOT NULL,
 PRIMARY KEY(profile,key));
"""


class Store:
    def __init__(self, path):
        self.path = str(path)
        with self.tx() as db:
            db.executescript(SCHEMA)
            if "client_seq" not in {row["name"] for row in db.execute("PRAGMA table_info(conversations)")}:
                db.execute("ALTER TABLE conversations ADD COLUMN client_seq INTEGER NOT NULL DEFAULT 0")

    @contextmanager
    def tx(self, write=True):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def recover(self):
        """Single server process: an unfinished turn cannot be resumed after restart."""
        with self.tx() as db:
            db.execute("UPDATE turns SET status='interrupted',response='',finished=? WHERE status='generating'", (utc(),))
            db.execute("UPDATE actions SET status='invalidated',finished=? WHERE status='pending'", (utc(),))

    def create(self, profile):
        cid = str(uuid.uuid4())
        with self.tx() as db:
            db.execute("INSERT INTO conversations(id,profile,revision,created) VALUES(?,?,0,?)", (cid, profile, utc()))
        return cid

    @staticmethod
    def owned(db, cid, profile):
        row = db.execute("SELECT * FROM conversations WHERE id=? AND profile=?", (cid, profile)).fetchone()
        if not row:
            raise KeyError("Conversation not found")
        return row

    @staticmethod
    def _invalidate(db, cid):
        db.execute("UPDATE turns SET status='superseded',response='',finished=? WHERE conversation=? AND status='generating'", (utc(), cid))
        db.execute("UPDATE actions SET status='invalidated',finished=? WHERE conversation=? AND status='pending'", (utc(), cid))

    def begin(self, cid, profile, request_id, text, client_seq=None):
        with self.tx() as db:
            conv = self.owned(db, cid, profile)
            replay = db.execute("SELECT * FROM turns WHERE conversation=? AND request_id=?", (cid, request_id)).fetchone()
            if replay:
                if replay["user_text"] != text:
                    raise ValueError("An idempotency key cannot be reused for different text.")
                return dict(replay), False, None
            if client_seq is not None and client_seq <= conv["client_seq"]:
                raise ValueError("A newer browser instruction has already been accepted.")
            prev = db.execute("""SELECT reminder_id,task FROM actions WHERE conversation=?
                                 AND kind='schedule' ORDER BY revision DESC LIMIT 1""", (cid,)).fetchone()
            intent, clarification = reminder_intent(text, prev)
            revision = conv["revision"] + 1
            self._invalidate(db, cid)
            db.execute("UPDATE conversations SET revision=?,client_seq=? WHERE id=?",
                       (revision, client_seq if client_seq is not None else conv["client_seq"], cid))
            tid = str(uuid.uuid4())
            db.execute("""INSERT INTO turns(id,conversation,request_id,revision,user_text,status,created)
                          VALUES(?,?,?,?,?,'generating',?)""", (tid, cid, request_id, revision, text, utc()))
            fact = get_fact_write(text)
            if fact:
                db.execute("""INSERT INTO memory_intents VALUES(?,?,?)
                    ON CONFLICT(profile,key) DO UPDATE SET turn_id=excluded.turn_id""",
                           (profile, fact[0], tid))
            if intent:
                rid = intent["reminder_id"] or str(uuid.uuid4())
                intent["reminder_id"] = rid
                # Immediately suppress an older scheduled reminder when explicitly corrected/cancelled.
                # If the replacement fails or is stopped, no stale reminder is silently resurrected.
                if intent.get("correction") or intent["kind"] == "cancel":
                    db.execute("UPDATE reminders SET status='held' WHERE id=? AND status='scheduled'", (rid,))
                db.execute("""INSERT INTO actions(id,turn_id,conversation,revision,reminder_id,task,kind,payload,status,created)
                              VALUES(?,?,?,?,?,?,?,?,'pending',?)""",
                           (tid, tid, cid, revision, rid, intent["task"], intent["kind"], json.dumps(intent), utc()))
            return dict(db.execute("SELECT * FROM turns WHERE id=?", (tid,)).fetchone()), True, clarification

    @staticmethod
    def _current(db, tid):
        return db.execute("""SELECT t.*,c.profile FROM turns t JOIN conversations c ON c.id=t.conversation
            WHERE t.id=? AND t.status='generating' AND t.revision=c.revision""", (tid,)).fetchone()

    def current(self, tid):
        with self.tx(False) as db:
            return bool(self._current(db, tid))

    def cancel(self, cid, profile, expected_revision):
        with self.tx() as db:
            conv = self.owned(db, cid, profile)
            if conv["revision"] != expected_revision:
                return False
            active = db.execute("SELECT id FROM turns WHERE conversation=? AND status='generating'", (cid,)).fetchone()
            if not active:
                return False
            db.execute("UPDATE conversations SET revision=revision+1 WHERE id=?", (cid,))
            self._invalidate(db, cid)
            return True

    def partial(self, tid, content, route):
        with self.tx() as db:
            if not self._current(db, tid):
                return False
            db.execute("UPDATE turns SET response=?,route=? WHERE id=?", (content, route, tid))
            return True

    def action(self, tid):
        with self.tx(False) as db:
            row = db.execute("SELECT payload FROM actions WHERE turn_id=? AND status='pending'", (tid,)).fetchone()
            return json.loads(row["payload"]) if row else None

    def finish(self, tid, reply, route, latency, fact=None, error=False):
        """Linearization point: response, memory and reminder commit together or not at all."""
        with self.tx() as db:
            turn = self._current(db, tid)
            if not turn:
                return False
            action = db.execute("SELECT * FROM actions WHERE turn_id=? AND status='pending'", (tid,)).fetchone()
            if action:
                if error:
                    db.execute("UPDATE actions SET status='failed',finished=? WHERE id=?", (utc(), action["id"]))
                else:
                    intent = json.loads(action["payload"])
                    if intent["kind"] == "cancel":
                        db.execute("UPDATE reminders SET status='cancelled' WHERE id=? AND status IN ('scheduled','held')", (intent["reminder_id"],))
                        reply = f"Cancelled the reminder to {intent['task']}. Already fired notifications cannot be undone."
                    else:
                        db.execute("""INSERT INTO reminders VALUES(?,?,?,?,?,?,'scheduled',?,NULL)
                            ON CONFLICT(id) DO UPDATE SET task=excluded.task,due_at=excluded.due_at,
                            display=excluded.display,status='scheduled',action_id=excluded.action_id,fired_at=NULL""",
                            (intent["reminder_id"], turn["profile"], turn["conversation"],
                             intent["task"], intent["due_at"], intent["display"], action["id"]))
                        reply = f"Reminder set: {intent['task']} at {intent['display']}."
                    db.execute("UPDATE actions SET status='executed',finished=? WHERE id=?", (utc(), action["id"]))
            if fact and not error:
                key, value = fact
                latest = db.execute("SELECT turn_id FROM memory_intents WHERE profile=? AND key=?", (turn["profile"], key)).fetchone()
                if latest and latest["turn_id"] == tid:
                    existing = db.execute("SELECT version FROM facts WHERE profile=? AND key=?", (turn["profile"], key)).fetchone()
                    version = (existing["version"] + 1) if existing else 1
                    values = (turn["profile"], key, value, version, utc(), tid)
                    db.execute("""INSERT INTO facts VALUES(?,?,?,?,?,?)
                        ON CONFLICT(profile,key) DO UPDATE SET value=excluded.value,version=excluded.version,
                        updated=excluded.updated,turn_id=excluded.turn_id""", values)
                    db.execute("INSERT INTO fact_history VALUES(?,?,?,?,?,?)", values)
                else:
                    reply = "A newer correction to this information was received. The older value was not saved."
            db.execute("UPDATE turns SET response=?,route=?,status=?,finished=?,latency_ms=? WHERE id=?",
                       (reply, route, "failed" if error else "completed", utc(), latency, tid))
            return True

    def context(self, tid):
        with self.tx(False) as db:
            turn = db.execute("SELECT t.*,c.profile FROM turns t JOIN conversations c ON c.id=t.conversation WHERE t.id=?", (tid,)).fetchone()
            history = db.execute("""SELECT user_text,response FROM turns WHERE conversation=? AND revision<?
                        AND status='completed' ORDER BY revision DESC LIMIT 12""",
                                 (turn["conversation"], turn["revision"])).fetchall()
            facts = db.execute("SELECT key,value,version FROM facts WHERE profile=? ORDER BY key", (turn["profile"],)).fetchall()
            relevant = set(fact_keys(turn["user_text"]))
            # Reference resolution stays narrow; no other profile's data is retrieved.
            return [dict(r) for r in reversed(history)], [dict(r) for r in facts if r["key"] in relevant]

    def due(self):
        with self.tx() as db:
            db.execute("UPDATE reminders SET status='fired',fired_at=? WHERE status='scheduled' AND due_at<=?", (utc(), utc()))

    def state(self, cid, profile):
        with self.tx(False) as db:
            conv = self.owned(db, cid, profile)
            def rows(sql, args):
                return [dict(row) for row in db.execute(sql, args)]
            return {
                "conversation": cid, "revision": conv["revision"], "client_seq": conv["client_seq"],
                "turns": rows("SELECT * FROM turns WHERE conversation=? ORDER BY revision", (cid,)),
                "actions": rows("SELECT id,revision,reminder_id,task,kind,status,payload FROM actions WHERE conversation=? ORDER BY revision DESC", (cid,)),
                "reminders": rows("SELECT * FROM reminders WHERE profile=? ORDER BY due_at", (profile,)),
                "facts": rows("SELECT key,value,version,updated FROM facts WHERE profile=? ORDER BY key", (profile,)),
            }
