"""Database models: doctors, patients, appointments, conversation history."""
from datetime import datetime
from sqlalchemy import (Column, Integer, String, DateTime, Date, Time,
                        ForeignKey, Text, Boolean, UniqueConstraint)
from sqlalchemy.orm import relationship
from .database import Base


class Doctor(Base):
    __tablename__ = "doctors"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    speciality = Column(String, default="General Physician")
    # Working hours stored as "HH:MM" strings; days as comma list e.g. "mon,tue,wed"
    work_start = Column(String, default="09:00")
    work_end = Column(String, default="18:00")
    work_days = Column(String, default="mon,tue,wed,thu,fri,sat")
    slot_minutes = Column(Integer, default=20)
    is_active = Column(Boolean, default=True)

    appointments = relationship("Appointment", back_populates="doctor")


class Patient(Base):
    __tablename__ = "patients"

    id = Column(Integer, primary_key=True)
    phone = Column(String, unique=True, index=True, nullable=False)  # WhatsApp number
    name = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    appointments = relationship("Appointment", back_populates="patient")


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        # One booking per doctor per slot — the DB itself prevents double-booking
        UniqueConstraint("doctor_id", "date", "start_time",
                         name="uq_doctor_slot"),
    )

    id = Column(Integer, primary_key=True)
    doctor_id = Column(Integer, ForeignKey("doctors.id"), nullable=False)
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=False)
    date = Column(Date, nullable=False, index=True)
    start_time = Column(Time, nullable=False)
    end_time = Column(Time, nullable=False)
    reason = Column(String, nullable=True)
    status = Column(String, default="confirmed")  # confirmed | cancelled | completed
    booked_via = Column(String, default="whatsapp")  # whatsapp | clinic
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    doctor = relationship("Doctor", back_populates="appointments")
    patient = relationship("Patient", back_populates="appointments")

    def as_dict(self):
        return {
            "id": self.id,
            "doctor_id": self.doctor_id,
            "doctor_name": self.doctor.name if self.doctor else None,
            "patient_id": self.patient_id,
            "patient_name": self.patient.name if self.patient else None,
            "patient_phone": self.patient.phone if self.patient else None,
            "date": self.date.isoformat(),
            "start_time": self.start_time.strftime("%H:%M"),
            "end_time": self.end_time.strftime("%H:%M"),
            "reason": self.reason,
            "status": self.status,
            "booked_via": self.booked_via,
        }


class Message(Base):
    """Stored WhatsApp conversation history, per patient phone number."""
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True)
    phone = Column(String, index=True, nullable=False)
    role = Column(String, nullable=False)  # user | assistant
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ClinicEvent(Base):
    """Activity feed for the dashboard (bookings, cancellations, etc.)."""
    __tablename__ = "clinic_events"

    id = Column(Integer, primary_key=True)
    kind = Column(String, nullable=False)   # booked | cancelled | rescheduled | clinic_cancelled | clinic_moved
    detail = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    seen = Column(Boolean, default=False)
