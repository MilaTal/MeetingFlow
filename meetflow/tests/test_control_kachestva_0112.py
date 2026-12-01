# -*- coding: utf-8 -*-
"""Контроль качества MF (паритет с ПЛ, 01.12.2026): три точки, fallback_from, честный блок.

Дневная подготовка: живых вызовов нет — точки подменяются.
"""
from meetflow.core import control_kachestva as кк
from meetflow.core.types import LLMResult


class Точка:
    def __init__(self, point, model, поведение):
        self.point, self.model, self.поведение = point, model, поведение

    def complete(self, system, user, **kw):
        if isinstance(self.поведение, Exception):
            raise self.поведение
        return LLMResult(self.поведение, self.model)


def _журнал(tmp_path, monkeypatch):
    путь = tmp_path / "control_claude.jsonl"
    monkeypatch.setattr(кк, "_журнал_путь", lambda: путь)
    return путь


def test_credit_400_переводит_на_qwen_api(tmp_path, monkeypatch):
    журнал = _журнал(tmp_path, monkeypatch)
    точки = [Точка("claude", "claude-sonnet-5-5", RuntimeError("400 credit balance is too low")),
             Точка("qwen-api", "qwen4-max", '{"step_ok": true, "score": 4, "issues": [], "summary": "ок"}')]
    monkeypatch.setattr(кк, "точки_контроля", lambda: точки)
    строка = кк.контролировать(встреча=53, источник="и", протокол="п")
    assert строка and строка["step_ok"] is True
    assert строка["fallback_from"] == "claude"
    блок = кк.блок_текст(строка)
    assert "qwen4-max (переход с claude)" in блок and "замечаний 0" in блок
    заметка = кк.строка_build_note(строка)
    assert "контроль: qwen4-max (переход с claude)" in заметка
    import json
    row = json.loads(журнал.read_text(encoding="utf-8").splitlines()[-1])
    assert row["tried"] == ["claude", "qwen-api"] and row["fallback_from"] == "claude"


def test_все_точки_мертвы_блок_не_врёт(tmp_path, monkeypatch):
    _журнал(tmp_path, monkeypatch)
    точки = [Точка("claude", "claude-sonnet-5-5", RuntimeError("400 credit balance is too low")),
             Точка("qwen-api", "qwen4-max", RuntimeError("503 unavailable")),
             Точка("deepseek", "deepseek-flash", RuntimeError("timeout"))]
    monkeypatch.setattr(кк, "точки_контроля", lambda: точки)
    строка = кк.контролировать(встреча=53, источник="и", протокол="п")
    блок = кк.блок_текст(строка)
    assert "контроль НЕ выполнен" in блок and "замечаний 0" not in блок
    assert "проверка не состоялась" in блок
    assert "не выполнен" in кк.строка_build_note(строка)


def test_точки_идут_в_порядке_файла(monkeypatch):
    from meetflow.connectors import llm_routes
    monkeypatch.setattr(llm_routes, "role_chain", lambda role: ["claude", "qwen-api", "deepseek"])
    monkeypatch.setattr(llm_routes, "read", lambda: {"endpoints": {
        "claude": {"kind": "openai", "model": "claude-sonnet-5-5"},
        "qwen-api": {"kind": "openai", "model": "qwen4-max"},
        "deepseek": {"kind": "openai", "model": "deepseek-flash"}}})
    точки = кк.точки_контроля()
    assert [т.point for т in точки] == ["claude", "qwen-api", "deepseek"]
