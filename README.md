# Clinic AI Receptionist 🩺💬

An after-hours WhatsApp receptionist for clinics. Patients chat naturally on
WhatsApp to **book, cancel, or reschedule** appointments — handled by Claude
(Anthropic) with real tool-calling, not an if/else menu. The clinic gets a
**live web dashboard** with a day ledger per doctor, one-click actions, and an
activity feed. Every clinic-side change automatically notifies the patient on
WhatsApp.

## How it works

```
Patient on WhatsApp                         Clinic staff
       │                                         │
       ▼                                         ▼
Meta WhatsApp Cloud API  ──webhook──►  FastAPI backend ◄── Dashboard (frontend/index.html)
                                            │
                              ┌─────────────┼──────────────┐
                              ▼             ▼              ▼
                        Claude API     Scheduler      SQLite/Postgres
                       (conversation)  (hard rules)   (appointments)
```

**The key design decision:** the AI never writes to the database directly.
It can only call five tools (`get_availability`, `book_appointment`,
`get_my_appointments`, `cancel_appointment`, `reschedule_appointment`), and
every rule — no double-booking, working hours, no past slots, patients can
only touch their own appointments — is enforced in `app/scheduler.py` by
deterministic code plus a database unique constraint. The model converses
freely; the rules layer keeps it honest.

## Project layout

```
clinic-receptionist/
├── app/
│   ├── main.py          # FastAPI app: webhook + dashboard API
│   ├── ai_agent.py      # Claude receptionist (tools, prompt, agent loop)
│   ├── scheduler.py     # All booking rules live here
│   ├── whatsapp.py      # Meta Cloud API send/parse
│   ├── models.py        # SQLAlchemy models
│   └── database.py      # Engine/session (SQLite default, Postgres-ready)
├── frontend/index.html  # Clinic dashboard (also runs standalone in demo mode)
├── requirements.txt
└── .env.example
```

## 1. Run locally (5 minutes, no WhatsApp account needed)

```bash
pip install -r requirements.txt
cp .env.example .env          # add your ANTHROPIC_API_KEY
uvicorn app.main:app --reload --port 8000
```

Open **http://localhost:8000** → the dashboard, seeded with two demo doctors.

Test the AI receptionist without WhatsApp using the simulator endpoint:

```bash
curl -X POST http://localhost:8000/api/simulate \
  -H "Content-Type: application/json" \
  -d '{"phone":"919812345678","name":"Priya","text":"Hi, can I see a doctor tomorrow morning? I have had a fever for two days"}'
```

You'll get the receptionist's reply back, and the booking (once confirmed over
a few messages) appears live on the dashboard. With no `WHATSAPP_TOKEN` set,
outgoing patient notifications are logged to the console instead of sent —
so you can develop the whole flow offline.

## 2. Connect WhatsApp Business (Meta Cloud API)

1. Go to **developers.facebook.com** → create an app → type **Business**.
2. Add the **WhatsApp** product. Meta gives you a free **test number** and a
   temporary access token immediately — enough for full end-to-end testing
   with up to 5 recipient numbers.
3. Copy into `.env`:
   - `WHATSAPP_TOKEN` — the access token (later: a permanent System User token)
   - `WHATSAPP_PHONE_NUMBER_ID` — from the API Setup page (not the phone number itself)
   - `WHATSAPP_VERIFY_TOKEN` — any secret string you invent
4. Expose your local server: `ngrok http 8000`, copy the https URL.
5. In the app's WhatsApp → Configuration page, set the webhook:
   - Callback URL: `https://<your-ngrok-url>/webhook`
   - Verify token: the same string as in `.env`
   - Subscribe to the **messages** field.
6. Message the test number from your phone — the AI receptionist replies.

**Going to production:** verify your business, register the clinic's real
number, and create a permanent token. Note the 24-hour rule: WhatsApp lets you
send free-form messages only within 24h of the patient's last message. For
clinic-initiated messages outside that window (e.g. cancelling tomorrow's
appointment for a patient who hasn't written recently), you must use an
approved **template message** — create one like `appointment_update` in
WhatsApp Manager and extend `whatsapp.send_text` with a `send_template`
variant. Within the 24h window everything in this codebase works as-is.

## 3. Deploy

Any host that runs Python works. Easiest paths:

- **Railway / Render**: connect the repo, set env vars, start command
  `uvicorn app.main:app --host 0.0.0.0 --port $PORT`. Both give you a stable
  HTTPS URL for the Meta webhook (no ngrok needed).
- Switch to Postgres in production: set `DATABASE_URL` and add
  `psycopg2-binary` to requirements. SQLite is fine for a single small clinic.
- Put the dashboard behind auth before going live (e.g. HTTP basic auth
  middleware or an OAuth proxy) — it exposes patient names and numbers.

## 4. Customising for a real clinic

- **Doctors & hours**: edit the seed in `app/main.py` or insert rows directly;
  hours, working days, and slot length are per-doctor.
- **Clinic identity**: `CLINIC_NAME`, `CLINIC_ADDRESS`, `CLINIC_PHONE` in `.env`
  flow into both the AI's persona and patient notifications.
- **The receptionist's behaviour**: the system prompt in `ai_agent.py` is where
  you tune tone, languages (it will happily reply in Hindi/Marathi if patients
  write in them), escalation rules, and what it must refuse (it already
  declines medical advice and redirects emergencies to 112).

## Safety notes (important for a medical context)

- The agent is instructed to never give medical advice and to direct
  emergencies to emergency services — keep and strengthen this if you adapt it.
- Patient data: numbers and names are PII. Use Postgres with encrypted
  storage, restrict dashboard access, and check local regulations (e.g. DPDP
  Act in India) before storing health-related visit reasons.
- The `messages` table keeps conversation history; add a retention policy.
