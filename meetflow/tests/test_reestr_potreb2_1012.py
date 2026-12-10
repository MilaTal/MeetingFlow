# -*- coding: utf-8 -*-
"""P1-5 шаг 2, потребитель №2 (10.12.2026, зеркало Планёрки): люди общей «Команды» в приведение имён.

`meetflow.core.pipeline.люди_с_общей_командой` — слияние «Команды» проекта с общей (TEAM_SHARED)
для приведения имён (уменьшительные/падежи → полное ФИО). Правила: только подтверждённые человеком,
не внешние; дедуп по нормализованным фамилии+имя (локальная форма главнее); выключатель
TEAM_SHARED=off уважается; сбой/нет файла — локальный список без изменений."""
import sqlite3

from meetflow.core.pipeline import люди_с_общей_командой


def _общая_база(tmp_path):
    база = tmp_path / "team_shared.db"
    con = sqlite3.connect(база)
    con.executescript("""
        CREATE TABLE people (uid INTEGER PRIMARY KEY, full_name TEXT, department TEXT,
                             organization TEXT, is_external INTEGER, confirmed_human INTEGER);
    """)
    con.execute("INSERT INTO people (uid, full_name, organization, is_external, confirmed_human)"
                " VALUES (1, 'Юльева Юлия', '', 0, 1)")
    con.execute("INSERT INTO people (uid, full_name, organization, is_external, confirmed_human)"
                " VALUES (2, 'Внешний Поставщиков', 'ООО', 1, 1)")
    con.execute("INSERT INTO people (uid, full_name, organization, is_external, confirmed_human)"
                " VALUES (3, 'Неподтверждён Человек', '', 0, 0)")
    con.execute("INSERT INTO people (uid, full_name, organization, is_external, confirmed_human)"
                " VALUES (4, 'Иванов Иван', '', 0, 1)")
    con.commit()
    con.close()
    return база


def test_общая_команда_добавляется(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_SHARED", "on")
    monkeypatch.setenv("TEAM_SHARED_PATH", str(_общая_база(tmp_path)))
    итог = люди_с_общей_командой(["Иванов Иван Петрович", "Петрова Анна"])
    assert "Юльева Юлия" in итог, "человек общей Команды добавляется"
    assert "Внешний" not in " ".join(итог), "внешний не добавляется (правило 24.10 п. 7)"
    assert "Неподтверждён" not in " ".join(итог), "неподтверждённый человеком не добавляется"
    assert sum(1 for x in итог if x.lower().startswith("иванов иван")) == 1, "дедуп по фамилии+имя"


def test_выключенная_общая_команда(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_SHARED", "off")
    monkeypatch.setenv("TEAM_SHARED_PATH", str(_общая_база(tmp_path)))
    assert люди_с_общей_командой(["Иванов Иван"]) == ["Иванов Иван"]


def test_нет_файла_локальный_список(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_SHARED", "on")
    monkeypatch.setenv("TEAM_SHARED_PATH", str(tmp_path / "нет.db"))
    assert люди_с_общей_командой(["Иванов Иван"]) == ["Иванов Иван"]
