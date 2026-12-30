# Helpvani — AI Hospital & Clinic Patient Helpdesk

A full-stack, bilingual (**English / हिन्दी / Hinglish**) AI patient helpdesk built with **Flask**, **SQLite**, a **3-model offline AI ensemble**, **Hybrid Dense+Sparse RAG**, **hands-free Voice Assistant**, live human-agent handoff, **RBAC**, and an **Admin Analytics Dashboard**.

> Works **100% offline** out of the box — no paid API keys required. Optional **Gemini**, **OpenAI**, **SMTP Email**, and **WhatsApp Cloud API** integrations activate automatically via `.env`.

## Key Features

- **3-Model Mixture-of-Experts Ensemble (`ensemble.py`)**
  - Rule & Fuzzy NLP (exact phrases, Hindi/Devanagari, Hinglish, `difflib` typo correction)
  - Supervised ML Classifier (`scikit-learn` word + char TF-IDF + `LogisticRegression`)
  - Neural Semantic Transformer (`all-MiniLM-L6-v2`, 384-d embeddings, background warm-up)
  - Live **Model Agreement badge & per-reply Model Votes** breakdown in chat
- **Hybrid RAG & Knowledge Base (`rag.py`)**
  - PDF (`PyMuPDF`), DOCX (`python-docx`), and TXT ingestion with UUID storage outside `static/`
  - Fused TF-IDF + MiniLM-L6-v2 cosine semantic search with source citations
  - Pre-seeded Hospital Brochure, Cashless Insurance/TPA Partners, and Lab Pre-Test Fasting docs
- **Hospital & Clinic Workflows (`db.py`)**
  - Real SQLite **Appointments & Lab Reports** (`APT-1001`–`APT-1005`): *Booked → Confirmed → Sample Collected → Testing → Report Ready*
  - Honest `"not found"` responses for missing IDs (no fabricated statuses)
  - Live **Doctors Directory** with OPD timings, rooms, fees, and Staff availability toggles
  - **Emergency (`108`) safety guard** that never gets overridden by RAG snippets
- **Hands-Free Voice Assistant**
  - Real-time **Web Audio API** microphone waveform & animated orb
  - Continuous English/Hindi Speech-to-Text + Text-to-Speech loop with barge-in interrupt
  - Voice picker, speed control, mute, replay, and natural voice commands (`"wait"`, `"ruko"`, `"repeat"`, `"dark mode"`, `"create ticket"`, `"connect to agent"`)
- **Multi-Role Portals & Security (`app.py`)**
  - **Customer / Patient**: chat, history (works for guests too + auto-claim on login), PDF transcript export (`reportlab`), feedback & reply ratings, callback tickets, notifications
  - **Agent / Desk Queue**: live escalated chat handoff, appointments/lab reports manager, doctor availability toggles, ticket management with audit history
  - **Admin Dashboard**: KPIs, daily/weekly/monthly interactive SVG charts, user & agent management, FAQ/KB management
  - Password hashing (`werkzeug`), SHA-256 hashed session tokens (`HttpOnly; SameSite=Lax`), strict RBAC, rate limiting (`429`), security headers, and customer data isolation

## Quick Start

```bash
git clone https://github.com/garvpampattiwar/helpvani-hospital-ai.git
cd helpvani-hospital-ai
pip install -r requirements.txt
cp .env.example .env   # Optional: add GEMINI_API_KEY, OPENAI_API_KEY, SMTP_*
python app.py
```

Open **http://localhost:5000**

## Demo Accounts *(quick-fill buttons available in Sign In modal)*

| Role | Email | Password |
|---|---|---|
| Admin | `admin@smartassist.local` | `Admin@12345` |
| Support Agent | `agent@smartassist.local` | `Agent@12345` |
| Support Agent | `priya@smartassist.local` | `Agent@12345` |
| Customer / Patient | `demo@smartassist.local` | `Demo@12345` |

## Run Tests

```bash
python -m pytest tests -q
```
