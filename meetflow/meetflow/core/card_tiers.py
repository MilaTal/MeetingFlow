# -*- coding: utf-8 -*-
"""Трёхуровневый поток «Разбора» и дневной бюджет карточек человеку (09.12.2026, зеркало Планёрки).

Слово владелицы 09.12: «2–8 карточек/день МАКС, остальное — не рабочий вариант»; никаких молчаливых сбросов
(P0-10/11). Предложение «Пересмотр выноса карточек — best practices и корректировки (09.12.2026).md», §5
P0-B/P0-C. Планёрка: `app/services/card_tiers.py` (зеркало по смыслу; виды карточек у систем разные).

Уровни:
  * Tier 0 — авто-резолв, тихо: уверенный entity-linking (≥0.86 + отрыв, `klassifikator_tokenov`), whitelist,
    подтверждения владельцем (`registry.справочники_p0c`), память решений. Карточка НЕ заводится.
  * Tier 1 — пакетный дайджест (`razbor_digest`): unknown без адресата, glm_finding/verification_topic/fact_loss,
    review_finding, task_doubt (задача «под вопросом» в реестре), технические. Строка остаётся ОТКРЫТОЙ,
    разбирается пакетом встреча+вид; в дневной бюджет карточек не входит.
  * Tier 2 — карточка человеку: исполнитель/срок/статус живой задачи (assign_person, confirm_person,
    due_unconfirmed, closing_candidate, mass_closing), held_task (задача живёт только в карточке).
    Бюджет 2–8 (умолчание 5, настройка `razbor_daily_budget`); избыток → Tier 1, НЕ сброс.

Приоритет — влияние×риск×срок (`приоритет`): живая задача > люди > новое > прочее; риск — деньги/сроки/
контрагенты/эскалация; срок — что заведено раньше, то и истечёт раньше.

Маршрутизация — в `CardQueue.open` (одна точка создания карточек). Не откатывать P0-9/10/11.
"""
from __future__ import annotations

from datetime import datetime

TIER_AUTO = 0
TIER_DIGEST = 1
TIER_CARD = 2
TIER_ARCHIVE = 3  # архив «Разбора» (15.12.2026, зеркало Планёрки): сверх границы очереди

БЮДЖЕТ_ПО_УМОЛЧАНИЮ = 5
БЮДЖЕТ_МИН = 2
БЮДЖЕТ_МАКС = 8

# Задача живёт только в карточке (не заведена в реестр) — потерять карточку значит потерять задачу.
# Всегда Tier 2, не каппится и не понижается бюджетом (фикс P0-10↔кап, зеркало Планёрки).
ВСЕГДА_КАРТОЧКА = ("held_task",)

# Поля живой задачи: исполнитель, срок, статус — карточка человеку (Tier 2, бюджет применяется).
ПОЛЯ_ЖИВОЙ_ЗАДАЧИ = ("assign_person", "confirm_person", "due_unconfirmed", "closing_candidate", "mass_closing")

# Низкая уверенность / низкое влияние — пакетный дайджест (замер 09.12: glm_finding 50, verification_topic 17,
# fact_loss 9 открытых копились без ограничения; task_doubt 28 — задача уже в реестре с пометкой).
ПОЛЯ_ДАЙДЖЕСТА = ("unknown_token", "glm_finding", "verification_topic", "fact_loss", "review_finding",
                  "member_note", "task_doubt", "duplicate_assignees", "department_mismatch")

# Системные/технические — отдельный раздел дайджеста, не в бюджет карточек человеку.
СИСТЕМНЫЕ_ПОЛЯ = ("technical", "event", "waiting_tools", "waiting_project", "held_recording",
                  "suspicious_source", "source_kind", "limit_cut", "stopped_by_limit")

РИСК_СЛОВА = ("срок", "истёк", "истек", "эскалация", "просроч", "деньг", "оплат", "счёт", "счет",
              "договор", "контрагент", "штраф", "пеня", "аванс", "поставк")

# Влияние на рабочий реестр: меньше — выше (как razbor.влияние Планёрки).
_ВЛИЯНИЕ = {"task": 0, "people": 1, "new_task": 2, "agree": 3, "project": 4, "system": 5}
_ВИД_ПОЛЯ = {"assign_person": "people", "confirm_person": "people", "department_mismatch": "people",
             "duplicate_assignees": "people", "due_unconfirmed": "task", "closing_candidate": "task",
             "mass_closing": "task", "held_task": "new_task", "task_doubt": "task",
             "glm_finding": "task", "verification_topic": "task", "fact_loss": "task",
             "review_finding": "task", "member_note": "task", "unknown_token": "project"}


def _текст_карточки(kind: str, title: str, payload: dict | None) -> str:
    части = [title or ""]
    for ключ in ("description", "why", "reason", "detail", "text", "quote"):
        значение = (payload or {}).get(ключ)
        if isinstance(значение, str):
            части.append(значение)
    return " ".join(части)


def классифицировать(kind: str, payload: dict | None = None, title: str = "") -> int:
    """Tier карточки по виду и влиянию. Только классификация, без записи."""
    вид = kind or ""
    if вид in ВСЕГДА_КАРТОЧКА:
        return TIER_CARD
    if вид in ПОЛЯ_ЖИВОЙ_ЗАДАЧИ:
        return TIER_CARD
    if вид in СИСТЕМНЫЕ_ПОЛЯ or вид in ПОЛЯ_ДАЙДЖЕСТА:
        return TIER_DIGEST
    return TIER_CARD if (payload or {}).get("task_id") else TIER_DIGEST


def риск(kind: str, текст: str = "") -> int:
    балл = 0
    if kind in ВСЕГДА_КАРТОЧКА:
        балл = 2
    elif kind in ПОЛЯ_ЖИВОЙ_ЗАДАЧИ:
        балл = 1
    if any(слово in (текст or "").lower() for слово in РИСК_СЛОВА):
        балл += 1
    return min(балл, 3)


def приоритет(карточка: dict) -> tuple:
    """Ключ сортировки влияние×риск×срок (меньше — раньше). Карточка — строка таблицы cards."""
    влияние = _ВЛИЯНИЕ.get(_ВИД_ПОЛЯ.get(карточка.get("kind") or "", "system"), 5)
    if (карточка.get("payload") or {}).get("task_id") and _ВИД_ПОЛЯ.get(карточка.get("kind")) in (None, "new_task"):
        влияние = 0
    r = риск(карточка.get("kind") or "", карточка.get("title") or "")
    return (влияние, -r, карточка.get("created_at") or "", карточка.get("id") or 0)


def освобождена(карточка: dict) -> bool:
    """Нельзя понизить бюджетом/капом: задача, живущая только в карточке (held_task)."""
    return (карточка.get("kind") or "") in ВСЕГДА_КАРТОЧКА


def бюджет(store) -> int:
    import os
    окружение = os.environ.get("MEETFLOW_RAZBOR_BUDGET")
    if окружение is not None:
        try:
            return max(БЮДЖЕТ_МИН, min(БЮДЖЕТ_МАКС, int(окружение)))
        except (TypeError, ValueError):
            pass
    значение = store.get_setting("razbor_daily_budget", default=БЮДЖЕТ_ПО_УМОЛЧАНИЮ)
    try:
        return max(БЮДЖЕТ_МИН, min(БЮДЖЕТ_МАКС, int(значение)))
    except (TypeError, ValueError):
        return БЮДЖЕТ_ПО_УМОЛЧАНИЮ


def задать_бюджет(store, значение: int, by: str = "") -> int:
    """Настройка бюджета (2–8). Вне диапазона — зажимается; возвращает действующее значение."""
    try:
        итог = max(БЮДЖЕТ_МИН, min(БЮДЖЕТ_МАКС, int(значение)))
    except (TypeError, ValueError):
        итог = БЮДЖЕТ_ПО_УМОЛЧАНИЮ
    store.set_setting("razbor_daily_budget", итог, by=by or "card_tiers")
    return итог


def показано_сегодня(store, день: str | None = None) -> int:
    день = день or datetime.now().strftime("%Y-%m-%d")
    строки = store.q("SELECT COUNT(*) AS n FROM cards WHERE tier=? AND substr(created_at,1,10)=?",
                     (TIER_CARD, день))
    return int(строки[0]["n"]) if строки else 0


def маршрут(store, kind: str, payload: dict | None, title: str) -> tuple[int, str]:
    """Tier новой карточки + проверка дневного бюджета. Избыток → дайджест (открыто), не сброс."""
    tier = классифицировать(kind, payload, title)
    note = ""
    if tier == TIER_CARD and kind not in ВСЕГДА_КАРТОЧКА:
        предел = бюджет(store)
        if показано_сегодня(store) >= предел:
            tier = TIER_DIGEST
            note = f"Дневной бюджет {предел}: перенесено в дайджест (открыто, разбирается пакетом; не закрыто)"
    return tier, note


def классифицировать_открытые(store) -> int:
    """Открытые карточки без tier (старая очередь) — проставить tier, не понижая."""
    строки = store.q("SELECT id, kind, title, payload FROM cards WHERE status='open' AND tier IS NULL")
    import json
    n = 0
    for с in строки:
        try:
            payload = json.loads(с["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        store.update("cards", с["id"], tier=классифицировать(с["kind"], payload, с["title"] or ""))
        n += 1
    return n


def пересмотреть_бюджет(store) -> int:
    """Если Tier-2 карточек сегодня больше бюджета — низшие по приоритету уходят в дайджест (не сброс)."""
    день = datetime.now().strftime("%Y-%m-%d")
    строки = store.q("SELECT id, kind, title, payload, created_at FROM cards "
                     "WHERE tier=? AND substr(created_at,1,10)=?", (TIER_CARD, день))
    import json
    предел = бюджет(store)
    лишние = len(строки) - предел
    if лишние <= 0:
        return 0
    карточки = []
    for с in строки:
        try:
            с["payload"] = json.loads(с["payload"] or "{}")
        except (TypeError, ValueError):
            с["payload"] = {}
        карточки.append(с)
    понижаемые = sorted((с for с in карточки if not освобождена(с)), key=приоритет, reverse=True)[:лишние]
    for с in понижаемые:
        store.update("cards", с["id"], tier=TIER_DIGEST,
                     tier_note=f"Дневной бюджет {предел}: перенесено в дайджест (приоритет ниже; не закрыто)")
    return len(понижаемые)
