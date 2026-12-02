# -*- coding: utf-8 -*-
"""Приёмник: две записи одного дня не склеиваются + битый файл не роняет проход (02.12.2026, встреча 54).

Дефект 1: регулярка даты съедала «11-03-17» (ЧЧ-ММ-СС) → время_из_имени=None.
Дефект 2: строгий аудио при пустых временах источников возвращал True → второй файл дня прикреплялся к первому.
Сбой прохода: JSONDecodeError битого файла прерывал скан проекта.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from meetflow.core.intake import время_из_имени
from meetflow.web.app import create_app

ЗАПИСЬ = ("[00:01:00] Игнатов Иван: Начинаем по складу, повестка обычная.\n"
          "[00:02:00] Петрова Анастасия: Готовлю регламент склада к пятнице.\n")


def test_время_чч_мм_сс_не_съедается_датой():
    # 02.12: «11-03-17» — время, а не дата (дефисная дата только с 4-значным годом)
    assert время_из_имени("запись2026-12-02 11-03-17 (распознано локально).txt") == 11 * 60 + 3
    assert время_из_имени("Электронные путевые листы от 2 декабря ср 15_02 (распознано локально).txt") == 15 * 60 + 2
    # прежние случаи не сломаны
    assert время_из_имени("работа с тендерами 2026-11-06 11-59-7.m4a") == 11 * 60 + 59
    assert время_из_имени("Выгрузка ВКС 06.11.2026 10.15.txt") == 10 * 60 + 15
    assert время_из_имени("Встреча 06.11.2026.txt") is None
    assert время_из_имени("06.11") is None
    assert время_из_имени("Встреча 06-11-2026.txt") is None      # дефисная дата с 4-значным годом — дата, не время


def _приложение(tmp_path):
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    c = TestClient(app, raise_server_exceptions=False)
    st = app.state.store
    pid = st.insert("projects", name="Общие", theme="erp_rollout")
    st.set_setting("watch_folder", str(tmp_path / "приёмник"), pid, "тест")
    (tmp_path / "приёмник").mkdir()
    return c, st, pid


def test_строгое_аудио_пустые_времена_своя_встреча(tmp_path):
    c, st, pid = _приложение(tmp_path)
    svc = c.app.state.intake
    mid = st.insert("meetings", project_id=pid, date="2026-12-02", file_name="Запись без времени.txt")
    # источников с распарсенным временем нет → времена пусты
    assert svc._по_времени(mid, "Путевые листы 15_02.txt", строгое=True) is False   # своя встреча, не склейка
    assert svc._по_времени(mid, "Путевые листы 15_02.txt", строгое=False) is True   # нестрогие — как прежде


def test_две_записи_дня_разное_время_две_встречи(tmp_path):
    c, st, pid = _приложение(tmp_path)
    svc = c.app.state.intake
    a = svc._meeting_for(pid, "2026-12-02", "запись2026-12-02 11-03-17.txt", строгое=True)
    b = svc._meeting_for(pid, "2026-12-02", "Электронные путевые листы 15_02.txt", строгое=True)
    assert a != b                       # 11:03 и 15:02 — разные встречи, не одна на двоих


def test_повтор_файла_та_же_встреча(tmp_path):
    c, st, pid = _приложение(tmp_path)
    svc = c.app.state.intake
    a = svc._meeting_for(pid, "2026-12-02", "запись2026-12-02 11-03-17.txt", строгое=True)
    a2 = svc._meeting_for(pid, "2026-12-02", "запись2026-12-02 11-03-17.txt", строгое=True)
    assert a == a2                      # идемпотентность по file_name


def test_битый_json_не_роняет_проход(tmp_path):
    c, st, pid = _приложение(tmp_path)
    папка = tmp_path / "приёмник"
    (папка / "битый.json").write_text('{"tasks": [{"description": "незакрытая строка', encoding="utf-8")
    (папка / "Запись 06.11.2026 10-15.txt").write_text(ЗАПИСЬ, encoding="utf-8")
    svc = c.app.state.intake
    svc._intakes.pop(pid, None)
    svc.scan_project(pid)               # первый проход: размеры запомнены, файлы в waiting («ещё пишется»)
    res = svc.scan_project(pid)         # второй проход (тот же экземпляр): размеры совпали → обработка
    assert res.get("status") == "ok"
    assert "битый.json" in res.get("rejected", []), res
    # валидная запись обработана несмотря на битый файл
    встречи = st.q("SELECT id FROM meetings WHERE date='2026-11-06' AND deleted_at IS NULL")
    assert len(встречи) >= 1