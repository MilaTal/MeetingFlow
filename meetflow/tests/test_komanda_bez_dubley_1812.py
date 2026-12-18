# -*- coding: utf-8 -*-
"""Дубли в «Команде» MeetFlow: почему появились и как не появляются снова (18.12.2026).

Слово владелицы 18.12.2026: «Проверить, почему идёт дублирование членов команды — ранее точно делали проверку,
чтобы не было дублей; найди результат подготовки этой работы в папках проекта и примени».

Причина: 10.11 в общей «Команде» дописали отчества, `team_sync.sync_people` обновил `people` (2 слова → 3 слова,
правило 09.11 работало). Но `lyudi_v_komandu` (people → accounts, экран «Команда») сравнивал ФИО строго и 11.11
завёл 42 новых учётных записи «с отчеством», оставив старые «без отчества»; затем `komanda_v_lyudi`
(accounts → people) вернул короткие записи обратно в проекты. Проверка 09.11 (`proverka_komandy.py`) смотрела только
`people` и не видела `accounts` — поэтому «дублей 0» и расходилось с экраном.

Теперь оба направления сводят «фамилия + имя» (отчество дописывается в существующую запись; тёзки с разными
отчествами — разные люди), а `proverka_komandy.py` проверяет и проекты, и саму «Команду» (пары «без отчества +
с отчеством» — тоже дубль).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from meetflow.core.store import Store
from meetflow.web.erp import komanda

КОРЕНЬ = Path(__file__).resolve().parents[1]


def _скрипт():
    путь = КОРЕНЬ / "scripts" / "proverka_komandy.py"
    spec = importlib.util.spec_from_file_location("proverka_komandy", путь)
    м = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(м)
    return м


def _база(tmp_path) -> tuple[Store, int]:
    s = Store(str(tmp_path / "команда.db"))
    pid = s.insert("projects", name="Производство", theme="it_product", archived=0)
    return s, pid


def _учётка(s: Store, фио: str, **kw) -> int:
    return s.insert("accounts", login=None, full_name=фио, role=kw.pop("role", "member"), password_hash="",
                    active=1, failed_attempts=0, created_at="2026-11-11T17:48:00", position="",
                    project_role=kw.pop("project_role", ""), department=kw.pop("department", ""),
                    external=0, organization="", confirmed=1, confirmed_source="импорт", **kw)


def test_lyudi_v_komandu_dopisyvaet_otchestvo_а_не_заводит_двойника(tmp_path):
    s, pid = _база(tmp_path)
    _учётка(s, "Иванов Пётр", department="ОТО", project_role="Инженер")
    s.insert("people", project_id=pid, full_name="Иванов Пётр Сергеевич", role="Инженер", department="ОТО", confirmed=1)
    assert komanda.lyudi_v_komandu(s) == 0
    rows = s.q("SELECT full_name, department, project_role FROM accounts")
    assert [r["full_name"] for r in rows] == ["Иванов Пётр Сергеевич"]
    s.close()


def test_komanda_v_lyudi_dopisyvaet_otchestvo_в_проект_а_не_плодит(tmp_path):
    s, pid = _база(tmp_path)
    _учётка(s, "Иванов Пётр Сергеевич", department="ОТО")
    s.insert("people", project_id=pid, full_name="Иванов Пётр", department="ОТО", confirmed=1)
    komanda.komanda_v_lyudi(s)
    rows = s.q("SELECT full_name FROM people WHERE project_id=?", (pid,))
    assert [r["full_name"] for r in rows] == ["Иванов Пётр Сергеевич"]
    komanda.komanda_v_lyudi(s)                 # повторный проход — без третьей записи
    assert len(s.q("SELECT id FROM people WHERE project_id=?", (pid,))) == 1
    s.close()


def test_sinhronizatsiya_obe_storony_idempotentna_posle_pravki_otchestv(tmp_path):
    """Сценарий 11.11: сначала «Иванов Пётр» в обоих местах, потом в проект пришло отчество — второй записи быть не должно."""
    s, pid = _база(tmp_path)
    _учётка(s, "Иванов Пётр", department="ОТО")
    s.insert("people", project_id=pid, full_name="Иванов Пётр", department="ОТО", confirmed=1)
    for _ in range(2):
        komanda.lyudi_v_komandu(s)
        komanda.komanda_v_lyudi(s)
    assert len(s.q("SELECT id FROM accounts")) == 1 and len(s.q("SELECT id FROM people")) == 1

    # 10–11.11: отчество дописали в общей «Команде» → sync_people обновил people
    row = s.q("SELECT id FROM people WHERE project_id=?", (pid,))[0]
    s.update("people", row["id"], full_name="Иванов Пётр Сергеевич")
    for _ in range(2):
        komanda.lyudi_v_komandu(s)
        komanda.komanda_v_lyudi(s)
    assert [r["full_name"] for r in s.q("SELECT full_name FROM accounts")] == ["Иванов Пётр Сергеевич"]
    assert [r["full_name"] for r in s.q("SELECT full_name FROM people")] == ["Иванов Пётр Сергеевич"]
    s.close()


def test_тёзки_с_разными_отчествами_не_сливаются(tmp_path):
    s, pid = _база(tmp_path)
    _учётка(s, "Иванов Пётр Сергеевич")
    s.insert("people", project_id=pid, full_name="Иванов Пётр Иванович", confirmed=1)
    assert komanda.lyudi_v_komandu(s) == 1        # это другой человек — отдельная запись
    assert sorted(r["full_name"] for r in s.q("SELECT full_name FROM accounts")) == [
        "Иванов Пётр Иванович", "Иванов Пётр Сергеевич"]
    s.close()

    s2, pid2 = _база(tmp_path)
    _учётка(s2, "Иванов Пётр Сергеевич")
    _учётка(s2, "Иванов Пётр Иванович")
    komanda.komanda_v_lyudi(s2)
    assert len(s2.q("SELECT id FROM people WHERE project_id=?", (pid2,))) == 2
    s2.close()


def test_проверка_ловит_пару_без_отчества_и_в_команде(tmp_path, capsys):
    м = _скрипт()
    путь = tmp_path / "проверка.db"
    s = Store(str(путь))
    pid = s.insert("projects", name="Производство", theme="it_product", archived=0)
    s.insert("people", project_id=pid, full_name="Петрова Анна", confirmed=1)
    s.insert("people", project_id=pid, full_name="Петрова Анна Сергеевна", confirmed=1)
    _учётка(s, "Сидоров Иван")
    _учётка(s, "Сидоров Иван Петрович")
    s.close()

    разбор = м.собрать(путь)
    склад = next(п for п in разбор.values())
    assert len(склад["пары"]) == 1 and len(next(iter(склад["пары"].values()))) == 2
    команда = м.собрать_команду(путь)
    assert len(команда["пары"]) == 1 and команда["дубли"] == {}

    assert м.main(["--db", str(путь)]) == 2
    вывод = capsys.readouterr()
    assert "пара без отчества" in вывод.out and "ВНИМАНИЕ" in вывод.err


def test_полное_фио_без_пары_не_считается_дублем(tmp_path):
    """Тёзки с разными отчествами и одиночное «фамилия + имя» — не дубль."""
    м = _скрипт()
    люди = [{"full_name": "Иванов Пётр Сергеевич"}, {"full_name": "Иванов Пётр Иванович"},
            {"full_name": "Петрова Анна"}]
    раз = м.проверить(люди)
    assert раз["дубли"] == {} and раз["пары"] == {} and len(раз["тёзки"]) == 1
