# -*- coding: utf-8 -*-
"""Встреча части переговорки ищется по файлу: два файла с пустой меткой — две встречи (23.12.2026).

Блок теневого контроля: «15K4-Qlg.mp3» и «32wiJ-PG.mp3» (бессмысленные имена → тема пустая) в один день.
`_переговорка` искала встречу по project+date+label без file_name, и 32wiJ-PG попадала во встречу 91
(15K4-Qlg). Теперь поиск идёт и по file_name (повторный проход того же файла по-прежнему идемпотентен).
"""
from meetflow.core.intake import IntakeService
from meetflow.core.store import Store


def _приёмник(tmp_path):
    s = Store(str(tmp_path / "переговорка.db"))
    pid = s.insert("projects", name="Переговорка — каб.205", theme="it_product", archived=0)
    obj = IntakeService.__new__(IntakeService)
    obj.s = s
    return s, obj, pid


def test_разные_файлы_с_пустой_меткой_разные_встречи(tmp_path):
    s, obj, pid = _приёмник(tmp_path)
    m1 = obj._встреча_переговорки(pid, "2026-12-23", "", "15K4-Qlg.mp3", "папка проекта")
    m2 = obj._встреча_переговорки(pid, "2026-12-23", "", "32wiJ-PG.mp3", "папка проекта")
    assert m1 != m2
    rows = s.q("SELECT id, label, file_name FROM meetings ORDER BY id")
    assert [r["file_name"] for r in rows] == ["15K4-Qlg.mp3", "32wiJ-PG.mp3"]
    assert all(r["label"] == "" for r in rows)
    s.close()


def test_повторный_проход_того_же_файла_та_же_встреча(tmp_path):
    s, obj, pid = _приёмник(tmp_path)
    a = obj._встреча_переговорки(pid, "2026-12-23", "", "15K4-Qlg.mp3", "папка проекта")
    b = obj._встреча_переговорки(pid, "2026-12-23", "", "15K4-Qlg.mp3", "папка проекта")
    assert a == b
    c = obj._встреча_переговорки(pid, "2026-12-23", " · 12-53–36-10", "15K4-Qlg.mp3", "разделено по смыслу")
    assert c != a
    d = obj._встреча_переговорки(pid, "2026-12-23", " · 12-53–36-10", "15K4-Qlg.mp3", "разделено по смыслу")
    assert c == d
    assert len(s.q("SELECT id FROM meetings")) == 2
    s.close()
