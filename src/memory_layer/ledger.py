"""Input files and the SQLite store.

The store holds three inputs (transactions, claims, forget markers) and one output
(memory_records, rebuilt by `project`). Only markers survive `reset_replay`.
"""

import csv
import json
import sqlite3
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from pydantic import TypeAdapter

from memory_layer.models import Evidence, Marker, MemoryRecord, Probe, Transaction, Turn
from memory_layer.money import to_paise
from memory_layer.naming import brand

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    txn_id TEXT PRIMARY KEY, user_id TEXT, date TEXT, description TEXT, amount_paise INTEGER,
    direction TEXT, balance_paise INTEGER, category TEXT NOT NULL, payee TEXT, seq INTEGER
);
CREATE TABLE IF NOT EXISTS claims (claim_id TEXT PRIMARY KEY, user_id TEXT, key TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS forget_markers (
    user_id TEXT, families TEXT, subject_hash TEXT, body TEXT, PRIMARY KEY (user_id, families, subject_hash)
);
CREATE TABLE IF NOT EXISTS memory_records (user_id TEXT, position INTEGER, body TEXT);
CREATE TABLE IF NOT EXISTS rejections (turn_ref TEXT, reason TEXT);
"""
_TRANSACTION = TypeAdapter(Transaction)


# --- Input files


def read_transactions(folder: Path) -> list[Transaction]:
    """Every row of every `<user_id>.csv`, in file order. Categories are still unset."""
    rows = []
    for path in sorted(folder.glob("*.csv")):
        with path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                direction = row["direction"].strip().lower()
                if direction not in ("debit", "credit"):
                    raise ValueError(f"{row['txn_id']}: unknown direction {direction!r}")
                rows.append(
                    Transaction(
                        txn_id=row["txn_id"],
                        user_id=path.stem,
                        date=date.fromisoformat(row["date"]),
                        description=row["description"],
                        amount_paise=to_paise(row["amount"]),
                        direction=direction,
                        balance_paise=to_paise(row["balance"]),
                        payee=brand(row["description"]),
                    )
                )
    return rows


def read_turns(folder: Path) -> list[Turn]:
    """Every user turn across all users, in time order."""
    turns = []
    for path in sorted(folder.glob("*.json")):
        chat = json.loads(path.read_text(encoding="utf-8"))
        user_turns = [t for t in chat["turns"] if t["role"] == "user"]
        for index, turn in enumerate(user_turns, start=1):
            ts = datetime.fromisoformat(turn["ts"])
            turns.append(Turn(chat["conversation_id"], chat["user_id"], index, ts, turn["text"]))
    return sorted(turns, key=lambda t: (t.ts, t.conversation_id, t.index))


def read_probes(path: Path) -> list[Probe]:
    probes = json.loads(path.read_text(encoding="utf-8"))
    return [Probe(p["probe_id"], p["user_id"], date.fromisoformat(p["asked_on"]), p["question"]) for p in probes]


# --- The database


class Store:
    """Owns the database. `Store()` keeps it in memory, for tests. Each `with self.db` is one transaction."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        # Overwrites deleted rows, so a forgotten claim does not linger in the file.
        self.db.execute("PRAGMA secure_delete = ON")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def reset_replay(self) -> None:
        """Clears everything a run rebuilds. Forget markers stay, so topics stay forgotten."""
        with self.db:
            for table in ("transactions", "claims", "memory_records", "rejections"):
                self.db.execute(f"DELETE FROM {table}")

    def clear_markers(self) -> None:
        with self.db:
            self.db.execute("DELETE FROM forget_markers")

    def add_transactions(self, rows: Iterable[Transaction]) -> None:
        columns = ":txn_id, :user_id, :date, :description, :amount_paise, :direction, :balance_paise, :category, :payee"
        values = [{**_TRANSACTION.dump_python(row, mode="json"), "seq": seq} for seq, row in enumerate(rows)]
        with self.db:
            self.db.executemany(f"INSERT INTO transactions VALUES ({columns}, :seq)", values)

    def transactions(self, user_id: str, as_of: date) -> list[Transaction]:
        """One user's rows dated on or before `as_of`, oldest first."""
        sql = "SELECT * FROM transactions WHERE user_id = ? AND date <= ? ORDER BY date, seq"
        return [_TRANSACTION.validate_python(dict(row)) for row in self.db.execute(sql, (user_id, as_of.isoformat()))]

    def add_claims(self, user_id: str, claims: Iterable[Evidence]) -> None:
        """Claim ids come from the turn and position, so a replayed turn cannot add a duplicate."""
        rows = [(f"{c.source[0]}.{i}", user_id, c.key, c.model_dump_json()) for i, c in enumerate(claims)]
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO claims VALUES (?, ?, ?, ?)", rows)

    def claims(self, user_id: str) -> list[Evidence]:
        rows = self.db.execute("SELECT body FROM claims WHERE user_id = ?", (user_id,))
        found = [Evidence.model_validate_json(row["body"]) for row in rows]
        return sorted(found, key=lambda c: (c.recorded_at, c.source, c.key))

    def delete_claims(self, user_id: str, keys: Iterable[str]) -> None:
        with self.db:
            self.db.executemany("DELETE FROM claims WHERE user_id = ? AND key = ?", [(user_id, key) for key in keys])

    def add_marker(self, marker: Marker) -> None:
        """Adding the same topic again keeps the first request time, so re-runs change nothing."""
        row = (marker.user_id, " ".join(sorted(marker.families)), marker.subject_hash or "", marker.model_dump_json())
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO forget_markers VALUES (?, ?, ?, ?)", row)

    def markers(self, user_id: str) -> list[Marker]:
        rows = self.db.execute("SELECT body FROM forget_markers WHERE user_id = ? ORDER BY body", (user_id,))
        return [Marker.model_validate_json(row["body"]) for row in rows]

    def replace_records(self, user_id: str, records: Iterable[MemoryRecord]) -> None:
        rows = [(user_id, position, r.model_dump_json()) for position, r in enumerate(records)]
        with self.db:
            self.db.execute("DELETE FROM memory_records WHERE user_id = ?", (user_id,))
            self.db.executemany("INSERT INTO memory_records VALUES (?, ?, ?)", rows)

    def records(self, user_id: str) -> list[MemoryRecord]:
        rows = self.db.execute("SELECT body FROM memory_records WHERE user_id = ? ORDER BY position", (user_id,))
        return [MemoryRecord.model_validate_json(row["body"]) for row in rows]

    def log_rejection(self, turn_ref: str, reason: str) -> None:
        """Records that a claim was refused and why. Never pass the text."""
        with self.db:
            self.db.execute("INSERT INTO rejections VALUES (?, ?)", (turn_ref, reason))

    def rejections(self) -> list[tuple[str, str]]:
        return [
            (row["turn_ref"], row["reason"]) for row in self.db.execute("SELECT * FROM rejections ORDER BY turn_ref")
        ]
