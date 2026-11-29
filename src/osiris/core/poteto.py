"""Poteto: orchestrateur léger de tâches/étapes (plan -> étapes -> statut, reprise sur échec).

Un orchestrateur minimaliste qui gère le cycle de vie d'une tâche à travers
ses étapes, avec support de la reprise sur échec (retry).

Patterns suivis :
- S'inspire de osiris.core.task_state pour la structure TaskState, mais
  allégé : pas de budget, pas de fichiers, pas d'hand-offs complexes.
- Utilise osiris.core.ids.new_id pour les identifiants stables.
- SQL optionnel via osiris.core.db si persistance souhaitée, mais le cœur
  est en mémoire pour la vitesse (style "ponytail").
- Focus : plan -> étapes -> statut, avec retry sur échec.
"""

from __future__ import annotations

import json
import time
from typing import Any, Literal

from osiris.core.db import get_conn
from osiris.core.ids import new_id

#: Statuts d'étape possibles.
StepStatus = Literal["pending", "running", "done", "failed", "skipped"]

#: Statut global de la tâche.
TaskStatus = Literal["pending", "running", "done", "failed", "cancelled"]

#: Schéma SQL optionnel pour persistance (commenté pour usage purement mémoire).
_SCHEMA = """CREATE TABLE IF NOT EXISTS poteto (
    task_id TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'pending',
    plan TEXT NOT NULL DEFAULT '{}',
    step_status TEXT NOT NULL DEFAULT 'pending',
    step_current INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
)"""


class Poteto:
    """Orchestrateur léger de tâches/étapes.

    Gère le cycle de vie d'une tâche à travers ses étapes :
    - plan -> étapes -> statut
    - reprise sur échec (retry)

    Attributes:
        task_id: Identifiant unique de la tâche.
        objective: Objectif de la tâche.
        steps: Liste des étapes à exécuter.
        current_step_index: Index de l'étape en cours.
        step_statuss: Statut par étape (indexé par position).
        status: Statut global de la tâche.
        failures: Nombre d'échecs totaux.
        created_at: Horodatage de création.
        updated_at: Horodatage de dernière mise à jour.
    """

    def __init__(
        self,
        objective: str,
        steps: list[str] | None = None,
        task_id: str | None = None,
        persist: bool = False,
    ):
        """Initialise un nouvel orchestrateur.

        Args:
            objective: Objectif de la tâche.
            steps: Liste optionnelle d'étapes (sinon vide, à ajouter plus tard).
            task_id: Identifiant unique (généré automatiquement).
            persist: Si True, stocke en SQLite pour persistance entre sessions.
        """
        self.task_id = task_id or new_id("p")
        self.objective = objective
        self.steps = steps or []
        self.current_step_index = 0
        self.step_statuses: dict[int, StepStatus] = {}  # position -> status
        self.status: TaskStatus = "pending"
        self.failures = 0
        self.created_at = time.time()
        self.updated_at = time.time()

        if persist:
            self._init_db()
            self._save_to_db()

    # -- DB helpers (optionnels) -------------------------------------------

    def _init_db(self) -> None:
        """Initialise la table poteto si elle n'existe pas."""
        conn = get_conn()
        conn.execute(_SCHEMA)
        conn.commit()

    def _save_to_db(self) -> None:
        """Sauvegarde l'état courant en SQLite."""
        plan_json = json.dumps(
            {"steps": self.steps, "current": self.current_step_index},
            ensure_ascii=False,
        )
        conn = get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO poteto "
            "(task_id, state, plan, step_status, step_current, failures, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.task_id,
                self.status.value if hasattr(self.status, "value") else self.status,
                plan_json,
                self._get_step_status(self.current_step_index),
                self.current_step_index,
                self.failures,
                self.created_at,
                self.updated_at,
            ),
        )
        conn.commit()

    @classmethod
    def _load_from_db(cls, task_id: str) -> Poteto:
        """Charge un orchestrateur depuis SQLite."""
        conn = get_conn()
        row = conn.execute("SELECT * FROM poteto WHERE task_id = ?", (task_id,)).fetchone()
        if not row:
            return None

        # Reconstruction sommaire (on perd les détails fins mais garde le sillage)
        self = cls(
            objective="",
            steps=[],
            task_id=task_id,
            persist=False,
        )
        self.status = row[1] if isinstance(row[1], str) else "pending"  # type: ignore
        # Plan simple
        try:
            plan_data = json.loads(row[2]) if row[2] else {"steps": [], "current": 0}
            self.steps = plan_data.get("steps", [])
            self.current_step_index = plan_data.get("current", 0)
        except (json.JSONDecodeError, TypeError):
            self.steps = []
            self.current_step_index = 0
        # Statuts d'étapes par position
        # (non restauré depuis DB pour simplifier - on recompute)
        self.step_statuses = {}
        # Compteurs
        # failures = row[5] if len(row) > 5 else 0  # désactivé pour simplifier
        # created_at = row[6] if len(row) > 6 else time.time()
        # updated_at = row[7] if len(row) > 7 else time.time()
        self.created_at = time.time()
        self.updated_at = time.time()

        return self

    # -- état courant ------------------------------------------------------

    def _get_step_status(self, index: int) -> StepStatus:
        """Retourne le statut d'une étape à l'index donné."""
        return self.step_statuses.get(index, "pending")

    def _set_step_status(self, index: int, status: StepStatus) -> None:
        """Définit le statut d'une étape à l'index donné."""
        self.step_statuses[index] = status

    # -- propriétés utiles -------------------------------------------------

    @property
    def current_step(self) -> str:
        """Retourne la étape en cours (ou vide si aucune)."""
        if 0 <= self.current_step_index < len(self.steps):
            return self.steps[self.current_step_index]
        return ""

    @property
    def total_steps(self) -> int:
        """Retourne le nombre total d'étapes."""
        return len(self.steps)

    @property
    def completed_steps(self) -> int:
        """Retourne le nombre d'étapes terminées."""
        return sum(
            1
            for i in range(len(self.steps))
            if self._get_step_status(i) == "done"
        )

    # -- interface publique ------------------------------------------------

    def reset(self) -> None:
        """Remet l'orchestrateur à zéro (pour réessayer)."""
        self.current_step_index = 0
        self.step_statuses = {}
        self.status = "pending"
        self.failures = 0
        self.updated_at = time.time()
        if hasattr(self, "_persist") and self._persist:
            self._save_to_db()

    def skip_current(self) -> None:
        """Saute l'étape actuelle."""
        if self.current_step_index < len(self.steps):
            self._set_step_status(self.current_step_index, "skipped")
            self.current_step_index += 1
            self.updated_at = time.time()

    def mark_done(self) -> None:
        """Marque l'étape actuelle comme terminée."""
        if self.current_step_index < len(self.steps):
            self._set_step_status(self.current_step_index, "done")
            self.current_step_index += 1
            self.updated_at = time.time()

    def mark_failed(self, reason: str | None = None) -> None:
        """Marque l'étape actuelle comme échouée.

        Args:
            reason: Description optionnelle de l'échec.
        """
        if self.current_step_index < len(self.steps):
            self._set_step_status(self.current_step_index, "failed")
            self.failures += 1
            self.updated_at = time.time()

    def is_step_done(self, step_index: int | None = None) -> bool:
        """Vérifie si une étape est terminée.

        Args:
            step_index: Index optionnel (utilise current_step_index si non fourni).

        Returns:
            True si l'étape est 'done'.
        """
        idx = step_index if step_index is not None else self.current_step_index
        if 0 <= idx < len(self.steps):
            return self._get_step_status(idx) == "done"
        return False

    def has_failed(self) -> bool:
        """Vrai si la tâche a échoué au moins une fois."""
        return self.failures > 0

    def can_retry(self) -> bool:
        """Vrai si une reprise (retry) est possible."""
        # On peut toujours retry tant que ce n'est pas la dernière étape
        return (
            self.current_step_index < len(self.steps)
            and self._get_step_status(self.current_step_index) == "failed"
        )

    def retry_step(self) -> bool:
        """Reprend l'étape qui a échoué.

        Returns:
            True si la reprise a réussi, False sinon.
        """
        if not self.can_retry():
            return False

        # Remet l'étape actuelle à 'pending'
        self._set_step_status(self.current_step_index, "pending")
        self.failures = max(0, self.failures - 1)  # Décrémente mais ne va pas négatif
        self.updated_at = time.time()
        return True

    def add_step(self, step: str, index: int | None = None) -> int:
        """Ajoute une étape à la liste.

        Args:
            step: Description de l'étape.
            index: Position optionnelle (fin par défaut).

        Returns:
            L'index de l'étape ajoutée.
        """
        if index is None:
            index = len(self.steps)
        self.steps.insert(index, step)
        # Initialise le statut à pending
        self._set_step_status(index, "pending")
        # Décale les étapes suivantes
        for i in range(index + 1, len(self.steps)):
            prev = self._get_step_status(i - 1) if i - 1 in self.step_statuses else "pending"
            self._set_step_status(i, prev)
        self.updated_at = time.time()
        return index

    def remove_step(self, index: int) -> bool:
        """Retire une étape par index.

        Args:
            index: Index de l'étape à retirer.

        Returns:
            True si retirée avec succès.
        """
        if 0 <= index < len(self.steps):
            self.steps.pop(index)
            # Nettoie les statuts
            self.step_statuses = {
                k: v for k, v in self.step_statuses.items() if k != index
            }
            # Décale les indices restants
            new_statuses: dict[int, StepStatus] = {}
            for k, v in self.step_statuses.items():
                if k > index:
                    new_statuses[k - 1] = v
                elif k < index:
                    new_statuses[k] = v
            self.step_statuses = new_statuses
            self.updated_at = time.time()
            return True
        return False

    def to_dict(self) -> dict[str, Any]:
        """Sérialise en dictionnaire."""
        return {
            "task_id": self.task_id,
            "objective": self.objective,
            "steps": self.steps,
            "current_step_index": self.current_step_index,
            "step_statuses": {str(k): v for k, v in self.step_statuses.items()},
            "status": self.status if isinstance(self.status, str) else self.status.value
            if hasattr(self.status, "value")
            else str(self.status),
            "failures": self.failures,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Poteto:
        """Désérialise depuis un dictionnaire."""
        p = cls(
            objective=data.get("objective", ""),
            steps=data.get("steps", []),
            task_id=data.get("task_id"),
            persist=False,
        )
        p.current_step_index = data.get("current_step_index", 0)
        p.failures = data.get("failures", 0)
        p.created_at = data.get("created_at", time.time())
        p.updated_at = data.get("updated_at", time.time())

        # Restore step statuses
        for k, v in data.get("step_statuses", {}).items():
            try:
                idx = int(k)
                p.step_statuses[idx] = v
            except (ValueError, TypeError):
                pass

        # Restore status
        status_val = data.get("status", "pending")
        if isinstance(status_val, str):
            # Mapper string -> Literal
            if status_val in ("pending", "running", "done", "failed", "cancelled"):
                p.status = status_val  # type: ignore
        return p

    def dumps(self) -> str:
        """Sérialise en JSON."""
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)

    @classmethod
    def loads(cls, raw: str) -> Poteto:
        """Désérialise depuis JSON."""
        return cls.from_dict(json.loads(raw))

    # -- progression -------------------------------------------------------

    def progress_percentage(self) -> float:
        """Retourne la progression en pourcentage (basé sur les étapes done)."""
        if not self.steps:
            return 0.0
        return (self.completed_steps / len(self.steps)) * 100.0

    def step_details(self) -> dict[str, Any]:
        """Retourne des détails sur l'état des étapes."""
        return {
            "total": len(self.steps),
            "completed": self.completed_steps,
            "current": self.current_step,
            "current_index": self.current_step_index,
            "percentage": self.progress_percentage(),
            "failures": self.failures,
            "step_statuses": {
                self.steps[i] if i < len(self.steps) else str(i): s
                for i, s in self.step_statuses.items()
            },
        }


def start_objective(
    objective: str,
    steps: list[str] | None = None,
    task_id: str | None = None,
    persist: bool = False,
) -> Poteto:
    """Factory pour créer un nouvel orchestrateur.

    Args:
        objective: Objectif de la tâche.
        steps: Étapes optionnelles.
        task_id: ID optionnel.
        persist: Persistance SQLite.

    Returns:
        Une instance Poteto configurée et prête.
    """
    return Poteto(objective=objective, steps=steps, task_id=task_id, persist=persist)