"""Multilingual NLP, context memory, sentiment, summarization, RAG & Gemini/OpenAI engine."""

import json
import os
import random
import re
import string
from difflib import SequenceMatcher

import db
import ensemble
import rag

NEGATIVE_WORDS = {
    "angry", "bad", "terrible", "worst", "hate", "frustrated", "annoyed",
    "useless", "broken", "failed", "faild", "late", "poor", "scam", "delay",
    "delayed", "damaged", "missing", "गुस्सा", "खराब", "देरी", "गलत", "परेशान", "बेकार",
}
POSITIVE_WORDS = {
    "thanks", "thank", "great", "good", "awesome", "love", "perfect", "helpful",
    "excellent", "amazing", "happy", "fast", "धन्यवाद", "शुक्रिया", "बढ़िया", "अच्छा", "खुश",
}

SLANG_MAP = {
    "bak": "back",
    "pls": "please",
    "plz": "please",
    "adrs": "address",
    "addrs": "address",
    "acct": "account",
    "acnt": "account",
    "pwd": "password",
    "pw": "password",
    "thx": "thanks",
    "tnx": "thanks",
    "ty": "thanks",
    "pymt": "payment",
    "rfnd": "refund",
    "cncl": "cancel",
    "ordr": "order",
    "delv": "delivery",
    "shpg": "shipping",
    "wrty": "warranty",
    "kaha": "where",
    "kahan": "where",
    "mera": "my",
    "meri": "my",
    "kaise": "how",
    "karu": "do",
    "kare": "do",
    "chahiye": "want",
    "wapas": "refund",
    "paisa": "money",
    "paise": "money",
    "madad": "human",
    "baat": "talk",
    "namaskar": "namaste",
}

STOPWORDS = {
    "what", "when", "where", "which", "whom", "with", "from", "that", "this",
    "have", "does", "will", "would", "could", "should", "about", "your", "some",
    "need", "want", "please", "tell", "give", "make", "just", "here", "there",
    "they", "them", "been", "into", "over", "more", "than", "very", "like",
    "take", "help", "know", "long", "much", "many", "also", "only", "still",
    "never", "after", "before", "again", "joke", "weather",
}

HINGLISH_MARKERS = {
    "mera", "meri", "kaha", "kahan", "kaise", "hai", "hain", "nahi", "nhi",
    "chahiye", "paisa", "paise", "wapas", "karo", "karna", "kare", "hoga",
    "kab", "batao", "madad", "namaste", "shukriya", "dhanyawad", "aaya", "gaya",
    "ruko", "ruk", "chhodo", "phir", "dobara", "sun",
}

ORDER_STAGES = [
    ("Order confirmed", "We've received your order and it's being prepared.", "Processing", "2–3 business days"),
    ("Packed", "Your parcel is packed and waiting for pickup.", "In warehouse", "2–3 business days"),
    ("In transit", "Your parcel is on the way to the delivery hub.", "With carrier", "1–2 business days"),
    ("Out for delivery", "Your parcel is with the delivery agent today.", "Out for delivery", "Today"),
    ("Delivered", "Your order was delivered. We hope you love it!", "Delivered", "Delivered"),
]

ORDER_STAGES_HI = [
    "ऑर्डर कन्फर्म",
    "पैक हो गया",
    "रास्ते में है",
    "डिलीवरी के लिए निकला",
    "डिलीवर हो गया",
]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def detect_language(text: str, preferred: str = "auto") -> str:
    if preferred in ("en", "hi"):
        return preferred
    if re.search(r"[\u0900-\u097F]", text or ""):
        return "hi"
    words = set(re.findall(r"[a-z']+", (text or "").lower()))
    if len(words & HINGLISH_MARKERS) >= 1 and len(words) >= 2:
        return "hi"
    return "en"


def sentiment_of(text: str) -> str:
    words = set(re.findall(r"[\w\u0900-\u097F']+", (text or "").lower()))
    neg = len(words & NEGATIVE_WORDS)
    pos = len(words & POSITIVE_WORDS)
    if neg > pos:
        return "negative"
    if pos > neg:
        return "positive"
    return "neutral"


def extract_order_id(text: str):
    match = re.search(r"\bORD[-\s]?\d{4,8}\b", text or "", re.IGNORECASE)
    if match:
        return re.sub(r"\s", "-", match.group(0).upper())
    match = re.search(r"\b\d{6,8}\b", text or "")
    return match.group(0) if match else None


def extract_ticket_no(text: str):
    match = re.search(r"\bTKT-\d{8}-\d{4}\b", text or "", re.IGNORECASE)
    return match.group(0).upper() if match else None


def extract_apt_id(text: str):
    match = re.search(r"\bAPT[-\s]?\d{3,8}\b", text or "", re.IGNORECASE)
    if match:
        return re.sub(r"\s", "-", match.group(0).upper())
    return None


def appointment_lookup(apt_id: str):
    raw = (apt_id or "").strip().upper()
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM appointments WHERE UPPER(apt_id) = ?", (raw,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["stages"] = [s[0] for s in db.APT_STAGE_META]
    return d


def list_doctors_db(filter_text: str = ""):
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM doctors ORDER BY available DESC, department ASC").fetchall()
    docs = [dict(r) for r in rows]
    low = (filter_text or "").lower()
    dept_map = {
        "cardio": "Cardiology", "heart": "Cardiology", "हार्ट": "Cardiology",
        "ortho": "Orthopedics", "bone": "Orthopedics", "knee": "Orthopedics",
        "skin": "Dermatology", "derm": "Dermatology", "hair": "Dermatology",
        "child": "Pediatrics", "kid": "Pediatrics", "bachche": "Pediatrics", "बच्चों": "Pediatrics",
        "lab": "Pathology", "pathology": "Pathology", "blood": "Pathology",
        "general": "General Medicine", "fever": "General Medicine", "physician": "General Medicine",
    }
    matched_dept = next((v for k, v in dept_map.items() if k in low), None)
    if matched_dept:
        filtered = [d for d in docs if matched_dept.lower() in d["department"].lower()]
        if filtered:
            return filtered
    return docs


def order_lookup(order_id: str):
    """Look up a real order from SQLite. Returns None if the order does not exist."""
    raw = (order_id or "").strip().upper()
    candidates = [raw]
    if re.fullmatch(r"\d{6,8}", raw):
        candidates.append(f"ORD-{raw}")
    with db.get_db() as conn:
        for cid in candidates:
            row = conn.execute("SELECT * FROM orders WHERE UPPER(order_id) = ?", (cid,)).fetchone()
            if row:
                d = dict(row)
                d["stages"] = [s[0] for s in ORDER_STAGES]
                return d
    return None


def load_active_faqs():
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM faqs WHERE is_active = 1").fetchall()
    faqs = []
    for r in rows:
        kws = [k.strip().lower() for k in (r["keywords"] or "").split(",") if k.strip()]
        try:
            sug_en = json.loads(r["suggestions_en"] or "[]")
        except Exception:
            sug_en = []
        try:
            sug_hi = json.loads(r["suggestions_hi"] or "[]")
        except Exception:
            sug_hi = []
        faqs.append({
            "id": r["id"],
            "intent": r["intent"],
            "category": r["category"],
            "keywords": kws,
            "answer_en": r["answer_en"],
            "answer_hi": r["answer_hi"],
            "suggestions_en": sug_en,
            "suggestions_hi": sug_hi,
        })
    return faqs


def _correct_word(word: str, vocab: list[str]):
    if word in SLANG_MAP:
        return SLANG_MAP[word], True
    if word in vocab or word in STOPWORDS or len(word) < 4:
        return word, False
    best_match, best_ratio = word, 0.0
    for candidate in vocab:
        if abs(len(word) - len(candidate)) > 2:
            continue
        ratio = SequenceMatcher(None, word, candidate).ratio()
        if ratio > best_ratio:
            best_match, best_ratio = candidate, ratio
    if best_ratio >= 0.78:
        return best_match, True
    return word, False


SMALLTALK_INTENTS = {"greeting", "thanks", "goodbye"}


def _score_faqs(clean_text: str, words: set[str], faqs: list[dict]):
    best_faq, best_score = None, 0
    for faq in faqs:
        score = 0
        for kw in faq["keywords"]:
            if re.search(r"[\u0900-\u097F]", kw):
                if kw in clean_text:
                    score += 4 if " " in kw else 3
            elif " " in kw:
                if re.search(r"\b" + re.escape(kw) + r"\b", clean_text):
                    score += 5 if len(kw.split()) >= 3 else 4
            elif kw in words:
                score += 2 if len(kw) > 4 else 1
        # Prefer actionable intents over greeting/thanks/goodbye on a tie
        is_better = score > best_score or (
            score > 0 and score == best_score and best_faq and best_faq["intent"] in SMALLTALK_INTENTS and faq["intent"] not in SMALLTALK_INTENTS
        )
        if is_better:
            best_faq, best_score = faq, score
    return best_faq, best_score


def detect_intent(text: str, faqs: list[dict] = None):
    if faqs is None:
        faqs = load_active_faqs()
    clean = normalize(text)
    words = set(re.findall(r"[a-z']+", clean))
    best_faq, best_score = _score_faqs(clean, words, faqs)
    typo_fixed = 0

    if not best_faq:
        vocab = sorted({
            w for f in faqs for kw in f["keywords"]
            for w in re.findall(r"[a-z']+", kw) if len(w) >= 4
        })
        raw_words = re.findall(r"[a-z']+", clean)
        corrected = []
        for w in raw_words:
            fixed, changed = _correct_word(w, vocab)
            corrected.append(fixed)
            if changed:
                typo_fixed += 1
        if typo_fixed:
            fuzzy_clean = " ".join(corrected)
            best_faq, best_score = _score_faqs(fuzzy_clean, set(corrected), faqs)

    if not best_faq:
        return None, "fallback", 0.25

    penalty = min(0.12, typo_fixed * 0.04)
    confidence = max(0.55, min(0.96, 0.58 + best_score * 0.06 - penalty))
    return best_faq, best_faq["intent"], round(confidence, 2)


def active_llm_provider() -> str:
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return "gemini"
    if os.environ.get("OPENAI_API_KEY", "").strip():
        return "openai"
    return "local"


def _call_llm(prompt: str, context_msgs: list[dict], rag_chunks: list[dict], lang: str):
    provider = active_llm_provider()
    if provider == "local":
        return None

    lang_instruction = "Reply in clear, polite Hindi (Devanagari script)." if lang == "hi" else "Reply in concise, professional English."
    history_lines = []
    for m in context_msgs[-8:]:
        role = "Customer" if m["role"] == "user" else "Assistant"
        history_lines.append(f"{role}: {m['message'][:300]}")
    kb_lines = [f"[{c['title']}] {c['content'][:500]}" for c in rag_chunks]

    system_text = (
        "You are Helpvani, an enterprise AI customer support assistant. "
        f"{lang_instruction} "
        "Use the provided Knowledge Base excerpts when relevant, stay accurate, and do not invent order numbers or policies."
    )
    full_user = (
        (f"Knowledge Base context:\n" + "\n---\n".join(kb_lines) + "\n\n" if kb_lines else "")
        + (f"Recent conversation:\n" + "\n".join(history_lines) + "\n\n" if history_lines else "")
        + f"Customer message: {prompt}"
    )

    try:
        if provider == "gemini":
            from google import genai
            client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
            model = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash").strip()
            resp = client.models.generate_content(
                model=model,
                contents=f"{system_text}\n\n{full_user}",
            )
            return (resp.text or "").strip() or None
        if provider == "openai":
            from openai import OpenAI
            client = OpenAI(api_key=os.environ["OPENAI_API_KEY"].strip())
            model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip()
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_text},
                    {"role": "user", "content": full_user},
                ],
                temperature=0.3,
                max_tokens=450,
            )
            return (resp.choices[0].message.content or "").strip() or None
    except Exception:
        return None
    return None


def _ticket_lookup(ticket_no: str):
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT ticket_no, subject, priority, status, created_at FROM tickets WHERE ticket_no = ?",
            (ticket_no.upper(),),
        ).fetchone()
    return dict(row) if row else None


def _last_order_from_history(history_msgs: list[dict]):
    for m in reversed(history_msgs):
        oid = extract_order_id(m.get("message", ""))
        if oid:
            return oid
    return None


def generate_reply(text: str, session_id: str, history_msgs: list[dict], preferred_lang: str = "auto"):
    lang = detect_language(text, preferred_lang)
    sentiment = sentiment_of(text)
    faqs = load_active_faqs()

    # 0. Conversational pause/wait phrases (works in both text & voice chat)
    stripped_words = re.findall(r"[a-z\u0900-\u097F']+", (text or "").lower())
    wait_vocab = {"wait", "hold", "on", "stop", "pause", "ruko", "ruk", "jao", "ek", "minute", "sec", "second", "moment", "just", "one", "a", "please", "pls", "hang"}
    if stripped_words and len(stripped_words) <= 6 and all(w in wait_vocab for w in stripped_words) and any(w in {"wait", "hold", "stop", "pause", "ruko", "ruk"} for w in stripped_words):
        reply = (
            "ठीक है, कोई जल्दी नहीं है — मैं यहीं हूँ, जब आप तैयार हों तब बताएं।"
            if lang == "hi"
            else "Sure, take your time! I'm right here whenever you're ready."
        )
        return {
            "intent": "pause", "confidence": 0.95, "sentiment": "neutral",
            "language": lang, "reply": reply,
            "suggestions": ["Track my order", "Refund policy", "Talk to a human"] if lang == "en" else ["ऑर्डर ट्रैक करें", "रिफंड पॉलिसी", "एजेंट से बात करें"],
            "order": None, "ticket": None, "sources": [], "provider": "local",
        }

    # 1. Ticket lookup
    ticket_no = extract_ticket_no(text)
    if ticket_no:
        t = _ticket_lookup(ticket_no)
        if t:
            reply = (
                f"टिकट **{t['ticket_no']}** का वर्तमान स्टेटस **{t['status'].upper()}** है ({t['priority']} priority)।\n\nविषय: {t['subject']}"
                if lang == "hi"
                else f"Ticket **{t['ticket_no']}** is currently **{t['status'].upper()}** ({t['priority']} priority).\n\nSubject: {t['subject']}"
            )
            suggestions = ["एजेंट से बात करें", "ऑर्डर ट्रैक करें"] if lang == "hi" else ["Talk to a human", "Track my order", "Create a ticket"]
            return {
                "intent": "ticket_status", "confidence": 0.96, "sentiment": sentiment,
                "language": lang, "reply": reply, "suggestions": suggestions,
                "order": None, "ticket": t, "sources": [], "provider": "local",
            }
        reply = (
            f"मुझे **{ticket_no}** से मेल खाने वाला कोई टिकट नहीं मिला। कृपया टिकट नंबर जांचें या नया टिकट बनाएं।"
            if lang == "hi"
            else f"I couldn't find a ticket matching **{ticket_no}**. Please double-check the ID or create a new support ticket."
        )
        return {
            "intent": "ticket_status", "confidence": 0.85, "sentiment": sentiment,
            "language": lang, "reply": reply, "suggestions": ["Create a ticket", "Talk to a human"],
            "order": None, "ticket": None, "sources": [], "provider": "local",
        }

    # 1.5 Appointment / Lab Report lookup (real SQLite table!)
    apt_id = extract_apt_id(text)
    if apt_id:
        apt = appointment_lookup(apt_id)
        if not apt:
            reply = (
                f"मुझे हमारे अस्पताल डेटाबेस में अपॉइंटमेंट / रिपोर्ट **{apt_id}** नहीं मिली। कृपया आईडी जांचें (उदाहरण: `APT-1001`, `APT-1003`, `APT-1005`) या डेस्क से संपर्क करें।"
                if lang == "hi"
                else f"I couldn't find appointment / lab report **{apt_id}** in our hospital database. Please double-check the ID (examples: `APT-1001`, `APT-1003`, `APT-1005`) or create a callback request."
            )
            return {
                "intent": "appointment_not_found", "confidence": 0.92, "sentiment": sentiment,
                "language": lang, "reply": reply,
                "suggestions": ["APT-1003", "APT-1005", "Book appointment"] if lang == "en" else ["APT-1003", "APT-1005", "अपॉइंटमेंट बुक करें"],
                "order": None, "appointment": None, "doctors": None, "ticket": None, "sources": [], "provider": "local-db",
            }
        stages_hi = ["बुक", "कन्फर्म", "सैंपल लिया", "टेस्टिंग", "रिपोर्ट तैयार"]
        st_label = stages_hi[apt["stage_index"]] if lang == "hi" else apt["status"]
        reply = (
            f"🏥 अपॉइंटमेंट / रिपोर्ट **{apt['apt_id']}** की लाइव स्थिति: **{st_label}**।\n\n"
            f"• डॉक्टर: {apt['doctor_name']} ({apt['department']})\n"
            f"• टेस्ट/कारण: {apt['test_or_reason']}\n"
            f"• कमरा/लैब: {apt['room_or_lab']} · {apt['slot_time']}"
            + (f"\n• नोट: {apt['report_note']}" if apt.get("report_note") else "")
            if lang == "hi"
            else f"🏥 Appointment / Lab Report **{apt['apt_id']}** is currently **{apt['status']}**.\n\n"
            f"{apt['detail']}\n\n"
            f"• Doctor: {apt['doctor_name']} ({apt['department']})\n"
            f"• Test / Reason: {apt['test_or_reason']}\n"
            f"• Location: {apt['room_or_lab']} · {apt['slot_time']}"
            + (f"\n• Lab Note: {apt['report_note']}" if apt.get("report_note") else "")
        )
        return {
            "intent": "appointment_status", "confidence": 0.96, "sentiment": sentiment,
            "language": lang, "reply": reply,
            "suggestions": ["Fasting instructions", "Clinic timings", "Talk to a human"] if lang == "en" else ["फास्टिंग नियम", "क्लिनिक समय", "एजेंट से बात करें"],
            "order": None, "appointment": apt, "doctors": None, "ticket": None, "sources": [], "provider": "local-db",
        }

    # 2. Check Rule & Fuzzy NLP, then fuse with ML Classifier + MiniLM-L6-v2 Neural Transformer
    order_id = extract_order_id(text)
    faq_match, rule_intent, rule_conf = detect_intent(text, faqs)
    if rule_intent == "fallback" and re.search(r"\border\b", text.lower()) and re.search(r"\b(kaha|kahan|status|track|where)\b", text.lower()):
        for f in faqs:
            if f["intent"] == "order_status":
                faq_match, rule_intent, rule_conf = f, "order_status", 0.88
                break

    # Skip ensemble override for explicit order IDs or pure fallback noise
    ens = ensemble.engine.fuse_votes(text, rule_intent, rule_conf)
    intent = ens["intent"]
    confidence = ens["confidence"]
    if intent != rule_intent:
        faq_match = next((f for f in faqs if f["intent"] == intent), None)
    ensemble_meta = {
        "agreement": ens["agreement"],
        "models_active": ens["models_active"],
        "models_total": ens["models_total"],
        "neural_status": ens["neural_status"],
        "model_votes": ens["model_votes"],
    }
    if not order_id and intent in ("order_status", "fallback"):
        # Context-aware check for prior order ID in session
        if re.search(r"\b(it|that|this|same|status|where|kaha|kahan|now)\b", text.lower()):
            order_id = _last_order_from_history(history_msgs)

    if order_id and intent in ("order_status", "fallback"):
        data = order_lookup(order_id)
        if not data:
            display_id = order_id.upper()
            reply = (
                f"मुझे हमारे डेटाबेस में ऑर्डर **{display_id}** नहीं मिला। कृपया अपना ऑर्डर आईडी जांचें (उदाहरण: `ORD-771204`, `ORD-100004`) या सहायता के लिए टिकट बनाएं।"
                if lang == "hi"
                else f"I couldn't find order **{display_id}** in our database. Please double-check your order ID (examples: `ORD-100004`, `ORD-771204`, `ORD-482913`) or create a support ticket."
            )
            suggestions = ["ORD-100004", "ORD-771204", "टिकट बनाएं"] if lang == "hi" else ["ORD-100004", "ORD-771204", "Create a ticket"]
            return {
                "intent": "order_not_found", "confidence": 0.9, "sentiment": sentiment,
                "language": lang, "reply": reply, "suggestions": suggestions,
                "order": None, "ticket": None, "sources": [], "provider": "local-db",
            }
        items_line = f"\n• Items: {data['items_summary']}" if data.get("items_summary") else ""
        if lang == "hi":
            st_hi = ORDER_STAGES_HI[data["stage_index"]]
            items_hi = f"\n• आइटम: {data['items_summary']}" if data.get("items_summary") else ""
            reply = (
                f"ऑर्डर **{data['order_id']}** की लाइव स्थिति: **{st_hi}**।{items_hi}\n"
                f"• लोकेशन: {data['location']}\n"
                f"• कैरियर: {data['carrier']}\n"
                f"• ट्रैकिंग #: `{data['tracking']}`\n"
                f"• अनुमानित डिलीवरी: {data['eta']}"
            )
            suggestions = ["रिटर्न शुरू करें", "टिकट बनाएं", "एजेंट से बात करें"]
        else:
            reply = (
                f"Order **{data['order_id']}** is currently **{data['status']}**.\n\n"
                f"{data['detail']}\n"
                f"{items_line}\n"
                f"• Location: {data['location']}\n"
                f"• Carrier: {data['carrier']}\n"
                f"• Tracking: `{data['tracking']}`\n"
                f"• Estimated delivery: {data['eta']}"
            )
            suggestions = ["Start a return", "Create a ticket", "Talk to a human"]
        return {
            "intent": "order_status", "confidence": max(confidence, 0.94), "sentiment": sentiment,
            "language": lang, "reply": reply, "suggestions": suggestions,
            "order": data, "ticket": None, "sources": [], "provider": "local-db",
        }

    # 3. RAG search over uploaded PDF/DOCX/TXT knowledge base
    rag_hits = rag.semantic_search(text, top_k=3, min_score=0.26, include_faqs=False)
    sources = [{"title": h["title"], "file_type": h["file_type"], "score": h["score"]} for h in rag_hits]

    # 4. Optional Gemini / OpenAI LLM answer when API key is configured
    llm_reply = _call_llm(text, history_msgs, rag_hits, lang)
    if llm_reply:
        final_intent = intent if intent != "fallback" else ("knowledge_base" if rag_hits else "ai_general")
        conf = round(min(0.95, max(confidence, (rag_hits[0]["score"] + 0.55) if rag_hits else 0.82)), 2)
        suggestions = (faq_match["suggestions_hi"] if lang == "hi" else faq_match["suggestions_en"]) if faq_match else (
            ["टिकट बनाएं", "एजेंट से बात करें"] if lang == "hi" else ["Create a ticket", "Talk to a human"]
        )
        return {
            "intent": final_intent, "confidence": conf, "sentiment": sentiment,
            "language": lang, "reply": llm_reply, "suggestions": suggestions,
            "order": None, "ticket": None, "sources": sources,
            "provider": f"ensemble+{active_llm_provider()}", "ensemble": ensemble_meta,
        }

    # 5. Grounded offline RAG answer (never override critical emergency alerts or live doctors directory)
    if rag_hits and intent not in ("emergency", "doctors_list") and (intent == "fallback" or rag_hits[0]["score"] >= 0.30):
        top = rag_hits[0]
        snippet = top["content"][:520].strip()
        if len(top["content"]) > 520:
            snippet += "…"
        prefix = (
            f"अपलोड किए गए दस्तावेज़ **{top['title']}** के आधार पर:\n\n"
            if lang == "hi"
            else f"Based on **{top['title']}** from the Knowledge Base:\n\n"
        )
        reply = prefix + snippet
        conf = round(min(0.94, 0.52 + top["score"] * 0.55), 2)
        return {
            "intent": "knowledge_base", "confidence": conf, "sentiment": sentiment,
            "language": lang, "reply": reply,
            "suggestions": ["Create a ticket", "Talk to a human"] if lang == "en" else ["टिकट बनाएं", "एजेंट से बात करें"],
            "order": None, "ticket": None, "sources": sources,
            "provider": top.get("retrieval", "rag-local"), "ensemble": ensemble_meta,
        }

    # 6. FAQ / Ensemble intent reply
    if faq_match:
        reply = faq_match["answer_hi"] if lang == "hi" else faq_match["answer_en"]
        suggestions = faq_match["suggestions_hi"] if lang == "hi" else faq_match["suggestions_en"]
        doctors_payload = list_doctors_db(text) if intent == "doctors_list" else None
        if sentiment == "negative" and intent in ("refund", "returns", "shipping", "payment", "warranty", "cancel_order", "appointment_status"):
            empathy = (
                "इस परेशानी के लिए हमें खेद है — मैं आपकी समस्या को प्राथमिकता से हल करने में मदद करूँगा।\n\n"
                if lang == "hi"
                else "I'm sorry you're dealing with this — I understand how frustrating that is.\n\n"
            )
            reply = empathy + reply
        return {
            "intent": intent, "confidence": confidence, "sentiment": sentiment,
            "language": lang, "reply": reply, "suggestions": suggestions,
            "order": None, "appointment": None, "doctors": doctors_payload,
            "ticket": None, "sources": sources,
            "provider": f"ensemble-{ens['models_active']}/{ens['models_total']}", "ensemble": ensemble_meta,
        }

    # 7. Fallback
    reply = (
        "मुझे इस सवाल का सटीक उत्तर अभी नहीं मिला, लेकिन मैं आपकी मदद कर सकता हूँ। आप ऑर्डर, रिफंड, रिटर्न, शिपिंग, पेमेंट, वारंटी या अपलोड किए गए डॉक्यूमेंट्स के बारे में पूछ सकते हैं — या मैं आपको लाइव एजेंट से जोड़ सकता हूँ।"
        if lang == "hi"
        else "I'm not fully sure about that one yet. You can ask about orders, refunds, returns, shipping, payments, warranty, coupons, or uploaded Knowledge Base documents — or connect directly to a human agent."
    )
    suggestions = ["एजेंट से बात करें", "टिकट बनाएं", "ऑर्डर ट्रैक करें"] if lang == "hi" else ["Connect to agent", "Create a ticket", "Track my order"]
    return {
        "intent": "fallback", "confidence": 0.25, "sentiment": sentiment,
        "language": lang, "reply": reply, "suggestions": suggestions,
        "order": None, "ticket": None, "sources": [],
        "provider": f"ensemble-{ens['models_active']}/{ens['models_total']}", "ensemble": ensemble_meta,
    }


def summarize_conversation(messages: list[dict]) -> str:
    if not messages:
        return "No messages to summarize yet."

    user_msgs = [m for m in messages if m.get("role") == "user"]
    intents = []
    sentiments = []
    refs = set()
    for m in messages:
        if m.get("intent") and m["intent"] not in intents:
            intents.append(m["intent"])
        if m.get("sentiment"):
            sentiments.append(m["sentiment"])
        oid = extract_order_id(m.get("message", ""))
        if oid:
            refs.add(oid)
        tno = extract_ticket_no(m.get("message", ""))
        if tno:
            refs.add(tno)

    # Try LLM summary if configured
    if active_llm_provider() != "local":
        convo = "\n".join(f"{m['role']}: {m['message'][:250]}" for m in messages[-20:])
        llm_sum = _call_llm(
            "Summarize this support conversation in 3 concise bullet points (Issue, Key IDs/Actions, Current Status/Next Step).",
            [], [{"title": "Transcript", "content": convo}], "en",
        )
        if llm_sum:
            return llm_sum

    dominant_mood = "neutral"
    if sentiments.count("negative") > sentiments.count("positive"):
        dominant_mood = "negative"
    elif sentiments.count("positive") > sentiments.count("negative"):
        dominant_mood = "positive"

    topics = ", ".join(i.replace("_", " ").title() for i in intents[:5]) or "General Inquiry"
    first_q = user_msgs[0]["message"][:120] if user_msgs else "—"
    last_q = user_msgs[-1]["message"][:120] if len(user_msgs) > 1 else None
    ref_line = ", ".join(sorted(refs)) if refs else "None mentioned"

    lines = [
        f"• Topics covered: {topics}",
        f"• Opening query: \"{first_q}\"",
    ]
    if last_q:
        lines.append(f"• Latest query: \"{last_q}\"")
    lines.append(f"• References: {ref_line}")
    lines.append(f"• Messages: {len(messages)} total ({len(user_msgs)} from customer) · Overall sentiment: {dominant_mood.title()}")
    return "\n".join(lines)
