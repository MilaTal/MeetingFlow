# -*- coding: utf-8 -*-
"""Архив «Разбора» MeetFlow (tier=3) и исключение архива из очереди/счётчиков (16.12.2026, зеркало Планёрки 3735bc12).

Граница очереди (`razbor_queue_cap`, умолчание 50) уводит старейшие незащищённые карточки Tier 1+2 в архив
(tier=3): карточка остаётся открытой, но из очереди/бейджа/дайджеста исключена. Защищённые (task_doubt,
held_task, unknown_token) не архивируются. Обнуление (`razbor_archive_reset_days`, умолчание 30) удаляет
архивные старше срока со следом-событием в журнале.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from meetflow.core import card_tiers, razbor_archive
from meetflow.core.store import Store

W = {"X-Requested-With": "erp-webapp"}


def _назад(дней=0):
    return (datetime.now() - timedelta(days=дней)).strftime("%Y-%m-%dT%H:%M:%S")


def _карточка(st, pid, mid, kind, created, tier=1, payload=None):
    return st.insert("cards", project_id=pid, meeting_id=mid, kind=kind, title=f"Карточка {kind}",
                     payload=payload or {}, status="open", tier=tier, created_at=created)


def test_граница_уводит_старейшие_в_архив_и_не_трогает_защищённые(tmp_path):
    st = Store(str(tmp_path / "m.db"))
    pid = st.insert("projects", name="П", theme="erp_rollout")
    mid = st.insert("meetings", project_id=pid, date="2026-12-01")
    st.set_setting("razbor_queue_cap", "3")
    обычные = [_карточка(st, pid, mid, "glm_finding", _назад(дней=10 - i)) for i in range(7)]
    защищённые = [_карточка(st, pid, mid, "unknown_token", _назад(дней=30), payload={"токен": "Х"})]
    итог = razbor_archive.сократить(st)
    assert итог["в_архив"] == 4
    архивные = [c for c in обычные if st.get("cards", c)["tier"] == card_tiers.TIER_ARCHIVE]
    assert len(архивные) == 4
    # архивированы СТАРЕЙШИЕ (меньшие created_at), новые остались в очереди
    assert sorted(архивные) == sorted(обычные[:4])
    assert all(st.get("cards", c)["status"] == "open" for c in обычные)   # не закрыты, не потеряны
    assert st.get("cards", защищённые[0])["tier"] == 1                     # защищённая осталась
    assert razbor_archive.сократить(st)["в_архив"] == 0                    # идемпотентно
    st.close()


def test_обнуление_удаляет_старый_архив_со_следом_и_не_трогает_свежий(tmp_path):
    st = Store(str(tmp_path / "m.db"))
    pid = st.insert("projects", name="П", theme="erp_rollout")
    mid = st.insert("meetings", project_id=pid, date="2026-12-01")
    st.set_setting("razbor_archive_reset_days", "30")
    старый = _карточка(st, pid, mid, "glm_finding", _назад(дней=40), tier=card_tiers.TIER_ARCHIVE)
    свежий = _карточка(st, pid, mid, "glm_finding", _назад(дней=5), tier=card_tiers.TIER_ARCHIVE)
    итог = razbor_archive.сократить(st)
    assert итог["архив_удалено"] == 1
    assert st.get("cards", старый) is None
    assert st.get("cards", свежий) is not None
    события = st.q("SELECT title FROM cards WHERE kind='event' AND title LIKE 'Архив «Разбора» обнулён%'")
    assert len(события) == 1                                             # след в журнале
    st.close()


@pytest.fixture
def env(tmp_path):
    from meetflow.web.app import create_app
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    c = TestClient(app)
    st = app.state.store
    pid = st.insert("projects", name="Склад", theme="erp_rollout", archived=0)
    админ = st.insert("accounts", login=None, full_name="Орлова Анна", role="super_admin", password_hash="",
                      active=1, confirmed=1)
    c.h = lambda: {**W, "X-User-Id": str(админ), "X-Project-Id": str(pid)}
    c.pid, c.st = pid, st
    return c


def test_архив_не_виден_в_очереди_и_бейдже(env):
    c, st = env, env.st
    mid = st.insert("meetings", project_id=c.pid, date="2026-12-01")
    свежая = _карточка(st, c.pid, mid, "glm_finding", _назад(дней=1), tier=1)
    архивная = _карточка(st, c.pid, mid, "glm_finding", _назад(дней=20), tier=card_tiers.TIER_ARCHIVE)
    список = c.get("/task-conflicts", headers=c.h()).json()
    assert [x["id"] for x in список] == [свежая]
    assert c.get("/task-conflicts/count", headers=c.h()).json()["count"] == 1
    бейдж = c.get("/badges", headers=c.h()).json()
    assert бейдж["conflicts"] == 1                         # архив в бейдж не входит
    assert st.get("cards", архивная)["status"] == "open"  # но карточка жива (открыта, в архиве)
