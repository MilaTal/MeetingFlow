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


# --- 01.12.2026: корень «долгого source22» — вотчдог убивал легитимную диаризацию -------------------------
def _чистые_активные():
    op._АКТИВНЫЕ.clear()


def test_активный_работник_выполнить_не_снимается(tmp_path, monkeypatch):
    """35+ мин и высокая CPU, но его ждёт `выполнить` — не сирота (source22 убивался каждые ~35 мин)."""
    _записи(tmp_path, monkeypatch, дни_назад=1.0)
    времена = iter([100.0, 200.0])   # 20 ядер — заведомо «зависший» по старому критерию
    monkeypatch.setattr(op, "_время_процесса", lambda pid: next(времена))
    _чистые_активные()
    op._пометить_активным(999)
    try:
        снятые = op.вотчдог_детей(активные=set(), пауза=lambda s: None)
    finally:
        _чистые_активные()
    assert снятые == [], "работник текущего `выполнить` — легитимный, даже 35+ мин"
    журнал = (tmp_path / "children_watchdog.log").read_text(encoding="utf-8")
    assert "активный, пропущен pid=999" in журнал, журнал


def test_ребёнок_активной_сборки_не_снимается(tmp_path, monkeypatch):
    """Тяжёлый ребёнок живого работника сборки: родитель в build_queue running — не сирота."""
    файл = tmp_path / "heavy_children.json"
    monkeypatch.setattr(op, "ФАЙЛ_ДЕТЕЙ", файл)
    файл.write_text(json.dumps([{"pid": 999, "created": time.time() - 2 * 3600, "parent": 555}]),
                    encoding="utf-8")
    monkeypatch.setattr(op, "_жив", lambda pid: True)
    monkeypatch.setattr(op, "_снять", lambda pid: None)
    monkeypatch.setattr(op, "_время_процесса", lambda pid: 100.0)
    снятые = op.вотчдог_детей(активные={555}, пауза=lambda s: None)
    assert снятые == [], "родитель ещё работает — ребёнок легитимен"
    журнал = (tmp_path / "children_watchdog.log").read_text(encoding="utf-8")
    assert "активный (родитель в сборке), пропущен pid=999" in журнал, журнал


def test_осиротевший_высокий_cpu_снимается(tmp_path, monkeypatch):
    """Нет active-записи и родителя в активных — настоящий зависший сирота снимается."""
    _записи(tmp_path, monkeypatch, дни_назад=1.0)
    времена = iter([100.0, 120.0])
    monkeypatch.setattr(op, "_время_процесса", lambda pid: next(времена))
    _чистые_активные()
    снятые = op.вотчдог_детей(активные=set(), пауза=lambda s: None)
    assert [з["pid"] for з in снятые] == [999]