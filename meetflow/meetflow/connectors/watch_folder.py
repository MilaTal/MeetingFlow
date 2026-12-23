"""Папка-приёмник: забирает файлы встреч без участия человека.

Перенесено из Планёрки и ERP:
- Защита пути: нельзя корень диска, домашнюю папку, Документы, Рабочий стол,
  Загрузки; непустая папка принимается только с файлом-меткой.
- Файл берётся только «осевшим»: размер не меняется между двумя проходами
  (растущая запись давала платный прогон каждые 15 мин при «взято 0»).
- Дата — ровно одна из имени файла (core.dates.single_date); без даты
  файл остаётся на месте, причина сообщается ОДИН раз на имя.
- Дубль — по отпечатку содержимого, в том числе между папкой и ручной загрузкой.
- Обработанное уезжает в подпапку «обработано»; метки и .md-памятки не источники.
- Недоступная папка — не «пустой успешный проход», а ошибка.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from ..core.dates import single_date
from .base import ConnectorError

MARKER = "ЭТО ПАПКА-ПРИЕМНИК.txt"  # основное имя с «е» (правило владелицы 26.10.2026)
# Принимаются оба имени Планёрки и ERP («…ПРИЕМНИК.txt», «…ПРИЕМНИК ЗАПИСЕЙ.txt») с «е» или «ё» и в любом регистре:
# метку пишет человек руками, отказ по одной букве стоит ему рабочего времени (Планёрка 07.10.26, MeetFlow 26.10.26).
MARKER_NAMES = (MARKER, "ЭТО ПАПКА-ПРИЕМНИК ЗАПИСЕЙ.txt")
# Служебные файлы проводника и офиса папку «непустой» не делают.
SLUZHEBNYE = {"desktop.ini", "thumbs.db", ".ds_store"}


def _norm(name: str) -> str:
    return name.strip().casefold().replace("ё", "е")


_METKI = {_norm(n) for n in MARKER_NAMES}


def is_marker(name: str) -> bool:
    return _norm(name) in _METKI


def _sluzhebnyy(f: Path) -> bool:
    return f.name.casefold() in SLUZHEBNYE or f.name.startswith("~$")
DONE_DIR = "обработано"
STOPPED_DIR = "остановлено"   # прогон остановлен по пределу: повтор — решение человека (01/11)
SKIP_WORDS = ("не брать",)


def хэш_файла(файл: Path, кусок: int = 8 * 1024 * 1024) -> str:
    """X4 (аудит 29.11): sha256 файла ПОТОКОМ кусками (8 МБ), не `read_bytes` целиком — видео GB-размера больше не
    даёт пик памяти в размер записи и полный сетевой read одним куском. Значение хэша то же (тот же sha256)."""
    h = hashlib.sha256()
    with open(файл, "rb") as f:
        while True:
            б = f.read(кусок)
            if not б:
                break
            h.update(б)
    return h.hexdigest()


def дата_по_времени(файл: Path, сегодня: date | None = None) -> date | None:
    """День записи по времени изменения файла — только когда оно правдоподобно (16.11.2026).

    Не в будущем и не старше 120 дней: старое или «завтрашнее» время значит, что файл скопировали или время сбито,
    и угадывать день встречи нельзя — файл остаётся и человек получает карточку. Одна проверка на приём и на
    предпросмотр папки, чтобы обещания экрана совпадали с тем, что заберёт проход.
    """
    try:
        изменён = datetime.fromtimestamp(файл.stat().st_mtime)
    except OSError:
        return None
    сегодня = сегодня or date.today()
    if изменён.date() > сегодня or (сегодня - изменён.date()).days > 120:
        return None
    return изменён.date()


def _время_из_строки(текст: str) -> str | None:
    """«ЧЧ:ММ» из строки метаданных: «2026-12-21T15:24:00», «2026-12-21 15:24», «2026-12-21 15.24»."""
    m = re.search(r"[T\s](\d{1,2}):(\d{2})", текст or "")
    if not m:
        m = re.search(r"[T\s](\d{1,2})\.(\d{2})(?=$|[\sZ])", текст or "")
    if not m:
        return None
    ч, м_ = int(m.group(1)), int(m.group(2))
    if ч > 23 or м_ > 59:
        return None
    return f"{ч:02d}:{м_:02d}"


def _дата_время_из_строки(текст: str, сегодня: date | None = None) -> tuple[date | None, str | None]:
    """Дата (и время, если записано) из строки метаданных: «2026-12-21», «2026-12-21T15:24:00Z»,
    «21.12.2026 15:24». Будущий день — None (сбитые часы)."""
    s = (текст or "").strip("\x00 \t\r\n")
    if not s:
        return None, None
    из: date | None = None
    m = re.match(r"(\d{4})[-/.](\d{2})[-/.](\d{2})", s)
    if m:
        try:
            из = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            из = None
    if из is None:
        m = re.match(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", s)
        if m:
            try:
                из = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                из = None
    if из is None:
        return None, None
    сегодня = сегодня or date.today()
    if из > сегодня:
        return None, None
    return из, _время_из_строки(s)


def _id3_дата_время(голова: bytes, сегодня: date | None) -> tuple[date | None, str | None]:
    """ID3v2 (mp3; wav с ID3-чанком): TDRC (дата, может с временем), TYER+TDAT (только дата)."""
    размер = ((голова[6] & 0x7F) << 21) | ((голова[7] & 0x7F) << 14) | ((голова[8] & 0x7F) << 7) | (голова[9] & 0x7F)
    из: date | None = None
    время: str | None = None
    год: int | None = None
    день: str | None = None
    off, end = 10, min(10 + размер, len(голова))
    while off < end - 10:
        fid = голова[off:off + 4]
        if not fid.isalpha():
            break
        фразмер = (голова[off + 4] << 24) | (голова[off + 5] << 16) | (голова[off + 6] << 8) | голова[off + 7]
        if фразмер <= 0:
            break
        текст = голова[off + 10:off + 10 + фразмер][1:].decode("latin-1", "replace").strip("\x00 ")
        if fid == b"TDRC":
            из, время = _дата_время_из_строки(текст, сегодня)
            if из:
                break
        elif fid == b"TYER" and текст[:4].isdigit():
            год = int(текст[:4])
        elif fid == b"TDAT" and текст[:4].isdigit():
            день = текст[:4]
        off += 10 + фразмер
    if из is None and год and день and len(день) == 4:
        try:
            из = date(год, int(день[:2]), int(день[2:]))   # TDAT v2.3 — «ДДММ»
        except ValueError:
            из = None
        if из is not None:
            сегодня = сегодня or date.today()
            if из > сегодня:
                из = None
    return из, время


def _mp4_дата_время(файл: Path, сегодня: date | None) -> tuple[date | None, str | None]:
    """MP4/M4A: атом ©day в moov.udta.meta.ilst (строка даты/времени); moov бывает и в конце файла."""
    try:
        размер = файл.stat().st_size
        with файл.open("rb") as fh:
            куски = [fh.read(1024 * 1024)]
            if размер > 1024 * 1024:
                fh.seek(max(0, размер - 1024 * 1024))
                куски.append(fh.read(1024 * 1024))
    except OSError:
        return None, None
    for кусок in куски:
        i = кусок.find(b"\xa9day")
        if i < 0:
            continue
        pos = i + 4
        if pos + 16 > len(кусок):
            continue
        длина = int.from_bytes(кусок[pos:pos + 4], "big")
        if 16 <= длина <= 4096 and кусок[pos + 4:pos + 8] == b"data":
            текст = кусок[pos + 16:pos + длина].decode("utf-8", "replace")
        else:
            текст = кусок[pos:pos + 64].decode("utf-8", "replace")
        из, время = _дата_время_из_строки(текст, сегодня)
        if из:
            return из, время
    return None, None


def дата_время_из_метаданных(файл: Path, сегодня: date | None = None) -> tuple[date | None, str | None]:
    """Дата и время записи из собственных метаданных файла — для любых записывающих устройств (правило 23.12.2026:
    дату и время ищем и проверяем везде — и в имени, и в метаданных). Поддержано: ID3v2 (mp3: TDRC с временем,
    TYER+TDAT), MP4/M4A (iTunes ©day), Vorbis DATE= (ogg/flac), WAV INFO ICRD. Нет/бессмысленно/будущее —
    (None, None): вызывающий идёт дальше по цепочке (имя файла → папка → метаданные → время файла)."""
    try:
        with файл.open("rb") as fh:
            голова = fh.read(256 * 1024)
    except OSError:
        return None, None
    if голова[:3] == b"ID3":
        из, время = _id3_дата_время(голова, сегодня)
        if из:
            return из, время
    if b"ftyp" in голова[:64] or файл.suffix.lower() in (".m4a", ".mp4", ".mov", ".3gp"):
        из, время = _mp4_дата_время(файл, сегодня)
        if из:
            return из, время
    i = голова.find(b"DATE=")                       # Vorbis (ogg, flac): DATE=2026-12-21
    if i >= 0:
        текст = голова[i + 5:i + 5 + 40].split(b"\x00")[0].split(b"\n")[0].decode("utf-8", "replace")
        из, время = _дата_время_из_строки(текст, сегодня)
        if из:
            return из, время
    i = голова.find(b"ICRD")                        # WAV INFO: ICRD + размер(4, LE) + текст
    if i >= 0 and i + 8 <= len(голова):
        длина = int.from_bytes(голова[i + 4:i + 8], "little")
        if 0 < длина <= 64:
            текст = голова[i + 8:i + 8 + длина].decode("utf-8", "replace")
            из, время = _дата_время_из_строки(текст, сегодня)
            if из:
                return из, время
    return None, None


def дата_из_метаданных(файл: Path, сегодня: date | None = None) -> date | None:
    """Только день из метаданных (обёртка над дата_время_из_метаданных; прежнее имя оставлено)."""
    return дата_время_из_метаданных(файл, сегодня)[0]


def check_folder_path(path: Path, home: Path | None = None) -> None:
    p = path.resolve()
    home = (home or Path.home()).resolve()
    forbidden = {home, home / "Documents", home / "Desktop", home / "Downloads",
                 home / "Документы", home / "Рабочий стол", home / "Загрузки"}
    if p == Path(p.anchor) or p in forbidden:
        raise ConnectorError(f"Папку «{p}» нельзя назначить приёмником: это системная или общая папка.")
    if p.exists() and not p.is_dir():
        raise ConnectorError(f"«{p}» — это файл, а не папка.")
    if p.exists():
        vse = [f for f in p.iterdir() if not _sluzhebnyy(f)]
        if vse and not any(f.is_file() and is_marker(f.name) for f in vse):
            raise ConnectorError(f"Папка «{p}» не пустая и без файла-метки «{MARKER}» (подходит и «ЭТО ПАПКА-ПРИЕМНИК ЗАПИСЕЙ.txt», с «е» или «ё»).")


@dataclass
class IntakeItem:
    path: Path
    meeting_date: date
    digest: str
    источник_даты: str = ""   # откуда взята дата встречи: имя файла / папка / метаданные файла / время файла (23.12.2026)
    время_начала: str = ""    # «ЧЧ:ММ» начала записи из имени/метаданных (23.12.2026); пусто — неизвестно


def время_из_имени(имя: str) -> str | None:
    """«ЧЧ:ММ» из имени файла рядом с датой («… 24.11.2026 16.34.m4a») — если есть; иначе None."""
    без = re.sub(r"\d{1,2}[._-]\d{1,2}[._-]\d{2,4}|\d{4}[-_.]\d{2}[-_.]\d{2}", " ", имя or "")
    m = re.search(r"(?:^|[\s_\-.,])([0-2]?\d)[.:_-]([0-5]\d)(?=$|[\s_\-.,])", без)
    if not m:
        return None
    ч, м_ = int(m.group(1)), int(m.group(2))
    if ч > 23:
        return None
    return f"{ч:02d}:{м_:02d}"


def дата_время_файла(файл: Path, сегодня: date | None = None,
                     по_времени: bool = True) -> tuple[date | None, str | None, str]:
    """Дата и время записи файла по единой цепочке (правило владелицы 23.12.2026: дату и время ищем и проверяем
    ВЕЗДЕ — и в имени, и в метаданных; записи приходят с разных устройств): имя файла (дата+время) → имя папки →
    метаданные файла (ID3, MP4 ©day, DATE=, ICRD) → время файла (правдоподобное). Одна функция на проход приёмника
    и на предпросмотр папки — точка контроля тегов и метаданных для всех устройств."""
    d = single_date(файл.name, сегодня)
    if d:
        return d, время_из_имени(файл.name), "имя файла"
    d = single_date(файл.parent.name, сегодня)
    if d:
        return d, None, "папка"
    d, t = дата_время_из_метаданных(файл, сегодня)
    if d:
        return d, t, "метаданные файла"
    if по_времени:
        d = дата_по_времени(файл, сегодня)
        if d:
            return d, None, "время файла"
    return None, None, ""


def дата_файла(файл: Path, сегодня: date | None = None, по_времени: bool = True) -> tuple[date | None, str]:
    """Только день по единой цепочке (обёртка над дата_время_файла для предпросмотра и прежних вызовов)."""
    d, _, источник = дата_время_файла(файл, сегодня, по_времени)
    return d, источник


@dataclass
class ScanResult:
    ready: list[IntakeItem] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)     # ещё пишется
    no_date: list[str] = field(default_factory=list)     # сообщить один раз
    duplicates: list[str] = field(default_factory=list)
    дата_по_времени: list[str] = field(default_factory=list)   # дата взята по времени файла (16.11.2026)


class FolderIntake:
    def __init__(self, folder: str | Path, known_digests: set[str] | None = None, today: date | None = None,
                 дата_по_времени: bool = True):
        self.folder = Path(folder)
        self.known = known_digests if known_digests is not None else set()
        # Дата по времени файла (16.11.2026): рекордер пишет файл по теме и без даты в имени — дата встречи = день,
        # когда файл дописан (правдоподобное время). 26.11.2026 (передача приёмника): флаг ДОЛЖЕН гейтить правило
        # (раньше scan игнорировал флаг и угадывал дату всегда); default вкл — общее решение владелицы для общего
        # приёмника. Выключатель общего приёмника — watch_date_by_file (core/intake.py), не включающий режимы переговорки.
        self.дата_по_времени = дата_по_времени
        self._sizes: dict[Path, int] = {}
        self._reported_no_date: set[str] = set()
        self.today = today

    def scan(self) -> ScanResult:
        if not self.folder.exists() or not self.folder.is_dir():
            raise ConnectorError(f"Папка-приёмник недоступна: {self.folder}")
        res = ScanResult()
        for f in sorted(self.folder.rglob("*")):
            parts = f.relative_to(self.folder).parts
            if (not f.is_file() or DONE_DIR in parts or STOPPED_DIR in parts or is_marker(f.name) or _sluzhebnyy(f)
                    or f.suffix.lower() == ".md"):
                continue
            if any(w in f.name.lower() for w in SKIP_WORDS):
                continue
            size = f.stat().st_size
            if self._sizes.get(f) != size or size == 0:
                self._sizes[f] = size
                res.waiting.append(f.name)
                continue
            d, время_начала, источник = дата_время_файла(f, self.today, self.дата_по_времени)
            if d is not None and источник == "время файла":
                # Дата по времени файла (16.11.2026): записи с рекордера и из переговорки приходят с названием по теме,
                # без даты, и правило «дата только из имени» оставляло их в папке навсегда (12.11 и 16.11 — по пять
                # файлов). Время изменения файла — это день записи; берём его, если оно правдоподобно.
                # 26.11.2026: правило гейтится флагом (раньше scan игнорировал флаг) — выключатель реально работает.
                res.дата_по_времени.append(f.name)
            if d is None:
                if f.name not in self._reported_no_date:
                    self._reported_no_date.add(f.name)
                    res.no_date.append(f.name)
                continue
            dg = хэш_файла(f)   # X4: потоком кусками, не read_bytes (без GB-пика памяти на больших записях)
            if dg in self.known:
                res.duplicates.append(f.name)
                self.done(f)
                continue
            res.ready.append(IntakeItem(f, d, dg, источник, время_начала))
        return res

    def stopped(self, path: Path) -> Path:
        return self.done(path, STOPPED_DIR)

    def _дата_по_времени(self, f: Path) -> date | None:
        """День записи по времени изменения файла — та же проверка правдоподобия, что и в предпросмотре папки."""
        return дата_по_времени(f, self.today)

    def done(self, path: Path, subdir: str = DONE_DIR) -> Path:
        target_dir = self.folder / subdir
        target_dir.mkdir(exist_ok=True)
        target = target_dir / path.name
        n = 1
        while target.exists():
            target = target_dir / f"{path.stem} ({n}){path.suffix}"
            n += 1
        path.replace(target)
        self._sizes.pop(path, None)
        return target
