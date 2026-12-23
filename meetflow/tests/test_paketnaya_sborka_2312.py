# -*- coding: utf-8 -*-
"""Пакетная генерация протокола по темам (23.12.2026, встреча 94).

Один вызов на 23 темы оборвался потолком 48 000 токенов, а пакеты не включились: 13 868 знаков чуть меньше
старого порога 15 000. Теперь высокое число тем (>=20) тоже включает пакеты, а обрыв одиночного вызова
повторяется пакетами тем вместо пустых разделов.
"""
from __future__ import annotations

import json
import re

from conftest import TRANSCRIPT
from meetflow.connectors.base import AnswerTruncated
from meetflow.connectors.llm_mock import MockLLM
from meetflow.core import reestr_tem, temy_smysl
from meetflow.core.pipeline import нужна_пакетная_сборка_протокола
from meetflow.core.types import LLMResult


def test_порог_пакетов_по_темам():
    # встреча 94: 23 темы, 13 868 знаков — раньше не попадала в пакеты
    assert нужна_пакетная_сборка_протокола([{}] * 23, "x" * 13868) is True
    # встреча 105: 22 темы, 14 467 знаков
    assert нужна_пакетная_сборка_протокола([{}] * 22, "x" * 14467) is True
    # встреча 104: 16 тем, 12 158 знаков — остаётся одиночным вызовом
    assert нужна_пакетная_сборка_протокола([{}] * 16, "x" * 12158) is False
    # длинный текст при >=8 темах — как было
    assert нужна_пакетная_сборка_протокола([{}] * 8, "x" * 15000) is True
    assert нужна_пакетная_сборка_протокола([{}] * 7, "x" * 50000) is False


class ОбрывПакует(MockLLM):
    """Одиночный protocol обрывается потолком, пакетные вызовы protocol:N отдают разделы."""

    def __init__(self):
        super().__init__()
        self.пакетных = 0

    def complete(self, system, user, **k):
        p = k.get("purpose", "")
        if p == "protocol":
            raise AnswerTruncated("Ответ модели оборван потолком 48000 токенов")
        if p.startswith("protocol:"):
            self.пакетных += 1
            head = system.split("РАЗДЕЛЫ:", 1)[-1].split("\n\n", 1)[0]
            sections = re.findall(r"^- (.+)$", head, re.M)
            out = {"sections": {s: f"Пакет {self.пакетных}: {s}" for s in sections}}
            return LLMResult(json.dumps(out, ensure_ascii=False), self.model, 10, 10, 0.0, 0.0)
        return super().complete(system, user, **k)


def test_обрыв_одиночного_вызова_собирается_пакетами_тем(store, project, make_pipe, monkeypatch):
    mid = store.insert("meetings", project_id=project, date="2026-12-23", label="Встреча")
    модель = ОбрывПакует()
    темы = [{"title": f"Тема {i}", "windows": [(1, 2)]} for i in range(1, 4)]
    monkeypatch.setattr(temy_smysl, "темы", lambda текст, алиасы=None: темы)
    monkeypatch.setattr(temy_smysl, "пакеты", lambda реестр, размер=4: [[темы[0], темы[1]], [темы[2]]])
    monkeypatch.setattr(temy_smysl, "строки_для_тем", lambda текст: текст.splitlines())
    monkeypatch.setattr(reestr_tem, "краткий_список", lambda пакет: "Тема 1, Тема 2")
    p = make_pipe(gen=модель)
    p.ingest(project, mid, "t 23.12.2026.txt", TRANSCRIPT.encode())
    rep = p.run(project, mid)
    assert модель.пакетных == 2, "одиночный обрыв должен уйти в 2 пакета тем"
    assert rep.protocol_saved
    md = store.get("meetings", mid)["protocol_md"] or ""
    assert "Пакет" in md
    карточки = store.q("SELECT kind, title FROM cards WHERE meeting_id=?", (mid,))
    assert any(c["title"].startswith("Протокол собран пакетами тем после обрыва") for c in карточки), карточки
    assert not [c for c in карточки if c["title"] == "Разделы протокола не собраны"]
