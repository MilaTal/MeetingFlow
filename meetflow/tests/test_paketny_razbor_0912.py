# -*- coding: utf-8 -*-
"""Пакетный разбор карточек MeetFlow (слово владелицы 09.12.2026, зеркало Планёрки POST /task-conflicts/batch).

Одно действие на несколько карточек тем же кодом, что поодиночке (`decide_card` → `/api/cards/{id}/resolve`):
unknown_token → справочник/алиасы/память (`registry.подтвердить_unknown` / `отклонить_unknown`), задача «под вопросом»
→ подтверждение/снятие, поля задачи → применение значения. Идемпотентно, неудача одной не останавливает остальные,
права — администратор. Системное сообщение о пакетном действии. UI: флажки, «Выделить все», счётчик, пакетные кнопки.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meetflow.core.store import now
from meetflow.web.app import create_app

СТАТИКА = Path(__file__).resolve().parents[1] / "meetflow" / "web" / "static"


@pytest.fixture
def клиент(tmp_path):
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    c = TestClient(app)
    st = app.state.store
    uid = st.insert("accounts", login=None, full_name="Админ", role="super_admin", password_hash="", active=1, confirmed=1)
    mid_member = st.insert("accounts", login=None, full_name="Участник", role="member", password_hash="", active=1)
    pid = st.insert("projects", name="П", theme="erp_rollout")
    mid = st.insert("meetings", project_id=pid, date="2026-12-08")
    H = {"X-Requested-With": "erp-webapp", "X-User-Id": str(uid)}
    return c, st, pid, mid, H, mid_member


def _карточка(st, pid, mid, kind, payload=None, title="Карточка"):
    return st.insert("cards", project_id=pid, meeting_id=mid, kind=kind, title=title,
                     payload=json.dumps(payload or {}, ensure_ascii=False), status="open", created_at=now())


def _unknown(st, pid, mid, токен, кандидаты=None):
    return _карточка(st, pid, mid, "unknown_token",
                     {"токен": токен, "кандидаты": кандидаты or [], "предложение": "добавить в справочник/алиасы",
                      "текст": f"«{токен}» нет в справочнике — это не мусор."},
                     title=f"Нет в справочнике (не мусор): {токен}")


def _пакет(c, ids, action, H, **поля):
    return c.post("/task-conflicts/batch", json={"ids": ids, "action": action, **поля}, headers=H)


def _настрой(st, key, pid):
    v = st.get_setting(key, project_id=pid, default=[])
    return {str(x).strip().lower() for x in (v or [])}


# --- unknown_token → registry (P0-11 шаг 5) ----------------------------------------------------------------------------
def test_пакет_accept_unknown_в_справочник(клиент):
    c, st, pid, mid, H, _ = клиент
    карты = [_unknown(st, pid, mid, "Лупанов"), _unknown(st, pid, mid, "фобаза"), _unknown(st, pid, mid, "СканЛаб")]
    r = _пакет(c, карты, "accept", H)
    assert r.status_code == 200, r.text
    итог = r.json()
    assert итог["done"] == 3 and итог["skipped"] == 0 and итог["errors"] == []
    assert итог["by_kind"] == {"unknown_token": 3}
    assert "лупанов" in _настрой(st, "p0c_known_entities", pid)
    assert "сканлаб" in _настрой(st, "p0c_known_entities", pid)
    assert "фобаза" in _настрой(st, "p0c_known_words", pid)
    for cid in карты:
        assert st.get("cards", cid)["status"] == "accepted"


def test_пакет_reject_unknown_в_мусор(клиент):
    c, st, pid, mid, H, _ = клиент
    карты = [_unknown(st, pid, mid, "пособо"), _unknown(st, pid, mid, "Хрюз")]
    r = _пакет(c, карты, "reject", H)
    assert r.status_code == 200 and r.json()["done"] == 2
    assert "пособо" in _настрой(st, "p0c_garbage_words", pid)
    assert "хрюз" in _настрой(st, "p0c_garbage_entities", pid)
    for cid in карты:
        assert st.get("cards", cid)["status"] == "rejected"


def test_пакет_custom_unknown_пара_name_fixes(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Песковнов")
    r = _пакет(c, [cid], "custom", H, custom_value="Пискунов Андрей")
    assert r.status_code == 200 and r.json()["done"] == 1
    fixes = st.get_setting("p0c_name_fixes", project_id=pid, default={})
    assert fixes.get("Песковнов") == "Пискунов Андрей"
    assert st.get("cards", cid)["status"] == "accepted"


def test_пакет_accept_unknown_с_кандидатом(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Кенеф", [{"канон": "Кинеф", "оценка": 0.9}])
    r = _пакет(c, [cid], "accept", H)
    assert r.status_code == 200 and r.json()["done"] == 1
    # accept без custom: канон не пишется в name_fixes (как одиночный accept), токен становится известным
    assert "кенеф" in _настрой(st, "p0c_known_entities", pid)


def test_conflict_out_unknown_три_ответа(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Лупанов", [{"канон": "Лупанов А.", "оценка": 0.8}])
    r = c.get("/task-conflicts", headers=H)
    assert r.status_code == 200
    карточка = next(x for x in r.json() if x["id"] == cid)
    assert карточка["field"] == "unknown_token"
    assert карточка["answers"] == ["accept", "reject", "custom"]
    assert карточка["current_value"] == "Лупанов"
    assert карточка["proposed_value"] == "Лупанов А."


# --- задачи: held_task, task_doubt, due_unconfirmed --------------------------------------------------------------------
def test_пакет_accept_held_task_заводит_задачи(клиент):
    c, st, pid, mid, H, _ = клиент
    карты = [_карточка(st, pid, mid, "held_task", {"description": f"Задача {i}", "quote": "цитата", "assignee": "Игнатов Иван"})
             for i in range(3)]
    было = len(st.q("SELECT id FROM tasks"))
    r = _пакет(c, карты, "accept", H)
    assert r.status_code == 200 and r.json()["done"] == 3
    assert len(st.q("SELECT id FROM tasks")) == было + 3
    for cid in карты:
        assert st.get("cards", cid)["status"] == "accepted"


def test_пакет_reject_task_doubt_снимает_задачу(клиент):
    c, st, pid, mid, H, _ = клиент
    tid = st.insert("tasks", project_id=pid, description="Согласовать график", status="active",
                    doubt_reason="нет цитаты", date_set="2026-12-08", source_meeting_id=mid)
    cid = _карточка(st, pid, mid, "task_doubt", {"task_id": tid, "description": "Согласовать график"})
    r = _пакет(c, [cid], "reject", H)
    assert r.status_code == 200 and r.json()["done"] == 1
    assert st.get("tasks", tid)["status"] == "dropped"


def test_пакет_accept_task_doubt_снимает_пометку(клиент):
    c, st, pid, mid, H, _ = клиент
    tid = st.insert("tasks", project_id=pid, description="Проверить склад", status="active",
                    doubt_reason="нет предмета", date_set="2026-12-08", source_meeting_id=mid)
    cid = _карточка(st, pid, mid, "task_doubt", {"task_id": tid, "description": "Проверить склад"})
    r = _пакет(c, [cid], "accept", H)
    assert r.status_code == 200 and r.json()["done"] == 1
    t = st.get("tasks", tid)
    assert t["status"] == "active" and not (t["doubt_reason"] or "")


def test_пакет_accept_due_unconfirmed_ставит_срок(клиент):
    c, st, pid, mid, H, _ = клиент
    tid = st.insert("tasks", project_id=pid, description="Отгрузить", status="active", date_set="2026-12-08",
                    source_meeting_id=mid)
    cid = _карточка(st, pid, mid, "due_unconfirmed", {"task_id": tid, "proposed_value": "2026-12-15"})
    r = _пакет(c, [cid], "accept", H)
    assert r.status_code == 200 and r.json()["done"] == 1
    assert st.get("tasks", tid)["due_date"] == "15.12.2026"


# --- идемпотентность --------------------------------------------------------------------------------------------------
def test_повтор_пакета_не_решает_второй_раз(клиент):
    c, st, pid, mid, H, _ = клиент
    карты = [_unknown(st, pid, mid, "Лупанов"), _unknown(st, pid, mid, "фобаза")]
    assert _пакет(c, карты, "accept", H).json()["done"] == 2
    решений_до = len(st.q("SELECT id FROM decisions"))
    второй = _пакет(c, карты, "accept", H).json()
    assert второй["done"] == 0 and второй["skipped"] == 2 and второй["errors"] == []
    assert len(st.q("SELECT id FROM decisions")) == решений_до


def test_дубли_номеров_не_решают_дважды(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Лупанов")
    r = _пакет(c, [cid, cid, cid], "accept", H).json()
    assert r["total"] == 1 and r["done"] == 1


# --- права ------------------------------------------------------------------------------------------------------------
def test_пакет_требует_админа(клиент):
    c, st, pid, mid, H, member = клиент
    cid = _unknown(st, pid, mid, "Лупанов")
    r = _пакет(c, [cid], "accept", {"X-Requested-With": "erp-webapp", "X-User-Id": str(member)})
    assert r.status_code == 403
    assert st.get("cards", cid)["status"] == "open"


def test_пакет_без_личности_отказ(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Лупанов")
    r = c.post("/task-conflicts/batch", json={"ids": [cid], "action": "accept"}, headers={"X-Requested-With": "erp-webapp"})
    assert r.status_code == 401


# --- отбор по виду, смешанный пакет, ошибки ----------------------------------------------------------------------------
def test_вид_отбирает_только_свой(клиент):
    c, st, pid, mid, H, _ = клиент
    unk = _unknown(st, pid, mid, "Лупанов")
    tid = st.insert("tasks", project_id=pid, description="Отгрузить", status="active", date_set="2026-12-08")
    срок = _карточка(st, pid, mid, "due_unconfirmed", {"task_id": tid, "proposed_value": "2026-12-15"})
    r = _пакет(c, [unk, срок], "accept", H, вид="unknown_token").json()
    assert r["done"] == 1 and r["ids"] == [unk]
    assert any("due_unconfirmed" in e for e in r["errors"])
    assert st.get("cards", срок)["status"] == "open"


def test_несуществующий_номер_в_ошибках(клиент):
    c, st, pid, mid, H, _ = клиент
    unk = _unknown(st, pid, mid, "Лупанов")
    r = _пакет(c, [999999, unk], "accept", H).json()
    assert r["done"] == 1 and any("999999" in e for e in r["errors"])


def test_неудача_одной_не_останавливает_остальные(клиент):
    c, st, pid, mid, H, _ = клиент
    # task_doubt без task_id — разбор не применяет подтверждение, но карточка закрывается; рядом unknown решается
    unk = _unknown(st, pid, mid, "Лупанов")
    битая = _карточка(st, pid, mid, "task_doubt", {"description": "без задачи"})
    r = _пакет(c, [битая, unk], "accept", H)
    assert r.status_code == 200
    assert unk in r.json()["ids"]
    assert st.get("cards", unk)["status"] == "accepted"


# --- системное сообщение и валидация ----------------------------------------------------------------------------------
def test_системное_сообщение_о_пакете(клиент):
    c, st, pid, mid, H, _ = клиент
    карты = [_unknown(st, pid, mid, "Лупанов"), _unknown(st, pid, mid, "фобаза")]
    _пакет(c, карты, "accept", H)
    msg = st.q("SELECT title, payload FROM cards WHERE kind='event' AND title LIKE '%пакетное решение%'")
    assert msg, "системное сообщение о пакетном действии не заведено"
    assert "2 карточек" in msg[0]["title"]
    assert "unknown_token: 2" in json.loads(msg[0]["payload"])["message"]


def test_пустой_пакет_без_сообщения(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Лупанов")
    _пакет(c, [cid], "accept", H)
    st.q("DELETE FROM cards WHERE kind='event'")
    второй = _пакет(c, [cid], "accept", H).json()
    assert второй["done"] == 0
    assert not st.q("SELECT id FROM cards WHERE kind='event' AND title LIKE '%пакетное решение%'")


def test_неизвестное_действие_400(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Лупанов")
    assert _пакет(c, [cid], "to_task", H).status_code == 400


def test_custom_без_значения_422(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Лупанов")
    assert _пакет(c, [cid], "custom", H).status_code == 422


def test_пустой_ids_ноль(клиент):
    c, st, pid, mid, H, _ = клиент
    r = _пакет(c, [], "accept", H)
    assert r.status_code == 200 and r.json()["done"] == 0 and r.json()["total"] == 0


def test_close_нейтрально(клиент):
    c, st, pid, mid, H, _ = клиент
    cid = _unknown(st, pid, mid, "Лупанов")
    r = _пакет(c, [cid], "close", H).json()
    assert r["done"] == 1
    card = st.get("cards", cid)
    assert card["status"] == "rejected" and "без правки протокола" in (card["resolution"] or "")
    # нейтральное закрытие не пишет справочник/мусор
    assert "лупанов" not in _настрой(st, "p0c_known_entities", pid)
    assert "лупанов" not in _настрой(st, "p0c_garbage_entities", pid)


# --- UI-маркеры -------------------------------------------------------------------------------------------------------
def test_ui_пакетные_маркеры():
    cj = (СТАТИКА / "conflicts.js").read_text(encoding="utf-8")
    for маркер in ("конфликтПакет", "cf-batch-row", "cf-accept-picked", "cf-reject-picked", "cf-custom-picked",
                   "/task-conflicts/batch", "Неизвестные слова и названия", "cf-check", "cf-pick-all",
                   "Добавить в справочник — выбранные", "Отклонить как ошибку распознавания — выбранные",
                   "Подтвердить выбранные", "Отклонить выбранные", "Применить канон выбранные", "Выбрано: "):
        assert маркер in cj, маркер
    aj = (СТАТИКА / "app.js").read_text(encoding="utf-8")
    assert 'if (c.field === "unknown_token") {' in aj
    assert "unknown_token: \"Нет в справочнике" in aj
    # одиночный разбор не сломан
    assert "async function resolveConflict(" in aj


def test_ui_версия_поднята():
    html = (СТАТИКА / "index.html").read_text(encoding="utf-8")
    assert "conflicts.js?v=20261209mf1" in html and "app.js?v=20261209mf1" in html
