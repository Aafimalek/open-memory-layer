"""Input files and the SQLite store.

The store holds three inputs (transactions, claims, markers) and one output
(memory_records, rebuilt by `project`). Only markers survive `reset_replay`.
"""

import csv
import json
import sqlite3
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from memory_layer.models import (
    Category,
    Evidence,
    Marker,
    MemoryRecord,
    Probe,
    Transaction,
    Turn,
)
from memory_layer.money import to_paise
from memory_layer.naming import brand

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    txn_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    date TEXT NOT NULL,
    description TEXT NOT NULL,
    amount_paise INTEGER NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('debit', 'credit')),
    balance_paise INTEGER NOT NULL,
    category TEXT NOT NULL,
    payee TEXT NOT NULL,
    seq INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS transactions_by_day ON transactions (user_id, date, seq);
CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forget_markers (
    user_id TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (user_id, body)
);
CREATE TABLE IF NOT EXISTS memory_records (
    user_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (user_id, position)
);
CREATE TABLE IF NOT EXISTS rejections (
    turn_ref TEXT NOT NULL,
    reason TEXT NOT NULL
);
"""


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
            turns.append(
                Turn(
                    conversation_id=chat["conversation_id"],
                    user_id=chat["user_id"],
                    index=index,
                    ts=datetime.fromisoformat(turn["ts"]),
                    text=turn["text"],
                )
            )
    return sorted(turns, key=lambda t: (t.ts, t.conversation_id, t.index))


def read_probes(path: Path) -> list[Probe]:
    return [
        Probe(p["probe_id"], p["user_id"], date.fromisoformat(p["asked_on"]), p["question"])
        for p in json.loads(path.read_text(encoding="utf-8"))
    ]


class Store:
    """Owns the database. `Store(":memory:")` works for tests."""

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
        with self.db:
            for seq, t in enumerate(rows):
                if t.category is None:
                    raise ValueError(f"{t.txn_id} has no category")
                self.db.execute(
                    "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        t.txn_id,
                        t.user_id,
                        t.date.isoformat(),
                        t.description,
                        t.amount_paise,
                        t.direction,
                        t.balance_paise,
                        t.category.value,
                        t.payee,
                        seq,
                    ),
                )

    def transactions(self, user_id: str, as_of: date) -> list[Transaction]:
        """One user's rows dated on or before `as_of`, oldest first."""
        rows = self.db.execute(
            "SELECT * FROM transactions WHERE user_id = ? AND date <= ? ORDER BY date, seq",
            (user_id, as_of.isoformat()),
        )
        return [
            Transaction(
                txn_id=r["txn_id"],
                user_id=r["user_id"],
                date=date.fromisoformat(r["date"]),
                description=r["description"],
                amount_paise=r["amount_paise"],
                direction=r["direction"],
                balance_paise=r["balance_paise"],
                category=Category(r["category"]),
                payee=r["payee"],
            )
            for r in rows
        ]

    def add_claims(self, user_id: str, claims: Iterable[Evidence]) -> None:
        """Claim ids come from the turn and position, so a replayed turn cannot add a duplicate."""
        with self.db:
            for position, claim in enumerate(claims):
                self.db.execute(
                    "INSERT OR REPLACE INTO claims VALUES (?, ?, ?)",
                    (f"{claim.source[0]}.{position}", user_id, claim.model_dump_json()),
                )

    def claims(self, user_id: str) -> list[Evidence]:
        rows = self.db.execute("SELECT body FROM claims WHERE user_id = ?", (user_id,))
        found = [Evidence.model_validate_json(r["body"]) for r in rows]
        return sorted(found, key=lambda c: (c.recorded_at, c.source, c.key))

    def delete_claims(self, user_id: str, keys: Iterable[str]) -> None:
        doomed = set(keys)
        rows = self.db.execute("SELECT claim_id, body FROM claims WHERE user_id = ?", (user_id,)).fetchall()
        with self.db:
            for row in rows:
                if Evidence.model_validate_json(row["body"]).key in doomed:
                    self.db.execute("DELETE FROM claims WHERE claim_id = ?", (row["claim_id"],))

    def add_marker(self, marker: Marker) -> None:
        """Adding the same topic again keeps the first request time, so re-runs change nothing."""
        same = [m for m in self.markers(marker.user_id) if _topic(m) == _topic(marker)]
        if same:
            return
        with self.db:
            self.db.execute("INSERT INTO forget_markers VALUES (?, ?)", (marker.user_id, marker.model_dump_json()))

    def markers(self, user_id: str) -> list[Marker]:
        rows = self.db.execute("SELECT body FROM forget_markers WHERE user_id = ? ORDER BY body", (user_id,))
        return [Marker.model_validate_json(r["body"]) for r in rows]

    def replace_records(self, user_id: str, records: Iterable[MemoryRecord]) -> None:
        with self.db:
            self.db.execute("DELETE FROM memory_records WHERE user_id = ?", (user_id,))
            self.db.executemany(
                "INSERT INTO memory_records VALUES (?, ?, ?)",
                [(user_id, i, r.model_dump_json()) for i, r in enumerate(records)],
            )

    def records(self, user_id: str) -> list[MemoryRecord]:
        rows = self.db.execute("SELECT body FROM memory_records WHERE user_id = ? ORDER BY position", (user_id,))
        return [MemoryRecord.model_validate_json(r["body"]) for r in rows]

    def log_rejection(self, turn_ref: str, reason: str) -> None:
        """Records that a claim was refused and why. Never pass the text."""
        with self.db:
            self.db.execute("INSERT INTO rejections VALUES (?, ?)", (turn_ref, reason))

    def rejections(self) -> list[tuple[str, str]]:
        return [(r["turn_ref"], r["reason"]) for r in self.db.execute("SELECT * FROM rejections ORDER BY turn_ref")]


def _topic(marker: Marker) -> tuple[frozenset[str], str | None]:
    return frozenset(marker.families), marker.subject_hash
