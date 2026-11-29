"""Cavemem: mémoire compacte style caveman (stockage clé->valeur ultra-concis, persistant, cap taille, éviction LRU).

Un dictionnaire en mémoire avec:
- Capacité maximale (Taille).
- Éviction LRU lorsque la capacité est dépassée.
- Persistence SQLite pour la survie entre sessions.
- Format de valeur compact (JSON minimal, pas de nesting profond).
- Clés stables via osiris.core.ids.new_id pour le suivi.

Patterns suivis :
- Inspiré de osiris.core.memory mais allégé (pas de cache TTL, pas de compression).
- SQL léger via osiris.core.db.get_conn.
- Pas de dépendances lourdes (stdlib: json, time only).
"""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from osiris.core.db import get_conn
from osiris.core.ids import new_id


#: Taille par défaut du cache (entrées).
DEFAULT_CAPACITY = 100

#: Table SQL pour la persistance.
_SCHEMA = "CREATE TABLE IF NOT EXISTS cavemem (key TEXT PRIMARY KEY, value TEXT NOT NULL, expiry REAL NOT NULL DEFAULT 0, accessed REAL NOT NULL DEFAULT 0, frequency INTEGER NOT NULL DEFAULT 1)"


def _init_db() -> None:
    """Initialise la table cavemem si elle n'existe pas."""
    conn = get_conn()
    conn.execute(_SCHEMA)
    conn.commit()


class Cavemem:
    """Mémoire compacte style caveman avec LRU eviction et capacité limitée."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY):
        self.capacity = max(1, capacity)
        self._data: dict[str, Any] = {}
        self._access_order: list[str] = []  # Pour LRU
        self._frequency: dict[str, int] = {}  # Pour fréquence d'accès
        _init_db()
        self._load_from_db()

    def _load_from_db(self) -> None:
        """Charge les données depuis SQLite."""
        conn = get_conn()
        rows = conn.execute("SELECT key, value, expiry, accessed, frequency FROM cavemem").fetchall()
        now = time.time()
        for row in rows:
            key, value, expiry, accessed, frequency = row
            if expiry > 0 and expiry < now:
                # Entrée expirée, supprimer
                conn.execute("DELETE FROM cavemem WHERE key = ?", (key,))
                continue
            try:
                parsed = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                parsed = value
            self._data[key] = parsed
            self._access_order.append(key)
            self._frequency[key] = frequency

        # Nettoyer l'ordre d'accès pour les clés chargées
        self._access_order = [k for k in self._access_order if k in self._data]

    def _save_to_db(self, key: str, value: Any, expiry: float, accessed: float, frequency: int) -> None:
        """Enregistre une entrée en SQLite."""
        conn = get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO cavemem (key, value, expiry, accessed, frequency) VALUES (?, ?, ?, ?, ?)",
            (key, json.dumps(self._encode(value)), expiry, accessed, frequency),
        )
        conn.commit()

    @staticmethod
    def _encode(value: Any) -> Any:
        """Encode une valeur en format compact (JSON-safe)."""
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            return value
        if value is None:
            return None
        if isinstance(value, dict):
            return {k: Cavemem._encode(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [Cavemem._encode(v) for v in value]
        return str(value)

    def get(self, key: str, default: Any = None) -> Any:
        """Récupère une valeur par clé.

        Args:
            key: La clé à rechercher.
            default: Valeur par défaut si la clé n'existe pas ou est expirée.

        Returns:
            La valeur associée, ou default.
        """
        if key not in self._data:
            return default

        entry = self._data[key]
        now = time.time()

        # Vérifier l'expiration
        conn = get_conn()
        row = conn.execute("SELECT expiry FROM cavemem WHERE key = ?", (key,)).fetchone()
        if row and row[0] > 0 and row[0] < now:
            # Expirée, supprimer
            conn.execute("DELETE FROM cavemem WHERE key = ?", (key,))
            conn.commit()
            # Nettoyer en mémoire
            self._data.pop(key, None)
            self._access_order = [k for k in self._access_order if k != key]
            self._frequency.pop(key, None)
            return default

        # Mettre à jour l'accès LRU et fréquence
        self._update_access(key)

        return entry

    def _update_access(self, key: str) -> None:
        """Met à jour les compteurs d'accès pour le LRU."""
        now = time.time()
        self._frequency[key] = self._frequency.get(key, 0) + 1

        # Déplacer la clé en fin d'ordre (la plus récemment utilisée)
        if key in self._access_order:
            self._access_order.remove(key)
        self._access_order.append(key)

        # Mettre à jour en DB
        conn = get_conn()
        conn.execute(
            "UPDATE cavemem SET accessed = ?, frequency = ? WHERE key = ?",
            (now, self._frequency[key], key),
        )
        conn.commit()

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        """Associe une valeur à une clé avec capacité limitée.

        Si la capacité est atteinte, la clé moins récemment utilisée est évacuée.

        Args:
            key: La clé.
            value: La valeur à stocker.
            ttl: Time to live en secondes (optionnel). 0 ou None = pas d'expiration.
        """
        now = time.time()
        expiry = now + ttl if ttl else 0

        # Vérifier si la clé existe déjà
        if key in self._data:
            # Mise à jour en place
            self._data[key] = value
            self._save_to_db(key, value, expiry, now, self._frequency.get(key, 0) + 1)
            self._update_access(key)
            return

        # Vérifier si on dépasse la capacité
        if len(self._data) >= self.capacity and key not in self._data:
            # Éviction LRU : retirer la première entrée (la moins récemment utilisée)
            lru_key = self._access_order[0] if self._access_order else None

            if lru_key:
                # Supprimer de la mémoire
                self._data.pop(lru_key, None)
                # Supprimer de la liste d'ordre
                self._access_order = self._access_order[1:]
                # Supprimer de la fréquence
                self._frequency.pop(lru_key, None)
                # Supprimer de SQLite
                conn = get_conn()
                conn.execute("DELETE FROM cavemem WHERE key = ?", (lru_key,))
                conn.commit()

        # Ajouter la nouvelle entrée
        self._data[key] = value
        self._access_order.append(key)
        self._frequency[key] = self._frequency.get(key, 0) + 1
        self._save_to_db(key, value, expiry, now, self._frequency[key])

    def delete(self, key: str) -> bool:
        """Supprime une clé.

        Args:
            key: La clé à supprimer.

        Returns:
            True si la clé a été supprimée, False sinon.
        """
        if key not in self._data:
            return False

        del self._data[key]
        self._access_order = [k for k in self._access_order if k != key]
        self._frequency.pop(key, None)

        conn = get_conn()
        cur = conn.execute("DELETE FROM cavemem WHERE key = ?", (key,))
        conn.commit()
        return cur.rowcount > 0

    def __contains__(self, key: object) -> bool:
        """Vérifie si une clé existe (non expirée)."""
        if key not in self._data:
            return False
        now = time.time()
        conn = get_conn()
        row = conn.execute("SELECT expiry FROM cavemem WHERE key = ?", (str(key),)).fetchone()
        if row and row[0] > 0 and row[0] < now:
            return False
        return True

    def __getitem__(self, key: str) -> Any:
        """Accès dictionnaire-like: cm[key]."""
        val = self.get(key)
        if val is None and key not in self._data:
            raise KeyError(key)
        return val

    def __setitem__(self, key: str, value: Any) -> None:
        """Accès dictionnaire-like: cm[key] = value."""
        self.set(key, value)

    def __delitem__(self, key: str) -> None:
        """Accès dictionnaire-like: del cm[key]."""
        if not self.delete(key):
            raise KeyError(key)

    def __len__(self) -> int:
        """Nombre d'entrées actives."""
        return len(self._data)

    def __contains__internal(self, key: str) -> bool:
        """Vérification interne (non expirée)."""
        return key in self._data

    def get_all(self) -> dict[str, Any]:
        """Retourne toutes les entrées actives."""
        return dict(self._data)

    def clear(self) -> None:
        """Nettoie tout."""
        self._data.clear()
        self._access_order.clear()
        self._frequency.clear()
        conn = get_conn()
        conn.execute("DELETE FROM cavemem")
        conn.commit()

    def keys(self) -> list[str]:
        """Liste toutes les clés."""
        return list(self._data.keys())

    def values(self) -> list[Any]:
        """Liste toutes les valeurs."""
        return list(self._data.values())

    def items(self) -> list[tuple[str, Any]]:
        """Liste toutes les paires clé-valeur."""
        return list(self._data.items())


def make_cavemem(capacity: int = DEFAULT_CAPACITY) -> Cavemem:
    """Factory pour créer un cache cavemem.

    Args:
        capacity: Nombre maximum d'entrées.

    Returns:
        Une instance Cavemem configurée.
    """
    return Cavemem(capacity=capacity)