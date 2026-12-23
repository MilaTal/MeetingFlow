# -*- coding: utf-8 -*-
"""Дубль по отпечатку — до заведения встречи (23.12.2026).

Блок теневого контроля: f4iNfRFu.mp3 оказался копией уже обработанной встречи 23. _переговорка заводила встречу
95 ДО проверки отпечатка → осталась пустая встреча 95 с карточкой «уже обработан — встреча 23». Теперь
_дубль_чужого_файла вызывается до создания встреч: чужой отпечаток → id существующей встречи (без новой),
повторный проход того же файла (встреча из file_digests = встреча этого файла) → None (идём дальше).
"""
from meetflow.core.intake import IntakeService
from meetflow.core.store import Store


def _объект(tmp_path):
    s = Store(str(tmp_path / "dubl.db"))
    pid = s.insert("projects", name="Переговорка — каб.205", theme="it_product", archived=0)
    obj = IntakeService.__new__(IntakeService)
    obj.s = s
    return s, obj, pid


def test_чужой_отпечаток_возвращает_встречу_и_не_заводит_свою(tmp_path):
    s, obj, pid = _объект(tmp_path)
    m23 = s.insert("meetings", project_id=pid, date="2026-11-26", label="Финансы", file_name="5bND0T1W.mp3")
    s.insert("file_digests", digest="D1", meeting_id=m23, name="5bND0T1W.mp3", at="2026-11-26T12:00:00")
    assert obj._дубль_чужого_файла(pid, "2026-12-23", "f4iNfRFu.mp3", "D1") == m23
    assert len(s.q("SELECT id FROM meetings")) == 1          # новая встреча не заведена
    s.close()


def test_повторный_проход_того_же_файла_не_дубль(tmp_path):
    s, obj, pid = _объект(tmp_path)
    m = s.insert("meetings", project_id=pid, date="2026-12-23", label="", file_name="f4iNfRFu.mp3")
    s.insert("file_digests", digest="D2", meeting_id=m, name="f4iNfRFu.mp3", at="2026-12-23T10:00:00")
    assert obj._дубль_чужого_файла(pid, "2026-12-23", "f4iNfRFu.mp3", "D2") is None
    s.close()


def test_неизвестный_отпечаток_не_дубль(tmp_path):
    s, obj, pid = _объект(tmp_path)
    assert obj._дубль_чужого_файла(pid, "2026-12-23", "новый.mp3", "D3") is None
    s.close()
