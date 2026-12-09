"""Самопроверка на четырёх сценариях (ТЗ, стр. 15: J01–J04) и приёмка A01/A02.

Запуск из каталога проекта (или из каталога релиза):
    python tests.py            # J01–J04 и все 16 книг (A01, A02, контрольный заезд)
    python tests.py --quick    # только J01–J04

Работает на отдельной тестовой базе var/tests.db (гонка J04 — var/tests_race.db); рабочая база
var/jeruy.db не открывается. Другую тестовую базу можно задать переменной TESTS_DATABASE_URL.
По каждому сценарию печатается результат; при любом нарушении код возврата 1.
"""
import os
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Комплект релиза: зависимости лежат в vendor/ рядом с tests.py. Подключаем их и для дочерних процессов (J04).
_paths = [str(ROOT)]
if (ROOT / "vendor").is_dir():
    _paths.insert(0, str(ROOT / "vendor"))
for _p in reversed(_paths):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ["PYTHONPATH"] = os.pathsep.join(_paths + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep)
                                                     if p and p not in _paths])
os.environ["PYTHONNOUSERSITE"] = "1"

TEST_DB = os.environ.get("TESTS_DATABASE_URL") or f"sqlite:///{(ROOT / 'var' / 'tests.db').as_posix()}"
RACE_DB = f"sqlite:///{(ROOT / 'var' / 'tests_race.db').as_posix()}"
os.environ["DATABASE_URL"] = TEST_DB        # до импорта app: рабочая база не используется
os.environ["JERUY_TODAY"] = "2026-12-10"    # исходное состояние — утро 10.12.2026

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from collections import Counter  # noqa: E402
from datetime import date  # noqa: E402

from app import config, db, seed  # noqa: E402
from app import models  # noqa: E402,F401

db.configure(TEST_DB)

from app.housing import service as svc  # noqa: E402
from app.housing.audit import run_audit  # noqa: E402
from app.housing.engine import Planner, Req  # noqa: E402
from app.models import Person, Shortage, Stay  # noqa: E402

D = date.fromisoformat
PIO = "Пионерский лагерь"
RESULTS: list[tuple[str, int, int]] = []   # (сценарий, пройдено, нарушений)
_cur = {"name": "", "ok": 0, "fail": 0}


def check(name: str, cond, detail: str = "") -> bool:
    cond = bool(cond)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    _cur["ok" if cond else "fail"] += 1
    return cond


def scenario(title: str):
    def deco(fn):
        def run():
            print()
            print(title)
            _cur.update(name=title.split(":")[0], ok=0, fail=0)
            t0 = time.time()
            try:
                fn()
            except Exception as e:  # noqa: BLE001 — исключение тоже нарушение
                import traceback
                traceback.print_exc()
                check("Сценарий выполнен без исключений", False, repr(e))
            dt = time.time() - t0
            verdict = "ПРОЙДЕН" if _cur["fail"] == 0 else "НЕ ПРОЙДЕН"
            print(f"  Итог {_cur['name']}: {verdict} (проверок {_cur['ok'] + _cur['fail']}, "
                  f"нарушений {_cur['fail']}, {dt:.1f} с)")
            RESULTS.append((_cur["name"], _cur["ok"], _cur["fail"]))
        return run
    return deco


def excel_files() -> list[Path]:
    return sorted(config.EXCEL_DIR.glob("*.xlsx"))


def book(name: str) -> Path:
    return next(p for p in excel_files() if name in p.name)


def row_of(view: dict, ext_id: str, sheet: str = "arrivals") -> dict | None:
    return next((r for r in view[sheet] if r["ext_id"] == ext_id), None)


# =========================================================================== J01


@scenario("J01: три новичка одной смены на две допустимые койки, третья свободная — в комнате другой смены")
def j01():
    from app.housing.selfcheck import emp, make_book
    seed.reset(db.engine)
    d1, d2 = D("2026-12-12"), D("2026-12-27")
    with db.tx() as s:
        pl = Planner.load(s)
    pio = next(cid for cid, name in pl.camps.items() if name == PIO)
    probe = Req(ext_id="J01-0", d1=d1, d2=d2, full_name="Проба", camp_id=pio, shift="Дневная",
                department="ЗИФ", position="Аппаратчик")
    prof = pl.profile_of(probe)
    cands = [c["bed_code"] for c in pl.candidates(probe)]
    print(f"      Профиль новичка «ЗИФ / Аппаратчик», дневная смена: корпус {prof.building}; "
          f"допустимые свободные койки на {d1:%d.%m}–{d2:%d.%m}: {', '.join(cands)}")
    rooms: dict[str, list[str]] = {}
    for c in cands:
        rooms.setdefault(pl.beds[c].room, []).append(c)
    # Комната «другой смены»: в одну её койку селим синтетического жильца ночной смены, вторая остаётся свободной.
    night_room = next((r for r, b in sorted(rooms.items(), reverse=True) if len(b) >= 2), None)
    if not check("Исходные данные: в профильном корпусе есть комната с двумя свободными койками",
                 prof.building and night_room, str(rooms)):
        return
    night_bed, third_bed = rooms[night_room][0], rooms[night_room][1]
    allowed = [c for c in cands if pl.beds[c].room != night_room]
    fill = allowed[2:]          # лишние допустимые койки занимаем синтетическими проживаниями
    allowed = allowed[:2]
    if not check("Исходные данные: вне этой комнаты есть минимум две допустимые койки", len(allowed) == 2,
                 str(cands)):
        return
    with db.tx() as s:
        def filler(ext_id, shift):
            p = Person(kind="employee", ext_id=ext_id, full_name=f"Синтетический жилец {ext_id}", gender="М",
                       department="Тест J01", position="Тест", category=None, camp_id=pio, shift=shift,
                       source="directory")
            s.add(p)
            s.flush()
            return p.id
        s.add(Stay(person_id=filler("J01-N", "Ночная"), bed_code=night_bed, date_from=D("2026-12-10"),
                   date_to=D("2027-01-10"), method="free", status="active"))
        for i, b in enumerate(fill):
            s.add(Stay(person_id=filler(f"J01-D{i}", "Дневная"), bed_code=b, date_from=D("2026-12-10"),
                       date_to=D("2027-01-10"), method="free", status="active"))
    print(f"      Допустимые койки: {', '.join(allowed)}; в комнате {night_room} живёт ночная смена "
          f"({night_bed}), свободна {third_bed}" + (f"; занято синтетически: {', '.join(fill)}" if fill else ""))

    newcomers = [emp(f"990{i}", f"Новичок J01 {i}", "М", "ЗИФ", "Аппаратчик", "Дневная", PIO,
                     d1.strftime("%d.%m.%Y"), d2.strftime("%d.%m.%Y")) for i in (1, 2, 3)]
    v = svc.create_import(make_book(newcomers, []), "Вахта_2026-12-12.xlsx")
    bid = v["batch"]["id"]
    check("Книга разобрана без ошибок", v["batch"]["counts"]["errors"] == 0 and not v["batch"]["sheet_errors"],
          str(v["batch"]["sheet_errors"]))
    v = svc.allocate_batch(bid)
    rows = [row_of(v, f"990{i}") for i in (1, 2, 3)]
    for r in rows:
        print(f"      № {r['ext_id']}: {r['status_label']} {r['bed_code'] or ''} {r['reason']}".rstrip())
    got = [r for r in rows if r["status"] == "assigned"]
    short = [r for r in rows if r["status"] == "shortage"]
    check("Двое заселены на допустимые койки профильного корпуса",
          len(got) == 2 and sorted(r["bed_code"] for r in got) == sorted(allowed), str([r["bed_code"] for r in got]))
    check("Третий — «Не хватило мест»", len(short) == 1 and short[0]["status_label"] == "Не хватило мест",
          str([(r["status"], r["status_label"]) for r in rows]))
    if short:
        r3 = short[0]
        check("Причина конкретная: корпус и ночная смена в комнате со свободной койкой",
              r3["reason"].startswith(f"В {prof.building} ") and "ночная смена" in r3["reason"], r3["reason"])
        check("Свободная койка в комнате другой смены не выдана", r3["bed_code"] is None
              and all(r["bed_code"] != third_bed for r in rows))
        with db.tx() as s:
            pl2 = Planner.load(s)
        req3 = Req(ext_id=r3["ext_id"], d1=d1, d2=d2, full_name=r3["full_name"], camp_id=pio, shift="Дневная",
                   department="ЗИФ", position="Аппаратчик")
        for r in got:
            pl2.add_stay(Req(ext_id=r["ext_id"], d1=d1, d2=d2, camp_id=pio, shift="Дневная"), r["bed_code"])
        oop = [c for c in pl2.candidates(req3, include_out_of_profile=True) if c["out_of_profile"]]
        check("Предложение вне профиля существует, но не применено автоматически",
              bool(oop) and "только по решению коменданта" in r3["reason"] and not r3["out_of_profile"],
              f"вне профиля {len(oop)}; {r3['reason']}")
    check("Никто не заселён вне профиля автоматически", not any(r["out_of_profile"] for r in got))
    check("Аудит плана без нарушений", v["audit"] and v["audit"]["ok"], str(v["audit"]))
    v = svc.save_batch(bid)
    check("План сохранён", v["batch"]["status"] == "saved")
    with db.tx() as s:
        shs = [x for x in svc.list_shortages(s) if x["ext_id"] in ("9901", "9902", "9903")]
        st3 = s.query(Stay).join(Person, Person.id == Stay.person_id).filter(
            Person.ext_id.in_([r["ext_id"] for r in short]), Stay.status == "active").count()
    check("Нехватка сохранена в списке с табельным номером и причиной",
          len(shs) == 1 and shs[0]["reason"] and short and shs[0]["ext_id"] == short[0]["ext_id"], str(shs))
    check("У третьего нет проживания в базе", st3 == 0, str(st3))


# =========================================================================== J02


@scenario("J02: ремонт комнаты с жильцом, будущим заездом и закреплённой парой; откат; сбой в середине")
def j02():
    from app.housing.repairs_selfcheck import run_j02
    passed = run_j02(check)
    check("run_j02 вернул успех", passed)


# =========================================================================== J03


@scenario("J03: на женском этаже П3 одна допустимая койка — сотрудница раньше гостьи")
def j03():
    seed.reset(db.engine)
    d1, d2 = D("2026-12-20"), D("2027-01-04")
    with db.tx() as s:
        pl = Planner.load(s)
    fem = sorted((b for b in pl.beds.values() if b.female_floor and not pl.pins_by_bed.get(b.code)
                  and not pl.on_repair(b.room, d1, d2) and not pl.bed_occupants(b.code, d1, d2)),
                 key=lambda b: b.code)
    if not check("Исходные данные: на женском этаже не менее двух свободных незакреплённых коек", len(fem) >= 2,
                 str(len(fem))):
        return
    camp = fem[0].camp_id

    def scenario_plan(free_n: int):
        with db.tx() as s:
            p = Planner.load(s)
        filler = Req(ext_id="J03-F", d1=d1, d2=d2, kind="guest", full_name="Заглушка", gender="Ж", camp_id=camp)
        for b in fem[free_n:]:
            p.add_stay(filler, b.code)
        guest = Req(ext_id="J03-G", d1=d1, d2=d2, kind="guest", full_name="Гостья", gender="Ж", camp_id=camp,
                    order=0)
        worker = Req(ext_id="J03-W", d1=d1, d2=d2, kind="employee", full_name="Сотрудница", gender="Ж",
                     camp_id=camp, shift="Дневная", department="Хозслужба", position="Горничная", order=1)
        return p, p.allocate([guest, worker])   # гостья в плане первой — приоритет всё равно у сотрудницы

    p, (g, w) = scenario_plan(1)
    print(f"      Одна койка ({fem[0].code}): сотрудница — {w.status} {w.bed or ''}; гостья — {g.status}: {g.reason}")
    check("Койку получает сотрудница", w.status == "assigned" and w.bed == fem[0].code, str(w))
    check("Гостья — «Не хватило мест» с причиной", g.status == "shortage" and g.bed is None and bool(g.reason),
          g.reason)
    p, (g, w) = scenario_plan(2)
    print(f"      Две койки: сотрудница — {w.bed}; гостья — {g.bed}")
    check("При двух койках обе получают места на женском этаже",
          all(r.status == "assigned" and p.beds[r.bed].female_floor for r in (g, w)) and g.bed != w.bed,
          str([(r.status, r.bed) for r in (g, w)]))
    with db.tx() as s:
        n = s.query(Stay).filter(Stay.bed_code.in_([b.code for b in fem[:2]]), Stay.status == "active",
                                 Stay.date_from < d2, Stay.date_to > d1).count()
    check("План не подтверждён — в базе ничего не записано", n == 0, str(n))


# =========================================================================== J04


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


@scenario("J04: 50 разных сотрудников одновременно на последнее место занятия (13 из 14)")
def j04():
    from app.sport.race import run_race
    r = run_race(port=free_port(), db_url=RACE_DB, n=50, prefilled=13)
    check("Успешна одна запись", r["success"] == 1, str(r))
    check("49 получили отказ «Мест нет»", r["full"] == 49 and not r["other"], str(r["other"]))
    check("В базе 14 уникальных участников", r["rows"] == 14 and r["unique"] == 14 and r["counter"] == 14, str(r))
    check("Свободных мест 0", r["remaining"] == 0, str(r["remaining"]))
    check("Лимит занятия 14", r["capacity"] == 14, str(r["capacity"]))


# =========================================================================== A01/A02


@scenario("A01/A02: 16 книг из data/excel по порядку дат, аудит после каждой; контрольный заезд")
def acceptance():
    seed.reset(db.engine)
    v = svc.allocate_batch(svc.create_import(book("2026-12-12").read_bytes(), book("2026-12-12").name)["batch"]["id"])
    r = row_of(v, "1003")
    check("Контрольный заезд: № 1003 → П1-201-2", r and r["bed_code"] == "П1-201-2", r and f"{r['bed_code']} "
          f"{r['reason']}")

    seed.reset(db.engine)
    files = excel_files()
    check("В data/excel 16 книг", len(files) == 16, str(len(files)))
    tot = Counter()
    print(f"      {'Книга':26} {'Заезд':>5} {'Назн.':>5} {'Нехв.':>5} {'Уточн.':>6} {'Ошиб.':>5} {'Аудит':>6}")
    for p in files:
        v = svc.create_import(p.read_bytes(), p.name)
        bid = v["batch"]["id"]
        try:
            v = svc.save_batch(bid)
            saved = True
        except svc.ApiError as e:
            saved = False
            print(f"      {p.name}: {e.detail}")
            for ch in e.extra.get("audit", {}).get("checks", []):
                for x in ch["violations"][:3]:
                    print(f"        правило {x['rule']}: {x['who']} {x['bed']} {x['date']} {x['message']}")
            with db.tx() as s:
                v = svc.get_import(s, bid)
        c = v["batch"]["counts"]
        no_outcome = [r["ext_id"] for r in v["arrivals"]
                      if r["status"] not in ("assigned", "shortage", "clarify", "error")
                      or (r["status"] != "assigned" and not r["reason"])]
        audit = v["audit"] or {}
        checks = audit.get("checks", [])
        print(f"      {p.name:26} {c['arrivals']:5} {c['assigned']:5} {c['shortage']:5} {c['clarify']:6} "
              f"{c['errors']:5} {'ок' if audit.get('ok') else 'НАРУШ':>6}")
        tot.update({k: c[k] for k in ("arrivals", "assigned", "shortage", "clarify", "errors")})
        check(f"{p.name}: сохранено, аудит по всем правилам без нарушений, у каждой строки «Заезда» есть исход",
              saved and audit.get("ok") and len(checks) >= 6 and all("ok" in ch for ch in checks) and not no_outcome,
              f"saved={saved} audit={audit.get('ok')} правил={len(checks)} без исхода={no_outcome[:5]}")
    print(f"      {'Итого':26} {tot['arrivals']:5} {tot['assigned']:5} {tot['shortage']:5} {tot['clarify']:6} "
          f"{tot['errors']:5}")
    with db.tx() as s:
        a = run_audit(Planner.load(s))
        sh = s.query(Shortage).filter(Shortage.status == "open").count()
    print(f"      Открытых записей «Не хватило мест» / «Уточнить профиль»: {sh}")
    check("Итоговый аудит всей базы без нарушений", a["ok"], str([(c["rule"], c["count"]) for c in a["checks"]]))


# =========================================================================== запуск


def main() -> int:
    quick = "--quick" in sys.argv[1:]
    print(f"Python {sys.version.split()[0]} ({sys.executable})")
    print(f"Тестовая база: {TEST_DB}; гонка J04: {RACE_DB}; сегодня: {config.today()}")
    t0 = time.time()
    for fn in (j01, j02, j03, j04):
        fn()
    if quick:
        print("\nA01/A02 пропущены (--quick)")
    else:
        acceptance()
    print()
    print("Сводка:")
    for name, okn, fail in RESULTS:
        print(f"  {name:8} {'ПРОЙДЕН' if fail == 0 else 'НЕ ПРОЙДЕН':10} проверок {okn + fail}, нарушений {fail}")
    failed = [n for n, _, f in RESULTS if f]
    print(f"Время: {time.time() - t0:.0f} с")
    if failed:
        print(f"НЕ ПРОЙДЕНО: {', '.join(failed)}")
        return 1
    print("Все сценарии пройдены")
    return 0


if __name__ == "__main__":
    sys.exit(main())
