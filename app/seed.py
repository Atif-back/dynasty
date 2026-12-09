"""Загрузка исходных материалов кейса: состояние на утро 10.12.2026."""
import csv
import unicodedata
from datetime import date, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from . import config
from .db import Base
from .models import (Bed, BedPin, Building, Camp, GuestBooking, Person, Room, RoomRepair,
                     SportFacility, SportSlot, Stay)

BUILDING_PURPOSE = {
    "П1": "Инженеры и руководители",
    "П2": "Фабрика, энергетика, ремонт",
    "П3": "Транспорт, хозслужба; 2-й этаж женский",
    "П4": "Гости и подрядчики",
    "Л1": "Рудник, дневная смена",
    "Л2": "Рудник, ночная смена",
}
WEEKDAYS = {"Пн": 0, "Вт": 1, "Ср": 2, "Чт": 3, "Пт": 4, "Сб": 5, "Вс": 6}
REPAIR_OPEN_FROM = date(2000, 1, 1)


def parse_date(s: str) -> date:
    return datetime.strptime(s.strip(), "%d.%m.%Y").date()


def _read(seed_dir: Path, prefix: str) -> list[dict]:
    for p in seed_dir.iterdir():
        if unicodedata.normalize("NFC", p.name).startswith(prefix) and p.suffix == ".csv":
            with open(p, encoding="utf-8-sig", newline="") as f:
                return [{k.strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f, delimiter=";")]
    raise FileNotFoundError(f"В {seed_dir} нет файла «{prefix}*.csv»")


def is_empty(db: Session) -> bool:
    return db.query(Camp).first() is None


def reset(engine) -> None:
    """Вернуть базу к исходному состоянию на утро 10.12.2026."""
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        load(db)
        db.commit()


def load(db: Session, seed_dir: Path | None = None) -> None:
    seed_dir = Path(seed_dir or config.SEED_DIR)
    camps: dict[str, Camp] = {}

    def camp(name: str) -> Camp:
        if name not in camps:
            camps[name] = Camp(name=name, arrival_time=config.DEFAULT_ARRIVAL_TIME,
                               departure_time=config.DEFAULT_DEPARTURE_TIME)
            db.add(camps[name])
            db.flush()
        return camps[name]

    buildings: set[str] = set()
    for r in _read(seed_dir, "комнаты"):
        c = camp(r["Лагерь"])
        if r["Корпус"] not in buildings:
            buildings.add(r["Корпус"])
            db.add(Building(code=r["Корпус"], camp_id=c.id, purpose=BUILDING_PURPOSE.get(r["Корпус"], "")))
        repair = r["Статус"].lower() != "работает"
        db.add(Room(code=r["Комната"], building_code=r["Корпус"], camp_id=c.id, floor=int(r["Этаж"]),
                    capacity=int(r["Мест"]), female_floor=r["Женский этаж"].lower() == "да",
                    status="repair" if repair else "working"))
        if repair:
            db.add(RoomRepair(room_code=r["Комната"], date_from=REPAIR_OPEN_FROM, date_to=None))
    db.flush()

    people: dict[str, Person] = {}
    for r in _read(seed_dir, "сотрудники"):
        p = Person(kind="employee", ext_id=r["Таб. №"], full_name=r["ФИО"], gender=r["Пол"],
                   department=r["Подразделение"], position=r["Должность"], category=r["Категория"] or None,
                   camp_id=camp(r["Лагерь"]).id, shift=r["Смена"], rota_group=r["Вахтовая группа"],
                   partner_ext_id=r["Сменщик (таб. №)"] or None, source="directory")
        people[p.ext_id] = p
        db.add(p)
    db.flush()

    pinned_bed: dict[str, str] = {}
    for r in _read(seed_dir, "койко_места"):
        db.add(Bed(code=r["Койко-место"], room_code=r["Комната"], building_code=r["Корпус"],
                   camp_id=camp(r["Лагерь"]).id))
        for col in ("Закреплено за (таб. №)", "Сменщик (таб. №)"):
            if r[col] and r[col] in people:
                pinned_bed[r[col]] = r["Койко-место"]
    db.flush()
    for ext_id, bed in pinned_bed.items():
        db.add(BedPin(bed_code=bed, person_id=people[ext_id].id))

    guest_camp = db.get(Building, config.GUEST_BUILDING).camp_id
    bookings = _read(seed_dir, "гости")
    for r in bookings:
        if r["ID"] not in people:
            g = Person(kind="guest", ext_id=r["ID"], full_name=r["ФИО"], gender=r["Пол"],
                       organization=r["Организация"], purpose=r["Цель"], camp_id=guest_camp, source="booking")
            people[g.ext_id] = g
            db.add(g)
    db.flush()

    stays: dict[tuple, Stay] = {}
    for r in _read(seed_dir, "заселение"):
        ext_id = r["Таб. № / ID"]
        p = people.get(ext_id)
        if p is None:  # гость без брони
            p = Person(kind="guest" if r["Кто"] == "Гость" else "employee", ext_id=ext_id, full_name=r["ФИО"],
                       gender="М", camp_id=camp(r["Лагерь"]).id, source="directory")
            people[ext_id] = p
            db.add(p)
            db.flush()
        s = Stay(person_id=p.id, bed_code=r["Койко-место"], date_from=parse_date(r["Заехал"]),
                 date_to=parse_date(r["Плановый выезд"]),
                 method="pinned" if pinned_bed.get(ext_id) == r["Койко-место"] else "free")
        stays[(ext_id, s.date_from, s.date_to)] = s
        db.add(s)
    db.flush()

    for r in bookings:
        d1, d2 = parse_date(r["Дата заезда"]), parse_date(r["Дата выезда"])
        s = stays.get((r["ID"], d1, d2))  # R14, A07: уже заселённый гость — одна койка
        db.add(GuestBooking(person_id=people[r["ID"]].id, date_from=d1, date_to=d2,
                            status="placed" if s else "new", stay_id=s.id if s else None))

    facilities: dict[tuple, SportFacility] = {}
    for r in _read(seed_dir, "спорт_объекты"):
        f = SportFacility(name=r["Объект"], camp_id=camp(r["Лагерь"]).id,
                          capacity=int(r["Мест на одно занятие"]), instructor_name=r["Инструктор"])
        facilities[(r["Объект"], r["Лагерь"])] = f
        db.add(f)
    db.flush()
    for r in _read(seed_dir, "спорт_расписание"):
        db.add(SportSlot(facility_id=facilities[(r["Объект"], r["Лагерь"])].id, weekday=WEEKDAYS[r["День"]],
                         start=r["Начало"], end=r["Конец"], kind=r["Тип"]))
    db.flush()
