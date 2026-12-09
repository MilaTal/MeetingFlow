# -*- coding: utf-8 -*-
"""P1-1 (зеркало Планёрки, 09.12.2026): добивка слабых черновиков ДО ворот/стража.

Срок — явная фраза из цитаты (Н3, резолв — штатный путь сборки), исполнитель — говорящий при первом
лице, «будет X», «X работает», «узнать у X» (Н4/правило 1, только подтверждённый, ведущий не ставится),
предел 15 — только на модельный проход, выключатель OBOGASHCHENIE_ZADACH, мягкий сбой."""
from __future__ import annotations

from conftest import TRANSCRIPT

from meetflow.core.obogashchenie_zadach import (ПРЕДЕЛ_СЛАБЫХ, обогатить, окно_задачи,
                                                слабые, _фраза_срока)
from meetflow.core.people import Team
from meetflow.core.types import Person, TaskDraft

ИСТОЧНИК = "\n".join([
    "Игнатов Иван: Начнём со склада.",
    "Петрова Анастасия: Подготовлю регламент склада к пятнице.",
    "Игнатов Иван: Готовить ведомость будет Кузнецов Олег.",
    "Сидоров Пётр: Осуховский работает над актом.",
    "Петрова Анастасия: Узнать у Муканяевой паспортные данные.",
])


def test_выключатель_не_зовёт_модель(monkeypatch):
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "0")
    d = TaskDraft("Подготовить регламент", None, quote="Подготовлю регламент к пятнице")
    def _не_зовём(*a, **k):
        raise AssertionError("вызова быть не должно при выключенном обогащении")
    _drafts, стат = обогатить([d], ИСТОЧНИК, Team([Person("Петрова Анастасия")]), вызов=_не_зовём)
    assert стат["вызовов"] == 0 and стат["слабых"] == 0 and d.due_date is None


def test_н3_срок_из_цитаты(monkeypatch):
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "1")
    # явная фраза срока в цитате -> срок добивается кодом, без модели; числа — не срок
    assert _фраза_срока("Подготовлю регламент к пятнице") is not None
    assert _фраза_срока("завтра привезут документы") == "завтра"
    assert _фраза_срока("сумма 30 миллионов и 8 панелей") is None
    d = TaskDraft("Подготовить регламент склада", None, quote="Подготовлю регламент склада к пятнице")
    _drafts, стат = обогатить([d], ИСТОЧНИК, Team([Person("Петрова Анастасия")]),
                              вызов=lambda *a, **k: {"fills": []})
    assert d.due_date == "к пятнице" and стат["срок"] == 1


def test_н4_первое_лицо_говорящий_исполнитель(monkeypatch):
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "1")
    team = Team([Person("Игнатов Иван"), Person("Петрова Анастасия")])
    d = TaskDraft("Подготовить регламент склада", None,
                  quote="Петрова Анастасия: Подготовлю регламент склада к пятнице.")
    _drafts, стат = обогатить([d], ИСТОЧНИК, team, leaders="Игнатов Иван",
                              вызов=lambda *a, **k: {"fills": []})
    assert d.assignee == "Петрова Анастасия", "говорящий при первом лице — исполнитель"
    assert "предположительно" in (d.doubt_reason or ""), "спорное — пометка, не молча"
    assert стат["исполнитель_н4"] == 1


def test_ведущий_не_исполнитель(monkeypatch):
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "1")
    team = Team([Person("Игнатов Иван"), Person("Петрова Анастасия")])
    d = TaskDraft("Подготовить повестку", None, quote="Игнатов Иван: Я подготовлю повестку к пятнице.")
    _drafts, стат = обогатить([d], ИСТОЧНИК, team, leaders="Игнатов Иван",
                              вызов=lambda *a, **k: {"fills": []})
    assert d.assignee is None and стат["исполнитель_н4"] == 0


def test_правило_1_будет_и_работает(monkeypatch):
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "1")
    team = Team([Person("Игнатов Иван"), Person("Кузнецов Олег"), Person("Осуховский Пётр")])
    d1 = TaskDraft("Готовить ведомость", None, quote="Готовить ведомость будет Кузнецов Олег.")
    d2 = TaskDraft("Акт по складу", None, quote="Осуховский работает над актом по складу.")
    _drafts, стат = обогатить([d1, d2], ИСТОЧНИК, team, вызов=lambda *a, **k: {"fills": []})
    assert d1.assignee == "Кузнецов Олег" and d2.assignee == "Осуховский Пётр"
    assert стат["исполнитель_н4"] == 2


def test_узнать_у_исполнитель_говорящий(monkeypatch):
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "1")
    team = Team([Person("Петрова Анастасия"), Person("Муканяева Лариса")])
    d = TaskDraft("Получить паспортные данные", None,
                  quote="Петрова Анастасия: Узнать у Муканяевой паспортные данные.")
    _drafts, стат = обогатить([d], ИСТОЧНИК, team, leaders="Игнатов Иван",
                              вызов=lambda *a, **k: {"fills": []})
    # «узнать у X» — X контакт, исполнитель говорящий (самоназначение); с заглавной буквы тоже
    assert d.assignee == "Петрова Анастасия" and стат["исполнитель_н4"] == 1


def test_добивка_без_предела_модель_с_пределом(monkeypatch):
    """P1-1: кодовая добивка — для ВСЕХ слабых (без предела 15); предел — только на модельный проход."""
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "1")
    источник = "\n".join(f"Строка {i}: сделать график поставки к пятнице." for i in range(20))
    drafts = [TaskDraft(f"Сделать график {i}", None, quote=f"Строка {i}: сделать график поставки к пятнице.")
              for i in range(20)]
    зовов = []
    def вызов(system, user):
        зовов.append(1)
        return {"fills": []}
    _drafts, стат = обогатить(drafts, источник, Team([]), вызов=вызов)
    assert стат["срок"] == 20, "кодовая добивка без предела — все 20 сроков"
    assert стат["слабых_модель"] == ПРЕДЕЛ_СЛАБЫХ == 15 and len(зовов) == 1


def test_сбой_модели_мягкий(monkeypatch):
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "1")
    d = TaskDraft("Сделать график", None, quote="Строка 1: сделать график поставки.")
    def вызов(system, user):
        raise RuntimeError("сбой точки")
    _drafts, стат = обогатить([d], "Строка 1: сделать график поставки.", Team([]), вызов=вызов)
    assert стат["причина"] == "RuntimeError" and d.assignee is None


def test_окно_задачи_по_цитате():
    источник = "\n".join(["Строка один.", "Строка два: сделать график поставки.", "Строка три."])
    d = TaskDraft("График поставки", None, quote="Строка два: сделать график поставки.")
    окно = окно_задачи(d, источник)
    assert "Строка один" in окно and "Строка три" in окно and "Строка" in окно
    d2 = TaskDraft("График", None, quote="Нет такого в записи")
    assert окно_задачи(d2, источник) == "Нет такого в записи"


def test_слабые():
    assert слабые([TaskDraft("а", None), TaskDraft("б", "Иванов", due_date="02.10.2026"),
                   TaskDraft("в", None, due_date="02.10.2026")]) == \
        [TaskDraft("а", None), TaskDraft("в", None, due_date="02.10.2026")]


def test_сборка_добивает_срок_и_пишет_build_note(store, project, make_pipe, monkeypatch):
    """Интеграция: слабый черновик («…, подготовьте ведомость к пятнице», без срока) добивается кодом
    до ворот, резолвится штатным путём сборки, итог — в build_note (как timings в ПЛ).
    Заглушка отдаёт цитату строки (боевая модель возвращает quote, базовая Mock — нет)."""
    from meetflow.connectors.llm_mock import MockLLM

    class ЦитатнаяЗаглушка(MockLLM):
        def _extract(self, data):
            out = super()._extract(data)
            строки = data.splitlines()
            for t in out.get("tasks", []):
                if not t.get("quote"):
                    n = int(t.get("line") or 0)
                    if 0 <= n < len(строки):
                        t["quote"] = строки[n].strip()
            return out

    mid = store.insert("meetings", project_id=project, date="2026-10-01", label="встреча")
    monkeypatch.setenv("OBOGASHCHENIE_ZADACH", "1")
    p = make_pipe(gen=ЦитатнаяЗаглушка())
    текст = TRANSCRIPT + "\n[00:06:00] Игнатов Иван: Кузнецов Олег, подготовьте ведомость к пятнице\n"
    p.ingest(project, mid, "t 01.10.2026.txt", текст.encode())
    rep = p.run(project, mid)
    assert rep.status in ("ok", "ok_limited") and rep.protocol_saved
    t = store.q("SELECT * FROM tasks WHERE description LIKE '%ведомость%'")
    assert t and t[0]["due_date"], "срок «к пятнице» добит кодом и резолвлен сборкой"
    assert "обогащение задач" in (store.get("meetings", mid)["build_note"] or "")
