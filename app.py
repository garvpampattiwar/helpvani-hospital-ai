"""Helpvani — Full-Stack AI Customer Support Platform (Flask API)."""

import hashlib
import json
import os
import random
import re
import secrets
import string
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, Response, g, jsonify, make_response, request
from werkzeug.security import check_password_hash, generate_password_hash

import ai_engine
import db
import ensemble
import notifications
import pdf_export
import rag

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = Flask(__name__, static_folder=str(BASE_DIR / "static"), static_url_path="")
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024  # 12 MB upload guard
app.config["JSON_SORT_KEYS"] = False

# Backwards compatibility for tests that monkeypatch app.DB_PATH
DB_PATH = db.DB_PATH

TOKEN_COOKIE = "sa_token"
TOKEN_TTL_DAYS = 7

# Sliding-window in-memory rate limiter
_RATE_BUCKETS = defaultdict(deque)


def _sync_db_path():
    if DB_PATH != db.DB_PATH:
        db.DB_PATH = DB_PATH


def init_db():
    _sync_db_path()
    db.init_db()


def _rate_limit(bucket: str, limit: int, window_sec: int):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if app.config.get("DISABLE_RATE_LIMIT"):
                return fn(*args, **kwargs)
            key = f"{bucket}:{request.remote_addr or 'local'}"
            now = time.monotonic()
            q = _RATE_BUCKETS[key]
            while q and now - q[0] > window_sec:
                q.popleft()
            if len(q) >= limit:
                retry = max(1, int(window_sec - (now - q[0])))
                resp = jsonify({"error": "Rate limit exceeded. Please slow down and try again."})
                resp.status_code = 429
                resp.headers["Retry-After"] = str(retry)
                return resp
            q.append(now)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _extract_token():
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(TOKEN_COOKIE)


def _public_user(row):
    if not row:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "role": row["role"],
        "phone": row["phone"] or "",
        "language": row["language"] or "auto",
        "availability": row["availability"] or "offline",
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "last_seen": row["last_seen"],
    }


def _issue_session(user_id: int) -> str:
    raw = secrets.token_urlsafe(32)
    ts = db.now_iso()
    expires = (datetime.now(timezone.utc) + timedelta(days=TOKEN_TTL_DAYS)).isoformat()
    with db.get_db() as conn:
        conn.execute(
            "INSERT INTO auth_tokens (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (_hash_token(raw), user_id, ts, expires),
        )
        conn.execute("UPDATE users SET last_seen = ? WHERE id = ?", (ts, user_id))
    return raw


def _set_auth_cookie(resp, raw_token: str):
    resp.set_cookie(
        TOKEN_COOKIE,
        raw_token,
        httponly=True,
        samesite="Lax",
        max_age=TOKEN_TTL_DAYS * 86400,
        path="/",
    )
    return resp


@app.before_request
def _load_user():
    _sync_db_path()
    g.user = None
    raw = _extract_token()
    if not raw:
        return
    try:
        with db.get_db() as conn:
            row = conn.execute("""
                SELECT u.*, t.expires_at FROM auth_tokens t
                JOIN users u ON u.id = t.user_id
                WHERE t.token_hash = ? AND u.is_active = 1
            """, (_hash_token(raw),)).fetchone()
            if row and row["expires_at"] > db.now_iso():
                g.user = _public_user(row)
    except Exception:
        g.user = None


@app.after_request
def _security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not g.user:
            return jsonify({"error": "Authentication required."}), 401
        return fn(*args, **kwargs)
    return wrapper


def require_role(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not g.user:
                return jsonify({"error": "Authentication required."}), 401
            if g.user["role"] not in roles:
                return jsonify({"error": "Forbidden: insufficient permissions."}), 403
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def _valid_email(email: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", (email or "").strip()))


def _normalize_priority(raw: str) -> str:
    val = (raw or "medium").strip().lower()
    mapping = {"normal": "medium", "urgent": "high", "low": "low", "medium": "medium", "high": "high"}
    return mapping.get(val, "medium")


def _normalize_status(raw: str) -> str:
    val = (raw or "open").strip().lower().replace(" ", "_")
    if val in ("open", "in_progress", "resolved"):
        return val
    return "open"


def _can_access_thread(thread_row) -> bool:
    if not thread_row or thread_row["user_id"] is None:
        return True
    if not g.user:
        return False
    return g.user["id"] == thread_row["user_id"] or g.user["role"] in ("admin", "agent")


def _can_access_ticket(ticket_row) -> bool:
    if not ticket_row or ticket_row["user_id"] is None:
        return True
    if not g.user:
        return False
    return g.user["id"] == ticket_row["user_id"] or g.user["role"] in ("admin", "agent")


def _ensure_thread(session_id: str, user_id=None, title="New conversation", lang="auto"):
    ts = db.now_iso()
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
        if not row:
            conn.execute(
                """INSERT INTO conversation_threads (id, user_id, title, status, mode, language, created_at, updated_at)
                   VALUES (?, ?, ?, 'open', 'ai', ?, ?, ?)""",
                (session_id, user_id, title[:80], lang, ts, ts),
            )
            row = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
        elif user_id and row["user_id"] is None:
            conn.execute("UPDATE conversation_threads SET user_id = ?, updated_at = ? WHERE id = ?", (user_id, ts, session_id))
            row = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
    return dict(row)


def _create_ticket_record(name, email, subject, description, priority="medium", session_id=None, user_id=None, actor="System"):
    ticket_no = "TKT-" + datetime.now().strftime("%Y%m%d") + "-" + "".join(random.choices(string.digits, k=4))
    ts = db.now_iso()
    prio = _normalize_priority(priority)
    with db.get_db() as conn:
        # Pick available online agent if any for smart auto-assignment
        agent = conn.execute(
            "SELECT id, name FROM users WHERE role = 'agent' AND is_active = 1 AND availability = 'online' ORDER BY last_seen DESC LIMIT 1"
        ).fetchone()
        assigned_id = agent["id"] if agent else None
        conn.execute(
            """INSERT INTO tickets (ticket_no, session_id, user_id, name, email, subject, description, priority, status, assigned_agent_id, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)""",
            (ticket_no, session_id, user_id, name.strip(), email.strip().lower(),
             subject.strip(), description.strip(), prio, assigned_id, ts, ts),
        )
        conn.execute(
            "INSERT INTO ticket_events (ticket_no, actor_name, event_type, detail, created_at) VALUES (?, ?, 'created', ?, ?)",
            (ticket_no, actor, f"Ticket created with {prio.upper()} priority.", ts),
        )
        if agent:
            conn.execute(
                "INSERT INTO ticket_events (ticket_no, actor_name, event_type, detail, created_at) VALUES (?, 'Helpvani Router', 'assigned', ?, ?)",
                (ticket_no, f"Auto-assigned to {agent['name']}.", ts),
            )
    notifications.create_notification(
        title=f"Support ticket {ticket_no} created",
        body=f"Your ticket '{subject}' ({prio.upper()} priority) is open and tracked under {ticket_no}.",
        user_id=user_id,
        email=email,
        kind="ticket",
    )
    return ticket_no, prio


# ==============================================================================
# Static Entry & Health
# ==============================================================================

@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.get("/api/health")
def health():
    with db.get_db() as conn:
        doc_count = conn.execute("SELECT COUNT(*) FROM kb_documents WHERE is_active = 1").fetchone()[0]
        faq_count = conn.execute("SELECT COUNT(*) FROM faqs WHERE is_active = 1").fetchone()[0]
    return jsonify({
        "status": "ok",
        "service": "Helpvani",
        "llm_provider": ai_engine.active_llm_provider(),
        "ensemble": ensemble.engine.status_info(),
        "kb_documents": doc_count,
        "faqs": faq_count,
        "time": db.now_iso(),
    })


# ==============================================================================
# Authentication & Customer Profile
# ==============================================================================

@app.post("/api/auth/register")
@_rate_limit("auth_reg", 15, 60)
def register():
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name", "")).strip()
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))
    phone = str(payload.get("phone", "")).strip()
    language = str(payload.get("language", "auto")).strip()
    if language not in ("auto", "en", "hi"):
        language = "auto"

    if len(name) < 2:
        return jsonify({"error": "Name must be at least 2 characters."}), 400
    if not _valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400

    ts = db.now_iso()
    try:
        with db.get_db() as conn:
            cur = conn.execute(
                """INSERT INTO users (name, email, password_hash, role, phone, language, availability, is_active, created_at, last_seen)
                   VALUES (?, ?, ?, 'customer', ?, ?, 'offline', 1, ?, ?)""",
                (name, email, generate_password_hash(password), phone, language, ts, ts),
            )
            user_id = cur.lastrowid
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    except Exception:
        return jsonify({"error": "An account with this email already exists."}), 409

    token = _issue_session(user_id)
    notifications.create_notification(
        title="Welcome to Helpvani",
        body=f"Hi {name}, your Helpvani account is ready.",
        user_id=user_id,
        email=email,
        kind="welcome",
    )
    resp = make_response(jsonify({"user": _public_user(row), "token": token}), 201)
    return _set_auth_cookie(resp, token)


@app.post("/api/auth/login")
@_rate_limit("auth_login", 20, 60)
def login():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))
    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not row or not check_password_hash(row["password_hash"], password):
        return jsonify({"error": "Invalid email or password."}), 401
    if not row["is_active"]:
        return jsonify({"error": "This account is disabled. Please ask an admin to re-enable it."}), 403

    token = _issue_session(row["id"])
    resp = make_response(jsonify({"user": _public_user(row), "token": token}))
    return _set_auth_cookie(resp, token)


@app.post("/api/auth/logout")
def logout():
    raw = _extract_token()
    if raw:
        with db.get_db() as conn:
            conn.execute("DELETE FROM auth_tokens WHERE token_hash = ?", (_hash_token(raw),))
    resp = make_response(jsonify({"success": True}))
    resp.delete_cookie(TOKEN_COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def me():
    return jsonify({"user": g.user})


@app.put("/api/profile")
@require_auth
def update_profile():
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name", g.user["name"])).strip()
    phone = str(payload.get("phone", g.user["phone"])).strip()
    language = str(payload.get("language", g.user["language"])).strip()
    new_password = str(payload.get("new_password", ""))
    if len(name) < 2:
        return jsonify({"error": "Name must be at least 2 characters."}), 400
    if language not in ("auto", "en", "hi"):
        language = "auto"

    with db.get_db() as conn:
        if new_password:
            if len(new_password) < 6:
                return jsonify({"error": "New password must be at least 6 characters."}), 400
            conn.execute(
                "UPDATE users SET name = ?, phone = ?, language = ?, password_hash = ? WHERE id = ?",
                (name, phone, language, generate_password_hash(new_password), g.user["id"]),
            )
        else:
            conn.execute(
                "UPDATE users SET name = ?, phone = ?, language = ? WHERE id = ?",
                (name, phone, language, g.user["id"]),
            )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (g.user["id"],)).fetchone()
    return jsonify({"user": _public_user(row), "message": "Profile updated."})


# ==============================================================================
# Chat, Conversations, Memory, Summary, PDF Export, Ratings & Feedback
# ==============================================================================

@app.post("/api/chat")
@_rate_limit("chat", 60, 60)
def chat():
    t0 = time.monotonic()
    payload = request.get_json(silent=True) or {}
    message = str(payload.get("message", "")).strip()
    session_id = str(payload.get("session_id", "")).strip() or "anonymous"
    preferred_lang = str(payload.get("language", g.user["language"] if g.user else "auto")).strip()

    if not message:
        return jsonify({"error": "Message is required."}), 400
    if len(message) > 2000:
        return jsonify({"error": "Message is too long (max 2000 characters)."}), 400

    user_id = g.user["id"] if g.user else None
    with db.get_db() as conn:
        existing_thread = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
    if existing_thread and not _can_access_thread(existing_thread):
        return jsonify({"error": "Forbidden: conversation belongs to another account."}), 403
    thread = _ensure_thread(session_id, user_id=user_id, title=message[:60], lang=preferred_lang)
    ts = db.now_iso()

    with db.get_db() as conn:
        # Fetch prior context before saving new message
        hist_rows = conn.execute(
            "SELECT role, message, intent, sentiment FROM conversations WHERE session_id = ? ORDER BY id DESC LIMIT 12",
            (session_id,),
        ).fetchall()
        history_msgs = [dict(r) for r in reversed(hist_rows)]

        user_sentiment = ai_engine.sentiment_of(message)
        user_lang = ai_engine.detect_language(message, preferred_lang)
        conn.execute(
            """INSERT INTO conversations (session_id, role, message, sentiment, language, created_at)
               VALUES (?, 'user', ?, ?, ?, ?)""",
            (session_id, message, user_sentiment, user_lang, ts),
        )
        # Update thread title if it was default
        if thread["title"] in ("New conversation", ""):
            conn.execute("UPDATE conversation_threads SET title = ?, updated_at = ? WHERE id = ?", (message[:60], ts, session_id))
        else:
            conn.execute("UPDATE conversation_threads SET updated_at = ? WHERE id = ?", (ts, session_id))

    # If transferred to a human agent, hold message in queue for live agent reply
    if thread["mode"] == "human":
        return jsonify({
            "mode": "human",
            "queued": True,
            "reply": "",
            "intent": "human_queue",
            "confidence": 1.0,
            "sentiment": user_sentiment,
            "language": user_lang,
            "suggestions": [],
            "timestamp": ts,
        })

    result = ai_engine.generate_reply(message, session_id, history_msgs, preferred_lang)
    rtt_ms = max(1, int((time.monotonic() - t0) * 1000))
    reply_ts = db.now_iso()

    with db.get_db() as conn:
        cur = conn.execute(
            """INSERT INTO conversations (session_id, role, message, intent, confidence, sentiment, language, sources_json, response_time_ms, created_at)
               VALUES (?, 'assistant', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (session_id, result["reply"], result["intent"], result["confidence"], result["sentiment"],
             result["language"], json.dumps(result["sources"]), rtt_ms, reply_ts),
        )
        msg_id = cur.lastrowid

    # Automatic ticket generation if frustrated user hits fallback
    auto_ticket = None
    if result["intent"] == "fallback" and result["sentiment"] == "negative" and g.user:
        tno, prio = _create_ticket_record(
            name=g.user["name"],
            email=g.user["email"],
            subject="Auto-escalated: " + message[:55],
            description=f"Auto-generated from negative-sentiment query in session {session_id}:\n\n{message}",
            priority="high",
            session_id=session_id,
            user_id=g.user["id"],
            actor="Helpvani Auto-Router",
        )
        auto_ticket = {"ticket_no": tno, "priority": prio, "status": "open", "subject": message[:55], "created_at": reply_ts}

    result.update({
        "message_id": msg_id,
        "response_time_ms": rtt_ms,
        "timestamp": reply_ts,
        "mode": "ai",
        "auto_ticket": auto_ticket,
    })
    if auto_ticket and not result.get("ticket"):
        result["ticket"] = auto_ticket
    return jsonify(result)


@app.get("/api/history")
def history():
    session_id = request.args.get("session_id", "anonymous")
    with db.get_db() as conn:
        thread = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
        if thread and thread["user_id"] is not None:
            if not g.user or (g.user["id"] != thread["user_id"] and g.user["role"] not in ("admin", "agent")):
                return jsonify({"error": "Forbidden."}), 403
        rows = conn.execute(
            """SELECT id, role, message, intent, confidence, sentiment, language, sources_json, agent_id, response_time_ms, rating, created_at
               FROM conversations WHERE session_id = ? ORDER BY id ASC LIMIT 200""",
            (session_id,),
        ).fetchall()
    messages = []
    for r in rows:
        item = dict(r)
        try:
            item["sources"] = json.loads(item.pop("sources_json") or "[]")
        except Exception:
            item["sources"] = []
        messages.append(item)
    return jsonify({
        "session_id": session_id,
        "thread": dict(thread) if thread else None,
        "messages": messages,
    })


@app.get("/api/conversations")
@require_auth
def list_conversations():
    with db.get_db() as conn:
        if g.user["role"] == "admin":
            rows = conn.execute("""
                SELECT t.*,
                       (SELECT COUNT(*) FROM conversations c WHERE c.session_id = t.id) AS message_count
                FROM conversation_threads t
                ORDER BY t.updated_at DESC LIMIT 100
            """).fetchall()
        elif g.user["role"] == "agent":
            rows = conn.execute("""
                SELECT t.*,
                       (SELECT COUNT(*) FROM conversations c WHERE c.session_id = t.id) AS message_count
                FROM conversation_threads t
                WHERE t.user_id = ? OR t.user_id IS NULL
                ORDER BY t.updated_at DESC LIMIT 100
            """, (g.user["id"],)).fetchall()
        else:
            rows = conn.execute("""
                SELECT t.*,
                       (SELECT COUNT(*) FROM conversations c WHERE c.session_id = t.id) AS message_count
                FROM conversation_threads t
                WHERE t.user_id = ?
                ORDER BY t.updated_at DESC LIMIT 50
            """, (g.user["id"],)).fetchall()
    return jsonify({"conversations": [dict(r) for r in rows]})


@app.post("/api/conversations")
def create_conversation():
    payload = request.get_json(silent=True) or {}
    session_id = str(payload.get("session_id", "")).strip() or secrets.token_hex(12)
    lang = str(payload.get("language", g.user["language"] if g.user else "auto"))
    thread = _ensure_thread(session_id, user_id=g.user["id"] if g.user else None, lang=lang)
    return jsonify({"conversation": thread}), 201


@app.post("/api/conversations/mine")
def list_guest_conversations():
    """Return unassigned guest threads matching session IDs held in the caller's own browser."""
    payload = request.get_json(silent=True) or {}
    ids = [str(i).strip() for i in (payload.get("ids") or []) if str(i).strip()][:50]
    if not ids:
        return jsonify({"conversations": []})
    placeholders = ",".join("?" for _ in ids)
    with db.get_db() as conn:
        rows = conn.execute(f"""
            SELECT t.*,
                   (SELECT COUNT(*) FROM conversations c WHERE c.session_id = t.id) AS message_count
            FROM conversation_threads t
            WHERE t.user_id IS NULL AND t.id IN ({placeholders})
            ORDER BY t.updated_at DESC LIMIT 50
        """, ids).fetchall()
    return jsonify({"conversations": [dict(r) for r in rows]})


@app.post("/api/conversations/claim")
@require_auth
def claim_guest_conversations():
    """Attach unassigned guest threads from the caller's browser to their signed-in account."""
    payload = request.get_json(silent=True) or {}
    ids = [str(i).strip() for i in (payload.get("ids") or []) if str(i).strip()][:50]
    if not ids:
        return jsonify({"claimed": 0})
    placeholders = ",".join("?" for _ in ids)
    with db.get_db() as conn:
        cur = conn.execute(
            f"UPDATE conversation_threads SET user_id = ? WHERE user_id IS NULL AND id IN ({placeholders})",
            [g.user["id"], *ids],
        )
        claimed = cur.rowcount
    return jsonify({"claimed": claimed})


@app.delete("/api/conversations/<session_id>")
@require_auth
def delete_conversation(session_id):
    with db.get_db() as conn:
        row = conn.execute("SELECT user_id FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
        if not row:
            return jsonify({"error": "Conversation not found."}), 404
        if g.user["role"] != "admin" and row["user_id"] != g.user["id"]:
            return jsonify({"error": "Forbidden."}), 403
        conn.execute("DELETE FROM conversations WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM conversation_threads WHERE id = ?", (session_id,))
    return jsonify({"success": True})


@app.delete("/api/conversations")
@require_auth
def clear_all_conversations():
    with db.get_db() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM conversation_threads WHERE user_id = ?", (g.user["id"],)).fetchall()]
        for sid in ids:
            conn.execute("DELETE FROM conversations WHERE session_id = ?", (sid,))
        conn.execute("DELETE FROM conversation_threads WHERE user_id = ?", (g.user["id"],))
    return jsonify({"success": True, "deleted": len(ids)})


@app.post("/api/conversations/<session_id>/summary")
def conversation_summary(session_id):
    with db.get_db() as conn:
        thread = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
        if thread and thread["user_id"] is not None:
            if not g.user or (g.user["id"] != thread["user_id"] and g.user["role"] not in ("admin", "agent")):
                return jsonify({"error": "Forbidden."}), 403
        rows = conn.execute(
            "SELECT role, message, intent, sentiment, created_at FROM conversations WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    summary = ai_engine.summarize_conversation([dict(r) for r in rows])
    with db.get_db() as conn:
        conn.execute("UPDATE conversation_threads SET summary = ?, updated_at = ? WHERE id = ?", (summary, db.now_iso(), session_id))
    return jsonify({"session_id": session_id, "summary": summary})


@app.get("/api/conversations/<session_id>/pdf")
def export_conversation_pdf(session_id):
    with db.get_db() as conn:
        thread = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
        if thread and thread["user_id"] is not None:
            if not g.user or (g.user["id"] != thread["user_id"] and g.user["role"] not in ("admin", "agent")):
                return jsonify({"error": "Forbidden."}), 403
        rows = conn.execute(
            "SELECT role, message, intent, created_at FROM conversations WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    msgs = [dict(r) for r in rows]
    summary = thread["summary"] if (thread and thread["summary"]) else ai_engine.summarize_conversation(msgs)
    pdf_bytes = pdf_export.build_transcript_pdf(
        session_id=session_id,
        title=thread["title"] if thread else "Support Conversation",
        messages=msgs,
        summary=summary,
    )
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="helpvani-{session_id[:8]}.pdf"'},
    )


@app.post("/api/conversations/<session_id>/handoff")
def handoff_to_human(session_id):
    with db.get_db() as conn:
        existing_thread = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
    if existing_thread and not _can_access_thread(existing_thread):
        return jsonify({"error": "Forbidden: conversation belongs to another account."}), 403
    user_id = g.user["id"] if g.user else None
    thread = _ensure_thread(session_id, user_id=user_id)
    ts = db.now_iso()
    with db.get_db() as conn:
        agent = conn.execute(
            "SELECT id, name FROM users WHERE role = 'agent' AND is_active = 1 AND availability = 'online' ORDER BY last_seen DESC LIMIT 1"
        ).fetchone()
        agent_id = agent["id"] if agent else None
        conn.execute(
            "UPDATE conversation_threads SET mode = 'human', status = 'open', assigned_agent_id = ?, updated_at = ? WHERE id = ?",
            (agent_id, ts, session_id),
        )
        msg = (
            f"Conversation transferred to live support agent **{agent['name']}**. They will reply here shortly."
            if agent
            else "Conversation queued for the next available human support agent. Please stay online — replies will appear live."
        )
        conn.execute(
            "INSERT INTO conversations (session_id, role, message, intent, confidence, sentiment, created_at) VALUES (?, 'assistant', ?, 'handoff', 1.0, 'neutral', ?)",
            (session_id, msg, ts),
        )
    if agent:
        notifications.create_notification(
            title="New live chat assigned",
            body=f"Session {session_id[:8]} transferred to you.",
            user_id=agent["id"],
            kind="handoff",
        )
    return jsonify({"success": True, "mode": "human", "agent": dict(agent) if agent else None, "message": msg})


@app.post("/api/messages/<int:msg_id>/rate")
def rate_message(msg_id):
    payload = request.get_json(silent=True) or {}
    rating = payload.get("rating")
    if rating not in (1, -1):
        return jsonify({"error": "Rating must be 1 or -1."}), 400
    with db.get_db() as conn:
        conn.execute("UPDATE conversations SET rating = ? WHERE id = ?", (rating, msg_id))
    return jsonify({"success": True, "message_id": msg_id, "rating": rating})


@app.post("/api/feedback")
def submit_feedback():
    payload = request.get_json(silent=True) or {}
    try:
        rating = int(payload.get("rating", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Rating must be an integer 1–5."}), 400
    if not (1 <= rating <= 5):
        return jsonify({"error": "Rating must be between 1 and 5."}), 400
    comment = str(payload.get("comment", "")).strip()[:1000]
    session_id = str(payload.get("session_id", "")).strip() or None
    user_id = g.user["id"] if g.user else None
    with db.get_db() as conn:
        conn.execute(
            "INSERT INTO feedback (user_id, session_id, rating, comment, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, session_id, rating, comment, db.now_iso()),
        )
    return jsonify({"success": True, "message": "Thank you for your feedback!"}), 201


# ==============================================================================
# Hospital Appointments / Lab Reports & Doctors Directory API
# ==============================================================================

@app.get("/api/doctors")
def get_doctors():
    q = request.args.get("q", "").strip()
    return jsonify({"doctors": ai_engine.list_doctors_db(q)})


@app.patch("/api/doctors/<int:doc_id>")
@require_role("admin", "agent")
def toggle_doctor_availability(doc_id):
    payload = request.get_json(silent=True) or {}
    available = 1 if payload.get("available", True) else 0
    with db.get_db() as conn:
        cur = conn.execute("UPDATE doctors SET available = ? WHERE id = ?", (available, doc_id))
        if cur.rowcount == 0:
            return jsonify({"error": "Doctor not found."}), 404
        row = conn.execute("SELECT * FROM doctors WHERE id = ?", (doc_id,)).fetchone()
    return jsonify({"success": True, "doctor": dict(row)})


@app.get("/api/appointments")
@require_role("admin", "agent")
def list_appointments():
    q = request.args.get("q", "").strip()
    with db.get_db() as conn:
        if q:
            like = f"%{q}%"
            rows = conn.execute(
                """SELECT * FROM appointments
                   WHERE apt_id LIKE ? OR patient_name LIKE ? OR doctor_name LIKE ? OR department LIKE ? OR test_or_reason LIKE ?
                   ORDER BY updated_at DESC LIMIT 100""",
                (like, like, like, like, like),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM appointments ORDER BY updated_at DESC LIMIT 100").fetchall()
    return jsonify({"appointments": [dict(r) for r in rows]})


@app.get("/api/appointments/<apt_id>")
def get_appointment(apt_id):
    apt = ai_engine.appointment_lookup(apt_id)
    if not apt:
        return jsonify({"error": f"Appointment / Lab Report {apt_id.upper()} not found."}), 404
    return jsonify({"appointment": apt})


@app.post("/api/appointments")
def create_appointment():
    payload = request.get_json(silent=True) or {}
    patient_name = str(payload.get("patient_name", "")).strip() or (g.user["name"] if g.user else "Patient")
    patient_email = str(payload.get("patient_email", "")).strip().lower() or (g.user["email"] if g.user else "")
    patient_phone = str(payload.get("patient_phone", "")).strip()
    doctor_name = str(payload.get("doctor_name", "")).strip() or "Dr. Vivek Rao"
    department = str(payload.get("department", "")).strip() or "General Medicine"
    test_or_reason = str(payload.get("test_or_reason", "")).strip()
    if not test_or_reason:
        return jsonify({"error": "Reason for visit or lab test name is required."}), 400
    room_or_lab = str(payload.get("room_or_lab", "")).strip() or "OPD Desk 1"
    slot_time = str(payload.get("slot_time", "")).strip() or "Next available slot"
    try:
        fee = max(0.0, float(payload.get("fee", 500) or 0))
    except (TypeError, ValueError):
        fee = 500.0
    try:
        stage_index = max(0, min(4, int(payload.get("stage_index", 0))))
    except (TypeError, ValueError):
        stage_index = 0
    stage_meta = db.APT_STAGE_META[stage_index]
    apt_id = str(payload.get("apt_id", "")).strip().upper() or f"APT-{''.join(random.choices(string.digits, k=4))}"
    if not apt_id.startswith("APT-"):
        apt_id = f"APT-{apt_id}"
    report_note = str(payload.get("report_note", "")).strip()
    ts = db.now_iso()

    try:
        with db.get_db() as conn:
            conn.execute(
                """INSERT INTO appointments
                   (apt_id, patient_name, patient_email, patient_phone, doctor_name, department, test_or_reason, room_or_lab, slot_time, fee, stage_index, status, detail, report_note, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (apt_id, patient_name, patient_email, patient_phone, doctor_name, department,
                 test_or_reason, room_or_lab, slot_time, fee, stage_index, stage_meta[0], stage_meta[1], report_note, ts, ts),
            )
            row = conn.execute("SELECT * FROM appointments WHERE apt_id = ?", (apt_id,)).fetchone()
    except Exception:
        return jsonify({"error": f"Appointment {apt_id} already exists."}), 409

    if patient_email:
        notifications.create_notification(
            title=f"Appointment {apt_id} — {stage_meta[0]}",
            body=f"{doctor_name} ({department}) · {test_or_reason} · {slot_time}",
            email=patient_email,
            user_id=g.user["id"] if g.user else None,
            kind="appointment",
        )
    return jsonify({"success": True, "appointment": dict(row)}), 201


@app.put("/api/appointments/<apt_id>")
@require_role("admin", "agent")
def update_appointment(apt_id):
    payload = request.get_json(silent=True) or {}
    aid = apt_id.strip().upper()
    ts = db.now_iso()
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM appointments WHERE UPPER(apt_id) = ?", (aid,)).fetchone()
        if not row:
            return jsonify({"error": "Appointment not found."}), 404
        try:
            stage_index = max(0, min(4, int(payload.get("stage_index", row["stage_index"]))))
        except (TypeError, ValueError):
            stage_index = row["stage_index"]
        stage_meta = db.APT_STAGE_META[stage_index]
        room_or_lab = str(payload.get("room_or_lab", row["room_or_lab"])).strip() or row["room_or_lab"]
        report_note = str(payload.get("report_note", row["report_note"])).strip()
        changed = stage_index != row["stage_index"]
        conn.execute(
            "UPDATE appointments SET stage_index=?, status=?, detail=?, room_or_lab=?, report_note=?, updated_at=? WHERE apt_id=?",
            (stage_index, stage_meta[0], stage_meta[1], room_or_lab, report_note, ts, row["apt_id"]),
        )
        updated = conn.execute("SELECT * FROM appointments WHERE apt_id = ?", (row["apt_id"],)).fetchone()
    if changed and row["patient_email"]:
        notifications.create_notification(
            title=f"Lab / Appointment {row['apt_id']} — {stage_meta[0]}",
            body=f"{row['test_or_reason']} with {row['doctor_name']} is now {stage_meta[0]}. {report_note}".strip(),
            email=row["patient_email"],
            kind="appointment_update",
        )
    return jsonify({"success": True, "appointment": dict(updated)})


@app.delete("/api/appointments/<apt_id>")
@require_role("admin")
def delete_appointment(apt_id):
    with db.get_db() as conn:
        cur = conn.execute("DELETE FROM appointments WHERE UPPER(apt_id) = ?", (apt_id.strip().upper(),))
        if cur.rowcount == 0:
            return jsonify({"error": "Appointment not found."}), 404
    return jsonify({"success": True})


# ==============================================================================
# Real SQLite Order Management API
# ==============================================================================

@app.get("/api/orders")
@require_role("admin", "agent")
def list_orders():
    q = request.args.get("q", "").strip()
    with db.get_db() as conn:
        if q:
            like = f"%{q}%"
            rows = conn.execute(
                "SELECT * FROM orders WHERE order_id LIKE ? OR customer_name LIKE ? OR customer_email LIKE ? OR items_summary LIKE ? ORDER BY updated_at DESC LIMIT 100",
                (like, like, like, like),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM orders ORDER BY updated_at DESC LIMIT 100").fetchall()
    return jsonify({"orders": [dict(r) for r in rows]})


@app.get("/api/orders/<order_id>")
def get_order(order_id):
    order = ai_engine.order_lookup(order_id)
    if not order:
        return jsonify({"error": f"Order {order_id.upper()} not found."}), 404
    return jsonify({"order": order})


@app.post("/api/orders")
@require_role("admin", "agent")
def create_order():
    payload = request.get_json(silent=True) or {}
    customer_name = str(payload.get("customer_name", "")).strip() or "Customer"
    customer_email = str(payload.get("customer_email", "")).strip().lower()
    items_summary = str(payload.get("items_summary", "")).strip()
    if not items_summary:
        return jsonify({"error": "Items description is required."}), 400
    try:
        total_amount = max(0.0, float(payload.get("total_amount", 0) or 0))
    except (TypeError, ValueError):
        total_amount = 0.0
    try:
        stage_index = max(0, min(4, int(payload.get("stage_index", 0))))
    except (TypeError, ValueError):
        stage_index = 0

    stage_meta = db.ORDER_STAGE_META[stage_index]
    order_id = str(payload.get("order_id", "")).strip().upper() or f"ORD-{''.join(random.choices(string.digits, k=6))}"
    if not order_id.startswith("ORD-"):
        order_id = f"ORD-{order_id}"
    location = str(payload.get("location", "")).strip() or stage_meta[2]
    eta = str(payload.get("eta", "")).strip() or stage_meta[3]
    carrier = str(payload.get("carrier", "")).strip() or "SmartShip Express"
    tracking = "HV" + "".join(random.choices(string.digits, k=10))
    ts = db.now_iso()

    try:
        with db.get_db() as conn:
            conn.execute(
                """INSERT INTO orders
                   (order_id, customer_name, customer_email, items_summary, total_amount, stage_index, status, detail, location, eta, carrier, tracking, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (order_id, customer_name, customer_email, items_summary, total_amount,
                 stage_index, stage_meta[0], stage_meta[1], location, eta, carrier, tracking, ts, ts),
            )
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    except Exception:
        return jsonify({"error": f"Order {order_id} already exists."}), 409

    return jsonify({"success": True, "order": dict(row)}), 201


@app.put("/api/orders/<order_id>")
@require_role("admin", "agent")
def update_order(order_id):
    payload = request.get_json(silent=True) or {}
    oid = order_id.strip().upper()
    ts = db.now_iso()
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE UPPER(order_id) = ?", (oid,)).fetchone()
        if not row:
            return jsonify({"error": "Order not found."}), 404
        try:
            stage_index = max(0, min(4, int(payload.get("stage_index", row["stage_index"]))))
        except (TypeError, ValueError):
            stage_index = row["stage_index"]
        stage_meta = db.ORDER_STAGE_META[stage_index]
        location = str(payload.get("location", row["location"])).strip() or stage_meta[2]
        eta = str(payload.get("eta", row["eta"])).strip() or stage_meta[3]
        carrier = str(payload.get("carrier", row["carrier"])).strip() or row["carrier"]
        changed_status = stage_index != row["stage_index"]
        conn.execute(
            """UPDATE orders SET stage_index=?, status=?, detail=?, location=?, eta=?, carrier=?, updated_at=?
               WHERE order_id=?""",
            (stage_index, stage_meta[0], stage_meta[1], location, eta, carrier, ts, row["order_id"]),
        )
        updated = conn.execute("SELECT * FROM orders WHERE order_id = ?", (row["order_id"],)).fetchone()

    if changed_status and row["customer_email"]:
        notifications.create_notification(
            title=f"Order {row['order_id']} — {stage_meta[0]}",
            body=f"Your order ({row['items_summary']}) is now {stage_meta[0]}. Location: {location}. ETA: {eta}.",
            email=row["customer_email"],
            kind="order_update",
        )
    return jsonify({"success": True, "order": dict(updated)})


@app.delete("/api/orders/<order_id>")
@require_role("admin")
def delete_order(order_id):
    oid = order_id.strip().upper()
    with db.get_db() as conn:
        cur = conn.execute("DELETE FROM orders WHERE UPPER(order_id) = ?", (oid,))
        if cur.rowcount == 0:
            return jsonify({"error": "Order not found."}), 404
    return jsonify({"success": True})


# ==============================================================================
# Tickets & Notifications
# ==============================================================================

@app.post("/api/tickets")
@_rate_limit("tickets", 20, 60)
def create_ticket():
    payload = request.get_json(silent=True) or {}
    required = ["name", "email", "subject", "description"]
    missing = [f for f in required if not str(payload.get(f, "")).strip()]
    if missing:
        return jsonify({"error": f"Missing fields: {', '.join(missing)}"}), 400
    email = str(payload["email"]).strip()
    if not _valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400

    ticket_no, prio = _create_ticket_record(
        name=str(payload["name"]),
        email=email,
        subject=str(payload["subject"]),
        description=str(payload["description"]),
        priority=str(payload.get("priority", "medium")),
        session_id=str(payload.get("session_id", "anonymous")),
        user_id=g.user["id"] if g.user else None,
        actor=g.user["name"] if g.user else str(payload["name"]).strip(),
    )
    return jsonify({
        "success": True,
        "ticket_no": ticket_no,
        "priority": prio,
        "message": f"Ticket {ticket_no} created ({prio.upper()} priority). Our team will reply shortly.",
    }), 201


@app.get("/api/tickets")
def list_tickets():
    session_id = request.args.get("session_id", "").strip()
    status = request.args.get("status", "").strip().lower().replace(" ", "_")
    priority = request.args.get("priority", "").strip().lower()
    search = request.args.get("q", "").strip()

    clauses, params = [], []
    if g.user and g.user["role"] in ("admin", "agent"):
        if session_id:
            clauses.append("t.session_id = ?")
            params.append(session_id)
    elif g.user:
        if session_id:
            clauses.append("(t.user_id = ? OR t.session_id = ?)")
            params.extend([g.user["id"], session_id])
        else:
            clauses.append("t.user_id = ?")
            params.append(g.user["id"])
    elif session_id:
        clauses.append("t.session_id = ?")
        params.append(session_id)
    else:
        return jsonify({"tickets": []})

    if status in ("open", "in_progress", "resolved"):
        clauses.append("t.status = ?")
        params.append(status)
    if priority in ("low", "medium", "high"):
        clauses.append("t.priority = ?")
        params.append(priority)
    if search:
        like = f"%{search}%"
        clauses.append("(t.ticket_no LIKE ? OR t.subject LIKE ? OR t.email LIKE ?)")
        params.extend([like, like, like])

    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    with db.get_db() as conn:
        rows = conn.execute(f"""
            SELECT t.ticket_no, t.subject, t.description, t.name, t.email, t.priority, t.status,
                   t.session_id, t.assigned_agent_id, u.name AS assigned_agent_name,
                   t.created_at, t.updated_at
            FROM tickets t
            LEFT JOIN users u ON u.id = t.assigned_agent_id
            {where}
            ORDER BY t.id DESC LIMIT 100
        """, params).fetchall()
    return jsonify({"tickets": [dict(r) for r in rows]})


@app.get("/api/tickets/<ticket_no>")
def get_ticket(ticket_no):
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT t.*, u.name AS assigned_agent_name
            FROM tickets t
            LEFT JOIN users u ON u.id = t.assigned_agent_id
            WHERE t.ticket_no = ?
        """, (ticket_no.upper(),)).fetchone()
        if not row:
            return jsonify({"error": "Ticket not found."}), 404
        if not _can_access_ticket(row):
            return jsonify({"error": "Forbidden: ticket belongs to another account."}), 403
        events = conn.execute(
            "SELECT actor_name, event_type, detail, created_at FROM ticket_events WHERE ticket_no = ? ORDER BY id ASC",
            (ticket_no.upper(),),
        ).fetchall()
    data = dict(row)
    data["events"] = [dict(e) for e in events]
    return jsonify(data)


@app.put("/api/tickets/<ticket_no>")
@require_role("admin", "agent")
def update_ticket(ticket_no):
    payload = request.get_json(silent=True) or {}
    tno = ticket_no.upper()
    ts = db.now_iso()
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM tickets WHERE ticket_no = ?", (tno,)).fetchone()
        if not row:
            return jsonify({"error": "Ticket not found."}), 404

        new_status = _normalize_status(payload.get("status", row["status"]))
        new_priority = _normalize_priority(payload.get("priority", row["priority"]))
        new_agent = payload.get("assigned_agent_id", row["assigned_agent_id"])
        note = str(payload.get("note", "")).strip()

        changes = []
        if new_status != row["status"]:
            changes.append(f"Status changed to {new_status.replace('_', ' ').title()}")
        if new_priority != row["priority"]:
            changes.append(f"Priority changed to {new_priority.upper()}")
        if new_agent != row["assigned_agent_id"]:
            agent_name = "Unassigned"
            if new_agent:
                ag = conn.execute("SELECT name FROM users WHERE id = ?", (new_agent,)).fetchone()
                agent_name = ag["name"] if ag else f"Agent #{new_agent}"
            changes.append(f"Assigned to {agent_name}")

        conn.execute(
            "UPDATE tickets SET status = ?, priority = ?, assigned_agent_id = ?, updated_at = ? WHERE ticket_no = ?",
            (new_status, new_priority, new_agent or None, ts, tno),
        )
        for ch in changes:
            conn.execute(
                "INSERT INTO ticket_events (ticket_no, actor_name, event_type, detail, created_at) VALUES (?, ?, 'updated', ?, ?)",
                (tno, g.user["name"], ch, ts),
            )
        if note:
            conn.execute(
                "INSERT INTO ticket_events (ticket_no, actor_name, event_type, detail, created_at) VALUES (?, ?, 'note', ?, ?)",
                (tno, g.user["name"], note, ts),
            )
    if changes:
        notifications.create_notification(
            title=f"Ticket {tno} updated",
            body="; ".join(changes),
            user_id=row["user_id"],
            email=row["email"],
            kind="ticket_update",
        )
    return jsonify({"success": True, "ticket_no": tno, "status": new_status, "priority": new_priority})


@app.get("/api/notifications")
@require_auth
def list_notifications():
    with db.get_db() as conn:
        if g.user["role"] == "admin":
            rows = conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT 40").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM notifications WHERE user_id = ? OR email = ? ORDER BY id DESC LIMIT 40",
                (g.user["id"], g.user["email"]),
            ).fetchall()
    return jsonify({"notifications": [dict(r) for r in rows]})


@app.post("/api/notifications/read")
@require_auth
def mark_notifications_read():
    with db.get_db() as conn:
        conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ? OR email = ?", (g.user["id"], g.user["email"]))
    return jsonify({"success": True})


# ==============================================================================
# Knowledge Base & Semantic Search (RAG)
# ==============================================================================

@app.get("/api/kb/documents")
@require_role("admin", "agent")
def kb_list_docs():
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT d.*, u.name AS uploaded_by_name
            FROM kb_documents d
            LEFT JOIN users u ON u.id = d.uploaded_by
            ORDER BY d.id DESC
        """).fetchall()
    return jsonify({"documents": [dict(r) for r in rows]})


@app.post("/api/kb/documents")
@require_role("admin", "agent")
def kb_upload_doc():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded."}), 400
    try:
        doc = rag.ingest_document(request.files["file"], uploaded_by=g.user["id"])
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"success": True, "document": doc}), 201


@app.patch("/api/kb/documents/<int:doc_id>")
@require_role("admin", "agent")
def kb_toggle_doc(doc_id):
    payload = request.get_json(silent=True) or {}
    is_active = 1 if payload.get("is_active", True) else 0
    with db.get_db() as conn:
        conn.execute("UPDATE kb_documents SET is_active = ? WHERE id = ?", (is_active, doc_id))
    return jsonify({"success": True, "id": doc_id, "is_active": bool(is_active)})


@app.delete("/api/kb/documents/<int:doc_id>")
@require_role("admin", "agent")
def kb_delete_doc(doc_id):
    if not rag.delete_document(doc_id):
        return jsonify({"error": "Document not found."}), 404
    return jsonify({"success": True})


@app.post("/api/kb/search")
def kb_search():
    payload = request.get_json(silent=True) or {}
    query = str(payload.get("query", "")).strip()
    if not query:
        return jsonify({"error": "Query is required."}), 400
    hits = rag.semantic_search(query, top_k=5, min_score=0.10, include_faqs=True)
    return jsonify({"query": query, "results": hits})


@app.get("/api/faqs")
def list_faqs():
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM faqs ORDER BY category ASC, intent ASC").fetchall()
    return jsonify({"faqs": [dict(r) for r in rows]})


@app.post("/api/faqs")
@require_role("admin", "agent")
def save_faq():
    payload = request.get_json(silent=True) or {}
    intent = re.sub(r"[^a-z0-9_]+", "_", str(payload.get("intent", "")).strip().lower()).strip("_")
    category = str(payload.get("category", "General")).strip() or "General"
    keywords = str(payload.get("keywords", "")).strip()
    answer_en = str(payload.get("answer_en", "")).strip()
    answer_hi = str(payload.get("answer_hi", "")).strip() or answer_en
    if not intent or not keywords or not answer_en:
        return jsonify({"error": "Intent, keywords, and English answer are required."}), 400
    ts = db.now_iso()
    with db.get_db() as conn:
        exists = conn.execute("SELECT id FROM faqs WHERE intent = ?", (intent,)).fetchone()
        if exists:
            conn.execute(
                "UPDATE faqs SET category=?, keywords=?, answer_en=?, answer_hi=?, is_active=1, updated_at=? WHERE intent=?",
                (category, keywords, answer_en, answer_hi, ts, intent),
            )
        else:
            conn.execute(
                "INSERT INTO faqs (intent, category, keywords, answer_en, answer_hi, suggestions_en, suggestions_hi, is_active, updated_at) VALUES (?, ?, ?, ?, ?, '[]', '[]', 1, ?)",
                (intent, category, keywords, answer_en, answer_hi, ts),
            )
    return jsonify({"success": True, "intent": intent}), 201


@app.delete("/api/faqs/<int:faq_id>")
@require_role("admin")
def delete_faq(faq_id):
    with db.get_db() as conn:
        conn.execute("DELETE FROM faqs WHERE id = ?", (faq_id,))
    return jsonify({"success": True})


# ==============================================================================
# Human Agent Dashboard APIs
# ==============================================================================

@app.put("/api/agent/availability")
@require_role("agent", "admin")
def set_availability():
    payload = request.get_json(silent=True) or {}
    status = str(payload.get("availability", "online")).strip().lower()
    if status not in ("online", "busy", "offline"):
        return jsonify({"error": "Invalid availability status."}), 400
    with db.get_db() as conn:
        conn.execute("UPDATE users SET availability = ?, last_seen = ? WHERE id = ?", (status, db.now_iso(), g.user["id"]))
    return jsonify({"success": True, "availability": status})


@app.get("/api/agent/queue")
@require_role("agent", "admin")
def agent_queue():
    with db.get_db() as conn:
        threads = conn.execute("""
            SELECT t.*, u.name AS customer_name, u.email AS customer_email, a.name AS agent_name,
                   (SELECT COUNT(*) FROM conversations c WHERE c.session_id = t.id) AS message_count,
                   (SELECT c.message FROM conversations c WHERE c.session_id = t.id ORDER BY c.id DESC LIMIT 1) AS last_message
            FROM conversation_threads t
            LEFT JOIN users u ON u.id = t.user_id
            LEFT JOIN users a ON a.id = t.assigned_agent_id
            ORDER BY (t.mode = 'human') DESC, t.updated_at DESC
            LIMIT 60
        """).fetchall()
        agents = conn.execute(
            "SELECT id, name, email, availability, last_seen FROM users WHERE role IN ('agent', 'admin') AND is_active = 1 ORDER BY role, name"
        ).fetchall()
    return jsonify({
        "conversations": [dict(t) for t in threads],
        "agents": [dict(a) for a in agents],
    })


@app.post("/api/agent/conversations/<session_id>/reply")
@require_role("agent", "admin")
def agent_reply(session_id):
    payload = request.get_json(silent=True) or {}
    message = str(payload.get("message", "")).strip()
    if not message:
        return jsonify({"error": "Message cannot be empty."}), 400
    ts = db.now_iso()
    with db.get_db() as conn:
        thread = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
        if not thread:
            return jsonify({"error": "Conversation not found."}), 404
        # Compute simple response time since last user message
        last_user = conn.execute(
            "SELECT created_at FROM conversations WHERE session_id = ? AND role = 'user' ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        rt_ms = 500
        if last_user:
            try:
                delta = datetime.fromisoformat(ts) - datetime.fromisoformat(last_user["created_at"])
                rt_ms = max(100, int(delta.total_seconds() * 1000))
            except Exception:
                pass
        cur = conn.execute(
            """INSERT INTO conversations (session_id, role, message, intent, confidence, sentiment, agent_id, response_time_ms, created_at)
               VALUES (?, 'agent', ?, 'human_reply', 1.0, 'neutral', ?, ?, ?)""",
            (session_id, message, g.user["id"], rt_ms, ts),
        )
        conn.execute(
            "UPDATE conversation_threads SET mode = 'human', assigned_agent_id = ?, updated_at = ? WHERE id = ?",
            (g.user["id"], ts, session_id),
        )
    return jsonify({"success": True, "message_id": cur.lastrowid, "timestamp": ts, "agent_name": g.user["name"]})


@app.patch("/api/agent/conversations/<session_id>")
@require_role("agent", "admin")
def agent_update_conversation(session_id):
    payload = request.get_json(silent=True) or {}
    ts = db.now_iso()
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (session_id,)).fetchone()
        if not row:
            return jsonify({"error": "Conversation not found."}), 404
        mode = payload.get("mode", row["mode"])
        status = payload.get("status", row["status"])
        assigned = payload.get("assigned_agent_id", row["assigned_agent_id"])
        resolved_at = ts if status == "resolved" else (None if status == "open" else row["resolved_at"])
        conn.execute(
            "UPDATE conversation_threads SET mode=?, status=?, assigned_agent_id=?, updated_at=?, resolved_at=? WHERE id=?",
            (mode, status, assigned or None, ts, resolved_at, session_id),
        )
    return jsonify({"success": True, "mode": mode, "status": status})


# ==============================================================================
# Admin Dashboard & User Management
# ==============================================================================

@app.get("/api/admin/analytics")
@require_role("admin")
def admin_analytics():
    range_key = request.args.get("range", "week").lower()
    days = {"day": 1, "week": 7, "month": 30}.get(range_key, 7)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    with db.get_db() as conn:
        total_customers = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'customer'").fetchone()[0]
        total_conversations = conn.execute("SELECT COUNT(*) FROM conversation_threads").fetchone()[0]
        resolved_tickets = conn.execute("SELECT COUNT(*) FROM tickets WHERE status = 'resolved'").fetchone()[0]
        open_tickets = conn.execute("SELECT COUNT(*) FROM tickets WHERE status != 'resolved'").fetchone()[0]
        avg_rt = conn.execute("SELECT AVG(response_time_ms) FROM conversations WHERE response_time_ms IS NOT NULL").fetchone()[0] or 0

        # CSAT from 1-5 feedback + thumbs ratings
        fb_avg = conn.execute("SELECT AVG(rating) FROM feedback").fetchone()[0]
        up_cnt = conn.execute("SELECT COUNT(*) FROM conversations WHERE rating = 1").fetchone()[0]
        down_cnt = conn.execute("SELECT COUNT(*) FROM conversations WHERE rating = -1").fetchone()[0]
        if fb_avg is not None:
            csat = round((fb_avg / 5.0) * 100, 1)
        elif (up_cnt + down_cnt) > 0:
            csat = round((up_cnt / (up_cnt + down_cnt)) * 100, 1)
        else:
            csat = 100.0

        # Daily trend buckets
        trend_rows = conn.execute(
            "SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS cnt FROM conversations WHERE created_at >= ? GROUP BY day ORDER BY day ASC",
            (cutoff,),
        ).fetchall()
        intent_rows = conn.execute(
            "SELECT intent, COUNT(*) AS cnt FROM conversations WHERE intent IS NOT NULL AND created_at >= ? GROUP BY intent ORDER BY cnt DESC LIMIT 8",
            (cutoff,),
        ).fetchall()
        sentiment_rows = conn.execute(
            "SELECT COALESCE(sentiment, 'neutral') AS s, COUNT(*) AS cnt FROM conversations WHERE role = 'user' AND created_at >= ? GROUP BY s",
            (cutoff,),
        ).fetchall()
        agent_stats = conn.execute("""
            SELECT u.id, u.name, u.availability,
                   (SELECT COUNT(*) FROM tickets t WHERE t.assigned_agent_id = u.id AND t.status = 'resolved') AS resolved_tickets,
                   (SELECT COUNT(*) FROM conversations c WHERE c.agent_id = u.id) AS replies_sent
            FROM users u WHERE u.role IN ('agent', 'admin') ORDER BY u.role, u.name
        """).fetchall()

    return jsonify({
        "range": range_key,
        "kpis": {
            "total_customers": total_customers,
            "total_conversations": total_conversations,
            "resolved_queries": resolved_tickets,
            "unresolved_queries": open_tickets,
            "avg_response_ms": round(avg_rt),
            "csat_score": csat,
            "thumbs_up": up_cnt,
            "thumbs_down": down_cnt,
        },
        "trend": [dict(r) for r in trend_rows],
        "intents": [dict(r) for r in intent_rows],
        "sentiments": {r["s"]: r["cnt"] for r in sentiment_rows},
        "agents": [dict(r) for r in agent_stats],
    })


@app.get("/api/admin/users")
@require_role("admin")
def admin_list_users():
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY role ASC, id DESC").fetchall()
    return jsonify({"users": [_public_user(r) for r in rows]})


@app.post("/api/admin/users")
@require_role("admin")
def admin_create_user():
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name", "")).strip()
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))
    role = str(payload.get("role", "agent")).strip().lower()
    if role not in ("customer", "agent", "admin"):
        return jsonify({"error": "Invalid role."}), 400
    if len(name) < 2 or not _valid_email(email) or len(password) < 6:
        return jsonify({"error": "Provide valid name, email, and password (6+ chars)."}), 400
    ts = db.now_iso()
    try:
        with db.get_db() as conn:
            cur = conn.execute(
                "INSERT INTO users (name, email, password_hash, role, availability, is_active, created_at) VALUES (?, ?, ?, ?, 'online', 1, ?)",
                (name, email, generate_password_hash(password), role, ts),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
    except Exception:
        return jsonify({"error": "Email already exists."}), 409
    return jsonify({"user": _public_user(row)}), 201


@app.patch("/api/admin/users/<int:user_id>")
@require_role("admin")
def admin_update_user(user_id):
    payload = request.get_json(silent=True) or {}
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found."}), 404
        role = str(payload.get("role", row["role"])).lower()
        if role not in ("customer", "agent", "admin"):
            role = row["role"]
        is_active = 1 if payload.get("is_active", bool(row["is_active"])) else 0
        if user_id == g.user["id"] and (not is_active or role != "admin"):
            return jsonify({"error": "You cannot disable or demote your own admin account."}), 400
        conn.execute("UPDATE users SET role = ?, is_active = ? WHERE id = ?", (role, is_active, user_id))
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return jsonify({"user": _public_user(updated)})


# ==============================================================================
# Optional WhatsApp Business Cloud API Webhook
# ==============================================================================

@app.get("/api/whatsapp/webhook")
def whatsapp_verify():
    token = os.environ.get("WHATSAPP_VERIFY_TOKEN", "smartassist-verify")
    if request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == token:
        return Response(request.args.get("hub.challenge", ""), status=200)
    return jsonify({"error": "Verification failed."}), 403


@app.post("/api/whatsapp/webhook")
def whatsapp_incoming():
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("text", "")).strip()
    sender = str(payload.get("from", "whatsapp-guest")).strip()
    if not text:
        try:
            text = payload["entry"][0]["changes"][0]["value"]["messages"][0]["text"]["body"]
            sender = payload["entry"][0]["changes"][0]["value"]["messages"][0]["from"]
        except Exception:
            return jsonify({"status": "ignored"}), 200
    res = ai_engine.generate_reply(text, f"wa-{sender}", [], "auto")
    return jsonify({"status": "ok", "to": sender, "reply": res["reply"], "intent": res["intent"]})


if __name__ == "__main__":
    init_db()
    ensemble.engine.start_neural_warmup()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
