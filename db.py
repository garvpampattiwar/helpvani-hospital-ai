"""Database schema, connection helper, and seed data for Helpvani."""

import os
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "smartassist.db"
UPLOAD_DIR = BASE_DIR / "uploads"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'customer',
            phone TEXT DEFAULT '',
            language TEXT NOT NULL DEFAULT 'auto',
            availability TEXT NOT NULL DEFAULT 'offline',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            last_seen TEXT
        );

        CREATE TABLE IF NOT EXISTS auth_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_hash TEXT UNIQUE NOT NULL,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS conversation_threads (
            id TEXT PRIMARY KEY,
            user_id INTEGER,
            guest_token TEXT,
            title TEXT NOT NULL DEFAULT 'New conversation',
            status TEXT NOT NULL DEFAULT 'open',
            mode TEXT NOT NULL DEFAULT 'ai',
            language TEXT NOT NULL DEFAULT 'auto',
            assigned_agent_id INTEGER,
            summary TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            resolved_at TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
            FOREIGN KEY (assigned_agent_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            message TEXT NOT NULL,
            intent TEXT,
            confidence REAL,
            sentiment TEXT,
            language TEXT,
            sources_json TEXT,
            agent_id INTEGER,
            response_time_ms INTEGER,
            rating INTEGER,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_no TEXT UNIQUE NOT NULL,
            session_id TEXT,
            user_id INTEGER,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            subject TEXT NOT NULL,
            description TEXT NOT NULL,
            priority TEXT NOT NULL DEFAULT 'medium',
            status TEXT NOT NULL DEFAULT 'open',
            assigned_agent_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
            FOREIGN KEY (assigned_agent_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS ticket_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_no TEXT NOT NULL,
            actor_name TEXT NOT NULL,
            event_type TEXT NOT NULL,
            detail TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS faqs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            intent TEXT UNIQUE NOT NULL,
            category TEXT NOT NULL,
            keywords TEXT NOT NULL,
            answer_en TEXT NOT NULL,
            answer_hi TEXT NOT NULL,
            suggestions_en TEXT NOT NULL DEFAULT '[]',
            suggestions_hi TEXT NOT NULL DEFAULT '[]',
            is_active INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS kb_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            original_name TEXT NOT NULL,
            stored_name TEXT UNIQUE NOT NULL,
            file_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            uploaded_by INTEGER,
            created_at TEXT NOT NULL,
            FOREIGN KEY (uploaded_by) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS kb_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            FOREIGN KEY (document_id) REFERENCES kb_documents(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            session_id TEXT,
            rating INTEGER NOT NULL,
            comment TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            email TEXT,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'info',
            is_read INTEGER NOT NULL DEFAULT 0,
            email_sent INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY,
            customer_name TEXT NOT NULL DEFAULT '',
            customer_email TEXT NOT NULL DEFAULT '',
            items_summary TEXT NOT NULL DEFAULT '',
            total_amount REAL NOT NULL DEFAULT 0,
            stage_index INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Order confirmed',
            detail TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL DEFAULT 'Processing',
            eta TEXT NOT NULL DEFAULT '3–5 business days',
            carrier TEXT NOT NULL DEFAULT 'SmartShip Express',
            tracking TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS appointments (
            apt_id TEXT PRIMARY KEY,
            patient_name TEXT NOT NULL,
            patient_email TEXT NOT NULL DEFAULT '',
            patient_phone TEXT NOT NULL DEFAULT '',
            doctor_name TEXT NOT NULL,
            department TEXT NOT NULL,
            test_or_reason TEXT NOT NULL,
            room_or_lab TEXT NOT NULL DEFAULT 'OPD Desk 1',
            slot_time TEXT NOT NULL DEFAULT '10:30 AM',
            fee REAL NOT NULL DEFAULT 0,
            stage_index INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Booked',
            detail TEXT NOT NULL DEFAULT '',
            report_note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS doctors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            department TEXT NOT NULL,
            qualification TEXT NOT NULL,
            opd_days TEXT NOT NULL,
            opd_time TEXT NOT NULL,
            room TEXT NOT NULL,
            fee REAL NOT NULL DEFAULT 500,
            available INTEGER NOT NULL DEFAULT 1
        );

        CREATE INDEX IF NOT EXISTS idx_conversations_session ON conversations(session_id);
        CREATE INDEX IF NOT EXISTS idx_threads_user ON conversation_threads(user_id);
        CREATE INDEX IF NOT EXISTS idx_tickets_session ON tickets(session_id);
        CREATE INDEX IF NOT EXISTS idx_tickets_no ON tickets(ticket_no);
        CREATE INDEX IF NOT EXISTS idx_events_ticket ON ticket_events(ticket_no);
        CREATE INDEX IF NOT EXISTS idx_chunks_doc ON kb_chunks(document_id);
        CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id);
        """)

        # Lightweight migrations for existing smartassist.db created by earlier version
        _ensure_columns(conn, "conversations", {
            "confidence": "REAL",
            "sentiment": "TEXT",
            "language": "TEXT",
            "sources_json": "TEXT",
            "agent_id": "INTEGER",
            "response_time_ms": "INTEGER",
            "rating": "INTEGER",
        })
        _ensure_columns(conn, "tickets", {
            "user_id": "INTEGER",
            "assigned_agent_id": "INTEGER",
            "updated_at": "TEXT",
        })

        _seed_users(conn)
        _seed_faqs(conn)
        _seed_orders(conn)
        _seed_doctors(conn)
        _seed_appointments(conn)
        _seed_hospital_kb_docs(conn)
        _backfill_threads(conn)


APT_STAGE_META = [
    ("Booked", "Your appointment / lab request is booked. Please arrive 15 minutes early with a valid ID."),
    ("Confirmed", "Confirmed by the clinic desk. Token has been reserved for your selected slot."),
    ("Sample Collected", "Your sample has been safely collected and labeled for laboratory analysis."),
    ("Testing", "Your sample is currently being processed by our pathology / diagnostics lab."),
    ("Report Ready", "Your report is ready! Download from the patient portal or collect at Desk 1."),
]


def _seed_doctors(conn):
    docs = [
        ("Dr. Ananya Deshmukh", "Cardiology", "MD, DM (Cardiology)", "Mon–Fri", "10:00 AM – 2:00 PM", "Room 204", 900, 1),
        ("Dr. Rajesh Kulkarni", "Orthopedics", "MS (Ortho)", "Mon–Sat", "11:00 AM – 4:00 PM", "Wing B · 108", 700, 1),
        ("Dr. Meera Joshi", "Pathology & Diagnostics", "MD (Pathology)", "Mon–Sat", "8:00 AM – 6:00 PM", "Main Lab · C3", 0, 1),
        ("Dr. Vivek Rao", "General Medicine", "MBBS, MD", "Mon–Sat", "9:00 AM – 5:00 PM", "Room 102", 500, 1),
        ("Dr. Priya Nair", "Dermatology", "MD (Skin & Hair)", "Tue–Sat", "2:00 PM – 7:00 PM", "Room 305", 650, 1),
        ("Dr. Siddharth Mehta", "Pediatrics", "MD (Pediatrics)", "Mon–Fri", "9:30 AM – 1:30 PM", "Wing A · 112", 600, 0),
    ]
    for d in docs:
        conn.execute(
            """INSERT OR IGNORE INTO doctors (name, department, qualification, opd_days, opd_time, room, fee, available)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            d,
        )


def _seed_appointments(conn):
    ts = now_iso()
    rows = [
        ("APT-1001", "Aarav Sharma", "demo@smartassist.local", "9820011223", "Dr. Ananya Deshmukh", "Cardiology", "Complete Blood Count (CBC) & ECG", "OPD Room 204", "Today · 11:00 AM", 900, 0, "Booked", APT_STAGE_META[0][1], "Bring previous prescriptions if any."),
        ("APT-1002", "Riya Kapoor", "riya@example.com", "9811122334", "Dr. Rajesh Kulkarni", "Orthopedics", "X-Ray Right Knee & Consult", "Wing B · Floor 1", "Today · 12:30 PM", 1200, 1, "Confirmed", APT_STAGE_META[1][1], "Token #B-14 reserved."),
        ("APT-1003", "Karan Patel", "karan@example.com", "9833344556", "Dr. Meera Joshi", "Pathology & Diagnostics", "Lipid Profile & HbA1c Test", "Main Lab · Counter 3", "Today · 8:30 AM", 850, 2, "Sample Collected", APT_STAGE_META[2][1], "Fasting sample received at 8:35 AM."),
        ("APT-1004", "Neha Verma", "neha@example.com", "9844455667", "Dr. Vivek Rao", "General Medicine", "Thyroid Panel (T3, T4, TSH)", "Automated Lab Wing", "Today · 9:15 AM", 650, 3, "Testing", APT_STAGE_META[3][1], "Expected report in ~4 hours."),
        ("APT-1005", "Demo Patient", "demo@smartassist.local", "9855566778", "Dr. Priya Nair", "Dermatology", "Vitamin D3 & B12 Lab Panel", "Report Desk 1", "Yesterday · 3:00 PM", 1400, 4, "Report Ready", APT_STAGE_META[4][1], "All values verified by pathologist. Ready for pickup."),
    ]
    for r in rows:
        conn.execute(
            """INSERT OR IGNORE INTO appointments
               (apt_id, patient_name, patient_email, patient_phone, doctor_name, department, test_or_reason, room_or_lab, slot_time, fee, stage_index, status, detail, report_note, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (*r, ts, ts),
        )


HOSPITAL_KB_FILES = {
    "Helpvani_Hospital_Brochure.txt": (
        "Helpvani Multispeciality Hospital — Patient Guide & Facilities\n\n"
        "Emergency & Ambulance: 24x7 Trauma and Cardiac Emergency Ward on Ground Floor (Gate 1). "
        "For ambulance pickup or life-threatening emergencies call 108 or our direct desk at +91-22-4000-1080.\n\n"
        "Departments: Cardiology, Orthopedics, General Medicine, Pediatrics, Dermatology, Pathology & Diagnostics, "
        "Gynecology, ENT, and Physiotherapy.\n\n"
        "OPD Timings: Monday to Saturday, 9:00 AM to 8:00 PM IST. Sunday: Emergency, ICU, Lab, and Pharmacy remain open 24x7.\n\n"
        "Visiting Hours: General wards 4:00 PM – 6:30 PM; ICU 11:00 AM – 12:00 PM and 5:00 PM – 6:00 PM (1 attendant at a time).\n\n"
        "Pharmacy & Parking: 24x7 in-house pharmacy beside Gate 2 with home medicine delivery within 5 km. "
        "Free 2-hour parking for OPD patients; valet available for senior citizens and wheelchair users."
    ),
    "Insurance_TPA_Partners.txt": (
        "Helpvani Hospital — Cashless Insurance & TPA Partner List\n\n"
        "Approved Insurance & TPA Partners:\n"
        "- Star Health & Allied Insurance\n"
        "- HDFC ERGO General Insurance\n"
        "- ICICI Lombard Health Care\n"
        "- Niva Bupa (Max Bupa) Health Insurance\n"
        "- Care Health Insurance\n"
        "- Bajaj Allianz General Insurance\n"
        "- Ayushman Bharat (PM-JAY) & CGHS empaneled packages\n\n"
        "Cashless Admission Process:\n"
        "1. Visit the TPA Helpdesk (Ground Floor, Desk 4) at least 4 hours before planned admission, or within 24 hours for emergencies.\n"
        "2. Submit policy card / e-card, Aadhaar or PAN ID proof, and doctor's admission note.\n"
        "3. Pre-authorization approval normally takes 2–4 hours.\n"
        "4. Room rent eligibility and non-medical consumables (gloves, kits) depend on your insurer policy.\n"
        "TPA Desk Email: tpa@helpvani-hospital.example | Hours: Mon–Sat 9:00 AM – 7:00 PM."
    ),
    "Lab_PreTest_Instructions.txt": (
        "Helpvani Diagnostics — Pre-Test & Fasting Instructions\n\n"
        "Fasting Blood Sugar (FBS) & Lipid Profile: Fast for 10 to 12 hours before sample collection. "
        "Plain drinking water is allowed; avoid tea, coffee, milk, juice, alcohol, and smoking.\n\n"
        "Thyroid Profile (T3, T4, TSH): Preferably done in the morning. Take regular thyroid tablets after the blood test unless your doctor advises otherwise.\n\n"
        "HbA1c & Complete Blood Count (CBC): No fasting required. Can be collected anytime between 7:30 AM and 6:00 PM.\n\n"
        "Abdomen / Pelvis Ultrasound: Fast for 6 hours for upper abdomen; drink 4–5 glasses of water 1 hour before pelvis scan and do not urinate until scan finishes.\n\n"
        "Urine Routine Culture: Collect mid-stream morning sample in a sterile container from Lab Counter 3.\n\n"
        "Report Turnaround Times: CBC & Sugar within 3 hours; Lipid & Thyroid within 6 hours; Vitamin D3/B12 within 24 hours. "
        "Track live status anytime using your APT ID (for example APT-1003 or APT-1005) in Helpvani Chat or Voice Assist."
    ),
}


def _seed_hospital_kb_docs(conn):
    """Auto-populate 3 real Hospital KB text documents for out-of-the-box Hybrid RAG."""
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    ts = now_iso()
    for fname, content in HOSPITAL_KB_FILES.items():
        exists = conn.execute("SELECT id FROM kb_documents WHERE original_name = ?", (fname,)).fetchone()
        if exists:
            continue
        stored = f"hospital_{fname}"
        dest = UPLOAD_DIR / stored
        dest.write_text(content, encoding="utf-8")
        # Merge short title lines with body sections so RAG never returns just a heading
        raw_parts = [p.strip() for p in content.split("\n\n") if p.strip()]
        chunks = []
        buf = ""
        for part in raw_parts:
            if not buf:
                buf = part
            elif len(buf) < 110:
                buf = buf + "\n\n" + part
            else:
                chunks.append(buf)
                buf = part
        if buf and len(buf) > 25:
            chunks.append(buf)
        cur = conn.execute(
            """INSERT INTO kb_documents (original_name, stored_name, file_type, size_bytes, chunk_count, is_active, uploaded_by, created_at)
               VALUES (?, ?, 'txt', ?, ?, 1, NULL, ?)""",
            (fname, stored, dest.stat().st_size, len(chunks), ts),
        )
        doc_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO kb_chunks (document_id, chunk_index, content) VALUES (?, ?, ?)",
            [(doc_id, idx, ch) for idx, ch in enumerate(chunks)],
        )


ORDER_STAGE_META = [
    ("Order confirmed", "We've received your order and it's being prepared.", "Processing", "3–5 business days"),
    ("Packed", "Your parcel is packed and waiting for courier pickup.", "Warehouse", "2–3 business days"),
    ("In transit", "Your parcel is on the way to the delivery hub.", "Regional Hub", "1–2 business days"),
    ("Out for delivery", "Your parcel is with the delivery agent today.", "Local Delivery Hub", "Today"),
    ("Delivered", "Your order was delivered. We hope you love it!", "Delivered", "Delivered"),
]


def _seed_orders(conn):
    ts = now_iso()
    defaults = [
        ("ORD-100002", "Aarav Sharma", "demo@smartassist.local", "Wireless Earbuds (Black)", 2499.0, 0, "Order confirmed", ORDER_STAGE_META[0][1], "Mumbai Fulfillment", "3–4 business days", "SmartShip Express", "HV1000021001"),
        ("ORD-100003", "Riya Kapoor", "riya@example.com", "Smart Watch Pro", 5999.0, 1, "Packed", ORDER_STAGE_META[1][1], "Delhi Warehouse", "2–3 business days", "SmartShip Express", "HV1000031002"),
        ("ORD-100004", "Karan Patel", "karan@example.com", "Mechanical Keyboard RGB", 3899.0, 2, "In transit", ORDER_STAGE_META[2][1], "Pune Transit Hub", "1–2 business days", "BlueDart Express", "HV1000041003"),
        ("ORD-771204", "Neha Verma", "neha@example.com", "USB-C Fast Power Bank 20000mAh", 1799.0, 3, "Out for delivery", ORDER_STAGE_META[3][1], "Local Delivery Hub", "Today by 8 PM", "SmartShip Express", "HV7712041004"),
        ("ORD-482913", "Demo Customer", "demo@smartassist.local", "Noise-Cancelling Headphones", 7499.0, 4, "Delivered", ORDER_STAGE_META[4][1], "Delivered", "Delivered", "SmartShip Express", "HV4829131005"),
    ]
    for row in defaults:
        conn.execute(
            """INSERT OR IGNORE INTO orders
               (order_id, customer_name, customer_email, items_summary, total_amount, stage_index, status, detail, location, eta, carrier, tracking, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (*row, ts, ts),
        )


def _backfill_threads(conn):
    """Ensure every legacy session in conversations has a conversation_threads row."""
    orphans = conn.execute("""
        SELECT c.session_id,
               MIN(c.created_at) AS first_at,
               MAX(c.created_at) AS last_at,
               (SELECT c2.message FROM conversations c2
                WHERE c2.session_id = c.session_id AND c2.role = 'user'
                ORDER BY c2.id ASC LIMIT 1) AS first_msg
        FROM conversations c
        LEFT JOIN conversation_threads t ON t.id = c.session_id
        WHERE t.id IS NULL
        GROUP BY c.session_id
    """).fetchall()
    for row in orphans:
        title = (row["first_msg"] or "Previous conversation").strip()[:60]
        conn.execute(
            """INSERT OR IGNORE INTO conversation_threads (id, user_id, title, status, mode, language, created_at, updated_at)
               VALUES (?, NULL, ?, 'open', 'ai', 'auto', ?, ?)""",
            (row["session_id"], title, row["first_at"], row["last_at"]),
        )


def _ensure_columns(conn, table, cols):
    existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for name, col_type in cols.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {col_type}")


def _seed_users(conn):
    ts = now_iso()
    defaults = [
        ("Admin User", "admin@smartassist.local", "Admin@12345", "admin", "online"),
        ("Rohan Verma", "agent@smartassist.local", "Agent@12345", "agent", "online"),
        ("Priya Nair", "priya@smartassist.local", "Agent@12345", "agent", "online"),
        ("Demo Customer", "demo@smartassist.local", "Demo@12345", "customer", "offline"),
    ]
    for name, email, pw, role, avail in defaults:
        row = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if not row:
            conn.execute(
                """INSERT INTO users (name, email, password_hash, role, availability, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (name, email, generate_password_hash(pw), role, avail, ts),
            )


SEED_FAQS = [
    {
        "intent": "greeting",
        "category": "General",
        "keywords": "hi,hello,hey,namaste,good morning,good evening,hola,नमस्ते,हैलो,हाय,प्रणाम",
        "answer_en": "Hello! I'm Helpvani, your AI support assistant. I can help with orders, refunds, shipping, payments, returns, warranty, uploaded knowledge-base docs, or connect you with a human agent. How can I help today?",
        "answer_hi": "नमस्ते! मैं Helpvani हूँ, आपका AI सपोर्ट असिस्टेंट। मैं ऑर्डर ट्रैकिंग, रिफंड, रिटर्न, शिपिंग, पेमेंट, वारंटी और अकाउंट से जुड़े सवालों में मदद कर सकता हूँ। बताइए मैं आपकी क्या सहायता करूँ?",
        "suggestions_en": '["How to place order","Track my order","Refund policy","Talk to a human"]',
        "suggestions_hi": '["ऑर्डर कैसे करें","मेरा ऑर्डर ट्रैक करें","रिफंड पॉलिसी","एजेंट से बात करें"]',
    },
    {
        "intent": "place_order",
        "category": "Orders",
        "keywords": "how to place order,place an order,place order,how to place an order,how to order,how do i order,how to buy,how do i buy,make an order,order online,buy,purchase,checkout,add to cart,cart,shop,ordering,ऑर्डर कैसे करें,खरीदना,ऑर्डर करना,ऑर्डर कैसे",
        "answer_en": "Placing an order is simple:\n\n1. Browse products and choose your preferred variant/size.\n2. Click **Add to Cart** (or **Buy Now**).\n3. Open your **Cart** and click **Proceed to Checkout**.\n4. Enter your shipping address and select a payment method (Card, UPI, Net Banking, or COD).\n5. Click **Place Order** — you'll receive an Order ID like `ORD-482913` immediately.",
        "answer_hi": "ऑर्डर करना बहुत आसान है:\n\n1. अपना पसंदीदा प्रोडक्ट और साइज़/वेरिएंट चुनें।\n2. **Add to Cart** (या **Buy Now**) पर क्लिक करें।\n3. **Cart** खोलकर **Proceed to Checkout** पर जाएं।\n4. अपना डिलीवरी पता भरें और पेमेंट मोड चुनें (कार्ड, UPI, नेट बैंकिंग या कैश ऑन डिलीवरी)।\n5. **Place Order** दबाएं — आपको तुरंत `ORD-482913` जैसा ऑर्डर आईडी मिल जाएगा।",
        "suggestions_en": '["Payment methods","Shipping times","Any discount codes?"]',
        "suggestions_hi": '["पेमेंट के तरीके","शिपिंग समय","कूपन कोड"]',
    },
    {
        "intent": "modify_order",
        "category": "Orders",
        "keywords": "modify order,edit order,change order,update order,edit my order,change my order,update my order,modify my order,change address,update address,wrong address,delivery address,change delivery address,shipping address,update phone,address,पता बदलना,एड्रेस बदलना,ऑर्डर बदलना",
        "answer_en": "You can update your shipping address or phone number before your order is packed under **Account → Orders → Manage Order**. If it has already shipped, I can connect you with an agent to request a reroute.",
        "answer_hi": "ऑर्डर पैक होने से पहले आप **Account → Orders → Manage Order** से अपना डिलीवरी पता या फ़ोन नंबर बदल सकते हैं। अगर ऑर्डर शिप हो चुका है, तो मैं आपको हमारे एजेंट से जोड़ सकता हूँ।",
        "suggestions_en": '["Cancel my order","Track my order","Talk to a human"]',
        "suggestions_hi": '["ऑर्डर रद्द करें","ऑर्डर ट्रैक करें","एजेंट से बात करें"]',
    },
    {
        "intent": "discounts",
        "category": "Orders",
        "keywords": "coupon,promo,promo code,discount,discount code,voucher,offer,offers,deal,sale,cashback,code,कूपन,डिस्काउंट,छूट,ऑफर",
        "answer_en": "Apply any valid promo code in the **Have a coupon?** field on the Checkout page before paying. One coupon is allowed per order, and free standard shipping applies automatically above $50.",
        "answer_hi": "पेमेंट से पहले Checkout पेज पर **Have a coupon?** बॉक्स में अपना प्रोमो कोड डालें। एक ऑर्डर पर एक ही कूपन लागू होता है।",
        "suggestions_en": '["How to place order","Shipping times","Payment methods"]',
        "suggestions_hi": '["ऑर्डर कैसे करें","शिपिंग समय","पेमेंट के तरीके"]',
    },
    {
        "intent": "order_status",
        "category": "Orders",
        "keywords": "order status,track my order,track order,where is my order,track,tracking,shipment,delivery status,parcel,courier,delivered,not delivered,mera order kaha hai,order kaha hai,order kahan hai,ऑर्डर ट्रैक,ऑर्डर कहाँ है,पार्सल,ट्रैकिंग,डिलीवरी स्टेटस",
        "answer_en": "I can track that right away. Please share your order ID (for example, `ORD-482913`) or check the **Demo orders** panel on the left.",
        "answer_hi": "मैं अभी आपका ऑर्डर ट्रैक कर सकता हूँ। कृपया अपना ऑर्डर आईडी (जैसे `ORD-482913`) भेजें।",
        "suggestions_en": '["ORD-482913","ORD-771204","Shipping times"]',
        "suggestions_hi": '["ORD-482913","ORD-771204","शिपिंग समय"]',
    },
    {
        "intent": "refund",
        "category": "Billing",
        "keywords": "refund,money back,reimburse,refund status,return my money,charged twice,double charge,रिफंड,पैसे वापस,रुपये वापस,दो बार कट गए",
        "answer_en": "Refunds are processed within **5–7 business days** after we receive the returned item (or immediately for failed double charges). If it's been longer than 7 business days, I can create a priority ticket for you.",
        "answer_hi": "रिटर्न आइटम मिलने के **5–7 कार्य दिवसों** के भीतर रिफंड प्रोसेस कर दिया जाता है। अगर 7 दिन से ज़्यादा हो गए हैं, तो मैं आपके लिए हाई प्रायोरिटी टिकट बना सकता हूँ।",
        "suggestions_en": '["Create a ticket","Return policy","Talk to a human"]',
        "suggestions_hi": '["टिकट बनाएं","रिटर्न पॉलिसी","एजेंट से बात करें"]',
    },
    {
        "intent": "returns",
        "category": "Orders",
        "keywords": "return,exchange,send back,return policy,replace,damaged,wrong item,रिटर्न,वापस करना,बदलना,खराब सामान,गलत आइटम",
        "answer_en": "Most items can be returned or exchanged within **30 days** of delivery in unused condition with original packaging. Start a return from **Account → Orders → Return** or ask me to open a ticket.",
        "answer_hi": "ज़्यादातर प्रोडक्ट्स को डिलीवरी के **30 दिनों** के भीतर असली पैकेजिंग के साथ रिटर्न या एक्सचेंज किया जा सकता है। **Account → Orders → Return** से शुरू करें।",
        "suggestions_en": '["Start a return","Refund policy","Talk to a human"]',
        "suggestions_hi": '["रिटर्न शुरू करें","रिफंड पॉलिसी","एजेंट से बात करें"]',
    },
    {
        "intent": "shipping",
        "category": "Delivery",
        "keywords": "shipping,delivery time,how long,ship,dispatch,standard delivery,express,delivery charges,शिपिंग,डिलीवरी टाइम,कितने दिन,डिलीवरी चार्ज",
        "answer_en": "Standard shipping takes **3–5 business days** (free over $50). Express delivery arrives in **1–2 business days**. Orders placed before 2 PM dispatch the same day.",
        "answer_hi": "स्टैंडर्ड शिपिंग में **3–5 कार्य दिवस** और एक्सप्रेस डिलीवरी में **1–2 कार्य दिवस** लगते हैं। दोपहर 2 बजे से पहले किए गए ऑर्डर उसी दिन डिस्पैच हो जाते हैं।",
        "suggestions_en": '["Track my order","How to place order","Talk to a human"]',
        "suggestions_hi": '["ऑर्डर ट्रैक करें","ऑर्डर कैसे करें","एजेंट से बात करें"]',
    },
    {
        "intent": "payment",
        "category": "Billing",
        "keywords": "payment,pay,card,upi,failed payment,payment failed,billing,invoice,cod,cash on delivery,payment methods,पेमेंट,भुगतान,यूपीआई,कार्ड,कैश ऑन डिलीवरी,बिल",
        "answer_en": "We accept Credit/Debit Cards, UPI, Net Banking, and Cash on Delivery (COD). If a payment failed but money was debited, it is normally auto-reversed within **3–5 business days**.",
        "answer_hi": "हम क्रेडिट/डेबिट कार्ड, UPI, नेट बैंकिंग और कैश ऑन डिलीवरी (COD) स्वीकार करते हैं। अगर पेमेंट फेल होने के बाद पैसे कट गए हैं, तो **3–5 कार्य दिवसों** में ऑटो-रिफंड हो जाता है।",
        "suggestions_en": '["Create a ticket","Refund policy","Talk to a human"]',
        "suggestions_hi": '["टिकट बनाएं","रिफंड पॉलिसी","एजेंट से बात करें"]',
    },
    {
        "intent": "cancel_order",
        "category": "Orders",
        "keywords": "cancel,cancel order,cancel my order,cancellation,stop order,stop my order,रद्द,कैंसल,ऑर्डर रद्द,ऑर्डर कैंसल",
        "answer_en": "Orders can be cancelled for free before shipping via **Account → Orders → Cancel**. Once shipped, you can refuse delivery or initiate a return upon arrival.",
        "answer_hi": "शिप होने से पहले आप **Account → Orders → Cancel** से ऑर्डर फ्री में रद्द कर सकते हैं। शिप होने के बाद आप डिलीवरी लेने से मना कर सकते हैं या रिटर्न कर सकते हैं।",
        "suggestions_en": '["Track my order","Return policy","Talk to a human"]',
        "suggestions_hi": '["ऑर्डर ट्रैक करें","रिटर्न पॉलिसी","एजेंट से बात करें"]',
    },
    {
        "intent": "account",
        "category": "Account",
        "keywords": "account,login,log in,sign in,password,reset password,email change,profile,locked,अकाउंट,लॉगिन,पासवर्ड,प्रोफ़ाइल,लॉक",
        "answer_en": "Click **Forgot password** on the sign-in screen to reset access. You can update your name, phone number, language, and password anytime inside **Profile**.",
        "answer_hi": "पासवर्ड रीसेट करने के लिए लॉगिन पेज पर **Forgot password** पर क्लिक करें। आप **Profile** से अपना नाम, फ़ोन, भाषा और पासवर्ड कभी भी बदल सकते हैं।",
        "suggestions_en": '["Talk to a human","Create a ticket"]',
        "suggestions_hi": '["एजेंट से बात करें","टिकट बनाएं"]',
    },
    {
        "intent": "warranty",
        "category": "Support",
        "keywords": "warranty,guarantee,repair,defective,broken,not working,warranty claim,वारंटी,गारंटी,रिपेयर,खराब,टूट गया",
        "answer_en": "Most electronics include a **12-month manufacturer warranty**. Keep your invoice ready and open a warranty ticket with your order ID and issue details.",
        "answer_hi": "ज़्यादातर इलेक्ट्रॉनिक्स पर **12 महीने की मैन्युफैक्चरर वारंटी** मिलती है। कृपया अपना इनवॉइस संभाल कर रखें और ऑर्डर आईडी के साथ वारंटी टिकट बनाएं।",
        "suggestions_en": '["Create a ticket","Return policy","Talk to a human"]',
        "suggestions_hi": '["टिकट बनाएं","रिटर्न पॉलिसी","एजेंट से बात करें"]',
    },
    {
        "intent": "hours",
        "category": "General",
        "keywords": "hours,open,timing,support hours,contact,when are you open,when are you available,समय,टाइमिंग,संपर्क,कब खुलता है",
        "answer_en": "Human support agents are available **Monday–Saturday, 9 AM–8 PM IST**. Helpvani AI is available **24/7**. Email: `support@helpvani.example`.",
        "answer_hi": "हमारे ह्यूमन सपोर्ट एजेंट **सोमवार–शनिवार, सुबह 9 बजे से रात 8 बजे तक (IST)** उपलब्ध हैं। Helpvani AI **24/7** सक्रिय है।",
        "suggestions_en": '["Talk to a human","Create a ticket"]',
        "suggestions_hi": '["एजेंट से बात करें","टिकट बनाएं"]',
    },
    {
        "intent": "human",
        "category": "Escalation",
        "keywords": "human,agent,representative,person,talk to someone,real person,support team,escalate,live agent,इंसान,एजेंट,सपोर्ट टीम,बात करनी है,कस्टमर केयर",
        "answer_en": "Of course — I can transfer this conversation to a live human support agent right now or create a tracked support ticket.",
        "answer_hi": "बिल्कुल — मैं इस बातचीत को अभी हमारे लाइव सपोर्ट एजेंट को ट्रांसफर कर सकता हूँ या आपके लिए सपोर्ट टिकट बना सकता हूँ।",
        "suggestions_en": '["Connect to agent","Create a ticket","Support hours"]',
        "suggestions_hi": '["लाइव एजेंट से जोड़ें","टिकट बनाएं","सपोर्ट समय"]',
    },
    {
        "intent": "thanks",
        "category": "General",
        "keywords": "thanks,thank you,thankyou,great,awesome,helpful,perfect,धन्यवाद,शुक्रिया,थैंक्स,बढ़िया",
        "answer_en": "You're very welcome! Let me know if there's anything else I can help you with.",
        "answer_hi": "आपका बहुत-बहुत स्वागत है! कोई और सहायता चाहिए तो बेझिझक पूछिए।",
        "suggestions_en": '["Track my order","How to place order"]',
        "suggestions_hi": '["ऑर्डर ट्रैक करें","ऑर्डर कैसे करें"]',
    },
    {
        "intent": "goodbye",
        "category": "General",
        "keywords": "bye,goodbye,see you,that's all,no thanks,done,अलविदा,बाय,ठीक है",
        "answer_en": "Thanks for chatting with Helpvani. Have a great day!",
        "answer_hi": "Helpvani से बात करने के लिए धन्यवाद। आपका दिन शुभ हो!",
        "suggestions_en": '["Start a new chat","Talk to a human"]',
        "suggestions_hi": '["नई चैट शुरू करें","एजेंट से बात करें"]',
    },
    # ---- Hospital & Clinic Patient Helpdesk FAQs ----
    {
        "intent": "book_appointment",
        "category": "Hospital",
        "keywords": "book appointment,appointment booking,schedule appointment,see a doctor,visit doctor,opd booking,doctor appointment,book lab test,book test,अपॉइंटमेंट बुक,डॉक्टर दिखाना,अपॉइंटमेंट कैसे",
        "answer_en": "Booking an OPD appointment or lab test is easy:\n\n1. Check available specialists by asking **\"Which doctors are available?\"**\n2. Call our Appointment Desk (`+91-22-4000-1080`) or ask **Staff / Desk** to book a slot right here.\n3. You'll receive a unique Appointment / Report ID like `APT-1001` to track live status: **Booked → Confirmed → Sample Collected → Testing → Report Ready**.\n\nArrive 15 minutes early with a valid photo ID and any old prescriptions.",
        "answer_hi": "OPD अपॉइंटमेंट या लैब टेस्ट बुक करना आसान है:\n\n1. **\"कौन से डॉक्टर उपलब्ध हैं?\"** पूछकर विशेषज्ञ डॉक्टर देखें।\n2. अपॉइंटमेंट डेस्क (`+91-22-4000-1080`) पर कॉल करें या **Doctor Callback** अनुरोध बनाएं।\n3. आपको `APT-1001` जैसा आईडी मिलेगा जिससे आप लाइव स्टेटस देख सकते हैं: **बुक → कन्फर्म → सैंपल लिया → टेस्टिंग → रिपोर्ट तैयार**।",
        "suggestions_en": '["Which doctors are available?","Track APT-1003","Create a ticket"]',
        "suggestions_hi": '["कौन से डॉक्टर उपलब्ध हैं?","APT-1003 ट्रैक करें","डॉक्टर कॉलबैक"]',
    },
    {
        "intent": "appointment_status",
        "category": "Hospital",
        "keywords": "appointment status,lab report,report status,blood test report,test result,my report,track appointment,report ready,लैब रिपोर्ट,रिपोर्ट कब मिलेगी,टेस्ट रिपोर्ट,अपॉइंटमेंट स्टेटस",
        "answer_en": "I can check your live appointment or lab report status from the hospital database. Please share your Appointment ID (examples: `APT-1001`, `APT-1003`, `APT-1005`).",
        "answer_hi": "मैं अस्पताल डेटाबेस से आपकी लाइव अपॉइंटमेंट या लैब रिपोर्ट स्थिति देख सकता हूँ। कृपया अपना `APT` आईडी भेजें (जैसे `APT-1003` या `APT-1005`)।",
        "suggestions_en": '["APT-1003","APT-1005","Fasting instructions"]',
        "suggestions_hi": '["APT-1003","APT-1005","फास्टिंग नियम"]',
    },
    {
        "intent": "doctors_list",
        "category": "Hospital",
        "keywords": "doctor,doctors,specialist,cardiologist,orthopedic,dermatologist,pediatrician,general physician,available doctors,doctor availability,डॉक्टर,स्पेशलिस्ट,हार्ट डॉक्टर,बच्चों के डॉक्टर,उपलब्ध डॉक्टर",
        "answer_en": "Here are the specialists currently listed in our hospital directory with live availability and OPD timings.",
        "answer_hi": "यहाँ हमारे अस्पताल के विशेषज्ञ डॉक्टरों की लाइव उपलब्धता और OPD समय की सूची है।",
        "suggestions_en": '["Book appointment","Clinic timings","Insurance & TPA"]',
        "suggestions_hi": '["अपॉइंटमेंट बुक करें","क्लिनिक समय","इंश्योरेंस / TPA"]',
    },
    {
        "intent": "clinic_timings",
        "category": "Hospital",
        "keywords": "clinic timings,hospital timings,opd timing,opd hours,visiting hours,open on sunday,hospital open,क्लिनिक टाइम,अस्पताल समय,विजिटिंग टाइम,ओपीडी समय",
        "answer_en": "**OPD Timings**: Mon–Sat, **9:00 AM – 8:00 PM IST**.\n**Emergency, ICU, Lab & Pharmacy**: Open **24×7** (including Sundays).\n**Visiting Hours**: General wards 4:00–6:30 PM | ICU 11:00 AM–12:00 PM & 5:00–6:00 PM.",
        "answer_hi": "**OPD समय**: सोमवार–शनिवार, **सुबह 9:00 से रात 8:00 बजे तक**।\n**इमरजेंसी, ICU, लैब और फार्मेसी**: **24×7** खुली रहती हैं।\n**विजिटिंग समय**: जनरल वार्ड 4:00–6:30 PM | ICU 11:00 AM–12:00 PM व 5:00–6:00 PM।",
        "suggestions_en": '["Which doctors are available?","Emergency help","Pharmacy"]',
        "suggestions_hi": '["कौन से डॉक्टर उपलब्ध हैं?","इमरजेंसी मदद","फार्मेसी"]',
    },
    {
        "intent": "insurance_tpa",
        "category": "Hospital",
        "keywords": "insurance,tpa,cashless,mediclaim,star health,hdfc ergo,icici lombard,niva bupa,ayushman,claim,health card,इंश्योरेंस,बीमा,कैशलेस,मेडिक्लेम,आयुष्मान",
        "answer_en": "We support **cashless hospitalization** with **Star Health, HDFC ERGO, ICICI Lombard, Niva Bupa, Care Health, Bajaj Allianz**, and **Ayushman Bharat (PM-JAY)**.\n\nVisit **TPA Desk 4 (Ground Floor)** with your e-card, Aadhaar/PAN, and doctor's admission note. Pre-authorization normally takes **2–4 hours**.",
        "answer_hi": "हम **Star Health, HDFC ERGO, ICICI Lombard, Niva Bupa, Care Health, Bajaj Allianz** और **आयुष्मान भारत (PM-JAY)** के साथ **कैशलेस इलाज** देते हैं।\n\nअपना हेल्थ कार्ड, आधार/पैन और डॉक्टर का नोट लेकर **TPA डेस्क 4 (ग्राउंड फ्लोर)** पर संपर्क करें।",
        "suggestions_en": '["Clinic timings","Create a ticket","Talk to a human"]',
        "suggestions_hi": '["क्लिनिक समय","टिकट बनाएं","एजेंट से बात करें"]',
    },
    {
        "intent": "lab_preparation",
        "category": "Hospital",
        "keywords": "fasting,before test,blood test prep,pre test,eat before,empty stomach,ultrasound prep,lipid profile prep,thyroid test prep,खाली पेट,फास्टिंग,टेस्ट से पहले,खाना खा सकते हैं",
        "answer_en": "**Pre-Test Guidelines**:\n\n• **Fasting Blood Sugar & Lipid Profile**: Fast **10–12 hours** (plain water is OK; no tea/coffee/milk).\n• **Thyroid (T3/T4/TSH)**: Best in the morning before taking thyroid tablet.\n• **CBC & HbA1c**: **No fasting** needed.\n• **Pelvis Ultrasound**: Drink 4–5 glasses of water 1 hour prior.\n\nCBC/Sugar reports take ~3 hrs; Lipid/Thyroid ~6 hrs; Vitamin D3/B12 ~24 hrs.",
        "answer_hi": "**टेस्ट से पहले ज़रूरी निर्देश**:\n\n• **शुगर (FBS) व लिपिड प्रोफाइल**: **10–12 घंटे खाली पेट** रहें (सादा पानी पी सकते हैं; चाय/कॉफी/दूध नहीं)।\n• **थायरॉइड**: सुबह खाली पेट बेहतर होता है।\n• **CBC व HbA1c**: खाली पेट रहने की ज़रूरत **नहीं** है।\n• **पेल्विस अल्ट्रासाउंड**: टेस्ट से 1 घंटा पहले 4–5 गिलास पानी पिएं।",
        "suggestions_en": '["APT-1003","APT-1005","Book appointment"]',
        "suggestions_hi": '["APT-1003","APT-1005","अपॉइंटमेंट बुक करें"]',
    },
    {
        "intent": "pharmacy",
        "category": "Hospital",
        "keywords": "pharmacy,medicine,medicines,chemist,medical store,tablets,home delivery medicine,दवाई,फार्मेसी,मेडिकल स्टोर,दवाइयाँ",
        "answer_en": "Our **24×7 in-house pharmacy** is located right beside **Gate 2 (Ground Floor)**. Free home medicine delivery is available within **5 km** for orders above ₹500.",
        "answer_hi": "हमारी **24×7 फार्मेसी** **गेट 2 (ग्राउंड फ्लोर)** के पास है। ₹500 से ऊपर के ऑर्डर पर **5 किमी के अंदर फ्री होम डिलीवरी** उपलब्ध है।",
        "suggestions_en": '["Clinic timings","Emergency help","Book appointment"]',
        "suggestions_hi": '["क्लिनिक समय","इमरजेंसी मदद","अपॉइंटमेंट बुक करें"]',
    },
    {
        "intent": "emergency",
        "category": "Emergency",
        "keywords": "emergency,ambulance,chest pain,heart attack,severe bleeding,unconscious,accident,urgent doctor,icu,इमरजेंसी,एम्बुलेंस,सीने में दर्द,एक्सीडेंट,खून,बेहोश,तुरंत डॉक्टर",
        "answer_en": "🚨 **Medical Emergency Alert**\n\nPlease call **108** (National Ambulance) or our **24×7 Emergency Desk at +91-22-4000-1080** immediately — or go straight to **Gate 1, Ground Floor (Trauma & Cardiac Emergency)**.\n\n*For life-threatening symptoms, do not wait for an online reply.*",
        "answer_hi": "🚨 **मेडिकल इमरजेंसी अलर्ट**\n\nकृपया तुरंत **108** (एम्बुलेंस) या हमारे **24×7 इमरजेंसी डेस्क (+91-22-4000-1080)** पर कॉल करें — या सीधे **गेट 1, ग्राउंड फ्लोर (इमरजेंसी वार्ड)** पर आएं।\n\n*गंभीर स्थिति में ऑनलाइन रिप्लाई का इंतज़ार न करें।*",
        "suggestions_en": '["Connect to agent","Create a ticket","Clinic timings"]',
        "suggestions_hi": '["लाइव एजेंट से जोड़ें","टिकट बनाएं","क्लिनिक समय"]',
    },
]


def _seed_faqs(conn):
    ts = now_iso()
    for faq in SEED_FAQS:
        exists = conn.execute("SELECT id FROM faqs WHERE intent = ?", (faq["intent"],)).fetchone()
        if not exists:
            conn.execute(
                """INSERT INTO faqs (intent, category, keywords, answer_en, answer_hi, suggestions_en, suggestions_hi, is_active, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                (faq["intent"], faq["category"], faq["keywords"], faq["answer_en"],
                 faq["answer_hi"], faq["suggestions_en"], faq["suggestions_hi"], ts),
            )
