# -*- coding: utf-8 -*-
"""P0 аудита 01.12.2026 (MF): призраки встреч, дубли карточек, сырой транскрипт в «дополнении».

1) `_meeting_for` при повторе того же файла возвращает ту же встречу, даже если в имени нет времени
   (иначе каждый проход приёмника создавал новую — 14 призраков id 36, 38–50).
2) `CardQueue.open` для waiting_tools/held_recording держит ОДНУ карточку на файл, текст ошибки обновляет.
3) `dopolnenie_protokola.подготовить` отсекает сырой транскрипт (таймкоды/тысячи знаков) и абзацы не того формата.
"""
from meetflow.core.dopolnenie_protokola import подготовить
from meetflow.core.intake import IntakeService
from meetflow.core.registry import CardQueue


def _intake(store):
    obj = IntakeService.__new__(IntakeService)
    obj.s = store
    return obj


def test_повтор_файла_без_времени_та_же_встреча(store, project):
    intake = _intake(store)
    имя = "26.11.2026 Серебряный С СМР, ВК, ВИК.m4a"
    первый = intake._meeting_for(project, "2026-11-26", имя, строгое=True)
    второй = intake._meeting_for(project, "2026-11-26", имя, строгое=True)
    третий = intake._meeting_for(project, "2026-11-26", имя, строгое=True)
    assert первый == второй == третий, "повторный проход не должен плодить встречи"
    assert len(store.q("SELECT id FROM meetings WHERE project_id=? AND date=?", (project, "2026-11-26"))) == 1


def test_карточка_waiting_tools_одна_на_файл(store, project):
    q = CardQueue(store)
    mid = store.insert("meetings", project_id=project, date="2026-11-26", label="Тест")
    a = q.open(project, "waiting_tools", "Запись «a.m4a»: Транс недоступен", {"file": "a.m4a"}, mid)
    b = q.open(project, "waiting_tools", "Запись «a.m4a»: whisper 400", {"file": "a.m4a"}, mid)
    assert a == b
    rows = store.q("SELECT id, title FROM cards WHERE meeting_id=? AND kind='waiting_tools'", (mid,))
    assert len(rows) == 1 and "whisper 400" in rows[0]["title"], "причина в той же карточке — без дубля"


def test_дополнение_отсекает_сырой_транскрипт():
    сырой = ("**Проект** – Сделаем логин и пароль. " + "Она не может понять, зачем. " * 300 +
             "[00:08:31] Нету файла. Обрыв")
    assert len(сырой) > 700
    assert подготовить(сырой, "Захаров: сделаем логин и пароль. Она не может понять, зачем. Нету файла.") == ""


def test_дополнение_отсекает_абзац_не_того_формата():
    assert подготовить("Сделаем логин и пароль, потом проверим загрузку файла в систему.", "сделаем логин и пароль") == ""


def test_дополнение_оставляет_короткий_абзац_с_опорой():
    источник = ("[00:01:00] Захаров Виктор: Сделаем логин и пароль для контрагента. "
                "Загрузка файлов в систему — через форму контракта, проверим обработку документации.")
    добавка = ("**Контрагенты** – Сделаем логин и пароль для контрагента. Загрузка файлов в систему идёт "
               "через форму контракта, проверим обработку документации.")
    итог = подготовить(добавка, источник)
    assert итог.startswith("**Контрагенты** – ") and "загрузка файлов" in итог.lower()
