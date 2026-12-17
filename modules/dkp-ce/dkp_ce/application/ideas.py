# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Каталог задач и мастер идеи (ТЗ §3 «Каталог», «Мастер идеи»; CE-1, CE-2).

Каталог:
* фильтры только по явно заданным предпочтениям (модуль, навыки, время, тип
  вклада, язык, риск) — без скрытой персонализации и рейтинга людей;
* зависимости, критерии и статус видны;
* некорректная схема задачи отвергается валидацией TaskSpec.

Мастер идеи:
* описать проблему, ожидаемое поведение, примеры, вложения;
* детерминированная проверка дубликатов (token-overlap по objective/title —
  без ИИ и без скрытых предсказаний);
* конструктор критериев и ручное утверждение спецификации человеком.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from dkp_ce.domain import (Contribution, ContributionType, Error, DomainErrorCode,
                           Evidence, RiskClass, TaskSpec, TaskState, new_id, to_iso,
                           utc_now, ArtifactKind, Role, AuditEvent)
from dkp_ce.domain.events import DomainEvent

STOP_WORDS = {
    "ru": {"и", "в", "на", "не", "что", "для", "как", "с", "по", "о", "при", "из",
           "или", "но", "чтобы", "файл", "файла", "функция", "функции"},
    "en": {"the", "a", "an", "for", "and", "or", "to", "of", "in", "on", "with",
           "file", "function"},
    "he": {"של", "לא", "על", "את", "קובץ", "פונקציה"},
}


def _tokenize(text: str, language: str) -> set[str]:
    words = re.findall(r"[0-9A-Za-zА-Яа-яЁё\u0590-\u05FF]{3,}", text.lower())
    stop = STOP_WORDS.get(language, set())
    return {w for w in words if w not in stop}


class CatalogService:
    """Поиск и фильтрация задач каталога. Детерминированно, без ранжирования людей."""

    def __init__(self, ctx):
        self._ctx = ctx

    # -- чтение ---------------------------------------------------------------

    def list_tasks(self, filters: Optional[dict] = None) -> list[TaskSpec]:
        """Фильтры: module, skills, max_minutes, contribution_type, language, risk_class,
        state (по умолчанию published). Порядок — детерминированный (по дате создания)."""
        filters = dict(filters or {})
        state = filters.pop("state", TaskState.PUBLISHED.value)
        tasks = self._ctx.storage.tasks.list_tasks()
        result = []
        for task in tasks:
            if state != "any" and task.state.value != state:
                continue
            if "module" in filters and task.module != filters["module"]:
                continue
            if "language" in filters and task.language != filters["language"]:
                continue
            if "risk_class" in filters and task.risk_class.value != filters["risk_class"]:
                continue
            if "contribution_type" in filters and \
                    task.contribution_type.value != filters["contribution_type"]:
                continue
            if "max_minutes" in filters and task.estimated_minutes > int(filters["max_minutes"]):
                continue
            if "skills" in filters:
                wanted = set(filters["skills"])
                if not wanted.issubset(set(task.claimed_skills)):
                    continue
            if "query" in filters and filters["query"]:
                tokens = _tokenize(filters["query"], task.language)
                text_tokens = _tokenize(f"{task.title} {task.objective}", task.language)
                if tokens and not tokens & text_tokens:
                    continue
            result.append(task)
        return result

    def get_task(self, task_id: str) -> TaskSpec:
        task = self._ctx.storage.tasks.get_task(task_id)
        if task is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Задача не найдена: {task_id}")
        return task

    # -- запись (привилегированный путь через Policy Gate) -----------------------

    def create_task(self, task_data: dict) -> TaskSpec:
        """Создать задачу. Валидация схемы + явная авторизация операции."""
        self._ctx.policy.authorize(self._ctx.actor(), "task.create", "task:*")
        task = TaskSpec.from_dict({**task_data, "task_id": task_data.get("task_id") or new_id(),
                                   "state": TaskState.DRAFT.value})
        expected = 0
        self._ctx.storage.tasks.save_task(task, expected)
        self._ctx.events.publish(DomainEvent("task.created", {"task_id": task.task_id}))
        return task

    def update_task(self, task_id: str, changes: dict) -> TaskSpec:
        """Изменение задачи: новая версия; критерии меняются только с явным
        указанием accept_criteria_changed (спека требует переподтверждения)."""
        self._ctx.policy.authorize(self._ctx.actor(), "task.update", f"task:{task_id}")
        task = self.get_task(task_id)
        if "acceptance" in changes and not changes.pop("accept_criteria_changed", False):
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Изменение критериев требует явного флага accept_criteria_changed=True "
                        "и переподтверждения спецификации")
        data = task.to_dict()
        data.update(changes)
        updated = TaskSpec.from_dict(data)
        updated.version = task.version + 1
        updated.updated_at = to_iso(utc_now())
        self._ctx.storage.tasks.save_task(updated, task.version)
        self._ctx.events.publish(DomainEvent("task.updated", {
            "task_id": task_id, "version": updated.version}))
        return updated

    def publish_task(self, task_id: str) -> TaskSpec:
        """Опубликовать в локальный каталог (локальная публикация, не сеть)."""
        self._ctx.policy.authorize(self._ctx.actor(), "task.publish", f"task:{task_id}")
        task = self.get_task(task_id)
        if not task.mandatory_criteria:
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Публикация требует хотя бы одного обязательного критерия приёмки")
        task.state = TaskState.PUBLISHED
        task.version += 1
        task.updated_at = to_iso(utc_now())
        self._ctx.storage.tasks.save_task(task, task.version - 1)
        self._ctx.events.publish(DomainEvent("task.published", {"task_id": task_id}))
        return task

    def find_duplicates(self, objective: str, language: str = "ru") -> list[dict]:
        """Детерминированный поиск дубликатов по пересечению токенов.

        Возвращает похожие задачи с коэффициентом Жаккара >= 0.5. Это
        правило, а не ИИ; порядок стабильный (по убыванию сходства, затем id).
        """
        tokens = _tokenize(objective, language)
        results = []
        for task in self._ctx.storage.tasks.list_tasks():
            task_tokens = _tokenize(f"{task.title} {task.objective}", task.language)
            if not tokens or not task_tokens:
                continue
            jaccard = len(tokens & task_tokens) / len(tokens | task_tokens)
            if jaccard >= 0.5:
                results.append({"task_id": task.task_id, "title": task.title,
                                "similarity": round(jaccard, 3)})
        results.sort(key=lambda r: (-r["similarity"], r["task_id"]))
        return results


@dataclass
class IdeaDraft:
    """Черновик идеи из мастера: проблема, ожидание, примеры, вложения."""
    title: str
    problem: str
    expected_behavior: str
    examples: str = ""
    module: str = "dkp-os"
    language: str = "ru"
    contribution_type: str = "feature_idea"
    attachments: list[dict] = None  # [{name, size, mime, sha256, workspace_path}]

    def __post_init__(self):
        if not self.title.strip() or not self.problem.strip():
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "Заголовок и описание проблемы обязательны")
        if len(self.title) > 200:
            raise Error(DomainErrorCode.INVALID_SCHEMA, "Заголовок: до 200 символов")
        if not self.expected_behavior.strip():
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "Ожидаемое поведение обязательно (мастер идеи, шаг 2)")


class IdeaService:
    """Мастер идеи: черновик → спецификация → ручное утверждение (ТЗ §3)."""

    def __init__(self, ctx):
        self._ctx = ctx

    def check_duplicates(self, draft: IdeaDraft) -> list[dict]:
        return CatalogService(self._ctx).find_duplicates(draft.problem, draft.language)

    def propose_spec(self, draft: IdeaDraft, help_mode: str = "explain") -> dict:
        """Сформировать ПРОЕКТ спецификации из идеи (детерминированный шаблон).

        Утверждает человек: spec.approved_by_human=False до явного подтверждения.
        Помощь ИИ (draft_spec через ACE) подключается отдельно и явно (ace.requested).
        """
        self._ctx.policy.authorize(self._ctx.actor(), "task.create", "task:*")
        spec = {
            "title": draft.title,
            "module": draft.module,
            "objective": (f"Проблема: {draft.problem}\n"
                          f"Ожидаемое поведение: {draft.expected_behavior}"),
            "language": draft.language,
            "contribution_type": draft.contribution_type,
            "acceptance": [
                {"criterion_id": "crit-1",
                 "description": f"Ожидаемое поведение воспроизводится: {draft.expected_behavior[:120]}",
                 "evidence_requirement": "Отчёт теста песочницы или ручная проверка со скриншотом",
                 "mandatory": True,
                 "verification_method": "manual_check"},
            ],
            "help_mode": help_mode,
            "approved_by_human": False,
        }
        if draft.examples.strip():
            spec["acceptance"].append({
                "criterion_id": "crit-2",
                "description": "Приведённые примеры работают как описано",
                "evidence_requirement": "Пример из черновика проходит проверку",
                "mandatory": False,
                "verification_method": "manual_check"})
        return spec

    def create_contribution_from_idea(self, draft: IdeaDraft, spec: dict,
                                      author_alias: Optional[str] = None) -> Contribution:
        """Создать вклад-черновик с утверждённой человеком спецификацией.

        Спецификация попадает в артефакт вклада с флагом approved_by_human;
        переход DRAFT→SPEC_APPROVED выполняет WorkspaceService после проверки.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "contribution.create", "contribution:*")
        if not spec.get("approved_by_human"):
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Спецификация не утверждена человеком (approved_by_human=False)")
        catalog = CatalogService(self._ctx)
        # находим или создаём задачу каталога по утверждённой спеке
        task_id = spec.get("task_id")
        if task_id:
            task = catalog.get_task(task_id)
        else:
            task = catalog.create_task({
                "module": spec.get("module", draft.module),
                "base_commit": spec["base_commit"],
                "objective": spec.get("objective", draft.problem),
                "title": spec.get("title", draft.title),
                "acceptance": spec.get("acceptance", []),
                "language": spec.get("language", draft.language),
                "contribution_type": spec.get("contribution_type", draft.contribution_type),
                "risk_class": spec.get("risk_class", RiskClass.LOW.value),
                "estimated_minutes": spec.get("estimated_minutes", 30),
                "state": TaskState.DRAFT.value,
            })
        contrib = Contribution(
            contribution_id=new_id(),
            task_id=task.task_id,
            author_alias=author_alias,
            author_local_id=self._ctx.local_subject,
            roles=[Role.IDEA_AUTHOR],
            artifact_kind=ArtifactKind.SPEC,
            artifact={"spec": spec, "idea": {
                "problem": draft.problem,
                "expected_behavior": draft.expected_behavior,
                "examples": draft.examples}},
        )
        contrib.set_artifact(contrib.artifact, ArtifactKind.SPEC)
        self._ctx.storage.contributions.save_contribution(contrib, 0)
        self._ctx.events.publish(DomainEvent("contribution.created", {
            "contribution_id": contrib.contribution_id, "task_id": task.task_id}))
        return contrib
