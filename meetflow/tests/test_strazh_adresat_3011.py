# -*- coding: utf-8 -*-
"""Страж «упомянутый/адресат ≠ исполнитель» (01.12.2026, слово владелицы: «Фадеева только упомянута, а она
ответственная»; встреча 52, 22 задачи-дубля).

Проверяем: «Переговорить с Фадеевой…» и «Уточнить у X…» НЕ ставят названного исполнителем (раньше отказ
стража по объекту/адресату отбрасывался, применялся только «компани»); задача остаётся без исполнителя и
человеку идёт карточка «кто исполнитель?»; пересборка СНИМАЕТ уже записанного ошибочного исполнителя.
"""
from __future__ import annotations

import json
from datetime import date

from meetflow.connectors.llm_mock import MockLLM

П = chr(10)
ТЕКСТ = ("[00:01:00] Попков Сергей: Переговорить с Фадеевой насчёт поставки до конца недели.\n"
         "[00:02:00] Попков Сергей: Уточнить у Петровой сроки поставки профиля до 10.12.\n"
         "[00:03:00] Попков Сергей: Игнатов Иван, подготовьте сводку по складу до 11.12.\n")
ФАДЕЕВА = "Фадеева Мария"


class Задачи(MockLLM):
    """Модель отдаёт заданные поручения (исполнителей называет так, как это делала ошибочная сборка)."""

    def __init__(self, tasks):
        super().__init__()
        self._tasks = tasks

    def _extract(self, data):
        return {"tasks": self._tasks}


def _встреча(store, project):
    return store.insert("meetings", project_id=project, date="2026-12-01", label="СМК")


def _карточки(store, mid):
    return [json.loads(r["payload"] or "{}") for r in
            store.q("SELECT payload FROM cards WHERE kind='assign_person' AND meeting_id=?", (mid,))]


def test_с_фадеевой_не_исполнитель(store, project, make_pipe):
    store.insert("people", project_id=project, full_name=ФАДЕЕВА)
    p = make_pipe(gen=Задачи([
        {"description": "Переговорить с Фадеевой насчёт поставки до конца недели", "assignee": ФАДЕЕВА,
         "quote": "Переговорить с Фадеевой насчёт поставки до конца недели."},
        {"description": "Подготовить сводку по складу до 11.12", "assignee": "Игнатов Иван",
         "quote": "Игнатов Иван, подготовьте сводку по складу до 11.12."},
    ]))
    mid = _встреча(store, project)
    p.ingest(project, mid, "t 01.12.2026.txt", ТЕКСТ.encode())
    p.run(project, mid)
    задачи = store.q("SELECT * FROM tasks WHERE source_meeting_id=?", (mid,))
    фадеева = [t for t in задачи if "фадеева" in (t["assignee"] or "").lower()]
    assert not фадеева, "«с Фадеевой» — адресат, а не исполнитель: задача не должна быть на ней"
    сводка = next(t for t in задачи if "сводку по складу" in (t["description"] or ""))
    assert сводка["assignee"] == "Игнатов Иван", "верный исполнитель не задет"
    карточки = _карточки(store, mid)
    assert any(к.get("reason") == "addressee" for к in карточки), карточки


def test_уточнить_у_петровой_не_исполнитель(store, project, make_pipe):
    p = make_pipe(gen=Задачи([
        {"description": "Уточнить у Петровой сроки поставки профиля до 10.12", "assignee": "Петрова Анастасия",
         "quote": "Уточнить у Петровой сроки поставки профиля до 10.12."},
    ]))
    mid = _встреча(store, project)
    p.ingest(project, mid, "t 01.12.2026.txt", ТЕКСТ.encode())
    p.run(project, mid)
    задачи = store.q("SELECT * FROM tasks WHERE source_meeting_id=?", (mid,))
    assert задачи and all("петрова" not in (t["assignee"] or "").lower() for t in задачи), \
        "«у Петровой» — объект, а не исполнитель"
    assert any(к.get("reason") == "addressee" for к in _карточки(store, mid))


def test_пересборка_снимает_отклонённого_стражем(store, project, make_pipe):
    """Пересборка не только не ставит нового, но и СНИМАЕТ уже записанного ошибочного исполнителя."""
    store.insert("people", project_id=project, full_name=ФАДЕЕВА)
    p = make_pipe(gen=Задачи([
        {"description": "Переговорить с Фадеевой насчёт поставки до конца недели", "assignee": ФАДЕЕВА,
         "quote": "Переговорить с Фадеевой насчёт поставки до конца недели."},
    ]))
    mid = _встреча(store, project)
    p.ingest(project, mid, "t 01.12.2026.txt", ТЕКСТ.encode())
    # прежняя сборка (до фикса) записала Фадееву: строка в работе с ошибочным исполнителем
    старый = store.insert("tasks", project_id=project, description="Переговорить с Фадеевой насчёт поставки до конца недели",
                          assignee=ФАДЕЕВА, status="active", source_meeting_id=mid,
                          source_quote="[00:01:00] Попков Сергей: Переговорить с Фадеевой насчёт поставки до конца недели.",
                          date_set="2026-12-01")
    p.run(project, mid)
    строки = store.q("SELECT * FROM tasks WHERE source_meeting_id=? AND status='active'", (mid,))
    та = [t for t in строки if "Переговорить с Фадеевой" in (t["source_quote"] or "")]
    assert len(та) == 1, f"второй строки-источника не появилось (найдено {len(та)})"
    assert not (та[0]["assignee"] or "").strip(), "пересборка обязана снять ошибочного исполнителя"
    assert та[0]["id"] == старый, "та же строка задачи, номер прежний"
    assert any(к.get("reason") == "addressee" for к in _карточки(store, mid))


def test_иванов_сказал_не_исполнитель(store, project, make_pipe):
    """«Иванов сказал» — упомянутый/говорящий, а не тот, кому поручено (реверс-тест координатора)."""
    текст = ("[00:02:00] Петрова Анастасия: Иванов сказал, что подготовит отчёт по складу до 10.12.\n"
             "[00:03:00] Петрова Анастасия: Игнатов Иван, проверьте отчёт по браку.\n")
    p = make_pipe(gen=Задачи([
        {"description": "Подготовить отчёт по складу до 10.12", "assignee": "Иванов Иван Иванович",
         "quote": "Иванов сказал, что подготовит отчёт по складу до 10.12."},
    ]))
    mid = _встреча(store, project)
    p.ingest(project, mid, "t 01.12.2026.txt", текст.encode())
    p.run(project, mid)
    задачи = store.q("SELECT * FROM tasks WHERE source_meeting_id=?", (mid,))
    assert задачи, "поручение должно остаться задачей"
    assert all("иванов" not in (t["assignee"] or "").lower() for t in задачи), "«Иванов сказал» — не исполнитель"


def test_самоназначение_я_спрошу_остаётся_говорящим(store, project, make_pipe):
    """«я спрошу» в подписанной реплике — исполнитель говорящий, а не Фадеева (реверс-тест координатора)."""
    текст = "[00:04:00] Игнатов Иван: Хорошо, я спрошу у Фадеевой про сроки поставки.\n"
    p = make_pipe(gen=Задачи([
        {"description": "Спросить у Фадеевой про сроки поставки", "assignee": "",
         "quote": "Хорошо, я спрошу у Фадеевой про сроки поставки."},
    ]))
    mid = _встреча(store, project)
    p.ingest(project, mid, "t 01.12.2026.txt", текст.encode())
    p.run(project, mid)
    строки = store.q("SELECT assignee FROM tasks WHERE source_meeting_id=? AND status='active'", (mid,))
    assert any((r["assignee"] or "") == "Игнатов Иван" for r in строки), \
        f"самоназначение потеряно: {[r['assignee'] for r in строки]}"


def test_объект_в_формулировке_сильнее_окна(store, project, make_pipe):
    """Цитаты нет, но в формулировке «Обсудить с Попковым» — Попков не исполнитель (задача 806 встречи 52)."""
    store.insert("people", project_id=project, full_name="Попков Евгений Сергеевич")
    текст = "[00:01:00] Минеев Анатолий Юрьевич: Надо обсудить вопросы по стройке.\n"
    p = make_pipe(gen=Задачи([
        {"description": "Обсудить с Попковым вопросы по стройке", "assignee": "Попков Евгений Сергеевич",
         "quote": ""},
    ]))
    mid = _встреча(store, project)
    p.ingest(project, mid, "t 01.12.2026.txt", текст.encode())
    p.run(project, mid)
    задачи = store.q("SELECT assignee FROM tasks WHERE source_meeting_id=? AND status='active'", (mid,))
    assert all("попков" not in (r["assignee"] or "").lower() for r in задачи), \
        f"«с Попковым» снова исполнитель: {[r['assignee'] for r in задачи]}"


def test_t2_ворота_снимают_объект():
    """Т2 реверс-аудита: ворота снимают исполнителя-объект («у Фадеева есть особенно»)."""
    from meetflow.core.gates import GateConfig, TaskGate
    from meetflow.core.people import Team
    from meetflow.core.types import Person, SourceDoc, SourceKind, TaskDraft

    запись = (f"[00:09:55] Говорящий 1: Причем у Фадеева есть особенно.{П}"
              f"[00:02:12] Говорящий 2: Поэтому первый вопрос к Фадеевой и Копчеляной.")
    команда = [Person(ФАДЕЕВА), Person("Попков Евгений Сергеевич")]
    src = SourceDoc("t", SourceKind.TRANSCRIPT, запись)
    g = TaskGate(Team(команда), cfg=GateConfig(require_assignee=False)).check(
        TaskDraft("Переговорить с Фадеевой и выяснить три вещи", ФАДЕЕВА,
                  quote="[00:09:55] Причем у Фадеева есть особенно.", line_no=0), src)
    assert g.accepted is True
    assert g.assignee is None, (g.assignee, g.pending)
    assert g.pending and g.pending.get("reason") in ("addressee", "assignee_rejected")


def test_t3_пересборка_исправляет_исполнителя_по_новой_сборке(store, project, make_pipe):
    """Т3: прежняя задача с Фадеевой пересборкой получает Попкова (не «заданного не меняем»)."""
    store.insert("people", project_id=project, full_name=ФАДЕЕВА)
    store.insert("people", project_id=project, full_name="Попков Евгений Сергеевич")
    mid = _встреча(store, project)
    цитата = "Попков Евгений Сергеевич, переговорите с Фадеевой насчёт поставки до конца недели."
    текст = f"[00:01:00] Говорящий 1: {цитата}{П}"
    p = make_pipe(gen=Задачи([
        {"description": "Переговорить с Фадеевой насчёт поставки до конца недели",
         "assignee": "Попков Евгений Сергеевич", "quote": цитата},
    ]))
    p.ingest(project, mid, "t 01.12.2026.txt", текст.encode())
    старый = store.insert("tasks", project_id=project,
                          description="Переговорить с Фадеевой насчёт поставки до конца недели",
                          assignee=ФАДЕЕВА, status="active", source_meeting_id=mid,
                          source_quote=f"[00:01:00] Говорящий 1: {цитата}", date_set="2026-12-01")
    p.run(project, mid)
    t = store.get("tasks", старый)
    assert (t["assignee"] or "") == "Попков Евгений Сергеевич", t["assignee"]
    assert t["status"] == "active"


def test_t4_дубли_с_разными_исполнителями_карточкой(store, project, make_pipe):
    """Т4: политика не меняется — обе задачи живы, но пара уходит карточкой duplicate_assignees."""
    store.insert("people", project_id=project, full_name=ФАДЕЕВА)
    store.insert("people", project_id=project, full_name="Попков Евгений Сергеевич")
    mid = _встреча(store, project)
    for кто in (ФАДЕЕВА, "Попков Евгений Сергеевич"):
        store.insert("tasks", project_id=project,
                     description="Обсудить с Попковым вопросы по стройке", assignee=кто,
                     status="active", source_meeting_id=mid, date_set="2026-12-01")
    p = make_pipe()
    снято = p._свести_дубли(mid)
    assert снято == [], "разные исполнители — не сливаем"
    живые = store.q("SELECT id FROM tasks WHERE source_meeting_id=? AND status='active'", (mid,))
    assert len(живые) == 2
    карточки = store.q("SELECT kind FROM cards WHERE meeting_id=? AND kind='duplicate_assignees'", (mid,))
    assert len(карточки) == 1, "пара с разными исполнителями — карточкой, не молча"

