# -*- coding: utf-8 -*-
"""P0 52-атрибуция (01.12.2026): анонимный «Говорящий 2» и повелительное «Назначайте» — не Минеев.

Факты встречи 52: задачи 795–797 и 804 были active на Минееве, хотя в источнике «Я вам принесу схему» и
«Мне дано поручение описать…» говорит Говорящий 2, а «Назначайте на понедельник 11» Минеев говорит собеседнику.
"""
from meetflow.core.gates import GateConfig, TaskGate
from meetflow.core.people import Team
from meetflow.core.types import Person, SourceDoc, SourceKind, TaskDraft

TEAM = Team([Person("Минеев Анатолий Юрьевич"), Person("Фадеева Ольга"), Person("Попков Евгений Сергеевич")])
GATE = TaskGate(TEAM, cfg=GateConfig(require_assignee=False))


def _src(*lines):
    return SourceDoc("t", SourceKind.TRANSCRIPT, "\n".join(lines))


def test_говорящий_2_я_принесу_не_становится_Минеевым():
    lines = ["[00:12:03] Говорящий 2: Я вам принесу схему.",
             "[00:12:04] Минеев Анатолий Юрьевич: Ну, нет, ну давайте."]
    g = GATE.check(TaskDraft("Принести схему по заявке", "Минеев Анатолий Юрьевич", quote=lines[0], line_no=0),
                   _src(*lines))
    assert g.accepted and g.assignee is None, "анонимный говорящий сам обещает — исполнителя в записи нет"
    assert g.pending and g.pending.get("reason") == "unknown"


def test_мне_дано_поручение_говорящего_2_не_Минеев():
    lines = ["[00:03:06] Говорящий 2: Мне дано поручение описать строительный процесс.",
             "[00:03:07] Минеев Анатолий Юрьевич: Да."]
    g = GATE.check(TaskDraft("Описать строительный процесс", "Минеев Анатолий Юрьевич", quote=lines[0], line_no=0),
                   _src(*lines))
    assert g.assignee is None, "Говорящий 2 не становится Минеевым"


def test_минеев_назначайте_не_исполнитель():
    line = "[00:02:30] Минеев Анатолий Юрьевич: Назначайте на понедельник 11."
    g = GATE.check(TaskDraft("Назначить встречу на понедельник", "Минеев Анатолий Юрьевич",
                             quote=line, line_no=0), _src(line))
    assert g.accepted and g.assignee is None, "повелительное другому — не самоназначение"


def test_самоназначение_остаётся():
    line = "[00:12:03] Минеев Анатолий Юрьевич: Я сам принесу схему."
    g = GATE.check(TaskDraft("Принести схему", "Минеев Анатолий Юрьевич", quote=line, line_no=0), _src(line))
    assert g.assignee and g.assignee.full_name == "Минеев Анатолий Юрьевич"
