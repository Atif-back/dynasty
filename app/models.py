"""Схема данных. Общая для расселения и спорта — менять только согласованно.

Ключевые соглашения
- Период проживания — полуинтервал [date_from, date_to): в день выезда койка уже свободна
  для следующего заезда (R07). Два проживания пересекаются, если a.from < b.to и b.from < a.to.
- Person.ext_id — табельный номер сотрудника («1004») или ID гостя («Г-003»).
- Активные проживания: Stay.status == 'active'. Отменённые/заменённые — 'cancelled' (история).
"""
from datetime import date, datetime

from sqlalchemy import (JSON, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> datetime:
    return datetime.now()


class Camp(Base):
    __tablename__ = "camp"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)        # «Пионерский лагерь», «Лагерь 2700»
    arrival_time: Mapped[str] = mapped_column(String(5), default="12:00")    # V07
    departure_time: Mapped[str] = mapped_column(String(5), default="12:00")  # V07


class Building(Base):
    __tablename__ = "building"
    code: Mapped[str] = mapped_column(String(10), primary_key=True)    # П1..П4, Л1, Л2
    camp_id: Mapped[int] = mapped_column(ForeignKey("camp.id"))
    purpose: Mapped[str] = mapped_column(String(200), default="")      # «Кто живёт» из приложения 1


class Room(Base):
    __tablename__ = "room"
    code: Mapped[str] = mapped_column(String(20), primary_key=True)    # П1-201
    building_code: Mapped[str] = mapped_column(ForeignKey("building.code"), index=True)
    camp_id: Mapped[int] = mapped_column(ForeignKey("camp.id"), index=True)
    floor: Mapped[int] = mapped_column(Integer)
    capacity: Mapped[int] = mapped_column(Integer)
    female_floor: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="working")  # working | repair (исходный статус)
    beds: Mapped[list["Bed"]] = relationship(back_populates="room")


class RoomRepair(Base):
    """Период ремонта комнаты. date_to = NULL — ремонт без даты окончания (M01).
    Комната недоступна в дни [date_from, date_to). Исходные «на ремонте» — запись с date_from=2000-01-01."""
    __tablename__ = "room_repair"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    room_code: Mapped[str] = mapped_column(ForeignKey("room.code"), index=True)
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("repair_plan.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Bed(Base):
    __tablename__ = "bed"
    code: Mapped[str] = mapped_column(String(24), primary_key=True)    # П1-201-2
    room_code: Mapped[str] = mapped_column(ForeignKey("room.code"), index=True)
    building_code: Mapped[str] = mapped_column(ForeignKey("building.code"), index=True)
    camp_id: Mapped[int] = mapped_column(ForeignKey("camp.id"), index=True)
    room: Mapped[Room] = relationship(back_populates="beds")


class Person(Base):
    __tablename__ = "person"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))                      # employee | guest
    ext_id: Mapped[str] = mapped_column(String(20), unique=True)       # таб. № или ID гостя
    full_name: Mapped[str] = mapped_column(String(200))
    gender: Mapped[str] = mapped_column(String(1))                     # М | Ж
    department: Mapped[str] = mapped_column(String(100), default="")
    position: Mapped[str] = mapped_column(String(100), default="")
    category: Mapped[str | None] = mapped_column(String(20), nullable=True)   # ИТР | Рабочий | None (новичок)
    camp_id: Mapped[int | None] = mapped_column(ForeignKey("camp.id"), nullable=True)
    shift: Mapped[str | None] = mapped_column(String(10), nullable=True)      # Дневная | Ночная
    rota_group: Mapped[str] = mapped_column(String(10), default="")
    partner_ext_id: Mapped[str | None] = mapped_column(String(20), nullable=True)  # сменщик
    organization: Mapped[str] = mapped_column(String(200), default="")  # для гостей
    purpose: Mapped[str] = mapped_column(String(200), default="")       # для гостей
    source: Mapped[str] = mapped_column(String(20), default="directory")  # directory | excel | booking
    # B11: профиль корпуса, уточнённый комендантом вручную (код корпуса) — перекрывает расчёт.
    profile_override: Mapped[str | None] = mapped_column(String(10), nullable=True)


class BedPin(Base):
    """Закрепление койки за сотрудником. У пары сменщиков — две строки с одной койкой (R08, R09)."""
    __tablename__ = "bed_pin"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bed_code: Mapped[str] = mapped_column(ForeignKey("bed.code"), index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), unique=True)


class ImportBatch(Base):
    """Одна загруженная кадровая книга. До «Сохранить назначения» — status='preview' (K04)."""
    __tablename__ = "import_batch"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    rota_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="preview")  # preview | saved | discarded
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    saved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sheet_errors: Mapped[list] = mapped_column(JSON, default=list)      # X05: отсутствующие листы и т. п.
    audit: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # A02: отчёт аудита
    rows: Mapped[list["ImportRow"]] = relationship(back_populates="batch", cascade="all, delete-orphan")


class ImportRow(Base):
    __tablename__ = "import_row"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("import_batch.id"), index=True)
    sheet: Mapped[str] = mapped_column(String(20))                     # Заезд | Выезд | Гость (бронь)
    row_no: Mapped[int] = mapped_column(Integer)                       # номер строки в Excel (с 1)
    ext_id: Mapped[str] = mapped_column(String(20), default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)             # разобранные поля строки
    errors: Mapped[list] = mapped_column(JSON, default=list)           # [{field, message, code, blocking}]
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    # Итог подбора: assigned | shortage | clarify | error | departure | pending
    status: Mapped[str] = mapped_column(String(20), default="pending")
    bed_code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    method: Mapped[str | None] = mapped_column(String(20), nullable=True)  # pinned | free | manual
    reason: Mapped[str] = mapped_column(Text, default="")
    batch: Mapped[ImportBatch] = relationship(back_populates="rows")


class Stay(Base):
    """Проживание человека на койке в период [date_from, date_to)."""
    __tablename__ = "stay"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    bed_code: Mapped[str] = mapped_column(ForeignKey("bed.code"), index=True)
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date] = mapped_column(Date)
    method: Mapped[str] = mapped_column(String(20), default="pinned")   # pinned | free | manual  (K12)
    status: Mapped[str] = mapped_column(String(20), default="active")   # active | cancelled
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batch.id"), nullable=True)
    out_of_profile: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)            # растёт при каждом изменении (M10)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
    person: Mapped[Person] = relationship()

    __table_args__ = (Index("ix_stay_bed_dates", "bed_code", "date_from", "date_to"),)


class Shortage(Base):
    """Запись «Не хватило мест» / «Уточнить профиль» (правило 6: не селим наугад)."""
    __tablename__ = "shortage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(20), default="shortage")   # shortage | clarify
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="open")     # open | resolved
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batch.id"), nullable=True)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("repair_plan.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    person: Mapped[Person] = relationship()


class GuestBooking(Base):
    __tablename__ = "guest_booking"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date] = mapped_column(Date)
    # new — ещё не размещена; placed — есть Stay; shortage — не хватило мест
    status: Mapped[str] = mapped_column(String(20), default="new")
    stay_id: Mapped[int | None] = mapped_column(ForeignKey("stay.id"), nullable=True)
    person: Mapped[Person] = relationship()

    __table_args__ = (UniqueConstraint("person_id", "date_from", "date_to", name="uq_guest_booking"),)  # R14


class RepairPlan(Base):
    __tablename__ = "repair_plan"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    room_code: Mapped[str] = mapped_column(ForeignKey("room.code"))
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="draft")    # draft | applied | rolled_back
    items: Mapped[list] = mapped_column(JSON, default=list)             # строки плана (M05)
    snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # состояние до применения (M09)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditLog(Base):
    """Журнал действий (F13): автор, время, сотрудник, прежняя и новая койки."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now)
    actor: Mapped[str] = mapped_column(String(100), default="")
    action: Mapped[str] = mapped_column(String(50))
    person_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    old_bed: Mapped[str | None] = mapped_column(String(24), nullable=True)
    new_bed: Mapped[str | None] = mapped_column(String(24), nullable=True)
    details: Mapped[str] = mapped_column(Text, default="")


# ---------------------------------------------------------------- спорт

class SportFacility(Base):
    __tablename__ = "sport_facility"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))                      # Фитнес-зал, Футбол, Волейбол
    camp_id: Mapped[int] = mapped_column(ForeignKey("camp.id"))
    capacity: Mapped[int] = mapped_column(Integer)
    instructor_name: Mapped[str] = mapped_column(String(200))


class SportSlot(Base):
    """Строка недельного расписания."""
    __tablename__ = "sport_slot"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    facility_id: Mapped[int] = mapped_column(ForeignKey("sport_facility.id"), index=True)
    weekday: Mapped[int] = mapped_column(Integer)                       # 0 = Пн … 6 = Вс
    start: Mapped[str] = mapped_column(String(5))                       # HH:MM
    end: Mapped[str] = mapped_column(String(5))
    kind: Mapped[str] = mapped_column(String(50), default="")           # Свободное посещение | Секция
    facility: Mapped[SportFacility] = relationship()


class SportSession(Base):
    """Счётчик занятых мест конкретного занятия (слот + дата). Место занимается атомарным
    UPDATE … SET booked = booked + 1 WHERE booked < capacity — одинаково на SQLite и PostgreSQL (S08, A04)."""
    __tablename__ = "sport_session"
    slot_id: Mapped[int] = mapped_column(ForeignKey("sport_slot.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    capacity: Mapped[int] = mapped_column(Integer)
    booked: Mapped[int] = mapped_column(Integer, default=0)


class SportBooking(Base):
    """Активная запись. Отмена удаляет строку (S10)."""
    __tablename__ = "sport_booking"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("sport_slot.id"), index=True)
    day: Mapped[date] = mapped_column(Date)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    attended: Mapped[bool] = mapped_column(Boolean, default=False)      # T03
    by_schedule: Mapped[bool] = mapped_column(Boolean, default=False)   # допуск «по графику» (V03)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    person: Mapped[Person] = relationship()
    slot: Mapped[SportSlot] = relationship()

    __table_args__ = (UniqueConstraint("slot_id", "day", "person_id", name="uq_sport_booking"),)  # S06
