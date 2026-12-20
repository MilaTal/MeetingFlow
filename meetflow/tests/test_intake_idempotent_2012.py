# -*- coding: utf-8 -*-
"""Идемпотентность ветки «Общие встречи» приёмника (20.12.2026, дубли встреч 83–88 и карточек 1459–1464).

Дефект: в ветке `цель is None` (`intake.py`) сверялись только время и тема, а `file_name` — нет (в `_meeting_for`
проверка есть с 01.12, P0-1). Аудиозапись без времени в имени при `строгое=True` по времени не прикрепляется,
и каждый проход папки-приёмника заводил НОВУЮ встречу и карточку «ждёт инструментов»: один и тот же
`5269615621661834296.ogg` дал 6 встреч (83–88) и 6 карточек (1459–1464) за 14:05–15:45.

Фикс: решение вынесено в `_та_же_встреча` — сначала точное совпадение имени файла, затем время/тема как прежде.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from meetflow.web.app import create_app

ИМЯ = "5269615621661834296.ogg"          # аудио без времени в имени — как в сбое 17.12
ДРУГОЕ = "Другая запись 15_02.ogg"        # аудио с временем, но другой файл того же дня


def _приложение(tmp_path):
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    c = TestClient(app, raise_server_exceptions=False)
    st = app.state.store
    pid = st.insert("projects", name="Общие", theme="erp_rollout")
    st.set_setting("watch_folder", str(tmp_path / "приёмник"), pid, "тест")
    (tmp_path / "приёмник").mkdir()
    return c, st, pid


def _все_дня(st, pid, дата="2026-12-17"):
    return st.q("SELECT id, label, file_name FROM meetings WHERE project_id IN (?, ?) AND date=? "
                "AND deleted_at IS NULL ORDER BY id", (pid, pid, дата))


def test_повторный_проход_того_же_аудио_та_же_встреча(tmp_path):
    """Повторный проход того же файла — та же встреча, даже если времени в имени нет (дефект 83–88)."""
    c, st, pid = _приложение(tmp_path)
    svc = c.app.state.intake
    первая = st.insert("meetings", project_id=pid, date="2026-12-17", file_name=ИМЯ,
                       project_how="проект определится по содержанию записи")
    таже = svc._та_же_встреча(_все_дня(st, pid), ИМЯ, None, строгое=True)
    assert таже is not None and таже["id"] == первая
    # и ещё раз — всё та же (идемпотентно, без роста встреч)
    assert svc._та_же_встреча(_все_дня(st, pid), ИМЯ, None, строгое=True)["id"] == первая


def test_другое_аудио_дня_не_прикрепляется(tmp_path):
    """Регрессия 26.11/02.12: разные записи дня не склеиваются — у аудио без совпадения времени своя встреча."""
    c, st, pid = _приложение(tmp_path)
    svc = c.app.state.intake
    st.insert("meetings", project_id=pid, date="2026-12-17", file_name=ИМЯ)
    assert svc._та_же_встреча(_все_дня(st, pid), ДРУГОЕ, None, строгое=True) is None


def test_нестрогие_по_времени_и_теме_как_раньше(tmp_path):
    """Выгрузка ВКС/транскрипт рядом с записью: время в имени → та же встреча; без времени — по теме, иначе первая."""
    c, st, pid = _приложение(tmp_path)
    svc = c.app.state.intake
    первая = st.insert("meetings", project_id=pid, date="2026-12-17", file_name="Встреча 17.12.2026.txt",
                       label="Артикулы и сертификация")
    st.insert("meetings", project_id=pid, date="2026-12-17", file_name="Другая тема.txt", label="Другая тема")
    все = _все_дня(st, pid)
    # то же время (10:15) против времён источников — источников нет, нестрогие прикрепляются к первой
    таже = svc._та_же_встреча(все, "Выгрузка ВКС 10.15.txt", None, строгое=False)
    assert таже is not None
    # без времени в имени и с той же темой — встреча ЭТОЙ темы (самая ранняя с ней), а не первая за день
    вторая = svc._та_же_встреча(_все_дня(st, pid), "Выгрузка без времени.txt", "Другая тема", строгое=False)
    assert вторая is not None and вторая["label"] == "Другая тема" and вторая["id"] != первая


def test_удалённая_встреча_не_используется(tmp_path):
    """Удалённая (deleted_at) встреча не берётся как «та же» — иначе повторный проход прилипал бы к удалённой."""
    c, st, pid = _приложение(tmp_path)
    svc = c.app.state.intake
    mid = st.insert("meetings", project_id=pid, date="2026-12-17", file_name=ИМЯ)
    st.update("meetings", mid, deleted_at="2026-12-17T16:00:00")
    assert svc._та_же_встреча(_все_дня(st, pid), ИМЯ, None, строгое=True) is None
