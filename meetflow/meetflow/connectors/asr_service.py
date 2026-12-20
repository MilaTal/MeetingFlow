# -*- coding: utf-8 -*-
"""Вызов сервиса распознавания во внутренней сети — с временами реплик.

Зачем свой вызов, а не общий `model_routes._asr_service`: общий модуль — байтовая копия ERP и Планёрки, и менять
его в MeetFlow нельзя (тест `test_shared_modules_are_byte_copies`). Общий вызов оставляет только готовые строки
«ЧЧ:ММ:СС<TAB>текст»; для разделения по голосам нужны ещё начало и конец каждой реплики, поэтому ответ сервиса
разбирается здесь и в сводку кладутся `segment_lines` / `segment_times`.

Протокол тот же, что у общего вызова: `form=multipart` — multipart с полем `file`, иначе — wav телом и параметры
в строке запроса. Разделение по голосам у сервиса не просим (`diarization=false`): его делает наш код.

С 27.10.2026 — как общий вызов ERP и Планёрки от 26.10.2026 («Транс» рвал соединение на wav с подсказкой):
подсказка (`initial_prompt`, `hotwords`) в строку запроса не идёт — у формы raw с подсказкой запрос уходит multipart,
запись полем `file`, параметры и подсказка полями формы под прежними именами (прежний путь — `prompt_in=query`);
`audio` у точки — формат звука: `wav` (по умолчанию), `m4a` или `ogg` — сжатие общим `_звук_для_сервиса`, временная
папка удаляется сразу. Что ушло сервису — в сводке: `audio_sent`, `audio_bytes`, `prompt_sent`.

С 17.12.2026 — нарезка для точек с `chunk_seconds`/`max_mb` (зеркало Планёрки: `transcribe.extract_audio` +
`model_routes._куски_wav`): запись конвертируется ffmpeg в wav 16 кГц моно и режется на куски не длиннее
`chunk_seconds` секунд и не тяжелее `max_mb` МБ. Куски уходят тем же протоколом, времена реплик сдвигаются на
начало куска, ответы склеиваются. Без `chunk_seconds` — прежний путь (запись целиком; так работает «Транс»).
"""
from __future__ import annotations

import contextlib
import json
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from .shared import model_routes as _mr


class НеWav(ValueError):
    """Запись не превратилась в wav (нет ffmpeg / не звук): вызывающий решает, слать ли запись как раньше."""


def _сделать_wav(запись, папка: Path) -> Path:
    """wav 16 кГц моно из любой записи через ffmpeg (как `transcribe.extract_audio` Планёрки). НеWav — не вышло."""
    import subprocess
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # noqa: BLE001
        raise НеWav(f"ffmpeg недоступен: {type(e).__name__}") from e
    wav = папка / "audio.wav"
    готово = subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(запись), "-ac", "1", "-ar", "16000",
                             "-vn", str(wav)], capture_output=True, timeout=1800)
    if готово.returncode != 0 or not wav.exists() or wav.stat().st_size == 0:
        причина = (готово.stderr or b"").decode("utf-8", "replace").strip()[-200:]
        raise НеWav(f"ffmpeg не сделал wav: {причина or готово.returncode}")
    return wav


@contextlib.contextmanager
def временный_wav(запись):
    """Временный wav 16 кГц моно из любой записи; папка удаляется по выходе.

    17.12.2026 (m89, карточка 1465): контрольная расшифровка идёт общим `model_routes.asr_callable`, а его
    нарезка `_куски_wav` понимает только wav — ogg уходил в whisper целиком (33,7 МБ) и получал 400."""
    import shutil
    import tempfile
    папка = Path(tempfile.mkdtemp(prefix="mf-asr-wav-"))
    try:
        yield _сделать_wav(запись, папка)
    finally:
        shutil.rmtree(папка, ignore_errors=True)


def _куски_записи(wav_path, кусок_секунд: int, предел_байт: int | None):
    """(начало_с, длительность_с, wav-байты) — куски записи под лимит точки (chunk_seconds/max_mb).

    Зеркало Планёрки: звук любой записи → wav 16 кГц моно через ffmpeg (как `transcribe.extract_audio`),
    затем общий `_куски_wav` режет по кадрам. ValueError — нарезать не вышло (нет ffmpeg, не аудио):
    вызывающий отправляет запись целиком, как раньше."""
    with временный_wav(wav_path) as wav:
        куски = list(_mr._куски_wav(str(wav), int(кусок_секунд), предел_байт))
    if not куски:
        raise ValueError("нарезка дала пусто")
    return куски


def call(route, wav_path, *, language: str = "ru", initial_prompt: str = "",
         hotwords: str | None = None) -> tuple[str, dict]:
    """Текст «ЧЧ:ММ:СС<TAB>реплика» и сводка с временами реплик."""
    if not _mr._internal_url(route.url):
        raise _mr.RoutesError("сервис распознавания — только во внутренней сети")
    prompt = " ".join(x for x in (initial_prompt or "", hotwords or "") if x)
    prompt_in_query = str(route.opt("prompt_in") or "form").strip().lower() == "query"
    form = str(route.opt("form") or "").strip().lower()
    try:
        кусок_секунд = int(str(route.opt("chunk_seconds") or "").strip() or 0)
    except ValueError:
        кусок_секунд = 0
    try:
        предел_байт = int(float(route.opt("max_mb") or 0) * 1024 * 1024) or None
    except (TypeError, ValueError):
        предел_байт = None
    куски = []
    if кусок_секунд > 0 and form == "multipart":
        try:
            куски = _куски_записи(wav_path, кусок_секунд, предел_байт)
        except Exception:  # noqa: BLE001 — не вышло нарезать: шлём запись целиком, как раньше
            куски = []
    data = b""
    filename = Path(wav_path).name or "audio.wav"
    audio_type = "audio/wav"
    sending: dict = {}
    if not куски:
        audio_format = str(route.opt("audio") or "wav").strip().lower()
        data, filename, audio_type, sent = _mr._звук_для_сервиса(wav_path, audio_format)
        sending = {"audio_sent": sent, "audio_bytes": len(data)}
    started = time.monotonic()

    def collect(raw: dict, сдвиг: float = 0.0) -> tuple[str, dict]:
        segments = raw.get("segments") if isinstance(raw.get("segments"), list) else []
        rows, texts, times = [], [], []
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            phrase = str(segment.get("text") or "").strip()
            if not phrase:
                continue
            try:
                начало = float(segment.get("start") or 0)
                конец = float(segment.get("end") or начало)
                start = начало + сдвиг
                end = конец + сдвиг
            except (TypeError, ValueError):
                continue
            stamp = int(start)
            rows.append(f"{stamp // 3600:02d}:{stamp % 3600 // 60:02d}:{stamp % 60:02d}\t{phrase}")
            texts.append(phrase)
            times.append([round(start, 2), round(end, 2)])
        text = "\n".join(rows) if rows else str(raw.get("text") or "")
        duration = raw.get("duration") or raw.get("media_seconds") \
            or (raw.get("meta") or {}).get("media_seconds")
        meta = dict(raw.get("meta") or {})
        meta.setdefault("model", route.name)
        meta.setdefault("device", "сервис в сети")
        meta.update({
            "engine": route.url,
            "language": raw.get("language") or meta.get("language"),
            "duration": duration,
            "media_seconds": round(float(duration)) if duration else None,
            "lines": len(rows) or len([x for x in text.splitlines() if x.strip()]),
            "elapsed_seconds": round(time.monotonic() - started),
            "speakers": raw.get("speaker_count") or meta.get("speakers"),
            "segments": len(segments),
            "segment_lines": texts,
            "segment_times": times,
        })
        meta.update(sending)
        return text, {k: v for k, v in meta.items() if v not in (None, [], "")}

    def send_form(fields: list[tuple[str, str]], данные: bytes | None = None,
                  имя_файла: str | None = None, тип: str | None = None) -> dict:
        boundary = "----meetflow-asr-" + uuid.uuid4().hex
        file_field = str(route.opt("file_field") or "file")
        parts: list[bytes] = []
        for name, value in fields:
            if value == "":
                continue
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n"
                         .encode("utf-8"))
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
                     f"filename=\"{имя_файла or filename}\"\r\nContent-Type: {тип or audio_type}\r\n\r\n".encode("utf-8"))
        parts.append((данные if данные is not None else data) + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        req = urllib.request.Request(route.url, data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                              "Content-Length": str(len(body))})
        with urllib.request.urlopen(req, timeout=float(route.opt("timeout_sec", 3600))) as resp:
            return json.loads(resp.read().decode("utf-8"))

    if form != "multipart":
        query = {k: v for k, v in {"language": language, "initial_prompt": initial_prompt,
                                   "hotwords": hotwords or ""}.items()
                 if isinstance(v, (str, int, float)) and v != ""}
        has_prompt = bool(query.get("initial_prompt") or query.get("hotwords"))
        if has_prompt and not prompt_in_query:
            # подсказка в строке запроса — несколько килобайт после urlencode: полями формы под прежними именами
            sending["prompt_sent"] = "поле формы"
            return collect(send_form([(str(k), str(v)) for k, v in query.items()]))
        if has_prompt:
            sending["prompt_sent"] = "строка запроса"
        url = route.url + (("&" if "?" in route.url else "?") + urllib.parse.urlencode(query) if query else "")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": audio_type}, method="POST")
        with urllib.request.urlopen(req, timeout=float(route.opt("timeout_sec", 3600))) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        return collect(raw)

    fields = [("language", language), ("prompt", prompt), ("wait", "true"),
              ("diarization", "false"), ("identify_speakers", "false"), ("word_timestamps", "false")]
    fields += [(str(k), str(v)) for k, v in (route.opt("extra_fields") or {}).items()]
    if куски:
        # 17.12.2026: запись длиннее лимита точки — режем по chunk_seconds/max_mb (зеркало Планёрки).
        строки: list[str] = []
        сегменты_строки: list[str] = []
        сегменты_времена: list[list[float]] = []
        всего_секунд = 0.0
        байт_всего = 0
        язык_ответа = None
        for старт, длительность, данные_куска in куски:
            всего_секунд += float(длительность)
            байт_всего += len(данные_куска)
            имя = f"{Path(wav_path).stem or 'audio'}-{int(старт):06d}.wav"
            raw = send_form(fields, данные_куска, имя, "audio/wav")
            т, м = collect(raw, сдвиг=float(старт))
            if т.strip():
                строки.append(т)
            сегменты_строки.extend(м.get("segment_lines") or [])
            сегменты_времена.extend(м.get("segment_times") or [])
            язык_ответа = язык_ответа or м.get("language")
        текст = "\n".join(строки)
        if not сегменты_строки and not текст.strip():
            raise RuntimeError(f"сервис не вернул текста ни по одному из {len(куски)} кусков")
        мета = {
            "model": route.name, "device": "сервис в сети", "engine": route.url,
            "language": язык_ответа, "duration": всего_секунд, "media_seconds": round(всего_секунд),
            "lines": len(сегменты_строки) or len([x for x in текст.splitlines() if x.strip()]),
            "elapsed_seconds": round(time.monotonic() - started),
            "segments": len(сегменты_строки),
            "segment_lines": сегменты_строки, "segment_times": сегменты_времена,
            "chunks": len(куски), "chunk_seconds": кусок_секунд,
            "audio_sent": f"wav (кусками по {кусок_секунд} с)", "audio_bytes": байт_всего,
        }
        if prompt:
            мета["prompt_sent"] = "поле формы"
        return текст, {k: v for k, v in мета.items() if v not in (None, [], "")}
    if prompt:
        sending["prompt_sent"] = "поле формы"
    return collect(send_form(fields))
