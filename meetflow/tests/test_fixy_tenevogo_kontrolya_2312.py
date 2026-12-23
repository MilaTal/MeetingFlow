# -*- coding: utf-8 -*-
"""Регрессии исправлений теневого контроля MeetFlow 23.12.2026.

Каждый блокер, снятый в тот день, закреплён проверкой: окно длительности темы (06c8e65), auth_required без
ожидания занятого store (adff01a), длина первой части после деления по смыслу (ac4b5d7), сборка без голосов и
замечаний по именам не падает на пустом примечании (a7b4373).
"""
from __future__ import annotations

import json
import threading
import time

from meetflow.connectors.llm_mock import MockLLM
from meetflow.connectors.registry import default_registry
from meetflow.core import peregovorka
from meetflow.core.accounts import Accounts
from meetflow.core.config import load_theme
from meetflow.core.intake import IntakeService
from meetflow.core.pipeline import MeetingPipeline
from meetflow.core.store import Store


def test_окно_длительности_mf_protocol_покрывает_119_мин():
    тема = load_theme("mf_protocol")
    assert float(тема.get("intake.duration_max")) >= 240, "запись переговорки 119,5 мин не должна уходить в held"


def test_auth_required_возвращает_кэш_не_дожидаясь_замка_store(tmp_path):
    s = Store(str(tmp_path / "auth.db"))
    acc = Accounts(s)
    acc._auth_required = True
    started, release = threading.Event(), threading.Event()

    def hold():
        with s._lock:
            started.set()
            release.wait(0.6)

    t = threading.Thread(target=hold)
    t.start()
    assert started.wait(1.0)
    t0 = time.monotonic()
    got = acc.auth_required()
    dt = time.monotonic() - t0
    release.set()
    t.join()
    s.close()
    assert got is True
    assert dt < 0.2, f"auth_required ждал замок store {dt:.2f} с — /health снова повиснет на сборке"


class _Карточки:
    def __init__(self):
        self.calls = []

    def open(self, *args, **kwargs):
        self.calls.append((args, kwargs))


class _Pipe:
    def __init__(self):
        self.cards = _Карточки()
        self.ingested = []

    def ingest(self, project_id, mid, name, data=None, *args, **kwargs):
        self.ingested.append((project_id, mid, name, data))
        return {"status": "ok"}


def test_после_деления_по_смыслу_длина_первой_части_в_meta(tmp_path, monkeypatch):
    s = Store(str(tmp_path / "split.db"))
    pid = s.insert("projects", name="Переговорка", theme="it_product", archived=0)
    mid = s.insert("meetings", project_id=pid, date="2026-12-23", label="Тема", file_name="a.mp3")
    sid = s.insert("sources", meeting_id=mid, name="a.txt", kind="transcript", text="часть1 часть2",
                   meta=json.dumps({"media_seconds": 1000.0}, ensure_ascii=False))
    obj = IntakeService.__new__(IntakeService)
    obj.s, obj.pipe = s, _Pipe()
    monkeypatch.setattr(peregovorka, "границы_по_смыслу",
                        lambda текст, паузы: {"авто": [{"секунда": 400}], "подсказки": []})
    monkeypatch.setattr(peregovorka, "разрезать_текст",
                        lambda текст, границы: [{"начало_с": 0, "конец_с": 400, "текст": "часть1"},
                                                 {"начало_с": 400, "конец_с": 1000, "текст": "часть2"}])
    новые = obj._разделить_по_смыслу(pid, mid, "Тема", "a.mp3", {"паузы": []}, {})
    assert новые and len(новые) == 1
    строка = s.get("sources", sid)
    assert строка["text"] == "часть1"
    assert json.loads(строка["meta"])["media_seconds"] == 400.0, "длина первой части, а не всей записи"
    s.close()


def test_сборка_без_голосов_и_имён_не_падает_на_примечании(tmp_path):
    s = Store(":memory:")
    тема = load_theme("mf_protocol")
    pid = s.insert("projects", name="Пилот", theme=тема.id)
    mid = s.insert("meetings", project_id=pid, date="2026-12-23", label="Встреча", file_name="a.mp3")
    s.insert("sources", meeting_id=mid, name="текст", kind="transcript",
             text="Обсудили поставку профиля и сроки. Решили подготовить отчёт к пятнице.",
             digest="a7b4373", local_asr=0, meta=json.dumps({}, ensure_ascii=False),
             created_at="2026-12-23T10:00:00")
    p = MeetingPipeline(тема, s, default_registry(), MockLLM(), MockLLM(),
                        journal_path=tmp_path / "j.jsonl")
    rep = p.run(pid, mid)
    карточки = [c["title"] for c in s.q("SELECT title FROM cards WHERE meeting_id=?", (mid,))]
    s.close()
    assert rep.status != "error", rep.detail
    assert not [t for t in карточки if "Сбой сохранения" in t], карточки
