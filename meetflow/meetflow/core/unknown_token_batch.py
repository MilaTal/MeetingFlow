# -*- coding: utf-8 -*-
"""Граница накопления unknown-токенов MeetFlow (16.12.2026, зеркало Планёрки; слово владелицы «по мере накопления
пакетно — предложи границу накопления самостоятельно и поставь её»).

Открытые карточки «нет в справочнике» (`unknown_token`) копятся до пакетного разбора человеком (в архив не идут —
`razbor_archive._защищена`). Когда их не меньше `unknown_token_batch_threshold` (умолчание 20; 0 — выключено) —
в системные сообщения (карточка `technical`) ставится одно напоминание «пора разобрать пакетно»; опустело ниже
границы (разобрали) или граница выключена — напоминание закрывается само.

Точка прохода — `cards_cap.разбор` (открытие экрана «Разбор»; часового потока в MeetFlow нет), рядом с архивом.
Это сигнал человеку, а не автоматическое решение (P0-11): решение по токенам — за человеком.
"""
from __future__ import annotations

from . import card_tiers
from .store import now

ПОРОГ_ПО_УМОЛЧАНИЮ = 20
ЗАГОЛОВОК = "Неизвестные слова и названия: накопилось — пора разобрать пакетно"


def порог(store) -> int:
    значение = store.get_setting("unknown_token_batch_threshold", default=ПОРОГ_ПО_УМОЛЧАНИЮ)
    try:
        return max(0, int(значение))
    except (TypeError, ValueError):
        return ПОРОГ_ПО_УМОЛЧАНИЮ


def сколько(store) -> int:
    return int(store.q("SELECT COUNT(*) AS n FROM cards WHERE kind='unknown_token' AND status='open'")[0]["n"] or 0)


def проверить(store) -> dict:
    """Шаг открытия «Разбора». Накопилось ≥ порога — одно напоминание (technical); ниже — закрыть открытое."""
    порог_знач = порог(store)
    n = сколько(store)
    открытые = store.q("SELECT id FROM cards WHERE kind='technical' AND title=? AND status='open'", (ЗАГОЛОВОК,))
    if порог_знач > 0 and n >= порог_знач:
        if not открытые:
            store.insert("cards", project_id=None, meeting_id=None, kind="technical", title=ЗАГОЛОВОК,
                         payload={"count": n, "threshold": порог_знач,
                                  "hint": "Разобрать пакетно: «Разбор» → блок «Неизвестные слова и названия» → "
                                          "«Добавить в справочник — выбранные» / «Отклонить как ошибку распознавания — "
                                          "выбранные»"},
                         status="open", created_at=now(), tier=card_tiers.TIER_DIGEST)
        return {"count": n, "threshold": порог_знач, "reminded": True}
    for r in открытые:
        store.update("cards", r["id"], status="accepted",
                     resolution=f"Закрыто автоматически: открытых «нет в справочнике» — {n} (ниже границы {порог_знач})"
                     if порог_знач > 0 else "Закрыто автоматически: граница накопления выключена (0)")
    return {"count": n, "threshold": порог_знач, "reminded": False}
