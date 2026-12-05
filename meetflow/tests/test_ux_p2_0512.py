# -*- coding: utf-8 -*-
"""P2 UX-аудит 29.11 (задача владелицы 05.12.2026, зеркало Планёрки): grid вместо наложений,
точечное автообновление «Мониторинга», подсказка «i» — в боковой панели.

Проверки статические, как принято в репозитории: фронт — vanilla JS/CSS без сборки, поэтому сторож
держит не поведение браузера, а правила, которые легко потерять при следующей правке.
"""
from pathlib import Path

FRONT = Path(__file__).resolve().parents[1] / "meetflow" / "web" / "static"
APP = (FRONT / "app.js").read_text(encoding="utf-8")
STYLES = (FRONT / "styles.css").read_text(encoding="utf-8")
LINE = (FRONT / "theme-line.css").read_text(encoding="utf-8")


def test_мониторинг_grid_и_блоки():
    # Сетка карточек: широкие блоки на всю строку, короткие — по половине; на узком одна колонка.
    assert "#monitoring-panel.mon-grid { display: grid;" in STYLES
    assert "#monitoring-panel.mon-grid > .mon-wide { grid-column: 1 / -1; }" in STYLES
    assert "#monitoring-panel.mon-grid > .mon-half { grid-column: span 6; }" in STYLES
    assert "@media (max-width: 900px) { #monitoring-panel.mon-grid > .mon-half { grid-column: 1 / -1; } }" in STYLES
    # Блоки с устойчивым id — адрес точечной замены.
    assert "function сБлоком(" in APP and "function блокиМониторинга(" in APP
    assert 'э.setAttribute("data-mon-block", id);' in APP
    assert 'data-mon-block="${б.id}"' in APP


def test_точечное_автообновление():
    assert "function обновитьМониторинг(" in APP
    assert "function нормализованнаяКопия(" in APP
    assert "function startMonitoringLive(" in APP
    assert "}, 30000);" in APP
    # Сравнение с живым DOM идёт по нормализованной копии; заменяется только изменившийся блок.
    assert "подписьБлока(старый.outerHTML) === подписьБлока(б.html)" in APP
    assert "старый.replaceWith(новый);" in APP
    # Ввод в поле и выделенный текст обновление пропускает; фокус и прокрутка возвращаются.
    assert 'if (фокусВнутри && /^(INPUT|TEXTAREA|SELECT)$/.test(активный.tagName)) return null;' in APP
    assert "window.getSelection()" in APP and "выделение.isCollapsed" in APP
    assert "фокус.selection" in APP and "window.scrollTo(0, y);" in APP
    # Возраст проверки обновляется на месте, а не перерисовкой всего блока.
    assert 'data-mon-age="${пробаСек}"' in APP
    assert "э.dataset.monAge = String(n);" in APP


def test_разбор_одна_сетка_колонок():
    # Одна переменная колонок на оба списка — без независимых grid-template-columns.
    assert "--cf-cols: 24px minmax(0, 600px) 300px;" in LINE
    assert "--cf-cols: 24px minmax(0, 1fr);" in LINE
    assert "grid-template-columns: var(--cf-cols);" in LINE
    assert "#conflicts-list .cf-row.conflict-card { display: grid !important; grid-template-columns: 24px" not in LINE
    assert "#decisions-list .cf-row.conflict-card { display: grid !important; grid-template-columns: 24px" not in LINE
    # На ≤1100 контролы решения — сетка под описанием, а не столбик во всю ширину.
    assert "display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));" in LINE
    assert "margin-top: 8px;" in LINE and "max-width: none;" in LINE


def test_действия_на_узком_в_потоке():
    # Липкая «Показать все» — одна плашка .more-sticky; строки .list-more в потоке.
    assert ".more-sticky { position: sticky; bottom: 0;" in LINE
    assert ".list-more { position: static; z-index: auto; background: none; box-shadow: none; }" in LINE
    # «Встречи» на узком — grid-карточка, длинное название переносится.
    assert "#proto-list .proto-row { display: grid;" in LINE
    assert "overflow-wrap: anywhere;" in LINE


def test_подсказка_в_панели():
    # Текст подсказки — источник, а не absolute-область поверх соседей.
    assert ".tip-body { display: none !important; }" in STYLES
    assert ".help-panel { position: fixed;" in STYLES
    assert "max-height: 70vh;" in STYLES
    assert "function открытьПодсказку(" in APP and "function закрытьПодсказку(" in APP
    assert 'значок.setAttribute("aria-expanded", "true");' in APP
    assert 'e.key === "Escape"' in APP and "e.stopPropagation(); закрытьПодсказку();" in APP
    assert 'window.addEventListener("hashchange", закрытьПодсказку);' in APP
