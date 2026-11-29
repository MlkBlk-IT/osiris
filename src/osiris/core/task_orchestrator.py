# task_orchestrator.py - Poteto: lightweight task orchestration
# Plan -> steps -> status, retry on failure

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from osiris.core.ids import new_id

DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY = 0.5  # seconds


@dataclass
class Step:
    """Une étape du plan d'exécution."""
    name: str
    #: Fonction callable qui retourne True si succès, False si échec
    action: Callable[[], bool]
    #: Description humaine de l'étape
    description: str = ""
    #: Nombre d'essais déjà tentés
    retry_count: int = 0
    #: Dernier statut: 'pending', 'running', 'success', 'failed'
    status: str = "pending"
    #: Horodatage du dernier passage
    last_run_at: float | None = None
    #: Erreur rencontrée (le cas échéant)
    error: str | None = None


@dataclass
class Plan:
    """Un plan d'exécution composé d'étapes."""
    name: str = "unnamed"
    steps: list[Step] = field(default_factory=list)
    #: Index de l'étape courante (0-based)
    current_index: int = 0
    #: Étapes terminées avec succès
    completed: list[str] = field(default_factory=list)
    #: Étapes ayant échoué (pour référence)
    failed: list[str] = field(default_factory=list)

    def add_step(self, name: str, action: Callable[[], bool], description: str = "") -> Step:
        """Ajoute une étape au plan."""
        step = Step(name=name, action=action, description=description)
        self.steps.append(step)
        return step

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "steps": [s.to_dict() for s in self.steps],
            "current_index": self.current_index,
            "completed": self.completed,
            "failed": self.failed,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Plan:
        plan = cls(name=data.get("name", "unnamed"), current_index=data.get("current_index", 0))
        plan.completed = data.get("completed", [])
        plan.failed = data.get("failed", [])
        for sdata in data.get("steps", []):
            step = Step(
                name=sdata["name"],
                action=None,  # action cannot be serialized, must be rebound
                description=sdata.get("description", ""),
                retry_count=sdata.get("retry_count", 0),
                status=sdata.get("status", "pending"),
                last_run_at=sdata.get("last_run_at"),
                error=sdata.get("error"),
            )
            plan.steps.append(step)
        return plan

    def to_dict(self) -> dict[str, Any]:
        """Sérialisation compatible avec dict (pour JSON)."""
        return {
            "name": self.name,
            "steps": [
                {
                    "name": s.name,
                    "description": s.description,
                    "status": s.status,
                    "retry_count": s.retry_count,
                    "last_run_at": s.last_run_at,
                    "error": s.error,
                }
                for s in self.steps
            ],
            "current_index": self.current_index,
            "completed": self.completed,
            "failed": self.failed,
        }


@dataclass
class TaskOrchestrator:
    """Orchestrateur léger de tâches/étapes (plan -> étapes -> statut, reprise sur échec)."""

    task_id: str = field(default_factory=lambda: new_id("o"))
    objective: str = ""
    plan: Plan = field(default_factory=Plan)
    #: Statut global: 'pending', 'running', 'completed', 'failed'
    status: str = "pending"
    #: Nombre total d'essais échoués
    total_failures: int = 0
    #: Dernière mise à jour
    updated_at: float = field(default_factory=time.time)
    #: Si True, s'arrête au premier échec
    stop_on_failure: bool = False
    #: Nombre maximum d'essais globaux
    max_retries: int = DEFAULT_MAX_RETRIES
    #: Délai entre les essais (secondes)
    retry_delay: float = DEFAULT_RETRY_DELAY

    # -- état interne --------------------------------------------------------

    _running: bool = False
    _current_step_index: int = 0

    # -- cycle d'exécution ---------------------------------------------------

    def run(self) -> dict[str, Any]:
        """Exécute le plan étape par étape avec gestion d'échec.

        Returns:
            Dictionnaire contenant le résultat final du plan.
        """
        self.status = "running"
        self._running = True
        self._current_step_index = 0
        self.total_failures = 0
        self.plan.completed = []
        self.plan.failed = []
        self.updated_at = time.time()

        try:
            while self._running and self._current_step_index < len(self.plan.steps):
                step = self.plan.steps[self._current_step_index]
                result = self._execute_step(step)

                if result["status"] == "success":
                    self.plan.completed.append(step.name)
                    self._current_step_index += 1
                elif result["status"] == "failed":
                    self.plan.failed.append(step.name)
                    self.total_failures += 1
                    if self.stop_on_failure:
                        self.status = "failed"
                        break
                    # Retry the same step
                    if self._should_retry(step):
                        # Stay on same step, retry
                        continue
                    else:
                        # No more retries, move on
                        self._current_step_index += 1
                else:
                    # Unknown status, stop
                    self.status = "failed"
                    break
        except Exception as e:
            self.status = "failed"
            self.plan.failed.append(f"orchestrator_error:{str(e)}")
            self.total_failures += 1

        self.status = self._determine_final_status()
        self._running = False
        self.updated_at = time.time()

        return self._result()

    def _execute_step(self, step: Step) -> dict[str, Any]:
        """Exécute une étape unique avec retry.

        Args:
            step: L'étape à exécuter.

        Returns:
            Dictionnaire avec 'status' (success/failed) et 'error' le cas échéant.
        """
        step.status = "running"
        step.last_run_at = time.time()

        max_retries = self.max_retries if self.max_retries > 0 else DEFAULT_MAX_RETRIES
        delay = self.retry_delay if self.retry_delay > 0 else DEFAULT_RETRY_DELAY

        for attempt in range(max_retries):
            step.retry_count = attempt
            try:
                success = step.action()
                if success:
                    step.status = "success"
                    return {"status": "success"}
            except Exception as e:
                step.error = str(e)

            # Last attempt or no more retries
            if attempt < max_retries - 1:
                # Attendre avant retry
                time.sleep(delay)
            # Sinon, on sort de la boucle et on considère comme échec

        step.status = "failed"
        step.error = step.error or "Max retries exceeded"
        return {"status": "failed", "error": step.error}

    def _should_retry(self, step: Step) -> bool:
        """Détermine si on doit retry l'étape actuelle."""
        if step.retry_count >= (self.max_retries if self.max_retries > 0 else DEFAULT_MAX_RETRIES):
            return False
        # Toujours retry sauf si max_retries=0 (désactivé)
        return self.max_retries > 0 and self.max_retries != -1

    def _determine_final_status(self) -> str:
        """Détermine le statut final global."""
        if not self._running and self._current_step_index >= len(self.plan.steps):
            if self.plan.failed and not self.stop_on_failure:
                # On a poursuivi malgré des échecs
                return "completed_with_errors" if self.plan.completed else "failed"
            elif self.plan.failed and self.stop_on_failure:
                return "failed"
            return "completed"
        return self.status

    def _result(self) -> dict[str, Any]:
        """Retourne le résultat formaté."""
        return {
            "task_id": self.task_id,
            "objective": self.objective,
            "status": self.status,
            "total_steps": len(self.plan.steps),
            "completed_steps": len(self.plan.completed),
            "failed_steps": len(self.plan.failed),
            "completed": self.plan.completed,
            "failed": self.plan.failed,
            "updated_at": self.updated_at,
        }

    # -- helpers ------------------------------------------------------------

    def reset(self) -> None:
        """Remet à zéro l'orchestrateur."""
        self.status = "pending"
        self._running = False
        self._current_step_index = 0
        self.total_failures = 0
        self.plan = Plan(name=self.plan.name)
        self.updated_at = time.time()

    def skip_step(self, step_name: str) -> None:
        """Saute une étape par nom."""
        self.plan.completed.append(step_name)
        # Trouver et avancer l'index
        for i, step in enumerate(self.plan.steps):
            if step.name == step_name:
                self._current_step_index = i + 1
                break

    def fail_step(self, step_name: str, error: str = "") -> None:
        """Marque une étape comme échouée."""
        self.plan.failed.append(step_name)
        self.total_failures += 1
        if self.stop_on_failure:
            self.status = "failed"

    def set_objective(self, objective: str) -> None:
        """Définit l'objectif de la tâche."""
        self.objective = objective

    def set_stop_on_failure(self, stop: bool) -> None:
        """Configure l'arrêt au premier échec."""
        self.stop_on_failure = stop

    def set_max_retries(self, max_retries: int) -> None:
        """Configure le nombre maximum d'essais."""
        self.max_retries = max_retries

    def set_retry_delay(self, delay: float) -> None:
        """Configure le délai entre les essais."""
        self.retry_delay = delay

    def __repr__(self) -> str:
        return (
            f"<TaskOrchestrator task_id={self.task_id} status={self.status} "
            f"steps={len(self.plan.steps)}>"
        )


def make_orchestrator(
    objective: str,
    steps: list[tuple[str, Callable[[], bool], str | None]] | None = None,
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_delay: float = DEFAULT_RETRY_DELAY,
    stop_on_failure: bool = False,
) -> TaskOrchestrator:
    """Factory pour créer un orchestrateur avec un plan pré-construit.

    Args:
        objective: Objectif de la tâche.
        steps: Liste de (name, action, description) triples.
        max_retries: Nombre maximum d'essais par étape.
        retry_delay: Délai entre les essais (secondes).
        stop_on_failure: S'arrêter au premier échec.

    Returns:
        Un TaskOrchestrator configuré et prêt à l'emploi.
    """
    orch = TaskOrchestrator(
        objective=objective,
        max_retries=max_retries,
        retry_delay=retry_delay,
        stop_on_failure=stop_on_failure,
    )
    if steps:
        for name, action, description in steps:
            orch.plan.add_step(name, action, description or name)
    orch.objective = objective
    return orch
