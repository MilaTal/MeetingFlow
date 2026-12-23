# -*- coding: utf-8 -*-
"""Вложенная папка-приёмник: родительский приёмник не должен «забирать» её файлы (23.12.2026).

Блокировка на живом проходе: у проекта 6 «Общие встречи» приёмник — корень `P:\\Technical\\Протоколы встреч`,
у проекта 10 «Переговорка — каб.205» — вложенная папка `...\\Встречи по всем проектам\\Переговорка — каб.205`.
`папки_других(10)` возвращал корень проекта 6; `под_другим(файл, [корень])` для КАЖДОГО файла переговорки давал
True → все 25 файлов молча пропускались (`дата_по_времени` заполнен, а waiting/ingested/duplicates пусты).

Теперь папка, содержащая свою (родительская), «другой» не считается; для корневого проекта вложенная папка
другого проекта по-прежнему «другая» (её файлы забирает свой проект).
"""
from pathlib import Path

from meetflow.core.proekt_zapisi import папки_других, под_другим
from meetflow.core.store import Store


def _база(tmp_path):
    s = Store(str(tmp_path / "papki.db"))
    root = tmp_path / "Протоколы встреч"
    sub = root / "Встречи по всем проектам" / "Переговорка — каб.205"
    p6 = s.insert("projects", name="Общие встречи", theme="it_product", archived=0)
    p10 = s.insert("projects", name="Переговорка — каб.205", theme="it_product", archived=0)
    s.set_setting("watch_folder", str(root), p6)
    s.set_setting("watch_folder", str(sub), p10)
    return s, p6, p10, root, sub


def test_родительская_папка_не_считается_другой_для_вложенной(tmp_path):
    s, p6, p10, root, sub = _база(tmp_path)
    sub.mkdir(parents=True, exist_ok=True)
    файл = sub / "Запись.mp3"
    файл.write_bytes(b"x")
    другие10 = папки_других(s, p10, своя_папка=sub)
    assert root not in другие10
    assert not под_другим(файл, другие10), "файл переговорки не должен пропускаться"
    # для корневого проекта вложенная папка другого проекта — по-прежнему «другая»
    другие6 = папки_других(s, p6, своя_папка=root)
    assert sub in другие6 and под_другим(файл, другие6)
    s.close()


def test_настоящая_чужая_подпапка_остаётся_другой(tmp_path):
    s, p6, p10, root, sub = _база(tmp_path)
    чужая = sub / "Подпроект"
    p11 = s.insert("projects", name="Подпроект", theme="it_product", archived=0)
    s.set_setting("watch_folder", str(чужая), p11)
    другие10 = папки_других(s, p10, своя_папка=sub)
    assert чужая in другие10
    assert под_другим(чужая / "файл.mp3", другие10)
    assert not под_другим(sub / "свой.mp3", другие10)
    s.close()


def test_skip_папка_выше_своей_не_глушит_приёмник(tmp_path):
    s, p6, p10, root, sub = _база(tmp_path)
    s.set_setting("watch_skip_folders", [str(root)], None)
    другие10 = папки_других(s, p10, своя_папка=sub)
    assert root not in другие10
    s.close()


def test_файл_в_своей_папке_сильнее_имени_другого_проекта(tmp_path):
    """«Планирование производства…» в папке «Переговорка — каб.205» — проект папки, а не «Производство» (23.12.2026)."""
    from meetflow.core.proekt_zapisi import проект_файла
    s = Store(str(tmp_path / "papki2.db"))
    sub = tmp_path / "Переговорка — каб.205"
    sub.mkdir()
    p10 = s.insert("projects", name="Переговорка — каб.205", theme="it_product", archived=0)
    s.insert("projects", name="Производство", theme="it_product", archived=0)
    f = sub / "Планирование производства и завершение проектов.mp3"
    f.write_bytes(b"x")
    r = проект_файла(s, p10, sub, f)
    assert r["project_id"] == p10 and r["how"] == "папка проекта"
    s.close()
