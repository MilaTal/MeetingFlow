# -*- coding: utf-8 -*-
"""Трёхуровневый поток «Разбора» MeetFlow, бюджет 2–8, кап→дайджест (09.12.2026, зеркало Планёрки).

Слово владелицы 09.12: «2–8 карточек/день МАКС»; никаких молчаливых сбросов (P0-10/11).
Предложение «Пересмотр выноса карточек», §5 P0-A…D, P1-A. Планёрка: tests/test_razbor_tiers_0912.py.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from meetflow.core import card_tiers, cards_cap, razbor_digest
from meetflow.core.registry import CardQueue
from meetflow.core.store import Store, now


def _назад(дней=0, часов=0):
    return (datetime.now() - timedelta(days=дней, hours=часов)).strftime("%Y-%m-%dT%H:%M:%S")


def _карточка(st, pid, mid, kind, номер, created_at=None, payload=None):
    return st.insert("cards", project_id=pid, meeting_id=mid, kind=kind, title=f"Карточка {kind} {номер}",
                     payload=payload or {}, status="open", created_at=created_at or now())


def test_классификация_tiers():
    к = card_tiers.классифицировать
    assert к("unknown_token") == 1
    assert к("glm_finding") == 1
    assert к("verification_topic") == 1
    assert к("fact_loss") == 1
    assert к("review_finding") == 1
    assert к("task_doubt", {"task_id": 1}) == 1
    assert к("technical") == 1
    assert к("assign_person", {"task_id": 1}) == 2
    assert к("due_unconfirmed", {"task_id": 1}) == 2
    assert к("closing_candidate", {"task_id": 1}) == 2
    assert к("mass_closing") == 2
    assert к("held_task") == 2                      # задача живёт только в карточке
    assert к("неизвестный_вид", {"task_id": 1}) == 2
    assert к("неизвестный_вид") == 1


def test_бюджет_умолчание_и_диапазон(store):
    assert card_tiers.бюджет(store) == 5
    assert card_tiers.задать_бюджет(store, 1) == 2
    assert card_tiers.задать_бюджет(store, 99) == 8
    assert card_tiers.задать_бюджет(store, 3) == 3
    assert card_tiers.бюджет(store) == 3


def test_маршрут_при_создании_избыток_в_дайджест(store, project, meeting):
    q = CardQueue(store)
    ids = [q.open(project, "assign_person", f"Кто исполнитель {i}", {"task_id": i}) for i in range(9)]
    tier2 = [i for i in ids if store.get("cards", i)["tier"] == 2]
    tier1 = [i for i in ids if store.get("cards", i)["tier"] == 1]
    assert len(tier2) == 5
    assert len(tier1) == 4
    for i in tier1:
        с = store.get("cards", i)
        assert с["status"] == "open"                # НЕ сброшена
        assert "бюджет" in с["tier_note"].lower()
    assert not store.q("SELECT id FROM cards WHERE status='rejected'")


def test_held_task_не_понижается_бюджетом(store, project, meeting):
    q = CardQueue(store)
    for i in range(6):
        q.open(project, "assign_person", f"Кто исполнитель {i}", {"task_id": i})
    cid = q.open(project, "held_task", "Задача из записи не заведена", {"description": "текст"})
    assert store.get("cards", cid)["tier"] == 2


def test_кап_переносит_не_закрывает(store, project, meeting, monkeypatch):
    monkeypatch.setenv("MEETFLOW_RAZBOR_BUDGET", "8")
    срок = [_карточка(store, project, meeting, "due_unconfirmed", i, _назад(часов=i * 6)) for i in range(40)]
    задачи = [_карточка(store, project, meeting, "held_task", i, _назад(часов=i * 6)) for i in range(40)]
    moved = cards_cap.разбор(store)
    assert moved == 10                              # только due_unconfirmed сверх 30
    assert not store.q("SELECT id FROM cards WHERE status='rejected'")   # 0 молчаливых закрытий
    assert len(store.q("SELECT id FROM cards WHERE status='open' AND kind='due_unconfirmed'")) == 40
    assert len(store.q("SELECT id FROM cards WHERE kind='due_unconfirmed' AND tier=2")) == 30
    assert len(store.q("SELECT id FROM cards WHERE kind='held_task' AND tier=2")) == 40  # не под порогом
    assert cards_cap.разбор(store) == 0             # идемпотентно


def test_кап_не_гасит_unknown_и_task_doubt(store, project, meeting, monkeypatch):
    monkeypatch.setenv("MEETFLOW_RAZBOR_BUDGET", "8")
    unk = [_карточка(store, project, meeting, "unknown_token", i, _назад(часов=i * 6)) for i in range(40)]
    doubt = [_карточка(store, project, meeting, "task_doubt", i, _назад(часов=i * 6), {"task_id": i})
             for i in range(40)]
    moved = cards_cap.разбор(store)
    assert moved == 0
    for cid in unk + doubt:
        assert store.get("cards", cid)["status"] == "open"


def test_cleanup_переносит_в_дайджест_не_снимает(store, project, meeting):
    q = CardQueue(store)
    старые = [_карточка(store, project, meeting, "glm_finding", i, _назад(дней=10)) for i in range(5)]
    held = _карточка(store, project, meeting, "held_task", 100, _назад(дней=10))
    unk = _карточка(store, project, meeting, "unknown_token", 101, _назад(дней=10))
    doubt = _карточка(store, project, meeting, "task_doubt", 102, _назад(дней=10), {"task_id": 1})
    перенесено = q.cleanup(project, 7)
    assert перенесено == 5
    for cid in старые:
        с = store.get("cards", cid)
        assert с["status"] == "open"
        assert с["tier"] == 1
        assert "дайджест" in с["tier_note"].lower()
    for cid in (held, unk, doubt):
        assert store.get("cards", cid)["status"] == "open"
    assert q.cleanup(project, 7) == 0               # идемпотентно


def test_дайджест_группирует_и_отчёт(tmp_path, project=None):
    st = Store(str(tmp_path / "m.db"))
    pid = st.insert("projects", name="П", theme="erp_rollout")
    m1 = st.insert("meetings", project_id=pid, date="2026-12-01")
    m2 = st.insert("meetings", project_id=pid, date="2026-12-02")
    q = CardQueue(st)
    q.open(pid, "unknown_token", "Нет в справочнике: А", {"токен": "А"}, m1)
    q.open(pid, "unknown_token", "Нет в справочнике: Б", {"токен": "Б"}, m1)
    q.open(pid, "unknown_token", "Нет в справочнике: А", {"токен": "А"}, m2)
    q.open(pid, "glm_finding", "Находка проверки", {}, m1)
    st.insert("tasks", project_id=pid, description="Задача под вопросом", status="active",
              doubt_reason="нет дословной цитаты", source_meeting_id=m1, date_set="2026-12-01")
    st.insert("possible_assignments", project_id=pid, meeting_id=m1, text="Возможное поручение",
              reason="нет адресата", state="истекло", created_at=now())
    гр = razbor_digest.группы(st)
    ключи = {(x["meeting_id"], x["kind"]) for x in гр}
    assert (m1, "unknown_token") in ключи
    assert (m2, "unknown_token") in ключи
    assert (m1, "glm_finding") in ключи
    assert (m1, "under_question") in ключи
    assert (m1, "possible_expired") in ключи
    группа = next(x for x in гр if x["kind"] == "unknown_token" and x["meeting_id"] == m1)
    assert группа["count"] == 2
    итог = razbor_digest.собрать(st)
    assert итог["file"] and Path(итог["file"]).exists()
    сообщение = st.q("SELECT * FROM cards WHERE kind='technical' AND title LIKE 'Дайджест%'")
    assert len(сообщение) == 1
    assert razbor_digest.по_расписанию(st) is not None or st.get_setting("razbor_digest_day")
    st.close()


def test_дайджест_раз_в_день(store, project, meeting):
    _карточка(store, project, meeting, "glm_finding", 1)
    assert razbor_digest.по_расписанию(store) is not None
    assert razbor_digest.по_расписанию(store) is None


def test_ноль_молчаливых_потерь(store, project, meeting, monkeypatch):
    monkeypatch.setenv("MEETFLOW_RAZBOR_BUDGET", "8")
    q = CardQueue(store)
    for i in range(40):
        _карточка(store, project, meeting, "due_unconfirmed", i, _назад(часов=i * 6))
    for i in range(10):
        _карточка(store, project, meeting, "glm_finding", i, _назад(дней=10))
    cards_cap.разбор(store)
    q.cleanup(project, 7)
    assert not store.q("SELECT id FROM cards WHERE status != 'open'")
    # 50 строк разбора на месте; +1 системное сообщение дайджеста (technical) — не строка разбора
    assert len(store.q("SELECT id FROM cards WHERE kind != 'technical'")) == 50


def test_замер_притока_день_67_строк_до_8_карточек(store, project, meeting):
    """Синтетический день по составу замера 09.12 (≈67 карточек/день MF): glm 20, verification 10,
    fact_loss 5, unknown 15, task_doubt 10, assign_person 5, due 2. Человеку (Tier 2) — не больше бюджета."""
    q = CardQueue(store)
    состав = ([("glm_finding", {})] * 20 + [("verification_topic", {})] * 10 + [("fact_loss", {})] * 5
              + [("unknown_token", {"токен": "т"})] * 15 + [("task_doubt", {"task_id": 1})] * 10
              + [("assign_person", {"task_id": 1})] * 5 + [("due_unconfirmed", {"task_id": 1})] * 2)
    for i, (kind, payload) in enumerate(состав):
        q.open(project, kind, f"Замер {i} {kind}", payload, meeting)
    всего = len(store.q("SELECT id FROM cards"))
    человеку = len(store.q("SELECT id FROM cards WHERE tier=2"))
    assert всего == 67                              # 0 потерь
    assert человеку <= 8                            # бюджет владелицы
    assert человеку == 5                            # дефолт
    assert not store.q("SELECT id FROM cards WHERE status != 'open'")
