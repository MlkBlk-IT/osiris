# debt_ledger.py - Unpaid debt ledger for OSIRIS
# Tracks technical/decision debts in suspension

import os
import time

from osiris.config import Settings
from osiris.core.db import get_conn

settings = Settings()


def _init_db() -> None:
    """Initialise la base de donn'e si n'est d'j'exist'e."""
    path = settings.db_path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = get_conn()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS debt_ledger ("
        "id TEXT PRIMARY KEY, "
        "description TEXT NOT NULL, "
        "priority TEXT NOT NULL DEFAULT 'medium', "
        "timestamp REAL NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'open', "
        "task_id TEXT, "
        "linked_task TEXT)"
    )
    conn.commit()


def new_id(prefix: str = "d") -> str:
    """G'ne un nouvel identifiant unique."""
    return f"{prefix}_{int(time.time() * 1000):013x}"


def DebtEntry(description: str, priority: str, task_id: str = "", linked_task: str = "") -> dict:
    """Cre' un entry de dette."""
    return {
        "id": new_id(),
        "description": description,
        "priority": priority,
        "task_id": task_id,
        "linked_task": linked_task,
        "timestamp": time.time(),
        "status": "open",
    }


def add(
    description: str,
    priority: str = "medium",
    task_id: str = "",
    linked_task: str = "",
) -> dict:
    """Ajoute une dette au ledger.

    Args:
        description: Description de la dette.
        priority: Priorite' (low/medium/high).
        task_id: T'che li'e (optionnel).
        linked_task: T'che li'e plus sp'cifique (optionnel).

    Returns:
        L'entree de dette cr'ee.
    """
    _init_db()
    entry = DebtEntry(description, priority, task_id, linked_task)
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO debt_ledger "
        "(id, description, priority, timestamp, status, task_id, linked_task) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (entry["id"], entry["description"], entry["priority"], entry["timestamp"], entry["status"],
         entry["task_id"], entry["linked_task"]),
    )
    conn.commit()
    return entry


def record(
    task_id: str,
    description: str,
    priority: str = "medium",
    linked_task: str | None = None,
    status: str = "open",
) -> dict:
    """Enregistre une entr'e de dette technique.

    Args:
        task_id: Identifiant de la t'che li'e.
        description: Description de la dette.
        priority: Priorite' ('low', 'medium', 'high', 'critical').
        linked_task: T'che li'e (optionnel).
        status: Statut ('open' ou 'paid').

    Returns:
        Le dictionnaire de l'entr'e enregistr'e.
    """
    _init_db()
    entry_id = new_id("d")
    ts = time.time()

    conn = get_conn()
    conn.execute(
        "INSERT INTO debt_ledger "
        "(id, task_id, description, priority, status, linked_task, timestamp) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (entry_id, task_id, description, priority, status, linked_task, ts),
    )
    conn.commit()

    return {
        "id": entry_id,
        "task_id": task_id,
        "description": description,
        "priority": priority,
        "status": status,
        "linked_task": linked_task,
        "ts": ts,
    }


def mark_paid(debt_id: str) -> bool:
    """Marque une dette comme pay'e.

    Args:
        debt_id: ID de la dette ' marquer.

    Returns:
        True si la dette a't trouv'e et marqu'e, False sinon.
    """
    _init_db()
    conn = get_conn()
    cur = conn.execute(
        "UPDATE debt_ledger SET status = 'paid' WHERE id = ?",
        (debt_id,),
    )
    conn.commit()
    return cur.rowcount > 0


def get_open(debt_id: str | None = None, task_id: str | None = None) -> list[dict]:
    """R'cup're les dettesouvertes.

    Args:
        debt_id: ID sp'cifique (optionnel).
        task_id: Filtrer par task (optionnel).

    Returns:
        Liste des dettesouvertes.
    """
    _init_db()
    conn = get_conn()
    if debt_id:
        row = conn.execute(
            "SELECT id, description, priority, timestamp, status, task_id, linked_task "
            "FROM debt_ledger WHERE id = ? AND status = 'open'",
            (debt_id,),
        ).fetchone()
        if row:
            return [
                {
                    "id": row["id"],
                    "description": row["description"],
                    "priority": row["priority"],
                    "timestamp": row["timestamp"],
                    "status": row["status"],
                    "task_id": row["task_id"],
                    "linked_task": row["linked_task"],
                }
            ]
        return []

    where = "status = 'open'"
    params: list = []
    if task_id:
        where += " AND task_id = ?"
        params.append(task_id)

    rows = conn.execute(
        "SELECT id, description, priority, timestamp, status, task_id, linked_task "
        f"FROM debt_ledger WHERE {where} ORDER BY timestamp ASC",
        params,
    ).fetchall()
    return [
        {
            "id": r["id"],
            "description": r["description"],
            "priority": r["priority"],
            "timestamp": r["timestamp"],
            "status": r["status"],
            "task_id": r["task_id"],
            "linked_task": r["linked_task"],
        }
        for r in rows
    ]


def get_all() -> list[dict]:
    """R'cup're toutes les dettes.

    Returns:
        Liste de toutes les dettes.
    """
    _init_db()
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, description, priority, timestamp, status, task_id, linked_task "
        "FROM debt_ledger ORDER BY timestamp ASC"
    ).fetchall()
    return [
        {
            "id": r["id"],
            "description": r["description"],
            "priority": r["priority"],
            "timestamp": r["timestamp"],
            "status": r["status"],
            "task_id": r["task_id"],
            "linked_task": r["linked_task"],
        }
        for r in rows
    ]


def list_by_priority(priority: str) -> list[dict]:
    """Filtre par priorit'e.

    Args:
        priority: Priorite' 'low', 'medium', 'high', 'critical'.

    Returns:
        Liste des dettes avec cette priorit'.
    """
    _init_db()
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, description, priority, timestamp, status, task_id, linked_task "
        "FROM debt_ledger "
        "WHERE priority = ? ORDER BY timestamp ASC",
        (priority,),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "description": r["description"],
            "priority": r["priority"],
            "timestamp": r["timestamp"],
            "status": r["status"],
            "task_id": r["task_id"],
            "linked_task": r["linked_task"],
        }
        for r in rows
    ]


def count_open(task_id: str | None = None) -> int:
    """Compte les dettesouvertes.

    Args:
        task_id: Filtrer par task (optionnel).

    Returns:
        Nombre de dettesouvertes.
    """
    _init_db()
    conn = get_conn()
    if task_id:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM debt_ledger WHERE task_id = ? AND status = 'open'",
            (task_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM debt_ledger WHERE status = 'open'"
        ).fetchone()
    return int(row["n"])


def delete(debt_id: str) -> bool:
    """Supprime une dette du ledger.

    Args:
        debt_id: ID de la dette ' supprimer.

    Returns:
        True si la dette a't supprim'e, False si introuvable.
    """
    _init_db()
    conn = get_conn()
    cur = conn.execute(
        "DELETE FROM debt_ledger WHERE id = ?",
        (debt_id,),
    )
    conn.commit()
    return cur.rowcount > 0


def dump(task_id: str | None = None) -> str:
    """Exporte les dettes au format JSON/texte.

    Args:
        task_id: Filtrer par task (optionnel).

    Returns:
        Repr'sentation textuelle des dettes.
    """
    _init_db()
    conn = get_conn()

    if task_id:
        rows = conn.execute(
            "SELECT id, description, priority, timestamp, status, task_id, linked_task "
            "FROM debt_ledger "
            "WHERE task_id = ? ORDER BY timestamp ASC",
            (task_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, description, priority, timestamp, status, task_id, linked_task "
            "FROM debt_ledger "
            "ORDER BY timestamp ASC"
        ).fetchall()

    if not rows:
        return "{}"

    items = []
    for r in rows:
        items.append(
            f'  "{r["id"]}": {{"description": "{r["description"]}", "priority": "{r["priority"]}", '
            f'"timestamp": {r["timestamp"]}, "status": "{r["status"]}", '
            f'"task_id": "{r["task_id"]}", "linked_task": "{r["linked_task"]}"}}'
        )

    return "{" + ",\n".join(items) + "}"


if __name__ == "__main__":
    # Test basic operations when run directly
    _init_db()
    e = record(
        task_id="task-1",
        description="Refactor authentication module",
        priority="high",
        linked_task="task-2",
    )
    print(f"Recorded: {e}")
    print(f"Open for task-1: {get_open(task_id='task-1')}")
    print(f"Mark paid: {mark_paid(e['id'])}")
    print(f"Open after paid: {get_open(task_id='task-1')}")
    print(f"Dump: {dump('task-1')}")
    print(f"All: {get_all()}")
    print(f"Count open: {count_open('task-1')}")
    print(f"Delete: {delete(e['id'])}")
    print(f"Count after delete: {count_open('task-1')}")
