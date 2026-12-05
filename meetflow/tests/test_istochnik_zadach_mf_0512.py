# -*- coding: utf-8 -*-
"""Источник задачи в MF (05.12.2026): повтор по диаризации/секретарю, без вызовов модели."""
from datetime import date

from meetflow.core import istochnik_zadach as iz
from meetflow.core import zone_check
from meetflow.core.people import Team
from meetflow.core.store import Store
from meetflow.core.types import Person


def _user(uid=1, имя="Попков Евгений Сергеевич", отдел="Коммерческая служба", роль="Руководитель проекта"):
    return Person(id=uid, full_name=имя, department=отдел, role=роль, confirmed=True)


def _задача(**kw):
    база = {"id": 1, "description": "Подготовить график отгрузки", "assignee": "", "due_date": "",
            "project_id": None, "project_text": "", "quote": "подготовлю график к пятнице",
            "speaker": "Попков", "topic_text": "", "doubt_reason": "", "source_quote": ""}
    база.update(kw)
    база["source_quote"] = база.get("source_quote") or база.get("quote") or ""
    return база


def _дополнить(задача, **kw):
    параметры = dict(тексты_речи="[00:01:00] Попков Евгений: подготовлю график к пятнице",
                     строки_секретаря=[], users=[_user()], проекты=[], meeting_date=date(2026, 11, 27),
                     leaders=set(), team=Team([_user()]))
    параметры.update(kw)
    return iz.дополнить_задачу(задача, **параметры)


# --- срок ---------------------------------------------------------------------------------------------------------

def test_абсолютная_дата_со_словом_срока():
    t = _задача(source_quote="Сделать отчёт до 15.12", speaker="")
    _дополнить(t, users=[], тексты_речи="", meeting_date=date(2026, 12, 4))
    assert t["due_date"] == "15.12.2026"


def test_относительная_фраза_н3():
    t = _задача(source_quote="подготовлю график к пятнице", speaker="")
    _дополнить(t, users=[], тексты_речи="", meeting_date=date(2026, 12, 4))  # пятница
    assert t["due_date"] == "11.12.2026"  # следующая пятница, а не сегодня


def test_срок_раньше_встречи_не_ставится():
    t = _задача(source_quote="Сделать до 01.12.2026", speaker="")
    _дополнить(t, users=[], тексты_речи="", meeting_date=date(2026, 12, 4))
    assert t["due_date"] == ""


def test_голая_дата_без_слова_срока_не_срок():
    t = _задача(source_quote="Встреча 15.12, обсудили отчёт", speaker="")
    _дополнить(t, users=[], тексты_речи="", meeting_date=date(2026, 12, 4))
    assert t["due_date"] == ""


# --- говорящий и исполнитель --------------------------------------------------------------------------------------

def test_говорящий_по_метке_источника():
    t = _задача(speaker="", source_quote="подготовлю график к пятнице")
    итог = _дополнить(t)
    assert t["speaker"] == "Попков Евгений"
    assert "говорящий" in итог["изменения"]


def test_исполнитель_из_говорящего_предположительно():
    t = _задача()
    итог = _дополнить(t)
    assert t["assignee"] == "предположительно Попков Евгений Сергеевич"
    assert _под_вопросом(t)
    assert итог["карточка"]["proposed_value"] == "Попков Евгений Сергеевич"


def _под_вопросом(t):
    return bool(t.get("doubt_reason")) and "предположительно" in t["doubt_reason"]


def test_ведущий_не_исполнитель():
    t = _задача()
    _дополнить(t, leaders={"Попков Евгений Сергеевич"})
    assert t["assignee"] == ""


def test_не_первое_лицо_не_исполнитель():
    t = _задача(source_quote="Попков, подготовь график к пятнице", speaker="Попков")
    _дополнить(t)
    assert t["assignee"] == ""


def test_неподтверждённый_не_ставится():
    t = _задача()
    _дополнить(t, users=[], team=Team([]))
    assert t["assignee"] == ""


def test_длинная_цитата_без_будущего_не_исполнитель():
    # «я вчера докладывал» — рассказ, а не обязательство; голое «я» исполнителем не делает.
    t = _задача(source_quote="Я вчера докладывал, что просмотр был завершён, но бумаги пока нет. Ждём разрешение.",
                speaker="Попков")
    _дополнить(t)
    assert t["assignee"] == ""


def test_обращение_по_имени_не_исполнитель():
    # К кандидату обращаются («Андрей Иванович, какой план?»), а не он берёт работу.
    t = _задача(source_quote="Андрей Иванович, какой план по Кондор-Эко? Надо прокатать программу.",
                speaker="Андрей Дупак")
    _дополнить(t, users=[_user(uid=4, имя="Дупак Андрей Иванович", отдел="Коммерческая служба",
                               роль="Менеджер")],
               team=Team([_user(uid=4, имя="Дупак Андрей Иванович", отдел="Коммерческая служба", роль="Менеджер")]))
    assert t["assignee"] == ""


def test_заполненное_не_перезаписывается():
    t = _задача(assignee="Иванов Иван Иванович", due_date="01.01.2027", project_id=1,
                project_text="Титан", speaker="Иванов")
    _дополнить(t)
    assert (t["assignee"], t["due_date"], t["project_id"], t["speaker"]) == (
        "Иванов Иван Иванович", "01.01.2027", 1, "Иванов")


def test_проект_из_темы_можно_отключить():
    проект = {"id": 1, "name": "Титан", "aliases": ""}
    t = _задача(description="Провести совещание по контрагентам", source_quote="", topic_text="раздел ВО, Титан",
                project_id=None)
    _дополнить(t, проекты=[проект], тексты_речи="", project_from_topic=True)
    assert t["project_id"] == 1 and t["project_text"] == "Титан"
    t2 = _задача(description="Провести совещание по контрагентам", source_quote="", topic_text="раздел ВО, Титан",
                 project_id=None)
    _дополнить(t2, проекты=[проект], тексты_речи="", project_from_topic=False)
    assert t2["project_id"] is None


# --- зона ---------------------------------------------------------------------------------------------------------

def test_зона_склад_не_у_разработчика():
    инженер = Person(id=2, full_name="Позолотина Юлия Сергеевна", department="Отдел технического обеспечения",
                     role="Разработчик 1С", confirmed=True)
    кладовщик = Person(id=3, full_name="Габбасова Юлия Вячеславовна", department="Отдел хранения и комплектации",
                       role="Склад, отгрузки", confirmed=True)
    итог = zone_check.проверить(инженер, "Приёмка и отгрузка на складе", [инженер, кладовщик])
    assert итог["status"] == "mismatch"
    assert any(слово.startswith("отгруз") or слово.startswith("склад") for слово in итог["words"])


def test_зона_совпала_по_отделу():
    кладовщик = Person(id=3, full_name="Габбасова Юлия Вячеславовна", department="Отдел хранения и комплектации",
                       role="Склад, отгрузки", confirmed=True)
    итог = zone_check.проверить(кладовщик, "Приёмка и отгрузка на складе", [кладовщик])
    assert итог["status"] == "match"


def test_зона_не_названа_unknown():
    итог = zone_check.проверить(_user(), "Подготовить график", [_user()])
    assert итог["status"] == "unknown"


def test_чужая_зона_даёт_карточку_с_причиной():
    коммерсант = _user()
    кладовщик = Person(id=3, full_name="Габбасова Юлия Вячеславовна", department="Отдел хранения и комплектации",
                       role="Склад, отгрузки", confirmed=True)
    t = _задача(description="Организовать отгрузку со склада",
                source_quote="подготовлю отгрузку со склада к пятнице")
    итог = _дополнить(t, users=[коммерсант, кладовщик], team=Team([коммерсант, кладовщик]),
                      тексты_речи="[00:01:00] Попков Евгений: подготовлю отгрузку со склада к пятнице")
    assert итог["зона"]["status"] == "mismatch"
    assert "зона не совпала" in t["doubt_reason"]
    assert "mismatch" in итог["карточка"]["evidence_quote"]


# --- секретарь ----------------------------------------------------------------------------------------------------

def test_таблица_без_строки_раздела_читается():
    текст = ("Планерка 18.09.2026\n"
             "№ | Задача | Ответственный | Срок\n"
             " | Исправить задвоение в отчёте | Минеев | 17.09.2026\n"
             " | Передать размеры профилей на склад | Очкивский | 18.09.2026\n")
    строки = iz.строки_секретаря_из_текста(текст)
    assert len(строки) == 2
    assert строки[0]["responsible"] == "Минеев" and строки[0]["due_date"] == "17.09.2026"


def test_секретарь_заполняет_срок_и_исполнителя():
    сотрудник = _user(имя="Попков Евгений Сергеевич")
    t = _задача(description="Исправить задвоение в отчёте", source_quote="", speaker="", assignee="", due_date="")
    строки = [{"description": "Исправить задвоение в отчёте по Новым обязательствам",
               "responsible": "Попков", "due_date": "15.12.2026"}]
    итог = _дополнить(t, строки_секретаря=строки, тексты_речи="", meeting_date=date(2026, 12, 4),
                      users=[сотрудник], team=Team([сотрудник]))
    assert t["due_date"] == "15.12.2026"
    assert t["assignee"] == "Попков Евгений Сергеевич"
    assert "срок_секретарь" in итог["изменения"] and итог["секретарь"]


# --- прогон по базе -----------------------------------------------------------------------------------------------

def _база(tmp_path):
    store = Store(tmp_path / "mf.db")
    store.insert("projects", name="Общие встречи", theme="it_product", active=1, deleted=0)
    store.insert("meetings", project_id=1, date="2026-12-04", label="Планёрка 04.12.2026", leader="")
    store.insert("people", project_id=1, full_name="Попков Евгений Сергеевич", department="Коммерческая служба",
                 role="Руководитель проекта", confirmed=1)
    store.insert("sources", meeting_id=1, name="Запись", kind="transcript",
                 text="[00:01:00] Попков Евгений: подготовлю график к пятнице")
    task_id = store.insert("tasks", project_id=1, description="Подготовить график отгрузки", status="active",
                           source_meeting_id=1, date_set="2026-12-04",
                           source_quote="[00:01:00] Попков Евгений: подготовлю график к пятнице", speaker="")
    return store, task_id


def test_прогон_по_базе_пишет_и_не_плодит_карточки(tmp_path):
    store, task_id = _база(tmp_path)
    try:
        стат1 = iz.применить_к_реестру(store, meeting_id=1, dry_run=False)
        задача = store.get("tasks", task_id)
        assert задача["assignee"] == "предположительно Попков Евгений Сергеевич"
        assert задача["due_date"] == "11.12.2026"
        assert задача["doubt_reason"] and "предположительно" in задача["doubt_reason"]
        assert стат1["карточек"] == 1
        assert len(store.q("SELECT id FROM cards WHERE kind='assign_person'")) == 1

        стат2 = iz.применить_к_реестру(store, meeting_id=1, dry_run=False)
        assert стат2["карточек"] == 0
        assert len(store.q("SELECT id FROM cards WHERE kind='assign_person'")) == 1
    finally:
        store.close()


def test_dry_run_не_пишет(tmp_path):
    store, task_id = _база(tmp_path)
    try:
        стат = iz.применить_к_реестру(store, meeting_id=1, dry_run=True)
        задача = store.get("tasks", task_id)
        assert not (задача["assignee"] or "").strip()
        assert not (задача["due_date"] or "").strip()
        assert стат["заполнено_исполнитель"] >= 1  # посчитано, но не записано
        assert len(store.q("SELECT id FROM cards")) == 0
    finally:
        store.close()


def test_отчёт_по_базе_считает_пустые(tmp_path):
    store, task_id = _база(tmp_path)
    try:
        store.update("tasks", task_id, assignee="Попков Евгений Сергеевич")
        store.insert("tasks", project_id=None, description="Без полей", status="active", source_meeting_id=1)
        отчёт = iz.отчёт_по_базе(store, meeting_id=1)
        assert отчёт["всего"] == 2
        assert отчёт["исполнитель"] == 1
        assert отчёт["пусто_исполнитель"] == 1
        assert отчёт["пусто_срок"] == 2
        assert отчёт["слабых_все_три"] == 1
    finally:
        store.close()
