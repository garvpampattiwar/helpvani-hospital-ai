"""Comprehensive tests for SmartAssist Enterprise AI Support Platform."""

import io
import pytest
import app as sa
import db


@pytest.fixture()
def client(tmp_path, monkeypatch):
    test_db = tmp_path / "test.db"
    test_uploads = tmp_path / "uploads"
    monkeypatch.setattr(sa, "DB_PATH", test_db)
    monkeypatch.setattr(db, "DB_PATH", test_db)
    monkeypatch.setattr(db, "UPLOAD_DIR", test_uploads)
    sa.app.config["TESTING"] = True
    sa.app.config["DISABLE_RATE_LIMIT"] = True
    sa._RATE_BUCKETS.clear()
    sa.init_db()
    with sa.app.test_client() as c:
        yield c


def _login(client, email, password):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_health(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "ok"
    assert data["faqs"] >= 15


def test_auth_rbac_and_profile(client):
    # Unauthenticated access blocked on admin & agent routes
    assert client.get("/api/admin/analytics").status_code == 401
    assert client.get("/api/admin/users").status_code == 401
    assert client.get("/api/agent/queue").status_code == 401

    # Register customer
    reg = client.post("/api/auth/register", json={
        "name": "Aarav Test", "email": "aarav@example.com", "password": "Password123", "language": "hi"
    })
    assert reg.status_code == 201
    assert reg.get_json()["user"]["role"] == "customer"
    assert "password_hash" not in reg.get_json()["user"]

    # Customer cannot access admin/agent endpoints
    assert client.get("/api/admin/analytics").status_code == 403
    assert client.get("/api/admin/users").status_code == 403

    # Profile update
    upd = client.put("/api/profile", json={"name": "Aarav Updated", "phone": "9999999999", "language": "en"})
    assert upd.status_code == 200
    assert upd.get_json()["user"]["name"] == "Aarav Updated"

    # Logout & login as agent (must NOT access admin endpoints)
    client.post("/api/auth/logout")
    assert _login(client, "agent@smartassist.local", "Agent@12345").status_code == 200
    assert client.get("/api/agent/queue").status_code == 200
    assert client.get("/api/admin/analytics?range=week").status_code == 403
    assert client.get("/api/admin/users").status_code == 403

    # Logout & login as admin
    client.post("/api/auth/logout")
    assert _login(client, "admin@smartassist.local", "wrong").status_code == 401
    assert _login(client, "admin@smartassist.local", "Admin@12345").status_code == 200
    assert client.get("/api/admin/analytics?range=week").status_code == 200
    assert client.get("/api/admin/users").status_code == 200


@pytest.mark.parametrize("prompt,expected_intent", [
    ("hello", "greeting"),
    ("how to place order", "place_order"),
    ("change my delivery address", "modify_order"),
    ("do you have any discount codes?", "discounts"),
    ("where is my order", "order_status"),
    ("cancel my order", "cancel_order"),
    ("payment failed", "payment"),
    ("need mony bak", "refund"),
    ("wher is my ordr", "order_status"),
    ("cancl pls", "cancel_order"),
    ("I didn't receive the cash I spent", "refund"),
    ("can I swap this shirt for a bigger size", "returns"),
    ("the courier never arrived", "order_status"),
    ("I forgot my secret code to sign in", "account"),
    ("What's the weather in Mumbai?", "fallback"),
    ("Tell me a joke", "fallback"),
])
def test_intents_and_fuzzy_typos(client, prompt, expected_intent):
    res = client.post("/api/chat", json={"message": prompt, "session_id": "t-intent"}).get_json()
    assert res["intent"] == expected_intent
    assert "ensemble" in res and len(res["ensemble"]["model_votes"]) == 3


def test_hindi_and_hinglish_support(client):
    hi = client.post("/api/chat", json={"message": "नमस्ते, रिफंड पॉलिसी क्या है?", "session_id": "t-hi"}).get_json()
    assert hi["language"] == "hi"
    assert hi["intent"] == "refund"
    assert "रिफंड" in hi["reply"]

    hing = client.post("/api/chat", json={"message": "mera order kaha hai", "session_id": "t-hi2"}).get_json()
    assert hing["intent"] == "order_status"
    assert hing["language"] == "hi"


def test_context_memory_order_tracking(client):
    first = client.post("/api/chat", json={"message": "ORD-482913", "session_id": "t-ctx"}).get_json()
    assert first["order"]["order_id"] == "ORD-482913"
    # Follow-up without repeating the ID
    follow = client.post("/api/chat", json={"message": "where is it now?", "session_id": "t-ctx"}).get_json()
    assert follow["intent"] == "order_status"
    assert follow["order"]["order_id"] == "ORD-482913"
    assert follow["order"]["tracking"] == first["order"]["tracking"]


def test_rag_upload_search_answer_and_delete(client):
    _login(client, "admin@smartassist.local", "Admin@12345")
    content = b"Our Quantum Headphones come with a special 36-month extended replacement plan exclusively for VIP members."
    up = client.post(
        "/api/kb/documents",
        data={"file": (io.BytesIO(content), "vip_policy.txt")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 201
    doc_id = up.get_json()["document"]["id"]
    assert up.get_json()["document"]["chunk_count"] >= 1

    # Semantic search finds it
    srch = client.post("/api/kb/search", json={"query": "Quantum Headphones VIP replacement plan"}).get_json()
    assert any("vip_policy.txt" in r["title"] for r in srch["results"])

    # Chat grounds answer on uploaded document
    chat = client.post("/api/chat", json={
        "message": "What is the Quantum Headphones VIP replacement plan?",
        "session_id": "t-rag",
    }).get_json()
    assert chat["intent"] == "knowledge_base"
    assert "36-month" in chat["reply"]
    assert chat["sources"][0]["title"] == "vip_policy.txt"

    # Delete doc
    assert client.delete(f"/api/kb/documents/{doc_id}").status_code == 200


def test_tickets_lifecycle_notifications_and_handoff(client):
    # Create ticket as customer
    _login(client, "demo@smartassist.local", "Demo@12345")
    cr = client.post("/api/tickets", json={
        "name": "Demo Customer", "email": "demo@smartassist.local",
        "subject": "Missing cable", "description": "No USB cable in box",
        "priority": "high", "session_id": "t-life",
    })
    assert cr.status_code == 201
    tno = cr.get_json()["ticket_no"]

    # Customer has notification
    notifs = client.get("/api/notifications").get_json()["notifications"]
    assert any(tno in n["title"] for n in notifs)

    # Handoff to human agent
    ho = client.post("/api/conversations/t-life/handoff").get_json()
    assert ho["mode"] == "human"

    # Message while in human mode is queued
    queued = client.post("/api/chat", json={"message": "Is anyone there?", "session_id": "t-life"}).get_json()
    assert queued["queued"] is True

    # Agent logs in, replies live, and updates ticket status
    client.post("/api/auth/logout")
    _login(client, "agent@smartassist.local", "Agent@12345")
    rep = client.post("/api/agent/conversations/t-life/reply", json={"message": "Hi, Rohan here! Checking your box."})
    assert rep.status_code == 200

    upd = client.put(f"/api/tickets/{tno}", json={"status": "resolved", "note": "Replacement cable dispatched"})
    assert upd.status_code == 200

    detail = client.get(f"/api/tickets/{tno}").get_json()
    assert detail["status"] == "resolved"
    assert len(detail["events"]) >= 3


def test_summary_pdf_rating_and_feedback(client):
    msg = client.post("/api/chat", json={"message": "ORD-482913", "session_id": "t-pdf"}).get_json()
    assert client.post(f"/api/messages/{msg['message_id']}/rate", json={"rating": 1}).status_code == 200
    assert client.post("/api/feedback", json={"rating": 5, "comment": "Super helpful!", "session_id": "t-pdf"}).status_code == 201

    summ = client.post("/api/conversations/t-pdf/summary").get_json()
    assert "ORD-482913" in summ["summary"]

    pdf_res = client.get("/api/conversations/t-pdf/pdf")
    assert pdf_res.status_code == 200
    assert pdf_res.mimetype == "application/pdf"
    assert pdf_res.data.startswith(b"%PDF")


def test_security_isolation_and_self_lockout_guard(client):
    # Alice registers, chats, and creates ticket
    client.post("/api/auth/register", json={"name": "Alice", "email": "alice@test.local", "password": "Password1"})
    client.post("/api/chat", json={"message": "Alice private chat", "session_id": "alice-s1"})
    tno = client.post("/api/tickets", json={
        "name": "Alice", "email": "alice@test.local",
        "subject": "Private", "description": "Secret", "session_id": "alice-s1",
    }).get_json()["ticket_no"]
    client.post("/api/auth/logout")

    # Bob cannot access or modify Alice's chat or ticket
    client.post("/api/auth/register", json={"name": "Bob", "email": "bob@test.local", "password": "Password1"})
    assert client.get("/api/history?session_id=alice-s1").status_code == 403
    assert client.post("/api/chat", json={"message": "Injected", "session_id": "alice-s1"}).status_code == 403
    assert client.post("/api/conversations/alice-s1/handoff").status_code == 403
    assert client.get(f"/api/tickets/{tno}").status_code == 403
    client.post("/api/auth/logout")

    # Admin cannot disable or demote self
    _login(client, "admin@smartassist.local", "Admin@12345")
    me_id = client.get("/api/auth/me").get_json()["user"]["id"]
    assert client.patch(f"/api/admin/users/{me_id}", json={"is_active": False}).status_code == 400
    assert client.patch(f"/api/admin/users/{me_id}", json={"role": "customer"}).status_code == 400


def test_real_orders_crud_and_not_found(client):
    # Non-existent order returns honest order_not_found (no fake status!)
    fake = client.post("/api/chat", json={"message": "ORD-999999", "session_id": "t-ord"}).get_json()
    assert fake["intent"] == "order_not_found"
    assert fake["order"] is None
    assert "couldn't find" in fake["reply"].lower()
    assert client.get("/api/orders/ORD-999999").status_code == 404

    # Seeded real orders return exact DB status
    confirmed = client.post("/api/chat", json={"message": "ORD-100002", "session_id": "t-ord"}).get_json()
    assert confirmed["order"]["status"] == "Order confirmed"

    # Agent creates and live-updates an order; chat reflects update instantly
    _login(client, "agent@smartassist.local", "Agent@12345")
    cr = client.post("/api/orders", json={
        "order_id": "ORD-555555",
        "customer_name": "Test Buyer",
        "customer_email": "demo@smartassist.local",
        "items_summary": "Gaming Mouse",
        "total_amount": 1499,
        "stage_index": 0,
    })
    assert cr.status_code == 201
    assert client.post("/api/chat", json={"message": "ORD-555555", "session_id": "t-ord2"}).get_json()["order"]["status"] == "Order confirmed"

    upd = client.put("/api/orders/ORD-555555", json={"stage_index": 2, "location": "Nagpur Hub", "eta": "Tomorrow"})
    assert upd.status_code == 200
    live = client.post("/api/chat", json={"message": "track ORD-555555", "session_id": "t-ord2"}).get_json()
    assert live["order"]["status"] == "In transit"
    assert live["order"]["location"] == "Nagpur Hub"


def test_hospital_appointments_doctors_emergency_and_kb(client):
    # Honest not-found for missing appointment
    miss = client.post("/api/chat", json={"message": "APT-9999", "session_id": "t-hosp"}).get_json()
    assert miss["intent"] == "appointment_not_found"
    assert miss["appointment"] is None
    assert client.get("/api/appointments/APT-9999").status_code == 404

    # Seeded appointment lookup
    apt = client.post("/api/chat", json={"message": "APT-1003", "session_id": "t-hosp"}).get_json()
    assert apt["intent"] == "appointment_status"
    assert apt["appointment"]["status"] == "Sample Collected"

    # Doctors directory card returned live
    docs = client.post("/api/chat", json={"message": "Which doctors are available?", "session_id": "t-hosp"}).get_json()
    assert docs["intent"] == "doctors_list"
    assert len(docs["doctors"]) >= 1

    # Emergency returns 108 alert
    em = client.post("/api/chat", json={"message": "my chest hurts emergency ambulance", "session_id": "t-hosp"}).get_json()
    assert em["intent"] == "emergency"
    assert "108" in em["reply"]

    # Hospital pre-seeded KB docs answer insurance & fasting questions
    ins = client.post("/api/chat", json={"message": "Does Star Health cashless insurance work?", "session_id": "t-hosp"}).get_json()
    assert ins["intent"] in ("insurance_tpa", "knowledge_base")
    assert "star health" in ins["reply"].lower()

    # Agent updates APT-1001 live to Report Ready
    _login(client, "agent@smartassist.local", "Agent@12345")
    upd = client.put("/api/appointments/APT-1001", json={"stage_index": 4, "report_note": "Normal ECG & CBC"})
    assert upd.status_code == 200
    after = client.post("/api/chat", json={"message": "APT-1001", "session_id": "t-hosp"}).get_json()
    assert after["appointment"]["status"] == "Report Ready"
    assert "Normal ECG" in after["appointment"]["report_note"]


def test_whatsapp_webhook_and_rate_limit(client):
    verify = client.get("/api/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=smartassist-verify&hub.challenge=12345")
    assert verify.status_code == 200
    assert verify.data == b"12345"

    wa = client.post("/api/whatsapp/webhook", json={"from": "919999999999", "text": "refund policy"}).get_json()
    assert wa["status"] == "ok"
    assert wa["intent"] == "refund"

    # Rate limit triggers 429
    sa.app.config["DISABLE_RATE_LIMIT"] = False
    sa._RATE_BUCKETS.clear()
    statuses = [client.post("/api/auth/login", json={"email": "x@y.com", "password": "bad"}).status_code for _ in range(21)]
    assert 429 in statuses
