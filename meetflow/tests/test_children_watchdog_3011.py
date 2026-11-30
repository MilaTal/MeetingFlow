# -*- coding: utf-8 -*-
"""A-2 (30.11): вотчдог зависших spawn-детей — CPU-дельта > 0.5 ядра И возраст > 30 мин → снятие; активная сборка
(pid из build_queue) не трогается; молодой/тихий ребёнок не трогается."""
import json
import time

from meetflow.core import otdelnyy_process as op


def _записи(tmp_path, monkeypatch, дни_назад=1.0):
    файл = tmp_path / "heavy_children.json"
    monkeypatch.setattr(op, "ФАЙЛ_ДЕТЕЙ", файл)
    файл.write_text(json.dumps([{"pid": 999, "created": time.time() - дни_назад * 3600, "parent": 1}]), encoding="utf-8")
    monkeypatch.setattr(op, "_жив", lambda pid: True)
    monkeypatch.setattr(op, "_снять", lambda pid: None)
    return файл


def test_зависший_ребёнок_снимается(tmp_path, monkeypatch):
    _записи(tmp_path, monkeypatch)
    времена = iter([100.0, 110.0])   # дельта 10 с за окно 5 с = 2.0 ядра > 0.5
    monkeypatch.setattr(op, "_время_процесса", lambda pid: next(времена))
    снятые = op.вотчдог_детей(активные=set(), пауза=lambda s: None)
    assert [з["pid"] for з in снятые] == [999] and снятые[0]["cpu_ядра"] == 2.0


def test_активная_сборка_не_трогается(tmp_path, monkeypatch):
    _записи(tmp_path, monkeypatch)
    monkeypatch.setattr(op, "_время_процесса", lambda pid: 100.0)   # даже если бы жёг — не наш случай
    снятые = op.вотчдог_детей(активные={999}, пауза=lambda s: None)
    assert снятые == [], "активная сборка (build_queue running) не убивается"


def test_молодой_ребёнок_не_трогается(tmp_path, monkeypatch):
    _записи(tmp_path, monkeypatch, дни_назад=0.1)   # 6 минут < 30
    monkeypatch.setattr(op, "_время_процесса", lambda pid: 100.0)
    снятые = op.вотчдог_детей(активные=set(), пауза=lambda s: None)
    assert снятые == [], "возраст < 30 мин — легитимный работник"


def test_тихий_ребёнок_не_трогается(tmp_path, monkeypatch):
    _записи(tmp_path, monkeypatch)
    времена = iter([100.0, 100.5])   # дельта 0.5 с за 5 с = 0.1 ядра < 0.5
    monkeypatch.setattr(op, "_время_процесса", lambda pid: next(времена))
    снятые = op.вотчдог_детей(активные=set(), пауза=lambda s: None)
    assert снятые == [], "низкий CPU — не зависший"