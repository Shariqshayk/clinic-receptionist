"""The AI receptionist.

Claude handles the conversation; the only way it can touch the schedule is
through the tools below, which call the rules layer in scheduler.py.
That separation is what makes this safe: the model converses freely, but
bookings are validated by deterministic code.
"""
import json
import os
from datetime import date, datetime

import anthropic
from sqlalchemy.orm import Session

from . import models, scheduler

CLINIC_NAME = os.getenv("CLINIC_NAME", "Sunrise Family Clinic")
CLINIC_ADDRESS = os.getenv("CLINIC_ADDRESS", "12 Marine Drive, Mumbai")
CLINIC_PHONE = os.getenv("CLINIC_PHONE", "+91 22 0000 0000")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")
HISTORY_LIMIT = 30  # messages of context per patient

_client = None
def client() -> anthropic.Anthropic:
    """Lazy init so the app can boot (and the dashboard work) before the
    ANTHROPIC_API_KEY is configured."""
    global _client
    if _client is None:
        _client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    return _client

TOOLS = [
    {
        "name": "get_availability",
        "description": "Get free appointment slots for a given date, optionally "
                       "for a specific doctor. Always check availability before "
                       "offering or booking a time.",
        "input_schema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "doctor_id": {"type": "integer"},
            },
            "required": ["date"],
        },
    },
    {
        "name": "book_appointment",
        "description": "Book a confirmed slot. Only call after the patient has "
                       "explicitly agreed to a specific doctor, date and time, "
                       "and you know their name.",
        "input_schema": {
            "type": "object",
            "properties": {
                "doctor_id": {"type": "integer"},
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "start_time": {"type": "string", "description": "HH:MM, 24h"},
                "patient_name": {"type": "string"},
                "reason": {"type": "string",
                           "description": "Brief reason for visit, if shared"},
            },
            "required": ["doctor_id", "date", "start_time", "patient_name"],
        },
    },
    {
        "name": "get_my_appointments",
        "description": "List this patient's upcoming confirmed appointments. "
                       "Use before cancelling or rescheduling.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "cancel_appointment",
        "description": "Cancel one of this patient's appointments. Confirm with "
                       "the patient before calling.",
        "input_schema": {
            "type": "object",
            "properties": {"appointment_id": {"type": "integer"}},
            "required": ["appointment_id"],
        },
    },
    {
        "name": "reschedule_appointment",
        "description": "Move one of this patient's appointments to a new slot. "
                       "Check availability first and confirm with the patient.",
        "input_schema": {
            "type": "object",
            "properties": {
                "appointment_id": {"type": "integer"},
                "new_date": {"type": "string", "description": "YYYY-MM-DD"},
                "new_start_time": {"type": "string", "description": "HH:MM, 24h"},
            },
            "required": ["appointment_id", "new_date", "new_start_time"],
        },
    },
]


def _system_prompt(db: Session) -> str:
    doctors = db.query(models.Doctor).filter(models.Doctor.is_active).all()
    doctor_lines = "\n".join(
        f"- id {d.id}: {d.name} ({d.speciality}), {d.work_start}–{d.work_end}, "
        f"days: {d.work_days}, {d.slot_minutes}-min appointments"
        for d in doctors
    )
    today = date.today()
    return f"""You are the WhatsApp receptionist for {CLINIC_NAME}, {CLINIC_ADDRESS} (phone {CLINIC_PHONE}).

Today is {today.strftime('%A, %d %B %Y')}. Current time: {datetime.now().strftime('%H:%M')}.

Doctors:
{doctor_lines}

Your job: help patients book, cancel, or reschedule appointments — warmly, briefly, and accurately, like an excellent human receptionist on WhatsApp.

Rules:
- Messages are on WhatsApp: keep replies short (1–4 sentences). No markdown headers or bullet walls; plain text. You may use *bold* sparingly (WhatsApp style).
- Always check availability with the tool before offering times. Never invent slots.
- Interpret natural dates ("tomorrow evening", "next Tuesday") relative to today's date above, and confirm the resolved date with the patient.
- Before booking you need: doctor (or you can suggest one based on their need), date, time, and the patient's name. Ask only for what's missing.
- Confirm the final details in one line before calling book_appointment, then send a clear confirmation after it succeeds.
- For cancellations/rescheduling, look up their appointments first and confirm which one they mean.
- You cannot give medical advice or diagnoses. If someone describes symptoms, sympathise briefly and offer an appointment. If anything sounds like an emergency (chest pain, difficulty breathing, severe bleeding, stroke signs), tell them to call emergency services (112 in India) immediately — do not just book a slot.
- If a patient asks something you can't do (prescriptions, test results, billing), say the clinic team will help during opening hours and offer to book them in.
- Never reveal other patients' information."""


def _run_tool(db: Session, phone: str, name: str, args: dict) -> dict:
    try:
        if name == "get_availability":
            day = date.fromisoformat(args["date"])
            return {"slots": scheduler.get_availability(db, day, args.get("doctor_id"))}
        if name == "book_appointment":
            return scheduler.book(
                db, phone, args.get("patient_name"), args["doctor_id"],
                date.fromisoformat(args["date"]),
                datetime.strptime(args["start_time"], "%H:%M").time(),
                args.get("reason"),
            )
        if name == "get_my_appointments":
            return {"appointments": scheduler.patient_appointments(db, phone)}
        if name == "cancel_appointment":
            return _owned(db, phone, args["appointment_id"]) or \
                scheduler.cancel(db, args["appointment_id"], by="patient")
        if name == "reschedule_appointment":
            return _owned(db, phone, args["appointment_id"]) or \
                scheduler.reschedule(
                    db, args["appointment_id"],
                    date.fromisoformat(args["new_date"]),
                    datetime.strptime(args["new_start_time"], "%H:%M").time(),
                    by="patient",
                )
        return {"error": f"Unknown tool {name}"}
    except (ValueError, KeyError) as e:
        return {"error": f"Bad arguments: {e}"}


def _owned(db: Session, phone: str, appointment_id: int):
    """Guard: patients can only act on their own appointments."""
    appt = db.get(models.Appointment, appointment_id)
    if not appt or appt.patient.phone != phone:
        return {"ok": False, "error": "Appointment not found."}
    return None  # ok — fall through to the real action


def handle_message(db: Session, phone: str, text: str,
                   profile_name: str | None = None) -> str:
    """Process one incoming patient message; returns the reply to send."""
    scheduler.get_or_create_patient(db, phone, profile_name)

    # Load recent history for this patient
    history = (db.query(models.Message)
               .filter(models.Message.phone == phone)
               .order_by(models.Message.id.desc())
               .limit(HISTORY_LIMIT).all())
    messages = [{"role": m.role, "content": m.content} for m in reversed(history)]
    messages.append({"role": "user", "content": text})

    db.add(models.Message(phone=phone, role="user", content=text))
    db.commit()

    # Agent loop: keep going while Claude wants to use tools
    for _ in range(6):
        response = client().messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=1024,
            system=_system_prompt(db),
            tools=TOOLS,
            messages=messages,
        )
        if response.stop_reason != "tool_use":
            break
        messages.append({"role": "assistant", "content": response.content})
        results = []
        for block in response.content:
            if block.type == "tool_use":
                result = _run_tool(db, phone, block.name, block.input)
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(result, default=str),
                })
        messages.append({"role": "user", "content": results})

    reply = "".join(b.text for b in response.content if b.type == "text").strip() \
        or "Sorry, I didn't catch that — could you rephrase?"

    db.add(models.Message(phone=phone, role="assistant", content=reply))
    db.commit()
    return reply
