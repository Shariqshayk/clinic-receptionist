"""FastAPI app: WhatsApp webhook + clinic dashboard API.

Run:  uvicorn app.main:app --reload --port 8000
Dashboard: http://localhost:8000/
"""
import os
from datetime import date, datetime, timedelta

from fastapi import FastAPI, Depends, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from . import ai_agent, models, scheduler, whatsapp
from .database import Base, engine, get_db

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Clinic AI Receptionist")
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])

FRONTEND = os.path.join(os.path.dirname(__file__), "..", "frontend", "index.html")


# ----------------------------------------------------------------------------
# Seed demo doctors on first run
# ----------------------------------------------------------------------------
@app.on_event("startup")
def seed():
    db = next(get_db())
    if db.query(models.Doctor).count() == 0:
        db.add_all([
            models.Doctor(name="Dr. Asha Mehta", speciality="General Physician",
                          work_start="09:00", work_end="13:00",
                          work_days="mon,tue,wed,thu,fri,sat", slot_minutes=20),
            models.Doctor(name="Dr. Rohan Kulkarni", speciality="Paediatrician",
                          work_start="16:00", work_end="20:00",
                          work_days="mon,tue,wed,thu,fri", slot_minutes=20),
        ])
        db.commit()


# ----------------------------------------------------------------------------
# WhatsApp webhook
# ----------------------------------------------------------------------------
@app.get("/webhook")
def verify_webhook(request: Request):
    """Meta calls this once to verify your webhook URL."""
    params = request.query_params
    if (params.get("hub.mode") == "subscribe"
            and params.get("hub.verify_token") == whatsapp.VERIFY_TOKEN):
        return PlainTextResponse(params.get("hub.challenge", ""))
    raise HTTPException(403, "Verification failed")


@app.post("/webhook")
async def receive_webhook(request: Request, db: Session = Depends(get_db)):
    payload = await request.json()
    for msg in whatsapp.parse_incoming(payload):
        reply = ai_agent.handle_message(db, msg["from"], msg["text"], msg["name"])
        await whatsapp.send_text(msg["from"], reply)
    return {"status": "ok"}


# ----------------------------------------------------------------------------
# Dev-only: simulate a patient message without WhatsApp credentials
# ----------------------------------------------------------------------------
class SimulateIn(BaseModel):
    phone: str
    text: str
    name: str | None = None


@app.post("/api/simulate")
def simulate(body: SimulateIn, db: Session = Depends(get_db)):
    reply = ai_agent.handle_message(db, body.phone, body.text, body.name)
    return {"reply": reply}


# ----------------------------------------------------------------------------
# Dashboard API
# ----------------------------------------------------------------------------
@app.get("/")
def dashboard():
    return FileResponse(FRONTEND)


@app.get("/api/overview")
def overview(db: Session = Depends(get_db)):
    today = date.today()
    appts = (db.query(models.Appointment)
             .filter(models.Appointment.date >= today)
             .order_by(models.Appointment.date, models.Appointment.start_time)
             .all())
    events = (db.query(models.ClinicEvent)
              .order_by(models.ClinicEvent.id.desc()).limit(25).all())
    doctors = db.query(models.Doctor).filter(models.Doctor.is_active).all()
    return {
        "today": today.isoformat(),
        "doctors": [{
            "id": d.id, "name": d.name, "speciality": d.speciality,
            "work_start": d.work_start, "work_end": d.work_end,
            "slot_minutes": d.slot_minutes,
        } for d in doctors],
        "appointments": [a.as_dict() for a in appts],
        "events": [{
            "id": e.id, "kind": e.kind, "detail": e.detail,
            "at": e.created_at.isoformat(),
        } for e in events],
    }


@app.get("/api/availability")
def availability(day: str = Query(...), doctor_id: int | None = None,
                 db: Session = Depends(get_db)):
    return scheduler.get_availability(db, date.fromisoformat(day), doctor_id)


class ClinicBookIn(BaseModel):
    phone: str
    patient_name: str
    doctor_id: int
    date: str
    start_time: str
    reason: str | None = None


@app.post("/api/appointments")
async def clinic_book(body: ClinicBookIn, db: Session = Depends(get_db)):
    result = scheduler.book(
        db, body.phone, body.patient_name, body.doctor_id,
        date.fromisoformat(body.date),
        datetime.strptime(body.start_time, "%H:%M").time(),
        body.reason, via="clinic",
    )
    if not result["ok"]:
        raise HTTPException(409, result["error"])
    a = result["appointment"]
    await whatsapp.send_text(
        body.phone,
        f"Hello {body.patient_name}, this is {ai_agent.CLINIC_NAME}. "
        f"Your appointment with {a['doctor_name']} is confirmed for "
        f"{a['date']} at {a['start_time']}. Reply here if you need to change it.")
    return result


@app.post("/api/appointments/{appt_id}/cancel")
async def clinic_cancel(appt_id: int, db: Session = Depends(get_db)):
    result = scheduler.cancel(db, appt_id, by="clinic")
    if not result["ok"]:
        raise HTTPException(404, result["error"])
    a = result["appointment"]
    await whatsapp.send_text(
        a["patient_phone"],
        f"Hello {a['patient_name'] or ''}, this is {ai_agent.CLINIC_NAME}. "
        f"Unfortunately we've had to cancel your appointment with "
        f"{a['doctor_name']} on {a['date']} at {a['start_time']}. "
        f"Reply here and I can help you rebook at a time that suits you.")
    return result


class MoveIn(BaseModel):
    new_date: str
    new_start_time: str


@app.post("/api/appointments/{appt_id}/move")
async def clinic_move(appt_id: int, body: MoveIn, db: Session = Depends(get_db)):
    result = scheduler.reschedule(
        db, appt_id, date.fromisoformat(body.new_date),
        datetime.strptime(body.new_start_time, "%H:%M").time(), by="clinic")
    if not result["ok"]:
        raise HTTPException(409, result["error"])
    a = result["appointment"]
    await whatsapp.send_text(
        a["patient_phone"],
        f"Hello {a['patient_name'] or ''}, this is {ai_agent.CLINIC_NAME}. "
        f"We've had to move your appointment with {a['doctor_name']}. "
        f"It is now on {a['date']} at {a['start_time']}. "
        f"If that doesn't work for you, reply here and I'll find another slot.")
    return result


@app.get("/api/conversations/{phone}")
def conversation(phone: str, db: Session = Depends(get_db)):
    msgs = (db.query(models.Message).filter(models.Message.phone == phone)
            .order_by(models.Message.id).limit(200).all())
    return [{"role": m.role, "content": m.content,
             "at": m.created_at.isoformat()} for m in msgs]
