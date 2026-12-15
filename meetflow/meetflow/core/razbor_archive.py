# -*- coding: utf-8 -*-
"""Архив «Разбора» и его обнуление (15.12.2026, зеркало Планёрки `razbor_archive`, слово владелицы
«на разборе 700+ — их никто разбирать не будет»).

1. **Граница очереди** (`razbor_queue_cap`, умолчание 50): открытых карточек Tier 1+2 не больше границы;
   избыток — СТАРЕЙШИЕ — в архив разбора (`tier=3`): открыты, из очереди и дайджеста убраны, счётчиком.
   Защищённые не архивируются: `card_tiers.освобождена` (задача, живущая только в карточке) и
   `НЕ_ПОД_ПОРОГОМ` (unknown_token — P0-11, held_task/task_doubt — эскалации P0-10).
2. **Обнуление архива** (`razbor_archive_reset_days`, умолчание 30): архивные старше срока удаляются
   со следом в журнале, иначе архив растёт бездумно. Удаление карточки не трогает задачу реестра.

0 в настройке — мера выключена. Точка прохода — `cards_cap.разбор` (открытие экрана «Разбор»;
часового потока в MeetFlow нет) — там же, где применяется порог и собирается дайджест.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import card_tiers, cards_cap
from .store import now

ГРАНИЦА_ПО_УМОЛЧАНИЮ = 50
СБРОС_ПО_УМОЛЧАНИЮ_ДНЕЙ = 30


def _целое(значение, умолчание: int) -> int:
    try:
        return max(0, int(значение))
    except (TypeError, ValueError):
        return умолчание


def _защищена(карточка: dict) -> bool:
    if card_tiers.освобождена(карточка):
        return True
    return (карточка.get("kind") or "") in cards_cap.НЕ_ПОД_ПОРОГОМ


def сократить(store) -> dict:
    """Обнуление архива + граница очереди. Возвращает итоги по мерам."""
    итог: dict = {"архив_удалено": 0, "в_архив": 0}

    дней = _целое(store.get_setting("razbor_archive_reset_days", default=СБРОС_ПО_УМОЛЧАНИЮ_ДНЕЙ),
                  СБРОС_ПО_УМОЛЧАНИЮ_ДНЕЙ)
    if дней > 0:
        порог = (datetime.utcnow() - timedelta(days=дней)).isoformat()
        старые = store.q("SELECT id, kind, title FROM cards WHERE status='open' AND tier=? AND created_at < ?",
                         (card_tiers.TIER_ARCHIVE, порог))
        if старые:
            for к in старые:
                store.delete("cards", к["id"])
            итог["архив_удалено"] = len(старые)
            перечень = "; ".join(f"№{к['id']} {к['kind']} {(к['title'] or '')[:120]}" for к in старые[:40])
            store.insert("cards", kind="event", title=f"Архив «Разбора» обнулён: {len(старые)} карточек "
                                                      f"старше {дней} дн. удалены",
                         payload={"след": перечень}, status="open", tier=card_tiers.TIER_DIGEST)
        итог["архив_удалено"] = len(старые)

    кап = _целое(store.get_setting("razbor_queue_cap", default=ГРАНИЦА_ПО_УМОЛЧАНИЮ), ГРАНИЦА_ПО_УМОЛЧАНИЮ)
    if кап > 0:
        открытые = store.q("SELECT id, kind, title, created_at FROM cards WHERE status='open' AND tier IN (1, 2) "
                           "ORDER BY created_at ASC, id ASC")
        лишние = [к for к in открытые if not _защищена(к)]
        сверх = max(0, len(лишние) - кап)
        for к in лишние[:сверх]:
            store.update("cards", к["id"], tier=card_tiers.TIER_ARCHIVE,
                         tier_note=f"Сверх границы очереди {кап} — в архив «Разбора»")
        итог["в_архив"] = сверх
    return итог
