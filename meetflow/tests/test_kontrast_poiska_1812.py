"""Контраст строки поиска во всех вариантах оформления (18.12.2026).

Слово владелицы 18.12.2026: «курсор в строке поиска в макете дизайна предположительно белый — не виден, когда
становится в строку поиска; проверить все варианты макетов дизайна, цвет шрифта в достаточной контрастности к цвету
плашки и к строке поиска; свериться с лучшими практиками UI и UX».

Причина: `.qbar` (поиск в «Команде») имел жёсткий `background: #fff`, а `input[type=search]` не входил в общее правило
полей и рисовался браузером при `color-scheme: dark` — белый текст и белый курсор на белой плашке давали 1,00:1,
подсказка — 2,56:1. Теперь плашка — `var(--surface)`, поле — `var(--text)`/`caret-color: var(--text)`; голые
поисковые поля (`#agr-q`, `#vz-q`) получают цвета темы через `:where(input[type=search])` с нулевым весом.

Мерим числом, а не глазом: для всех 14 палитр и обеих тем — текст, курсор и подсказка ≥ 4,5:1 (WCAG 2.1 AA), рамка
фокуса (не текст) ≥ 3:1 (WCAG 1.4.11).
"""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from gen_palettes import contrast, mix  # noqa: E402

STATIC = ROOT / "meetflow" / "web" / "static"
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
THEME_LINE = (STATIC / "theme-line.css").read_text(encoding="utf-8")
PALETTES = ["indigo", "forest", "emerald", "polaris", "sage", "meadow",
            "petrol", "ocean", "slate", "graphite", "ochre", "clay", "copper", "claret"]


def _rule(css: str, selector: str) -> str:
    """Тело правила верхнего уровня по точному селектору (без @media-обёрток)."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    m = re.search(r"(?m)^\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, f"нет правила {selector}"
    return m.group(1)


def _token(body: str, name: str) -> str:
    m = re.search(r"--%s:\s*(#[0-9a-fA-F]{6})" % re.escape(name), body)
    assert m, f"нет токена --{name}"
    return m.group(1)


def _palette(name: str) -> str:
    return _rule(STYLES, f'[data-palette="{name}"]')


def _root_light() -> str:
    css = re.sub(r"/\*.*?\*/", "", STYLES, flags=re.S)
    m = re.search(r"(?m)^:root\s*\{([^}]*)\}", css)
    assert m
    return m.group(1)


def _root_dark() -> str:
    css = re.sub(r"/\*.*?\*/", "", STYLES, flags=re.S)
    m = re.search(r"(?m)^:root\[data-theme=\"dark\"\]\s*\{([^}]*)\}", css)
    assert m
    return m.group(1)


def test_плашка_поиска_цвет_темы_а_не_жёсткий_белый():
    q = _rule(STYLES, ".qbar")
    assert "background: var(--surface)" in q
    assert "#fff" not in q.lower() and "white" not in q.lower()


def test_поле_поиска_цвет_текста_и_курсора_от_темы():
    inp = _rule(STYLES, ".qbar input")
    assert "color: var(--text)" in inp
    assert "caret-color: var(--text)" in inp
    # голые поисковые поля (#agr-q, #vz-q) — через :where() нулевого веса, чтобы .pl-search и .qbar input не сломать
    base = _rule(STYLES, ":where(input[type=search])")
    assert "color: var(--text)" in base and "background: var(--surface)" in base
    assert "width:" not in base       # ширину не навязываем: у #agr-q свои flex/width


def test_фокус_рамка_и_тень_от_темы():
    q = _rule(STYLES, ".qbar:focus-within")
    assert "border-color: var(--accent-text)" in q
    assert "var(--accent-soft)" in q


def test_токены_текста_и_подсказки_оба_темы_aa():
    light, dark = _root_light(), _root_dark()
    # светлая: --text и --text-muted из :root; в theme-line для светлой темы приглушённый #3f3f46
    assert contrast(_token(light, "text"), _token(light, "surface")) >= 4.5
    muted_light = re.search(r":root:not\(\[data-theme=\"dark\"\]\)\s*\{\s*--text-muted:\s*(#[0-9a-fA-F]{6})",
                            THEME_LINE)
    assert muted_light and contrast(muted_light.group(1), _token(light, "surface")) >= 4.5
    # тёмная: --text и --text-muted — на --surface
    assert contrast(_token(dark, "text"), _token(dark, "surface")) >= 4.5
    assert contrast(_token(dark, "text-muted"), _token(dark, "surface")) >= 4.5


@pytest.mark.parametrize("name", PALETTES)
def test_фокус_рамка_видна_во_всех_палитрах_и_темах(name):
    """--accent-text (рамка фокуса поля) ≥ 3:1 к поверхности — в обеих темах для всех 14 палитр."""
    b = _palette(name)
    acc = _token(b, "accent")
    hov = re.search(r"--accent-hover:\s*(#[0-9a-fA-F]{6})", b)
    dark = re.search(r"--accent-dark:\s*(#[0-9a-fA-F]{6})", b)
    acc_light = hov.group(1) if name in ("polaris", "meadow") and hov else acc
    acc_dark = dark.group(1) if dark else mix(acc, 0.55, "#ffffff")
    surface_light, surface_dark = _token(_root_light(), "surface"), _token(_root_dark(), "surface")
    assert contrast(acc_light, surface_light) >= 3.0, (name, "light")
    assert contrast(acc_dark, surface_dark) >= 3.0, (name, "dark")


def test_версия_статики_поднята():
    """.qbar живёт в styles.css; браузер не должен отдать старый кэш."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'styles.css?v=20261218mf1' in html
