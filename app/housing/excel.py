"""Разбор кадровой книги .xlsx: листы «Заезд» и «Выезд» (X01–X17).

Строка заголовков ищется по ячейке «Таб. №», колонки — по названию. Даты принимаются строкой
ДД.ММ.ГГГГ, настоящей датой Excel и числом-серийным номером; табельный номер — строкой и числом.
Результат — список словарей строк; проверки, которым нужен справочник, выполняет validate().
"""
import io
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

import openpyxl

SHEET_IN = "Заезд"
SHEET_OUT = "Выезд"
SHEET_GUEST = "Гость (бронь)"
SHIFTS = ("Дневная", "Ночная")

# ключ -> (название в книге, допустимые написания после нормализации)
COLUMNS = {
    "ext_id": ("Таб. №", {"таб№", "табельныйномер", "табномер", "таб", "табельный№"}),
    "full_name": ("ФИО", {"фио", "фамилияимяотчество", "сотрудник"}),
    "gender": ("Пол", {"пол"}),
    "department": ("Подразделение", {"подразделение", "отдел", "служба"}),
    "position": ("Должность", {"должность"}),
    "shift": ("Смена", {"смена"}),
    "camp": ("Лагерь", {"лагерь"}),
    "date_from": ("Дата заезда", {"датазаезда", "заезд"}),
    "date_to": ("Дата выезда", {"датавыезда", "выезд"}),
    "note": ("Примечание", {"примечание", "комментарий"}),
}
REQUIRED = ("ext_id", "full_name", "gender", "department", "position", "shift", "camp", "date_from", "date_to")
FIELD_TITLE = {k: v[0] for k, v in COLUMNS.items()}


def _norm(v) -> str:
    s = str(v or "").lower().replace("ё", "е")
    return re.sub(r"[^0-9a-zа-я№]", "", s)


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def parse_tab(v) -> str:
    """Табельный номер: строка «1003», число 1003 или 1003.0."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else str(v)
    s = str(v).strip()
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".")[0]
    return s


_EXCEL_EPOCH = date(1899, 12, 30)


def parse_date(v):
    """-> (date | None, ошибка: '' | 'empty' | 'bad')."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, "empty"
    if isinstance(v, datetime):
        return v.date(), ""
    if isinstance(v, date):
        return v, ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 1 <= v < 2958466:
            return _EXCEL_EPOCH + timedelta(days=int(v)), ""
        return None, "bad"
    s = str(v).strip()
    s = re.sub(r"\s+\d{1,2}:\d{2}(:\d{2})?$", "", s)  # «12.12.2026 0:00:00»
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date(), ""
        except ValueError:
            pass
    return None, "bad"


def _find_header(rows: list[tuple]) -> int | None:
    for i, r in enumerate(rows[:50]):
        for c in r:
            if _norm(c) in COLUMNS["ext_id"][1]:
                return i
    return None


def _map_columns(header: tuple) -> dict[str, int]:
    cols: dict[str, int] = {}
    for idx, c in enumerate(header):
        n = _norm(c)
        if not n:
            continue
        for key, (_, aliases) in COLUMNS.items():
            if key not in cols and n in aliases:
                cols[key] = idx
                break
    return cols


def _find_sheet(wb, name: str):
    want = _norm(name)
    for ws in wb.worksheets:
        if _norm(ws.title) == want:
            return ws
    return None


def _rota_date_from(filename: str, title_rows: list[tuple]) -> date | None:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", filename or "")
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            pass
    for r in title_rows:
        for c in r:
            m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", str(c or ""))
            if m:
                try:
                    return date(int(m[3]), int(m[2]), int(m[1]))
                except ValueError:
                    pass
    return None


def parse_workbook(content: bytes, filename: str = "") -> dict:
    """-> {rota_date, sheet_errors:[{sheet, message}], rows:[row]}.
    row: {sheet, row_no, ext_id, full_name, gender, department, position, shift, camp, note,
          date_from, date_to (date|None), date_from_err, date_to_err, raw_date_from, raw_date_to}"""
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception:
        return {"rota_date": _rota_date_from(filename, []), "rows": [],
                "sheet_errors": [{"sheet": "", "message": "Файл не читается как книга Excel .xlsx"}]}
    sheet_errors, rows, title_rows = [], [], []
    for sheet in (SHEET_IN, SHEET_OUT):
        ws = _find_sheet(wb, sheet)
        if ws is None:
            sheet_errors.append({"sheet": sheet, "message": f"В книге нет листа «{sheet}»"})
            continue
        data = [tuple(r) for r in ws.iter_rows(values_only=True)]
        h = _find_header(data)
        if h is None:
            sheet_errors.append({"sheet": sheet,
                                 "message": f"На листе «{sheet}» не найдена строка заголовков с колонкой «Таб. №»"})
            continue
        title_rows.extend(data[:h])
        cols = _map_columns(data[h])
        for key in REQUIRED:
            if key not in cols:
                sheet_errors.append({"sheet": sheet, "message": f"На листе «{sheet}» нет колонки «{FIELD_TITLE[key]}»"})

        def cell(r, key):
            i = cols.get(key)
            return r[i] if i is not None and i < len(r) else None

        for i, r in enumerate(data[h + 1:], start=h + 2):
            main = [cell(r, k) for k in ("ext_id", "full_name", "date_from", "date_to", "gender", "camp")]
            if all(_text(v) == "" for v in main):
                continue  # пустая или итоговая строка
            d1, e1 = parse_date(cell(r, "date_from"))
            d2, e2 = parse_date(cell(r, "date_to"))
            rows.append({
                "sheet": sheet, "row_no": i, "ext_id": parse_tab(cell(r, "ext_id")),
                "full_name": _text(cell(r, "full_name")), "gender": _text(cell(r, "gender")),
                "department": _text(cell(r, "department")), "position": _text(cell(r, "position")),
                "shift": _text(cell(r, "shift")), "camp": _text(cell(r, "camp")), "note": _text(cell(r, "note")),
                "date_from": d1, "date_to": d2, "date_from_err": e1, "date_to_err": e2,
                "raw_date_from": _text(cell(r, "date_from")), "raw_date_to": _text(cell(r, "date_to")),
            })
    try:
        wb.close()
    except Exception:
        pass
    rota = _rota_date_from(filename, title_rows)
    if rota is None:
        ds = [r["date_from"] for r in rows if r["sheet"] == SHEET_IN and r["date_from"]]
        rota = max(set(ds), key=ds.count) if ds else None
    return {"rota_date": rota, "sheet_errors": sheet_errors, "rows": rows}


# --------------------------------------------------------------------------- проверки


def _err(field: str, message: str, code: str, blocking: bool = True) -> dict:
    return {"field": field, "message": message, "code": code, "blocking": blocking}


def match_camp(value: str, camps: dict[str, int]) -> int | None:
    """Лагерь по справочнику: точное совпадение без учёта регистра, либо однозначное сокращение
    («Пионерский» -> «Пионерский лагерь», «2700» -> «Лагерь 2700»)."""
    n = _norm(value)
    if not n:
        return None
    exact = [cid for name, cid in camps.items() if _norm(name) == n]
    if exact:
        return exact[0]
    part = [cid for name, cid in camps.items() if n in _norm(name) and len(n) >= 4]
    return part[0] if len(part) == 1 else None


def norm_gender(v: str) -> str | None:
    n = _norm(v)
    if n in ("м", "муж", "мужской", "m"):
        return "М"
    if n in ("ж", "жен", "женский", "f"):
        return "Ж"
    return None


def norm_shift(v: str) -> str | None:
    n = _norm(v)
    for s in SHIFTS:
        if n == _norm(s):
            return s
    return None


def _overlap(a1, a2, b1, b2) -> bool:
    return a1 < b2 and b1 < a2


def validate(rows: list[dict], camps: dict[str, int], directory: dict[str, dict]) -> None:
    """Проверки X06, X07, X09, X11–X17. Дописывает в каждую строку errors, warnings, is_new и
    нормализованные значения (gender, shift, camp, camp_id), подставляя данные справочника для пустых полей.
    directory: ext_id -> {full_name, gender, department, position, shift, camp_id, camp, source}."""
    camp_name = {cid: name for name, cid in camps.items()}
    for r in rows:
        errs: list[dict] = []
        r["warnings"] = []
        p = directory.get(r["ext_id"]) if r["ext_id"] else None
        r["is_new"] = bool(r["ext_id"]) and (p is None or p.get("source") == "excel")
        r["person_known"] = p is not None
        if not r["ext_id"]:
            errs.append(_err("Таб. №", "Не заполнено поле «Таб. №»", "X06"))
        # пустые поля известного сотрудника берём из справочника
        if p:
            for k in ("full_name", "department", "position"):
                if not r[k]:
                    r[k] = p.get(k) or ""
        if not r["full_name"]:
            errs.append(_err("ФИО", "Не заполнено поле «ФИО»", "X09"))
        # пол
        if r["gender"]:
            g = norm_gender(r["gender"])
            if g is None:
                errs.append(_err("Пол", f"Недопустимое значение поля «Пол»: «{r['gender']}». Укажите М или Ж", "X13"))
            else:
                r["gender"] = g
        elif p and p.get("gender"):
            r["gender"] = p["gender"]
        else:
            errs.append(_err("Пол", "Не заполнено поле «Пол»: укажите М или Ж", "X13"))
        # смена
        if r["shift"]:
            s = norm_shift(r["shift"])
            if s is None:
                errs.append(_err("Смена", "Неизвестная смена", "X12"))
            else:
                r["shift"] = s
        elif p and p.get("shift"):
            r["shift"] = p["shift"]
        else:
            errs.append(_err("Смена", "Неизвестная смена", "X12"))
        # лагерь
        r["camp_id"] = None
        if r["camp"]:
            cid = match_camp(r["camp"], camps)
            if cid is None:
                errs.append(_err("Лагерь", "Неизвестный лагерь", "X11"))
            else:
                r["camp_id"], r["camp"] = cid, camp_name[cid]
        elif p and p.get("camp_id"):
            r["camp_id"], r["camp"] = p["camp_id"], camp_name.get(p["camp_id"], "")
        else:
            errs.append(_err("Лагерь", "Неизвестный лагерь", "X11"))
        # даты
        for key in ("date_from", "date_to"):
            title = FIELD_TITLE[key]
            e = r[f"{key}_err"]
            if e == "empty":
                errs.append(_err(title, f"Не заполнено поле «{title}»", "X14"))
            elif e == "bad":
                errs.append(_err(title, f"Поле «{title}»: значение «{r['raw_' + key]}» не читается как дата", "X14"))
        if r["date_from"] and r["date_to"] and r["date_to"] <= r["date_from"]:
            errs.append(_err("Дата выезда", "Проверьте даты заезда и выезда", "X07"))
        r["errors"] = errs

    # X15: повтор номера на одном листе для того же (пересекающегося) периода
    by_sheet: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        if r["ext_id"]:
            by_sheet[(r["sheet"], r["ext_id"])].append(r)
    for (sheet, ext_id), group in by_sheet.items():
        if len(group) < 2:
            continue
        for r in group:
            dups = []
            for o in group:
                if o is r:
                    continue
                if (r["date_from"] and r["date_to"] and o["date_from"] and o["date_to"]
                        and not _overlap(r["date_from"], r["date_to"], o["date_from"], o["date_to"])):
                    continue
                dups.append(o["row_no"])
            if dups:
                nums = ", ".join(str(n) for n in sorted(dups + [r["row_no"]]))
                r["errors"].append(_err("Таб. №", f"Дубль: табельный номер {ext_id} повторяется на листе «{sheet}» "
                                                  f"в строках {nums}", "X15"))

    # X16, X17: номер на обоих листах
    ins = defaultdict(list)
    outs = defaultdict(list)
    for r in rows:
        if r["ext_id"]:
            (ins if r["sheet"] == SHEET_IN else outs)[r["ext_id"]].append(r)
    for ext_id in set(ins) & set(outs):
        for a in ins[ext_id]:
            for b in outs[ext_id]:
                msg = (f"Табельный номер {ext_id} есть на обоих листах: «{SHEET_IN}», строка {a['row_no']}; "
                       f"«{SHEET_OUT}», строка {b['row_no']}")
                a["warnings"].append({"message": msg, "rows": [a["row_no"], b["row_no"]], "code": "X16"})
                b["warnings"].append({"message": msg, "rows": [a["row_no"], b["row_no"]], "code": "X16"})
                if (a["date_from"] and a["date_to"] and b["date_from"] and b["date_to"]
                        and _overlap(a["date_from"], a["date_to"], b["date_from"], b["date_to"])):
                    m2 = (f"Периоды проживания пересекаются: «{SHEET_IN}», строка {a['row_no']} "
                          f"({a['date_from']:%d.%m.%Y}–{a['date_to']:%d.%m.%Y}) и «{SHEET_OUT}», строка {b['row_no']} "
                          f"({b['date_from']:%d.%m.%Y}–{b['date_to']:%d.%m.%Y}). Исправьте даты")
                    a["errors"].append(_err("Дата заезда", m2, "X17"))
                    b["errors"].append(_err("Дата выезда", m2, "X17"))
    for r in rows:
        r["blocking"] = any(e["blocking"] for e in r["errors"])
