# -*- coding: utf-8 -*-
"""Поиск в «Команде» MF (03.12.2026, зеркало ПЛ): строка, все контактные поля, «Найдено N из M»,
сброс, пустой результат; обе вкладки (внутренняя/внешняя) через один список."""
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "meetflow" / "web" / "static"


def _app() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC / "styles.css").read_text(encoding="utf-8")


def test_строка_поиска_и_счётчик_есть():
    js = _app()
    assert 'id="team-q"' in js and "Сбросить" in js
    assert "Найдено ${найденные.length} из ${users.length}" in js
    assert 'id="team-nothing"' in js and "Ничего не найдено" in js
    # Поиск идёт по данным ДО отрисовки: список свёрнут «Показать все», совпадение за первыми
    # строками иначе не найти (03.12.2026).
    assert "const найденные = слова.length ? users.filter" in js
    assert "${найденные.map(u =>" in js


def test_поиск_по_всем_контактным_полям_и_обе_вкладки():
    js = _app()
    for поле in ("full_name", "role", "project_role", "department", "organization", "login", "email"):
        assert поле in js
    assert "wireTeamSearch(users, external)" in js
    assert 'data-search="${esc(teamSearchText(u))}"' in js


def test_стили_поиска_не_ломают_скрытие_строк():
    css = _css()
    assert ".qbar" in css and ".reg-foot" in css
    assert "#users-list tbody tr[hidden] { display: none; }" in css
