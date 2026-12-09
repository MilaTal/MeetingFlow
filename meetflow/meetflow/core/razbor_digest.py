# -*- coding: utf-8 -*-
"""Пакетный дайджест «Разбора» MeetFlow — одна сводка вместо лавины карточек (09.12.2026, зеркало Планёрки).

Предложение «Пересмотр выноса карточек — best practices и корректировки (09.12.2026).md», §5 P1-A.
Планёрка: `app/services/razbor_digest.py` (system_log + отчёт-файл); здесь по смыслу: отчёт-файл
`data/reports/razbor_digest_ГГГГ-ММ-ДД.md` + системное сообщение (карточка `technical` — экран «Система →
Сообщения», дедуп по заголовку). Дайджест НЕ сбрасывает и не закрывает: строки Tier 1 открыты, разбираются
пакетом встреча+вид (потребитель — batch review, отдельная сессия). Технические виды — отдельный раздел,
не в бюджет карточек человеку.

Состав: открытые карточки Tier 1 (`card_tiers`); задачи «под вопросом» (doubt_reason, active) — группой
встреча+вид, карточки task_doubt с номером задачи не дублируются; «Возможные поручения» новое + истекло
(P0-D: «истекло» — дайджест-кандидаты, не потеря).

Запуск: раз в день из `cards_cap.разбор` (открытие экрана «Разбор»; часового потока в MeetFlow нет).
Замок — настройка `razbor_digest_day`. Недельная сводка по понедельникам. Выключатель MEETFLOW_RAZBOR_DIGEST=off.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

from . import card_tiers
from .store import now

ПОДПИСИ = {"under_question": "Задачи под вопросом", "possible": "Возможные поручения",
           "possible_expired": "Возможные поручения (истекло — не потеря)",
           "unknown_token": "Unknown-токены (не мусор)", "glm_finding": "Находки GLM-проверки",
           "verification_topic": "Темы проверки", "fact_loss": "Потери фактов",
           "review_finding": "Замечания проверки", "member_note": "Заметки участников",
           "task_doubt": "Задачи под вопросом (карточки)", "technical": "Система (технические)",
           "event": "Система (события)"}
СИСТЕМНЫЕ = ("technical", "event", "waiting_tools", "waiting_project", "held_recording",
             "suspicious_source", "source_kind", "limit_cut", "stopped_by_limit")


def отчёты_папка(store) -> Path | None:
    if store.path == ":memory:":
        return None
    return Path(store.path).parent / "reports"


def группы(store) -> list[dict]:
    """Группы дайджеста встреча+вид, только чтение."""
    г: dict[tuple, dict] = {}

    def добавить(meeting_id, kind, строка: dict, риск_строки: int = 0) -> None:
        ключ = (meeting_id or 0, kind)
        группа = г.get(ключ)
        if группа is None:
            группа = {"meeting_id": meeting_id or None, "kind": kind, "rows": [], "risk": 0,
                      "system": kind in СИСТЕМНЫЕ}
            г[ключ] = группа
        группа["rows"].append(строка)
        группа["risk"] = max(группа["risk"], риск_строки)

    for с in store.q("SELECT id, meeting_id, kind, title, payload, created_at FROM cards "
                     "WHERE status='open' AND tier=? ORDER BY id", (card_tiers.TIER_DIGEST,)):
        try:
            payload = json.loads(с["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        if с["kind"] == "task_doubt" and payload.get("task_id"):
            continue        # строка задачи «под вопросом» ниже представляет её — без двойного счёта
        добавить(с["meeting_id"], с["kind"],
                 {"source": "card", "id": с["id"], "title": (с["title"] or "")[:200],
                  "why": с.get("tier_note") or "", "created_at": с["created_at"]},
                 card_tiers.риск(с["kind"], с["title"] or ""))

    for t in store.q("SELECT id, source_meeting_id, description, doubt_reason, date_set FROM tasks "
                     "WHERE status='active' AND doubt_reason IS NOT NULL AND doubt_reason != '' ORDER BY id"):
        добавить(t["source_meeting_id"], "under_question",
                 {"source": "task", "id": t["id"], "title": (t["description"] or "")[:200],
                  "why": t["doubt_reason"] or "", "created_at": t["date_set"]},
                 card_tiers.риск("held_task", t["doubt_reason"] or ""))

    for с in store.q("SELECT id, meeting_id, text, reason, state, created_at FROM possible_assignments "
                     "WHERE state IN ('новое','истекло') ORDER BY id"):
        вид = "possible" if с["state"] == "новое" else "possible_expired"
        добавить(с["meeting_id"], вид,
                 {"source": "possible", "id": с["id"], "title": (с["text"] or "")[:200],
                  "why": с["reason"] or "", "state": с["state"], "created_at": с["created_at"]})

    итог = list(г.values())
    for группа in итог:
        группа["count"] = len(группа["rows"])
    итог.sort(key=lambda гр: (0 if not гр["system"] else 1, -гр["risk"], гр["meeting_id"] or 0))
    return итог


def _отчёт_текст(день: str, гр: list[dict], бюджет: int, показано: int) -> str:
    строк = [f"# Дайджест «Разбора» MeetFlow на {день}",
             "",
             f"Групп (встреча+вид): {len(гр)}. Строк: {sum(x['count'] for x in гр)}.",
             f"Дневной бюджет карточек человеку (Tier 2): {бюджет}; заведено сегодня: {показано}.",
             "",
             "Пакетный разбор: строки одного вида одной встречи — одним решением (batch review).",
             "Дайджест НЕ сбрасывает: строки открыты, срок Tier 1 переходит в следующий дайджест.",
             "Задачи, живущие только в карточке (held_task), и unknown (P0-11) не теряются; "
             "«истекло» у возможных поручений — кандидаты, не потеря."]
    for группа in гр:
        встреча = f"встреча №{группа['meeting_id']}" if группа["meeting_id"] else "без встречи"
        строк.append(f"## {ПОДПИСИ.get(группа['kind'], группа['kind'])} — {встреча} "
                     f"({группа['count']} строк, риск {группа['risk']})")
        for с in группа["rows"][:50]:
            источник = {"card": "карточка", "task": "задача", "possible": "возможное"}[с["source"]]
            строк.append(f"- {источник} №{с['id']}: {с['title']}"
                         + (f" | {с['why'][:120]}" if с.get("why") else ""))
        if группа["count"] > 50:
            строк.append(f"- … и ещё {группа['count'] - 50} строк")
    return "\n".join(строк) + "\n"


def _сообщение(store, заголовок: str, payload: dict) -> None:
    """Системное сообщение MeetFlow — карточка technical (экран «Система → Сообщения»), дедуп по заголовку."""
    уже = store.q("SELECT id FROM cards WHERE kind='technical' AND title=? AND status='open'", (заголовок,))
    if уже:
        return
    store.insert("cards", project_id=None, meeting_id=None, kind="technical", title=заголовок,
                 payload=payload, status="open", created_at=now(), tier=card_tiers.TIER_DIGEST)


def собрать(store, *, день: str | None = None, force: bool = False) -> dict:
    """Собрать дайджест: отчёт-файл + системное сообщение. Пустой дайджест сообщения не пишет."""
    день = день or datetime.now().strftime("%Y-%m-%d")
    гр = группы(store)
    бюджет = card_tiers.бюджет(store)
    показано = card_tiers.показано_сегодня(store, день)
    итог = {"day": день, "groups": len(гр), "rows": sum(x["count"] for x in гр), "file": None}
    if not гр and not force:
        return итог
    папка = отчёты_папка(store)
    if папка is not None:
        папка.mkdir(parents=True, exist_ok=True)
        путь = папка / f"razbor_digest_{день}.md"
        путь.write_text(_отчёт_текст(день, гр, бюджет, показано), encoding="utf-8")
        итог["file"] = str(путь)
    _сообщение(store, f"Дайджест «Разбора» на {день}: {итог['groups']} групп, {итог['rows']} строк — пакетный разбор",
               {"file": итог["file"], "groups": итог["groups"], "rows": итог["rows"], "budget": бюджет,
                "why": "09.12.2026: одна сводка вместо лавины карточек; строки открыты, ничего не сброшено"})
    return итог


def недельная_сводка(store, *, день: str | None = None) -> dict:
    день = день or datetime.now().strftime("%Y-%m-%d")
    граница = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
    заведено = store.q("SELECT tier, resolved_at, resolution FROM cards WHERE created_at >= ?", (граница,))
    по_tier: dict = {}
    for с in заведено:
        ключ = с["tier"] if с["tier"] is not None else "без tier"
        по_tier[ключ] = по_tier.get(ключ, 0) + 1
    закрыто_системой = sum(1 for с in заведено if с["resolved_at"] and "системно" in (с["resolution"] or "").lower())
    гр = группы(store)
    итог = {"week_to": день, "created": len(заведено), "by_tier": по_tier,
            "closed_system": закрыто_системой, "digest_groups": len(гр),
            "digest_rows": sum(x["count"] for x in гр), "file": None}
    папка = отчёты_папка(store)
    текст = "\n".join([
        f"# Недельная сводка «Разбора» MeetFlow на {день}",
        "",
        f"Заведено карточек за 7 дней: {итог['created']} (по уровням: {по_tier}).",
        f"Закрыто системно (кап/срок): {закрыто_системой} — молчаливых сбросов разбора быть не должно (09.12).",
        f"Дайджест сейчас: {итог['digest_groups']} групп, {итог['digest_rows']} строк.",
        f"Дневной бюджет Tier 2: {card_tiers.бюджет(store)} (2–8, слово владелицы 09.12.2026).",
    ]) + "\n"
    if папка is not None:
        папка.mkdir(parents=True, exist_ok=True)
        путь = папка / f"razbor_weekly_{день}.md"
        путь.write_text(текст, encoding="utf-8")
        итог["file"] = str(путь)
    _сообщение(store, f"Недельная сводка «Разбора» на {день}: заведено {итог['created']}",
               {"file": итог["file"], "why": "приток/разбор за 7 дней и текущий дайджест"})
    return итог


def по_расписанию(store, *, день: str | None = None) -> dict | None:
    """Раз в день — ежедневный дайджест; по понедельникам — недельная сводка. Замок — настройка."""
    if os.environ.get("MEETFLOW_RAZBOR_DIGEST", "on").strip().lower() in ("off", "0", "false"):
        return None
    день = день or datetime.now().strftime("%Y-%m-%d")
    if (store.get_setting("razbor_digest_day", default="") or "") == день:
        return None
    итог = собрать(store, день=день)
    store.set_setting("razbor_digest_day", день, by="razbor_digest")
    if datetime.now().weekday() == 0:
        папка = отчёты_папка(store)
        if папка is None or not (папка / f"razbor_weekly_{день}.md").exists():
            недельная_сводка(store, день=день)
    return итог
