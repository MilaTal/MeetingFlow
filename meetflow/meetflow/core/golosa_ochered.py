"""Второй этап: голоса для длинных записей — после протокола, фоном (12.11.2026).

Слово владелицы: пользователю нужен итоговый вариант **с голосами**, но ждать часы нельзя. Поэтому два этапа:

1. Расшифровка → протокол без голосов (минуты). Человек уже работает с протоколом.
2. Разделение по голосам в фоне, затем пересборка того же протокола — уже с подписями говорящих.

Деградация: если голоса не разобрались (нет модели, сбой pyannote, нет записи на диске), протокол остаётся
безымянным, в источнике — «сбой: причина», в «Конфликтах» — карточка. Ничего не теряется.

Почему так, а не «сначала голоса»: в рабочей практике (ASR-first, затем diarization) голоса ставятся на готовый
текст, и сбой разделения не отменяет расшифровку; разделение «сначала» передаёт ошибки границ в текст. Плюс
разделение по голосам на процессоре идёт часами — держать протокол в заложниках нельзя.
"""
from __future__ import annotations

import json
import hashlib
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

СОСТОЯНИЕ_ЖДЁТ = "ждут голоса (потом)"
# 01.12.2026, слово владелицы: протокол без голосов не оставляем навсегда. Если диаризация не удалась,
# сервисная ветка повторяет разбор до 3 раз с интервалом 30 минут; при успехе протокол пересобирается сам.
ПОВТОРОВ_ГОЛОСОВ = max(0, int(os.environ.get("MEETFLOW_VOICE_RETRIES", "3") or 3))
ПАУЗА_ПОВТОРА_МИНУТ = max(1, int(os.environ.get("MEETFLOW_VOICE_RETRY_MINUTES", "30") or 30))


def _мета(значение) -> dict:
    import json
    try:
        return json.loads(значение or "{}") if isinstance(значение, str) else dict(значение or {})
    except (ValueError, TypeError):
        return {}


def _запланировать_повтор(meta: dict) -> None:
    """Сбой диаризации: до 3 повторов через 30 минут; после третьего — только ручной повтор."""
    count = int(meta.get("voice_retry_count") or 0)
    if count == 0:
        count = 1                      # первый сбой — это попытка 1, дальше ещё две
    meta["voice_retry_count"] = count
    if count < ПОВТОРОВ_ГОЛОСОВ:
        meta["voice_retry_next_at"] = (datetime.now() + timedelta(minutes=ПАУЗА_ПОВТОРА_МИНУТ)) \
            .isoformat(timespec="seconds")
    else:
        meta.pop("voice_retry_next_at", None)


class GolosaOchered:
    """Очередь голосов: строки источников с состоянием «ждут голоса (потом)». Отдельной таблицы не заводим."""

    def __init__(self, pipe, intake=None, pause: float = 60.0):
        self.pipe = pipe
        self.s = pipe.s
        self.intake = intake
        self.pause = pause
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.идёт: dict | None = None        # что разбирается сейчас — для /health
        self.состояние = "не запущена"       # почему стоит или что делает — для /health и журнала

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._цикл, name="meetflow-voices", daemon=True)
        self._thread.start()
        self.состояние = "запущена"
        self._лог("очередь запущена")

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)

    def ожидают(self) -> int:
        return self.s.q("SELECT COUNT(*) AS n FROM sources WHERE removed_at IS NULL AND voice_state=?",
                        (СОСТОЯНИЕ_ЖДЁТ,))[0]["n"]

    def подобрать_осиротевшие(self) -> int:
        """После перезапуска сервера строки «ожидают голоса» — осиротевшие (26.11.2026).

        Это состояние ставится перед шагом голосов внутри прохода приёмника. Если процесс убили во время
        разбора (или шаг упал вместе с проходом), строка остаётся «ожидают голоса» навсегда: очередь ищет
        только «ждут голоса (потом)», и голоса не подписываются, хотя расшифровка цела. На старте сервера
        таких «живых» шагов быть не может — переводим их в очередь. Записи нет на диске — честный сбой.
        """
        n = 0
        for row in self.s.q("SELECT id, meta FROM sources WHERE removed_at IS NULL AND voice_state='ожидают голоса'"):
            try:
                meta = json.loads(row.get("meta") or "{}")
            except Exception:  # noqa: BLE001 — сводка не читается: запись всё равно не разобрать
                meta = {}
            if not meta.get("media_path"):
                self.s.update("sources", row["id"], voice_state="сбой: голоса не разобраны — запись не сохранена")
                continue
            self.s.update("sources", row["id"], voice_state=СОСТОЯНИЕ_ЖДЁТ,
                          meta=json.dumps(meta, ensure_ascii=False))
            n += 1
        if n:
            self._лог(f"после перезапуска в очередь голосов возвращено записей: {n}")
        return n

    def _взять_должный_повтор(self) -> list[dict]:
        """01.12.2026: после сбоя диаризации — до 3 повторов с интервалом 30 минут, пока запись на диске.

        Протокол уже собран без голосов; повтор идёт фоном. При успехе `_разобрать` сам ставит пересборку.
        """
        import json
        сейчас = datetime.now()
        for row in self.s.q("SELECT * FROM sources WHERE removed_at IS NULL AND voice_state LIKE 'сбой%' ORDER BY id"):
            meta = _мета(row.get("meta"))
            путь = Path(str(meta.get("media_path") or ""))
            if not meta.get("media_path") or not путь.is_file():
                continue
            if int(meta.get("voice_retry_count") or 0) >= ПОВТОРОВ_ГОЛОСОВ:
                continue
            когда = str(meta.get("voice_retry_next_at") or "")
            if когда:
                try:
                    due = datetime.fromisoformat(когда)
                except ValueError:
                    due = сейчас
                if due > сейчас:
                    continue
            meta["voice_retry_count"] = int(meta.get("voice_retry_count") or 0) + 1
            self.s.update("sources", row["id"], voice_state=СОСТОЯНИЕ_ЖДЁТ,
                          meta=json.dumps(meta, ensure_ascii=False))
            self._лог(f"повтор голосов {meta['voice_retry_count']} из {ПОВТОРОВ_ГОЛОСОВ}: источник {row['id']}")
            return self.s.q("SELECT * FROM sources WHERE id=?", (row["id"],))
        return []

    def _цикл(self) -> None:
        while not self._stop.is_set():
            try:
                if self.intake is not None and self.intake.busy():
                    self.состояние = "ждёт: идёт проход приёмника"
                    self._stop.wait(self.pause)      # идёт проход приёмника — не отбираем процессор
                    continue
                row = self.s.q("SELECT * FROM sources WHERE removed_at IS NULL AND voice_state=? ORDER BY id LIMIT 1",
                               (СОСТОЯНИЕ_ЖДЁТ,))
                if not row:
                    row = self._взять_должный_повтор()
                if not row:
                    self.состояние = "ждёт: записей в очереди нет"
                    self._stop.wait(self.pause)
                    continue
                self.состояние = f"работает: источник {row[0]['id']}"
                self._лог(f"взят источник {row[0]['id']} (встреча {row[0]['meeting_id']})")
                self._разобрать(row[0])
            except Exception as exc:  # noqa: BLE001 — фон не должен падать целиком
                self.идёт = None
                self.состояние = f"сбой: {type(exc).__name__}"
                # Журнал — первой строкой: если сбой случится в самой карточке, поток не должен умереть молча
                self._лог(f"СБОЙ: {type(exc).__name__}: {str(exc)[:400]}")
                try:
                    self.pipe.cards.open(None, "technical", "Сбой очереди голосов",
                                         {"error": type(exc).__name__, "detail": str(exc)[:300]})
                except Exception:  # noqa: BLE001 — карточка не важнее очереди
                    pass
                self._stop.wait(self.pause)
            self._stop.wait(5)

    @staticmethod
    def _лог(текст: str) -> None:
        import sys
        print(f"MeetFlow голоса: {текст}", file=sys.stderr, flush=True)

    def _разобрать(self, row: dict) -> None:
        sid, mid = int(row["id"]), int(row["meeting_id"])
        meta = json.loads(row.get("meta") or "{}")
        путь = Path(meta.get("media_path") or "")
        проект = self.s.q("SELECT project_id FROM meetings WHERE id=?", (mid,))
        project_id = int(проект[0]["project_id"]) if проект else None
        self.идёт = {"source_id": sid, "meeting_id": mid, "file": row.get("name") or ""}
        if not (meta.get("media_path") and путь.is_file()):
            self.s.update("sources", sid, voice_state="сбой: записи нет на диске — голоса не разобраны")
            self.pipe.cards.open(project_id, "technical", "Голоса: записи нет на диске",
                                 {"source_id": sid, "file": str(путь)}, mid)
            self.идёт = None
            return
        from .types import SourceDoc, SourceKind
        doc = SourceDoc(row.get("name") or "", SourceKind.TRANSCRIPT, row.get("text") or "", meta)
        разобралось = False
        try:
            self.pipe._voice_step(project_id, mid, путь, doc, row.get("name") or "")
            причина = str(doc.meta.get("voice_error") or "")
            # 03.12.2026 (зеркало ПЛ 68): один раз на digest текста — повторный разбор с теми же именами
            # пересборку не ставит. Digest хранится в meta источника и пишется ниже вместе с текстом.
            дайджест = hashlib.sha256((doc.text or "").encode("utf-8")).hexdigest()[:32]
            повтор_текста = doc.meta.get("voice_text_digest") == дайджест
            if not причина:
                doc.meta["voice_text_digest"] = дайджест
            if причина:
                _запланировать_повтор(doc.meta)
                self.s.update("sources", sid, text=doc.text, voice_state=("сбой: " + причина[:300]),
                              meta=json.dumps(doc.meta, ensure_ascii=False))
                # деградация видна человеку: протокол остался без подписей, причина и номер повтора названы
                self.pipe.cards.open(project_id, "technical", "Голоса не разобраны — протокол остался без подписей",
                                     {"source_id": sid, "file": str(путь), "причина": причина[:300],
                                      "повтор": f"{doc.meta.get('voice_retry_count')} из {ПОВТОРОВ_ГОЛОСОВ}"}, mid)
            else:
                for ключ in ("voice_retry_next_at", "voice_retry_count", "voice_error"):
                    doc.meta.pop(ключ, None)
                self.s.update("sources", sid, text=doc.text, voice_state="готово",
                              meta=json.dumps(doc.meta, ensure_ascii=False))
            разобралось = not причина
            if not причина and doc.meta.get("signed_lines") and not повтор_текста:
                # протокол собран без голосов — пересобираем, чтобы подписи говорящих попали в документ
                q = getattr(self.pipe, "queue", None)
                if q:
                    q.enqueue(project_id, mid, "голоса разобраны — пересборка протокола")
                else:
                    self.pipe.run(project_id, mid)
        except Exception as exc:  # noqa: BLE001 — деградация: протокол без голосов остаётся
            self.s.update("sources", sid, voice_state=f"сбой: {type(exc).__name__}: {str(exc)[:200]}")
            doc.meta["voice_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            _запланировать_повтор(doc.meta)
            self.s.update("sources", sid, meta=json.dumps(doc.meta, ensure_ascii=False))
            self.pipe.cards.open(project_id, "technical", "Голоса не разобраны — протокол остался без подписей",
                                 {"source_id": sid, "file": str(путь), "причина": str(doc.meta["voice_error"])[:300],
                                  "повтор": f"{doc.meta.get('voice_retry_count')} из {ПОВТОРОВ_ГОЛОСОВ}"}, mid)
        finally:
            self.идёт = None
        # Запись убираем только после удачного разбора (12.11.2026): при сбое она остаётся — иначе повтор шага
        # невозможен без новой отправки (урок встречи 9: `BrokenProcessPool`, файл удалён).
        if разобралось:
            try:
                if путь.is_file():
                    путь.unlink()
                    self.s.update("sources", sid,
                                  removed_reason="запись распознана и разобрана по голосам, файл удалён")
            except OSError:
                pass
