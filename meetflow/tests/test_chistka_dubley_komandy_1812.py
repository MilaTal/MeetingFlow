# -*- coding: utf-8 -*-
"""Чистка существующих дублей «Команды» (18.12.2026): пары «2 слова + 3 слова» и точные повторы.

Сценарий 11.11: «Иванов Пётр» (27.10) + «Иванов Пётр Сергеевич» (11.11) в accounts; те же пары в people
каждого проекта; в проекте «СМК» — ещё 48 точных повторов. Чистка оставляет полное ФИО, переносит роль
(super_admin/project_admin важнее member), активность, логин и заполненные поля, удаляет лишнюю запись.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from meetflow.core.store import Store

КОРЕНЬ = Path(__file__).resolve().parents[1]


def _модуль():
    путь = КОРЕНЬ / "scripts" / "chistka_dubley_komandy.py"
    spec = importlib.util.spec_from_file_location("chistka_dubley_komandy", путь)
    м = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(м)
    return м


def _учётка(s, фио, **kw):
    s.insert("accounts", login=kw.pop("login", None), full_name=фио, role=kw.pop("role", "member"),
             password_hash="", active=kw.pop("active", 1), failed_attempts=0, created_at="2026-11-11T17:48:00",
             position="", project_role=kw.pop("project_role", ""), department=kw.pop("department", ""),
             external=0, organization="", confirmed=kw.pop("confirmed", 1), confirmed_source="импорт", **kw)


def test_сводит_пару_в_команде_и_сохраняет_роль_и_логин(tmp_path):
    м = _модуль()
    путь = tmp_path / "команда.db"
    s = Store(str(путь))
    _учётка(s, "Иванов Пётр", role="super_admin", active=1)
    _учётка(s, "Иванов Пётр Сергеевич", role="member", active=0, login="petr")
    s.close()

    assert м.main(["--db", str(путь), "--apply"]) == 0
    s = Store(str(путь))
    rows = s.q("SELECT full_name, role, active, login FROM accounts")
    assert len(rows) == 1
    assert rows[0]["full_name"] == "Иванов Пётр Сергеевич"
    assert rows[0]["role"] == "super_admin" and rows[0]["active"] == 1 and rows[0]["login"] == "petr"
    s.close()
    assert list(tmp_path.glob("*.до-чистки-дублей-*")), "перед чисткой должна быть копия базы"


def test_сводит_people_точные_повторы_и_пары(tmp_path):
    м = _модуль()
    путь = tmp_path / "люди.db"
    s = Store(str(путь))
    pid = s.insert("projects", name="Производство", theme="it_product", archived=0)
    # точный повтор: один с ролью, другой с отделом
    s.insert("people", project_id=pid, full_name="Сидоров Иван Петрович", role="Инженер", department="", confirmed=1)
    s.insert("people", project_id=pid, full_name="Сидоров Иван Петрович", role="", department="ОТО", confirmed=1)
    # пара «без отчества + с отчеством»
    s.insert("people", project_id=pid, full_name="Петрова Анна", role="Бухгалтер", confirmed=1)
    s.insert("people", project_id=pid, full_name="Петрова Анна Сергеевна", role="", confirmed=1)
    s.close()

    assert м.main(["--db", str(путь), "--apply"]) == 0
    s = Store(str(путь))
    rows = {r["full_name"]: r for r in s.q("SELECT full_name, role, department FROM people")}
    assert set(rows) == {"Сидоров Иван Петрович", "Петрова Анна Сергеевна"}
    assert rows["Сидоров Иван Петрович"]["role"] == "Инженер" and rows["Сидоров Иван Петрович"]["department"] == "ОТО"
    assert rows["Петрова Анна Сергеевна"]["role"] == "Бухгалтер"
    s.close()


def test_сухой_ход_ничего_не_меняет(tmp_path):
    м = _модуль()
    путь = tmp_path / "сухо.db"
    s = Store(str(путь))
    _учётка(s, "Иванов Пётр")
    _учётка(s, "Иванов Пётр Сергеевич")
    s.close()
    assert м.main(["--db", str(путь)]) == 0
    s = Store(str(путь))
    assert len(s.q("SELECT id FROM accounts")) == 2
    s.close()
    assert not list(tmp_path.glob("*.до-чистки-дублей-*"))
