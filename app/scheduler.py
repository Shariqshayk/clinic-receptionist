"""Scheduling engine.

All booking rules live here, NOT in the AI. The AI can only call these
functions, so it can never double-book, book outside hours, or invent slots.
"""
from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAX_BOOKING_DAYS_AHEAD = 30


def _parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _doctor_slots_for_day(doctor: models.Doctor, day: date) -> list[time]:
    """All theoretical slot start times for a doctor on a given day."""
    if DAY_KEYS[day.weekday()] not in doctor.work_days.split(","):
        return []
    start = _parse_hhmm(doctor.work_start)
    end = _parse_hhmm(doctor.work_end)
    step = timedelta(minutes=doctor.slot_minutes)
    slots, cursor = [], datetime.combine(day, start)
    day_end = datetime.combine(day, end)
    while cursor + step <= day_end:
        slots.append(cursor.time())
        cursor += step
    return slots


def get_availability(db: Session, day: date,
                     doctor_id: Optional[int] = None) -> list[dict]:
    """Free slots for one day, per doctor. Past slots (today) are excluded."""
    if day < date.today() or day > date.today() + timedelta(days=MAX_BOOKING_DAYS_AHEAD):
        return []

    q = db.query(models.Doctor).filter(models.Doctor.is_active)
    if doctor_id:
        q = q.filter(models.Doctor.id == doctor_id)
    doctors = q.all()

    now = datetime.now()
    out = []
    for doc in doctors:
        taken = {
            a.start_time
            for a in db.query(models.Appointment).filter(
                models.Appointment.doctor_id == doc.id,
                models.Appointment.date == day,
                models.Appointment.status == "confirmed",
            )
        }
        free = []
        for slot in _doctor_slots_for_day(doc, day):
            if slot in taken:
                continue
            if day == date.today() and datetime.combine(day, slot) <= now:
                continue
            free.append(slot.strftime("%H:%M"))
        if free:
            out.append({
                "doctor_id": doc.id,
                "doctor_name": doc.name,
                "speciality": doc.speciality,
                "slot_minutes": doc.slot_minutes,
                "free_slots": free,
            })
    return out


def get_or_create_patient(db: Session, phone: str,
                          name: Optional[str] = None) -> models.Patient:
    patient = db.query(models.Patient).filter_by(phone=phone).first()
    if not patient:
        patient = models.Patient(phone=phone, name=name)
        db.add(patient)
        db.commit()
        db.refresh(patient)
    elif name and not patient.name:
        patient.name = name
        db.commit()
    return patient


def book(db: Session, phone: str, patient_name: Optional[str],
         doctor_id: int, day: date, start: time,
         reason: Optional[str], via: str = "whatsapp") -> dict:
    doctor = db.get(models.Doctor, doctor_id)
    if not doctor or not doctor.is_active:
        return {"ok": False, "error": "Unknown doctor."}

    if start not in _doctor_slots_for_day(doctor, day):
        return {"ok": False, "error": "That time is outside the doctor's working hours."}
    if day == date.today() and datetime.combine(day, start) <= datetime.now():
        return {"ok": False, "error": "That time has already passed."}

    patient = get_or_create_patient(db, phone, patient_name)
    end = (datetime.combine(day, start)
           + timedelta(minutes=doctor.slot_minutes)).time()

    appt = models.Appointment(
        doctor_id=doctor.id, patient_id=patient.id, date=day,
        start_time=start, end_time=end, reason=reason, booked_via=via,
    )
    db.add(appt)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"ok": False, "error": "That slot was just taken. Please pick another."}
    db.refresh(appt)
    _log(db, "booked",
         f"{patient.name or phone} booked with {doctor.name} on "
         f"{day.isoformat()} at {start.strftime('%H:%M')}"
         + (f" — {reason}" if reason else ""))
    return {"ok": True, "appointment": appt.as_dict()}


def patient_appointments(db: Session, phone: str) -> list[dict]:
    patient = db.query(models.Patient).filter_by(phone=phone).first()
    if not patient:
        return []
    appts = (db.query(models.Appointment)
             .filter(models.Appointment.patient_id == patient.id,
                     models.Appointment.status == "confirmed",
                     models.Appointment.date >= date.today())
             .order_by(models.Appointment.date, models.Appointment.start_time)
             .all())
    return [a.as_dict() for a in appts]


def cancel(db: Session, appointment_id: int, by: str = "patient") -> dict:
    appt = db.get(models.Appointment, appointment_id)
    if not appt or appt.status != "confirmed":
        return {"ok": False, "error": "Appointment not found or already cancelled."}
    appt.status = "cancelled"
    db.commit()
    kind = "cancelled" if by == "patient" else "clinic_cancelled"
    _log(db, kind,
         f"Appointment for {appt.patient.name or appt.patient.phone} with "
         f"{appt.doctor.name} on {appt.date.isoformat()} at "
         f"{appt.start_time.strftime('%H:%M')} cancelled by {by}")
    return {"ok": True, "appointment": appt.as_dict()}


def reschedule(db: Session, appointment_id: int, new_day: date,
               new_start: time, by: str = "patient") -> dict:
    appt = db.get(models.Appointment, appointment_id)
    if not appt or appt.status != "confirmed":
        return {"ok": False, "error": "Appointment not found or already cancelled."}

    old = f"{appt.date.isoformat()} {appt.start_time.strftime('%H:%M')}"
    result = book(db, appt.patient.phone, appt.patient.name, appt.doctor_id,
                  new_day, new_start, appt.reason, via=appt.booked_via)
    if not result["ok"]:
        return result
    appt.status = "cancelled"
    db.commit()
    kind = "rescheduled" if by == "patient" else "clinic_moved"
    _log(db, kind,
         f"{appt.patient.name or appt.patient.phone}'s appointment with "
         f"{appt.doctor.name} moved from {old} to {new_day.isoformat()} "
         f"{new_start.strftime('%H:%M')} by {by}")
    return result


def _log(db: Session, kind: str, detail: str):
    db.add(models.ClinicEvent(kind=kind, detail=detail))
    db.commit()
