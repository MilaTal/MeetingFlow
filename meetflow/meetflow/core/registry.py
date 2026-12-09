"""Реестр задач, карточки оператору и память решений.

Правила, ставшие кодом:
- Статус из встречи меняется только по цитате, которую правило отрицаний
  признало фактом (иначе — карточка «кандидат на закрытие»).
- «Снято» (dropped) — не «выполнено» (done); вернуть в работу можно оба.
- Каждое изменение пишется в историю с источником и цитатой.
- Нумерация для человека всегда с 1, внутренний id скрыт (02.10).
- Ответ оператора становится правилом только после N одинаковых ответов
  (по умолчанию 2: «на паузе: 1 из 2», ERP 02.10) — защита от ошибочного
  нажатия. Правила вида «не задача» затухают через 21 день. Снятие мягкое.
- Каждое решение по карточке — строка в журнале решений «что / решение / почему».
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from .negation import NegationRule
from .store import Store, now
from .types import CardStatus, TaskStatus


class TaskRegistry:
    def __init__(self, store: Store, negation: NegationRule | None = None):
        self.s = store
        self.neg = negation or NegationRule()

    def add(self, project_id: int, description: str, assignee: str | None, meeting_id: int | None = None,
            quote: str = "", due_date: str | None = None, date_set: str | None = None,
            due_kind: str | None = None, doubt_reason: str = "",
            project_text: str = "", topic_text: str = "", speaker: str = "") -> int:
        if meeting_id:   # формулировка от модели — через фильтр выхода; набранное человеком не трогаем
            from .guard import filter_text
            description = filter_text(description)[0]
        # хвост секретаря («задача с 29.09.2026 не обсуждали…») — при любом заведении (находка стенда 31, 13.10.26)
        from .document_marks import strip_tails
        description = strip_tails(description)[0]
        # Служебная пометка вместо цитаты (рекомендация Планёрки 09.11.2026): «эталон B+C 06.11.2026», имя файла — не
        # цитата; в поле не храним, иначе проверка «цитата есть» зелёная при пустом основании
        if quote:
            from .markery_citat import служебная
            if служебная(quote):
                quote = ""
        # Короткая цитата (записка 05.11.2026): строка распознавания в минуту — цитата из неё целиком ломает
        # поиск, сравнение дублей и сторожа. Длинную заменяем окном вокруг совпадения; нет совпадений — цитата
        # остаётся, задача получает пометку сомнения (поручение не теряется).
        if meeting_id and quote:
            from . import quote as quote_mod
            quote, подтверждена = quote_mod.короткая(quote, description)
            if not подтверждена and not doubt_reason:
                doubt_reason = quote_mod.ПОМЕТКА
        tid = self.s.insert("tasks", project_id=project_id, description=description, assignee=assignee,
                            status=TaskStatus.ACTIVE.value, due_date=due_date, due_kind=due_kind,
                            date_set=date_set or now()[:10],
                            source_meeting_id=meeting_id, source_quote=quote, doubt_reason=doubt_reason[:300],
                            project_text=project_text[:500], topic_text=topic_text[:500], speaker=speaker[:200])
        self._history(tid, None, TaskStatus.ACTIVE.value, "meeting" if meeting_id else "web_form", quote)
        return tid

    def set_description(self, task_id: int, text: str, by: str = "", note: str = "своя формулировка") -> None:
        """Своя формулировка оператора (карточка «под вопросом», 15.10.26) — с записью в историю."""
        text = (text or "").strip()[:2000]
        if not text:
            raise ValueError("формулировка пустая")
        with self.s.tx():
            t = self.s.get("tasks", task_id)
            if not t:
                raise KeyError(task_id)
            self.s.update("tasks", task_id, description=text)
            self._history(task_id, t["status"], t["status"], "operator", f"{note}: было «{(t['description'] or '')[:300]}»", by)

    def clear_doubt(self, task_id: int, by: str = "", note: str = "подтверждена") -> None:
        """Снять «под вопросом» (решение в карточке task_doubt, 15.10.26) — с записью в историю."""
        with self.s.tx():
            t = self.s.get("tasks", task_id)
            if not t:
                raise KeyError(task_id)
            self.s.update("tasks", task_id, doubt_reason="")
            self._history(task_id, t["status"], t["status"], "operator", f"под вопросом снято: {note}", by)

    def set_due(self, task_id: int, due: str | None, by: str = "", note: str = "") -> None:
        """Срок по решению в карточке «срок под вопросом» (владелец 12.10.26, как в Планёрке) — с записью в историю."""
        with self.s.tx():
            t = self.s.get("tasks", task_id)
            if not t:
                raise KeyError(task_id)
            self.s.update("tasks", task_id, due_date=due)
            self._history(task_id, t["status"], t["status"], "operator",
                          f"срок: {due or 'без срока'}" + (f" ({note})" if note else ""), by)

    def set_assignee(self, task_id: int, assignee: str, by: str = "", note: str = "") -> None:
        """Исполнитель в уже заведённую задачу — по выбору в карточке «кто из них» / «тот же или
        новый» (письмо 30: выбор ставит исполнителя в ту же задачу, новую не заводит)."""
        with self.s.tx():
            t = self.s.get("tasks", task_id)
            if not t:
                raise KeyError(task_id)
            self.s.update("tasks", task_id, assignee=assignee)
            self._history(task_id, t["status"], t["status"], "operator",
                          f"исполнитель: {assignee}" + (f" ({note})" if note else ""), by)

    def set_status(self, task_id: int, status: TaskStatus, source: str, quote: str = "",
                   by: str = "", meeting_date: str | None = None) -> bool:
        """source='meeting' требует цитату-факт. Возвращает, применено ли.
        Чтение и запись — одной транзакцией: иначе история рвалась при
        одновременных изменениях (итерация 4, 5 прогонов из 5)."""
        if source == "meeting" and status != TaskStatus.ACTIVE:
            ok = self.neg.states_removal(quote) if status == TaskStatus.DROPPED else self.neg.check(quote).states_fact
            if not quote or not ok:
                return False
        with self.s.tx():
            t = self.s.get("tasks", task_id)
            if not t:
                raise KeyError(task_id)
            if t["status"] == status.value:   # повтор той же смены (две вкладки, повтор запроса) — без записи
                return True
            closed =(meeting_date or now()[:10]) if status != TaskStatus.ACTIVE else None
            self.s.update("tasks", task_id, status=status.value, date_closed=closed)
            self._history(task_id, t["status"], status.value, source, quote, by)
        return True

    def comment(self, task_id: int, text: str, by: str) -> None:
        self.s.update("tasks", task_id, last_comment=text[:2000])
        self._history(task_id, None, None, "member_note", text[:2000], by)

    def _history(self, task_id, old, new, source, quote="", by="") -> None:
        self.s.insert("task_history", task_id=task_id, old_status=old, new_status=new, source=source,
                      evidence_quote=quote, changed_by=by, at=now())
        # версия строки растёт с каждой записью истории — экран с прежней версией получит отказ, а не затрёт правку
        # (замок на данных, как ERP 19.10.26; экраны 1 в 1, 27.10.2026)
        with self.s.tx() as c:
            c.execute("UPDATE tasks SET version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (now(), task_id))

    def list(self, project_id: int, status: TaskStatus | None = TaskStatus.ACTIVE) -> list[dict]:
        if status is None:
            rows = self.s.q("SELECT * FROM tasks WHERE project_id=? ORDER BY id", (project_id,))
        else:
            rows = self.s.q("SELECT * FROM tasks WHERE project_id=? AND status=? ORDER BY id",
                            (project_id, status.value))
        for i, r in enumerate(rows, 1):
            r["no"] = i  # номер для человека; id — только внутренний
        return rows

    def search(self, project_id: int, query: str) -> list[dict]:
        """Поиск без учёта регистра кириллицы — в Python (SQLite lower() её не знает)."""
        q = query.casefold().replace("ё", "е")
        return [r for r in self.list(project_id, None)
                if q in (r["description"] or "").casefold().replace("ё", "е")
                or q in (r["assignee"] or "").casefold().replace("ё", "е")]

    def history(self, task_id: int) -> list[dict]:
        return self.s.q("SELECT * FROM task_history WHERE task_id=? ORDER BY id", (task_id,))


class CardQueue:
    def __init__(self, store: Store):
        self.s = store

    def open(self, project_id: int, kind: str, title: str, payload: dict | None = None,
             meeting_id: int | None = None) -> int:
        """Та же открытая карточка не заводится второй раз (повторный прогон,
        повторяющийся сбой) — «двойной работы быть не должно» (16.09)."""
        body = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
        with self.s.tx():
            # 01.12.2026 (P0-1): «запись ждёт инструментов» — одна карточка на ФАЙЛ, а не на каждый проход.
            # Текст ошибки меняется от прохода к проходу, поэтому прежнее сравнение по title+payload плодило
            # 14 карточек на два файла. Здесь сверяем имя файла в payload и обновляем причину в той же карточке.
            имя_файла = (payload or {}).get("file")
            if kind in ("waiting_tools", "held_recording") and имя_файла:
                same_file = self.s.q("SELECT id, payload FROM cards WHERE project_id IS ? AND meeting_id IS ? AND "
                                     "kind=? AND status='open'", (project_id, meeting_id, kind))
                for c in same_file:
                    try:
                        if json.loads(c["payload"] or "{}").get("file") == имя_файла:
                            self.s.update("cards", c["id"], title=title, payload=payload or {})
                            return c["id"]
                    except (ValueError, TypeError):
                        continue
            same = self.s.q("SELECT id, payload FROM cards WHERE project_id IS ? AND meeting_id IS ? AND kind=? "
                            "AND title=? AND status='open'", (project_id, meeting_id, kind, title))
            for c in same:
                if json.dumps(json.loads(c["payload"] or "{}"), ensure_ascii=False, sort_keys=True) == body:
                    return c["id"]
            # Трёхуровневый поток (09.12.2026, зеркало Планёрки card_tiers): Tier 1 — пакетный дайджест,
            # Tier 2 — карточка человеку с дневным бюджетом 2–8; избыток → дайджест, НЕ сброс.
            from . import card_tiers
            tier, tier_note = card_tiers.маршрут(self.s, kind, payload, title)
            return self.s.insert("cards", project_id=project_id, meeting_id=meeting_id, kind=kind, title=title,
                                 payload=payload or {}, status=CardStatus.OPEN.value, created_at=now(),
                                 tier=tier, tier_note=tier_note)

    def delete_all(self) -> tuple[int, int]:
        """Все карточки разом — тестовый режим (слово владелицы 19.11.2026: «карточки — все убрать сейчас»).

        Удаляются и открытые, и решённые; журнал решений (`decisions`) остаётся. Возвращает (всего, открытых)."""
        with self.s.tx() as c:
            было = c.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
            открытых = c.execute("SELECT COUNT(*) FROM cards WHERE status='open'").fetchone()[0]
            c.execute("DELETE FROM cards")
        return int(было), int(открытых)

    def cleanup(self, project_id: int, days: int) -> int:
        """Нерешённые карточки старше N дней — в дайджест, НЕ снимать (пересмотр 09.12.2026, P0-D/P0-10).

        Порог в теме operator.card_cleanup_days / настройке card_cleanup_days; 0 — не трогать. Прежде карточка
        закрывалась «снято по сроку» (rejected) — разбор терялся молча. Теперь строка остаётся открытой,
        получает tier=1 (пакетный дайджест) и пометку; разбирается пакетом встреча+вид. Возвращает число перенесённых."""
        if days <= 0:
            return 0
        edge = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
        # карточки выбора и подтверждения исполнителя не снимаются сами (документ 14); «под вопросом» — тоже:
        # задача уже в реестре, без карточки её пометку нечем снять (15.10.26, как в Планёрке).
        # 09.12 (фикс P0-10↔кап): held_task (задача живёт только в карточке), unknown_token (P0-11) и
        # due_unconfirmed (срок живой задачи) по сроку не уходят вовсе; уже в дайджесте — не трогаем повторно.
        rows = self.s.q("SELECT id FROM cards WHERE project_id=? AND status='open' AND created_at < ? "
                        "AND (tier IS NULL OR tier != 1) "
                        "AND kind NOT IN ('technical', 'assign_person', 'confirm_person', 'task_doubt', "
                        "'held_task', 'unknown_token', 'due_unconfirmed')", (project_id, edge))
        for r in rows:
            self.s.update("cards", r["id"], tier=1,
                          tier_note=f"Срок {days} дн. истёк — перенесено в дайджест (открыто, пакетом; не снято)")
        return len(rows)

    def expire_assign(self, days: int = 7) -> int:
        """Карточка выбора исполнителя старше 7 дней закрывается сама — как в ERP (решение владелицы 25.10.2026).

        Задача при этом не теряется: она остаётся в реестре без исполнителя, а не снимается. Раньше `assign_person`
        не истекал вовсе — на 05.11.2026 таких карточек было 20, из них 14 старше недели."""
        edge = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
        rows = self.s.q("SELECT id FROM cards WHERE kind='assign_person' AND status='open' AND created_at < ?", (edge,))
        for r in rows:
            self.s.update("cards", r["id"], status=CardStatus.REJECTED.value,
                          resolution="срок карточки 7 дней: задача осталась без исполнителя", resolved_at=now())
        return len(rows)

    def list(self, project_id: int, status: CardStatus | None = CardStatus.OPEN) -> list[dict]:
        if status is None:
            rows = self.s.q("SELECT * FROM cards WHERE project_id=? ORDER BY id", (project_id,))
        else:
            rows = self.s.q("SELECT * FROM cards WHERE project_id=? AND status=? ORDER BY id",
                            (project_id, status.value))
        for r in rows:
            r["payload"] = json.loads(r["payload"] or "{}")
        return rows

    def resolve(self, card_id: int, status: CardStatus, resolution: str = "", why: str = "") -> dict:
        with self.s.tx():
            card = self.s.get("cards", card_id)
            if not card:
                raise KeyError(card_id)
            if card["status"] != CardStatus.OPEN.value:
                # check-then-write под одним замком: второе решение не затирает первое
                return card
            self.s.update("cards", card_id, status=status.value, resolution=resolution, resolved_at=now())
            self.s.insert("decisions", project_id=card["project_id"], what=card["title"],
                          decision=f"{status.value}: {resolution}".strip(": "), why=why, at=now())
        return self.s.get("cards", card_id) or card


class OperatorMemory:
    DECAYING = {"not_a_task": 21}

    def __init__(self, store: Store, confirmations: int = 2):
        self.s = store
        self.n = max(1, confirmations)

    def answer(self, project_id: int, kind: str, key: str, value: str) -> dict:
        key_n = key.strip().lower()
        rows = self.s.q("SELECT * FROM operator_rules WHERE project_id=? AND kind=? AND key=? AND revoked_at IS NULL",
                        (project_id, kind, key_n))
        if rows:
            rule = rows[0]
            pending = json.loads(rule["pending_answers"] or "[]")
        else:
            rid = self.s.insert("operator_rules", project_id=project_id, kind=kind, key=key_n, value=value,
                                pending_answers=[], active=0, created_at=now())
            rule, pending = self.s.get("operator_rules", rid), []
        pending.append(value)
        same = pending[-self.n:]
        active = len(same) >= self.n and len(set(same)) == 1
        expires = None
        if active and kind in self.DECAYING:
            expires = (datetime.now() + timedelta(days=self.DECAYING[kind])).strftime("%Y-%m-%dT%H:%M:%S")
        self.s.update("operator_rules", rule["id"], pending_answers=pending[-5:], value=value,
                      active=int(active), expires_at=expires)
        out = self.s.get("operator_rules", rule["id"])
        out["status_text"] = "действует" if active else f"на паузе: {min(len(same), self.n)} из {self.n}"
        return out

    def lookup(self, project_id: int, kind: str, key: str) -> str | None:
        rows = self.s.q("SELECT * FROM operator_rules WHERE project_id=? AND kind=? AND key=? AND active=1 "
                        "AND revoked_at IS NULL", (project_id, kind, key.strip().lower()))
        if not rows:
            return None
        r = rows[0]
        if r["expires_at"] and r["expires_at"] < now():
            return None
        self.s.update("operator_rules", r["id"], applied_count=r["applied_count"] + 1)
        return r["value"]

    def revoke(self, rule_id: int) -> None:
        self.s.update("operator_rules", rule_id, revoked_at=now())

    def restore(self, rule_id: int) -> None:
        self.s.update("operator_rules", rule_id, revoked_at=None)


# --- P0-11 (08.12.2026): обратная связь «unknown → справочник/алиасы/ASR-словарь» (зеркало Планёрки) ---
def _список_настрой(store: Store, key: str, project_id: int) -> list:
    val = store.get_setting(key, project_id=project_id, default=[])
    if isinstance(val, str):
        try:
            val = json.loads(val)
        except Exception:  # noqa: BLE001
            val = [x.strip() for x in val.split(",") if x.strip()]
    return list(val or [])


def _добавить_в_настрой(store: Store, key: str, project_id: int, токен: str) -> bool:
    from . import klassifikator_tokenov as kt
    lst = _список_настрой(store, key, project_id)
    if kt._норм(токен) in {kt._норм(x) for x in lst}:
        return False
    lst.append(токен.strip())
    store.set_setting(key, lst, project_id=project_id, by="p0c")
    return True


def _добавить_алиас_проекта(store: Store, проект: str, токены: list) -> int:
    """Дописать подтверждённые написания в алиасы проекта (JSON-список). Их читает slovar_whisper (ASR)."""
    from . import klassifikator_tokenov as kt
    rows = store.q("SELECT id, aliases FROM projects WHERE name=? AND deleted=0", (проект,))
    if not rows:
        return 0
    p = rows[0]
    try:
        алиасы = json.loads(p["aliases"] or "[]")
    except Exception:  # noqa: BLE001
        алиасы = [a.strip() for a in (p["aliases"] or "").split(",") if a.strip()]
    if not isinstance(алиасы, list):
        алиасы = []
    существующие = {kt._норм(a) for a in алиасы}
    новые = [t for t in токены if kt._норм(t) not in существующие]
    if not новые:
        return 0
    store.update("projects", p["id"], aliases=json.dumps(алиасы + новые, ensure_ascii=False))
    return len(новые)


def подтвердить_unknown(store: Store, project_id: int, токен: str, *, вид: str = "слово",
                        канон: str | None = None, проект: str | None = None, by: str = "") -> dict:
    """P0-11 шаг 5: подтверждённый владельцем unknown → справочник/алиасы/ASR-словарь.

    После подтверждения токен известен (настройки p0c_known_words/p0c_known_entities, алиасы проекта)
    и в следующий раз НЕ флагится. Канон — подтверждённая пара «услышано→правильно» (p0c_name_fixes).
    Зеркало Планёрки `operator_memory.подтвердить_unknown`. Возвращает дополнения.
    """
    from . import klassifikator_tokenov as kt
    t = (токен or "").strip()
    if not t:
        return {}
    доп = kt.подтверждения_в_словари(t, канон=канон, проект=проект, вид=вид)
    if вид == "название" or проект:
        _добавить_в_настрой(store, "p0c_known_entities", project_id, t)
    else:
        _добавить_в_настрой(store, "p0c_known_words", project_id, t)
    if канон and kt._норм(канон) != kt._норм(t):
        fixes = store.get_setting("p0c_name_fixes", project_id=project_id, default={}) or {}
        if isinstance(fixes, str):
            try:
                fixes = json.loads(fixes)
            except Exception:  # noqa: BLE001
                fixes = {}
        fixes[t] = канон
        store.set_setting("p0c_name_fixes", fixes, project_id=project_id, by="p0c")
        _добавить_в_настрой(store, "p0c_known_entities", project_id, канон)
    if проект:
        _добавить_алиас_проекта(store, проект, [t])
    store.insert("decisions", project_id=project_id, what=f"unknown: {t}",
                 decision="добавлено в справочник/алиасы", why=by or "P0-11", at=now())
    return доп


def отклонить_unknown(store: Store, project_id: int, токен: str, *, вид: str = "слово", by: str = "") -> None:
    """P0-11: владелец отклонил unknown как ошибку распознавания → known_garbage (память решений)."""
    t = (токен or "").strip()
    if not t:
        return
    key = "p0c_garbage_entities" if вид == "название" else "p0c_garbage_words"
    _добавить_в_настрой(store, key, project_id, t)
    store.insert("decisions", project_id=project_id, what=f"unknown: {t}",
                 decision="отклонено как ошибка распознавания", why=by or "P0-11", at=now())


def справочники_p0c(store: Store, project_id: int) -> dict:
    """Снимок подтверждений/отклонений P0-11 для классификатора (известные/мусор слова и названия)."""
    return {
        "известные_слова": set(_список_настрой(store, "p0c_known_words", project_id)),
        "известные_названия": set(_список_настрой(store, "p0c_known_entities", project_id)),
        "мусор_слова": set(_список_настрой(store, "p0c_garbage_words", project_id)),
        "мусор_названия": set(_список_настрой(store, "p0c_garbage_entities", project_id)),
    }
