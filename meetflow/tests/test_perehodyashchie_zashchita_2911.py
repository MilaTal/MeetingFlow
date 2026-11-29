# -*- coding: utf-8 -*-
"""B (29.11, зеркало Планёрки/ERP): переходящая задача секретаря из эталона не снимается пересборкой MF
(`rebuild.drop_missing`): ни «не вошла», ни «не прошла порог». Маркер — task_history source=secretary_carryover
либо «переходящая секретаря» в evidence_quote. Снятие — только решением человека."""
from meetflow.core.rebuild import drop_missing, из_переходящих_секретаря
from meetflow.core.registry import TaskRegistry
from meetflow.core.store import Store


def _среда():
    s = Store(":memory:")
    pid = s.insert("projects", name="П", theme="_default")
    mid = s.insert("meetings", project_id=pid, date="2026-11-27", label="В")
    return s, TaskRegistry(s), pid, mid


def _задача(s, pid, mid, текст):
    return s.insert("tasks", project_id=pid, description=текст, status="active", source_meeting_id=mid,
                    source_quote="[00:00:01] цитата", date_set="2026-11-27")


def test_переходящая_секретаря_не_снимается_пересборкой():
    s, reg, pid, mid = _среда()
    защищённая = _задача(s, pid, mid, "Переработать спецификации СевкомНефтегаз")
    s.insert("task_history", task_id=защищённая, old_status=None, new_status="active",
             source="secretary_carryover", evidence_quote="Заведено по эталону секретаря", at="2026-11-27T20:00:00")
    обычная = _задача(s, pid, mid, "Подготовить письмо поставщику окон")
    assert из_переходящих_секретаря(s, защищённая) is True
    assert из_переходящих_секретаря(s, обычная) is False
    res = drop_missing(s, reg, mid, "2026-11-27", set())   # новая сборка не подтвердила ни одну
    assert s.get("tasks", защищённая)["status"] == "active", "переходящая секретаря не снимается (B 29.11)"
    assert s.get("tasks", обычная)["status"] == "dropped", "без маркера задача снимается — путь работает"
    assert [t["id"] for t in res.get("kept_carryover", [])] == [защищённая]


def test_переходящая_по_пометке_v_evidence_quote():
    s, reg, pid, mid = _среда()
    защищённая = _задача(s, pid, mid, "Вытяжные шкафы: создать прототип")
    s.insert("task_history", task_id=защищённая, old_status="dropped", new_status="active",
             source="owner_decision", evidence_quote="п.4 29.11: переходящая секретаря (эталон)", at="2026-11-29T15:00:00")
    assert из_переходящих_секретаря(s, защищённая) is True
    drop_missing(s, reg, mid, "2026-11-27", set())
    assert s.get("tasks", защищённая)["status"] == "active"