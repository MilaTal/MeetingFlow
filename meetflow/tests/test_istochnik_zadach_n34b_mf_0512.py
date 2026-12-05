# -*- coding: utf-8 -*-
"""N34b в MF (05.12.2026, зеркало ПЛ P1-5): табличные метки записи, сроки из формулировки,
старшинство проекта и честные метрики.

Перенос с ПЛ `62813ed3`/`b0777cda`. В MF другая раскладка (`tasks.assignee/due_date/project_id/
source_quote`, `meetings.protocol_md`, `sources.text`), поэтому проверяется поведение, а не строки кода.
"""
from datetime import date

from meetflow.core import ispolnitel_strazh as strazh
from meetflow.core import istochnik_zadach as iz
from meetflow.core.people import Team
from meetflow.core.store import Store
from meetflow.core.types import Person


def _user(uid=1, имя="Попков Евгений Сергеевич", отдел="Коммерческая служба",
          роль="Руководитель проекта"):
    return Person(id=uid, full_name=имя, department=отдел, role=роль, confirmed=True)


def _задача(**kw):
    база = {"id": 1, "description": "Подготовить график отгрузки", "assignee": "", "due_date": "",
            "project_id": None, "project_text": "", "quote": "", "speaker": "",
            "topic_text": "", "doubt_reason": "", "source_quote": ""}
    база.update(kw)
    база["source_quote"] = база.get("source_quote") or база.get("quote") or ""
    return база


def _дополнить(задача, **kw):
    параметры = dict(тексты_речи="", строки_секретаря=[], users=[], проекты=[],
                     meeting_date=date(2026, 12, 4), leaders=set(), team=Team([]))
    параметры.update(kw)
    return iz.дополнить_задачу(задача, **параметры)


# --- табличные метки и чистка цитаты ------------------------------------------------------------------------------

def test_табличная_метка_записи_читается():
    запись = ("00:10:36\tАндреева Мария Владимировна\tДоброе утро всем.\n"
              "00:10:57\tАндреева Мария Владимировна\tЛибо когда вызовут, у нас там ШМР.\n")
    имя, реплика = strazh.говорящий_цитаты("00:10:57 Либо когда вызовут, у нас там ШМР.", запись)
    assert имя == "Андреева Мария Владимировна"
    assert реплика.startswith("Либо когда вызовут")


def test_служебная_строка_и_таймкод_в_цитате_не_мешают():
    запись = "[00:10:57] Андреева Мария Владимировна: Либо когда вызовут, у нас там ШМР."
    цитата = ("### Источник (transcript): Транскрипция 03.12.2026\n"
              "00:10:57 Либо когда вызовут, у нас там ШМР.")
    assert strazh.говорящий_цитаты(цитата, запись)[0] == "Андреева Мария Владимировна"


def test_колонка_имени_в_цитате_снимается():
    assert strazh.чистая_цитата("Шушакова Татьяна\tСделаем отчёт") == " Сделаем отчёт"
    assert strazh.речь_цитаты("Новиков Константин\tотправлю завтра") == " отправлю завтра"


def test_табличная_колонка_имени_не_блокирует_самоназначение():
    сотрудник = _user()
    запись = "00:01:00\tПопков Евгений\tподготовлю график к пятнице"
    t = _задача(source_quote="Попков Евгений\tподготовлю график к пятнице", speaker="")
    итог = _дополнить(t, тексты_речи=запись, users=[сотрудник], team=Team([сотрудник]),
                      meeting_date=date(2026, 12, 4))
    assert t["speaker"] == "Попков Евгений"
    assert t["assignee"] == "предположительно Попков Евгений Сергеевич"
    assert "исполнитель" in итог["изменения"]


def test_табличная_метка_заполняет_говорящего():
    t = _задача(description="Уточнить ШМР",
                source_quote="00:10:57 Либо когда вызовут, у нас там ШМР.", speaker="")
    запись = ("00:10:36\tАндреева Мария Владимировна\tДоброе утро всем.\n"
              "00:10:57\tАндреева Мария Владимировна\tЛибо когда вызовут, у нас там ШМР.\n")
    итог = _дополнить(t, тексты_речи=запись)
    assert t["speaker"] == "Андреева Мария Владимировна"
    assert "говорящий" in итог["изменения"]


# --- формы срока из формулировки и цитаты -------------------------------------------------------------------------

def test_срок_до_одиннадцатого_числа_из_цитаты():
    t = _задача(description="Собрать всё железо",
                source_quote="Задача такая у Тимура до 11-го собрать всё железо")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == "11.12.2026"   # 11.11 прошло — ближайшее 11.12


def test_срок_к_двадцатому():
    t = _задача(description="Согласовать смету к 20-му")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == "20.11.2026"


def test_срок_через_две_недели():
    t = _задача(description="Закрыть договоры через две недели")
    _дополнить(t, meeting_date=date(2026, 11, 24))
    assert t["due_date"] == "08.12.2026"


def test_срок_в_течение_недели():
    t = _задача(description="Доделать отчёт в течение недели")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == "26.11.2026"


def test_срок_на_этой_неделе():
    t = _задача(description="Согласовать план на этой неделе")
    _дополнить(t, meeting_date=date(2026, 11, 23))
    assert t["due_date"] == "27.11.2026"   # пятница этой недели


def test_срок_в_этом_месяце():
    t = _задача(description="Закрыть месяц в этом месяце")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == "30.11.2026"


def test_срок_в_четверг():
    t = _задача(description="Провести встречу в четверг")
    _дополнить(t, meeting_date=date(2026, 11, 23))
    assert t["due_date"] == "26.11.2026"


def test_срок_во_вторник():
    t = _задача(description="Сдать отчёт во вторник")
    _дополнить(t, meeting_date=date(2026, 11, 23))
    assert t["due_date"] == "24.11.2026"


def test_срок_до_конца_октября():
    t = _задача(description="Закрыть акты до конца октября")
    _дополнить(t, meeting_date=date(2026, 10, 5))
    assert t["due_date"] == "31.10.2026"


def test_срок_до_конца_дня():
    t = _задача(description="Завершить до конца дня")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == "19.11.2026"


def test_срок_сегодня():
    t = _задача(description="Сделать отчёт сегодня")
    _дополнить(t, meeting_date=date(2026, 11, 25))
    assert t["due_date"] == "25.11.2026"


def test_прошедшее_время_не_срок():
    t = _задача(description="Исправить всё, что было проведено в программе в пятницу")
    _дополнить(t, meeting_date=date(2026, 11, 23))
    assert t["due_date"] == ""


def test_отрицание_не_срок():
    t = _задача(description="Сделать отчёт сегодня не надо")
    _дополнить(t, meeting_date=date(2026, 11, 25))
    assert t["due_date"] == ""


def test_вопрос_и_выбор_сегодня_не_срок():
    t = _задача(description="Выяснить точные сроки: отгружаем сегодня или ждём ещё неделю")
    _дополнить(t, meeting_date=date(2026, 11, 25))
    assert t["due_date"] == ""


def test_выбор_из_двух_дней_не_срок():
    t = _задача(description="Организовать встречу на четверг или понедельник")
    _дополнить(t, meeting_date=date(2026, 11, 3))
    assert t["due_date"] == ""


def test_широкий_срок_формулировки_не_подменяется_цитатой():
    t = _задача(description="Вернуть оборудование на следующей неделе",
                source_quote="сделаем через две недели")
    _дополнить(t, meeting_date=date(2026, 11, 23))
    assert t["due_date"] == ""


def test_широкий_месяц_в_формулировке_не_подменяется_цитатой():
    t = _задача(description="Закрыть акты в следующем месяце",
                source_quote="закроем всё до 11-го числа")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == ""


def test_срок_из_длинной_цитаты_без_смысловой_связи_не_берётся():
    t = _задача(description="Согласовать пропуска на складе",
                source_quote="По аттестации до 21-го числа все документы соберём.")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == ""


def test_срок_из_длинной_цитаты_со_смысловой_связью_берётся():
    t = _задача(description="Собрать документы по аттестации",
                source_quote="По аттестации до 21-го числа все документы соберём.")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == "21.11.2026"


def test_срок_формулировки_важнее_цитаты():
    t = _задача(description="Закрыть сварку до 27-го числа",
                source_quote="закроем всё до 11-го числа")
    _дополнить(t, meeting_date=date(2026, 11, 19))
    assert t["due_date"] == "27.11.2026"


# --- проект: старшинство формулировка → цитата → тема -------------------------------------------------------------

def test_проект_старшинство_формулировка_важнее_темы():
    титан = {"id": 1, "name": "Титан", "aliases": ""}
    курск = {"id": 2, "name": "Курск261", "aliases": ""}
    t = _задача(description="Курск261: Собрать железо", quote="", topic_text="Титан, Курск261")
    _дополнить(t, проекты=[титан, курск])
    assert t["project_id"] == 2 and t["project_text"] == "Курск261"


def test_проект_два_названия_в_формулировке_не_угадываются():
    титан = {"id": 1, "name": "Титан", "aliases": ""}
    курск = {"id": 2, "name": "Курск261", "aliases": ""}
    t = _задача(description="Согласовать Титан и Курск261", quote="", topic_text="")
    _дополнить(t, проекты=[титан, курск])
    assert t["project_id"] is None


def test_проект_из_чужой_реплики_не_ставится():
    барнаул = {"id": 1, "name": "Барнаул", "aliases": ""}
    t = _задача(description="Уточнить, что происходит по ТМК",
                source_quote="Нет, вчера принимали Барнаул.")
    _дополнить(t, проекты=[барнаул], meeting_date=date(2026, 12, 2))
    assert t["project_id"] is None


def test_проект_из_цитаты_ставится_при_смысловой_связи():
    курск = {"id": 2, "name": "Курск261", "aliases": ""}
    t = _задача(description="Собрать железо по Курск261",
                source_quote="По Курск261 собрали железо, отправим завтра.", quote="")
    _дополнить(t, проекты=[курск], meeting_date=date(2026, 12, 2))
    assert t["project_id"] == 2 and t["project_text"] == "Курск261"


def test_проект_из_цитаты_важнее_темы():
    курск = {"id": 2, "name": "Курск261", "aliases": ""}
    титан = {"id": 1, "name": "Титан", "aliases": ""}
    t = _задача(description="Собрать железо", source_quote="По Курск261 собрали железо.",
                topic_text="Титан")
    _дополнить(t, проекты=[титан, курск], meeting_date=date(2026, 12, 2))
    assert t["project_id"] == 2


# --- честные метрики ----------------------------------------------------------------------------------------------

def test_отчёт_разделяет_подтверждённого_и_предположительного(tmp_path):
    store = Store(tmp_path / "mf.db")
    try:
        store.insert("tasks", description="Подтверждённый", status="active",
                     assignee="Попков Евгений Сергеевич")
        store.insert("tasks", description="Предположительный", status="active",
                     assignee="предположительно Попков Евгений Сергеевич")
        store.insert("tasks", description="Пустой", status="active")
        отчёт = iz.отчёт_по_базе(store)
        assert отчёт["исполнитель"] == 2
        assert отчёт["исполнитель_подтверждённо"] == 1
        assert отчёт["исполнитель_предположительно"] == 1
        assert отчёт["исполнитель_подтверждённо_доля"] == round(1 / 3, 4)
    finally:
        store.close()


def test_отчёт_считает_только_точный_срок(tmp_path):
    store = Store(tmp_path / "mf.db")
    try:
        store.insert("tasks", description="Точный", status="active", due_date="11.12.2026")
        store.insert("tasks", description="Оценка", status="active", due_date="12.12.2026",
                     due_kind="оценка")
        store.insert("tasks", description="Раньше встречи", status="active", due_date="01.12.2026",
                     due_kind="раньше встречи")
        store.insert("tasks", description="Пустой", status="active")
        отчёт = iz.отчёт_по_базе(store)
        assert отчёт["срок"] == 3
        assert отчёт["срок_точный"] == 1
        assert отчёт["срок_точный_доля"] == round(1 / 4, 4)
    finally:
        store.close()


def test_отчёт_считает_проект_связью(tmp_path):
    store = Store(tmp_path / "mf.db")
    try:
        store.insert("projects", name="Титан", theme="it_product", active=1, deleted=0)
        store.insert("tasks", description="Со связью", status="active", project_id=1)
        store.insert("tasks", description="Без связи", status="active", project_id=None)
        отчёт = iz.отчёт_по_базе(store)
        assert отчёт["проект"] == 1
        assert отчёт["проект_связью"] == 1
        assert отчёт["проект_связью_доля"] == 0.5
    finally:
        store.close()
