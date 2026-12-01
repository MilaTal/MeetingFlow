# -*- coding: utf-8 -*-
"""Название встречи — фраза по содержанию (слово владелицы 09.11.2026).

Владелица: имя встречи — «созданная по контексту тематики фраза (например, „Оформление транспортных документов для
ИП-ков“) + дата дд.мм.гг». Дата стоит отдельной колонкой и в заголовке; в метке — только фраза. Если модель не смогла,
прежний путь (строка «Предмет»/заголовок протокола) остаётся. Ручное название не перезаписывается. Тексты вымышленные.
"""
from __future__ import annotations

import json

from meetflow.connectors.llm_mock import MockLLM
from meetflow.connectors.registry import default_registry
from meetflow.core.config import load_theme
from meetflow.core.pipeline import MeetingPipeline

ЗАПИСЬ = "[00:00:10] Орлова Анна: Петрова Анастасия, подготовьте регламент склада до пятницы."


def _сборка(store, project, meeting, tmp_path, метка=None, файл="запись.m4a"):
    store.update("meetings", meeting, file_name=файл, label=метка)
    p = MeetingPipeline(load_theme("it_product"), store, default_registry(), MockLLM(), MockLLM(),
                        journal_path=tmp_path / "j.jsonl")
    store.insert("sources", meeting_id=meeting, name="запись", kind="transcript", text=ЗАПИСЬ,
                 digest="название" + str(meeting), local_asr=1,
                 meta=json.dumps({"voice_names": {}}, ensure_ascii=False), created_at="2026-11-09T10:00:00")
    p.run(project, meeting)
    return store.get("meetings", meeting)


def test_пустое_название_становится_фразой_по_содержанию(store, project, meeting, tmp_path):
    м = _сборка(store, project, meeting, tmp_path)
    # 01.12.2026: в метке — только фраза; дата стоит отдельной колонкой (канон 09.11.2026)
    assert м["label"] == "Рабочая встреча по содержанию", м["label"]


def test_ручное_название_не_перезаписывается(store, project, meeting, tmp_path):
    м = _сборка(store, project, meeting, tmp_path, метка="Проверка приёма")
    assert м["label"] == "Проверка приёма"


def test_бессмысленное_тест_становится_содержанием_и_датой(store, project, meeting, tmp_path):
    """Слово владелицы 01.12.2026: встреча 30.11 называлась «Тест» — бессмысленное имя считается системным,
    после сборки название по содержанию протокола; дата видна отдельной колонкой. Имя файла «тест …m4a» тему не задаёт."""
    from meetflow.core.nazvanie_vstrechi import для_показа, тема_из_приёмника
    assert для_показа("Тест") is None and для_показа("тест") is None
    assert тема_из_приёмника("тест 2026-11-30 16-06-23.m4a") == ""
    assert тема_из_приёмника("проверка.m4a") == ""
    assert тема_из_приёмника("record 2026-11-30.wav") == ""
    м = _сборка(store, project, meeting, tmp_path, метка="Тест")
    assert м["label"] == "Рабочая встреча по содержанию", м["label"]


def test_ручное_роснефть_смр_не_меняется(store, project, meeting, tmp_path):
    м = _сборка(store, project, meeting, tmp_path, метка="Роснефть СМР")
    assert м["label"] == "Роснефть СМР", "осмысленное ручное название не трогаем"


def test_ручное_тест_без_файла_записи_не_меняется(store, project, meeting, tmp_path):
    """01.12.2026: переименование — только у встречи приёма (есть file_name). Ручную «Тест» без файла не трогаем."""
    м = _сборка(store, project, meeting, tmp_path, метка="Тест", файл=None)
    assert м["label"] == "Тест", "ручное имя без файла записи не переписывается"


def test_длинная_тема_обрезается_по_границе_слова():
    """01.12.2026: обрезка ровно по 80 знакам ломала слово («…загрузка файло») — режем по пробелу с многоточием."""
    from meetflow.core.nazvanie_vstrechi import тема_из_протокола
    тема = тема_из_протокола("**Предмет:** Тестирование загрузки документации в систему: создание контракта, "
                              "загрузка файлов и проверка обработки.")
    assert тема.endswith("…"), тема
    assert "файло…" not in тема, тема
    assert len(тема) <= 81, тема


def test_промпт_просит_короткую_фразу_без_даты():
    from meetflow.core.prompts import PromptBuilder, profile
    pb = PromptBuilder("Ты называешь рабочую встречу по её содержанию.", profile("generic"))
    system, user = pb.название_встречи("Обсуждали оформление транспортных документов для ИП.")
    весь = system + "\n" + user
    assert "3–7 слов" in весь and "Без даты" in весь
    assert "«встреча», «синк», «протокол»" in весь
    assert "{\"name\"" in user
