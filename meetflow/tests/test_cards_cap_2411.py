"""Пороги карточек MeetFlow — 30 (решение владелицы 24.11.2026; пересмотр 09.12.2026).

Технические сообщения: 30 самых новых открытых, остальные закрываются системно (гигиена экрана сообщений).
«Разбор»: блоки «Срок» и «Задачи и замечания» — по 30 карточек очереди человека; ПЕРЕСМОТР 09.12 (P0-A):
избыток переносится в дайджест (tier=1, открыто), НЕ закрывается; held_task/task_doubt/unknown не под порогом.
"""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from meetflow.core import cards_cap
from meetflow.web.app import create_app

H = {"X-Requested-With": "erp-webapp", "X-User-Role": "super_admin", "X-User-Name": "admin"}
СТАТИКА = Path(__file__).resolve().parents[1] / "meetflow" / "web" / "static"


def _клиент(tmp_path):
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    c = TestClient(app)
    st = app.state.store
    uid = st.insert("accounts", login=None, full_name="Админ", role="super_admin", password_hash="", active=1,
                    confirmed=1)
    H["X-User-Id"] = str(uid)
    pid = st.insert("projects", name="П", theme="erp_rollout")
    mid = st.insert("meetings", project_id=pid, date="2026-11-24")
    return c, st, pid, mid


def _карточка(st, pid, mid, kind, номер, created_at):
    return st.insert("cards", project_id=pid, meeting_id=mid, kind=kind, title=f"Карточка {номер}",
                     payload="{}", status="open", created_at=created_at)


def test_технические_30_самых_новых(tmp_path):
    _c, st, pid, mid = _клиент(tmp_path)
    карточки = [_карточка(st, pid, mid, "technical", i, f"2026-11-24T10:{i:02d}:00") for i in range(40)]
    закрыто = cards_cap.технические(st)
    assert закрыто == 10
    открытые = st.q("SELECT id FROM cards WHERE status='open' AND kind IN ('technical','event')")
    assert len(открытые) == 30
    # created_at растёт с номером: новые — это последние 30 вставленных, старые 10 закрыты
    assert {r["id"] for r in открытые} == {c for c in карточки[10:]}


def test_разбор_по_30_в_блоке(tmp_path):
    """Пересмотр 09.12.2026 (P0-A): избыток переносится в дайджест (tier=1, открыто), НЕ закрывается;
    held_task (задача живёт только в карточке) не под порогом — кап не гасит эскалацию/разбор (P0-10)."""
    _c, st, pid, mid = _клиент(tmp_path)
    срок = [_карточка(st, pid, mid, "due_unconfirmed", i, f"2026-11-24T09:{i:02d}:00") for i in range(40)]
    задачи = [_карточка(st, pid, mid, "held_task", i, f"2026-11-24T08:{i:02d}:00") for i in range(40)]
    чужая = _карточка(st, pid, mid, "assign_person", 0, "2026-11-24T07:00:00")
    перенесено = cards_cap.разбор(st)
    assert перенесено == 10                          # только due_unconfirmed сверх 30
    assert not st.q("SELECT id FROM cards WHERE status='rejected'")   # 0 молчаливых закрытий
    assert len(st.q("SELECT id FROM cards WHERE status='open' AND kind='due_unconfirmed'")) == 40
    assert len(st.q("SELECT id FROM cards WHERE kind='due_unconfirmed' AND tier=2")) == 30
    assert len(st.q("SELECT id FROM cards WHERE kind='due_unconfirmed' AND tier=1")) == 10
    assert len(st.q("SELECT id FROM cards WHERE status='open' AND kind='held_task'")) == 40
    assert st.get("cards", чужая)["status"] == "open"


def test_close_карточки(tmp_path):
    c, st, pid, mid = _клиент(tmp_path)
    cid = _карточка(st, pid, mid, "due_unconfirmed", 1, "2026-11-24T09:00:00")
    r = c.patch(f"/task-conflicts/{cid}", json={"action": "close"}, headers=H)
    assert r.status_code == 200, r.text
    карточка = st.get("cards", cid)
    assert карточка["status"] == "rejected"
    assert "Закрыто системно" in (карточка.get("resolution") or "")


def test_unknown_token_не_под_порогом(tmp_path):
    """P0-11 (08.12, зеркало Планёрки): unknown — не мусор, порог не закрывает разбор молча.
    09.12: held_task/task_doubt тоже не под порогом (фикс P0-10↔кап)."""
    _c, st, pid, mid = _клиент(tmp_path)
    unk = [_карточка(st, pid, mid, "unknown_token", i, f"2026-11-24T06:{i:02d}:00") for i in range(40)]
    задачи = [_карточка(st, pid, mid, "held_task", i, f"2026-11-24T08:{i:02d}:00") for i in range(40)]
    перенесено = cards_cap.разбор(st)
    assert перенесено == 0
    assert len(st.q("SELECT id FROM cards WHERE status='open' AND kind='unknown_token'")) == 40
    assert len(st.q("SELECT id FROM cards WHERE status='open' AND kind='held_task'")) == 40
