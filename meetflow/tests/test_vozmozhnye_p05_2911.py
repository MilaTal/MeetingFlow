# -*- coding: utf-8 -*-
"""P0-5 MF (29.11, зеркало Планёрки/ERP): «Возможные поручения» не истекают молча. С адресатом — повышение в задачу
по правилу; без адресата — карточка человеку possible_no_addressee (решение «в задачу»/«не задача» в Разборе).
Без reg/cards — прежнее «истекло» (обратная совместимость)."""
from datetime import datetime, timedelta

from meetflow.core.store import Store
from meetflow.core.registry import CardQueue, TaskRegistry
from meetflow.core import vozmozhnye as vp


def _possible(s, responsible="", days_old=8, text="Проверить склад"):
    at = (datetime.now() - timedelta(days=days_old)).strftime("%Y-%m-%dT%H:%M:%S")
    return s.insert("possible_assignments", project_id=1, meeting_id=1, meeting_date="2026-11-20",
                    text=text, quote="цитата из записи", responsible=responsible, due="",
                    reason=vp.НЕТ_АДРЕСАТА, state=vp.НОВОЕ, created_at=at)


def test_истечение_без_адресата_карточка_не_молча():
    s = Store(":memory:")
    cards = CardQueue(s)
    pid = _possible(s, responsible="")
    n = vp.истечь(s, reg=TaskRegistry(s), cards=cards)
    assert n == 1
    row = s.get("possible_assignments", pid)
    assert row["state"] == vp.ИСТЕКЛО and "карточка человеку" in (row["decided_by"] or "")
    карточки = s.q("SELECT * FROM cards WHERE kind='possible_no_addressee' AND status='open'")
    assert len(карточки) == 1, "без адресата — карточка человеку, не молчаливое истечение"


def test_истечение_с_адресатом_повышение_в_задачу():
    s = Store(":memory:")
    reg = TaskRegistry(s)
    pid = _possible(s, responsible="Новиков Константин")
    vp.истечь(s, reg=reg, cards=CardQueue(s))
    row = s.get("possible_assignments", pid)
    assert row["state"] == vp.В_ЗАДАЧУ and row["task_id"], "с адресатом — повышение в задачу"
    assert s.get("tasks", row["task_id"])["status"] == "active"
    assert s.q("SELECT * FROM cards WHERE kind='possible_no_addressee'") == [], "с адресатом карточка не нужна"


def test_истечение_без_reg_cards_обратная_совместимость():
    s = Store(":memory:")
    pid = _possible(s)
    vp.истечь(s)
    row = s.get("possible_assignments", pid)
    assert row["state"] == vp.ИСТЕКЛО and row["decided_by"] == "система"


def test_свежая_строка_не_истекает():
    s = Store(":memory:")
    pid = _possible(s, days_old=1)
    assert vp.истечь(s, reg=TaskRegistry(s), cards=CardQueue(s)) == 0
    assert s.get("possible_assignments", pid)["state"] == vp.НОВОЕ