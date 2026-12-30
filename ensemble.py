"""Helpvani Mixture-of-Experts Ensemble Engine.

Combines up to 3 local offline AI models (plus optional Gemini/OpenAI LLM):
  1. Rule & Fuzzy NLP (handled in ai_engine.py, passed in as vote)
  2. Supervised ML Classifier (scikit-learn char+word TF-IDF + LogisticRegression)
  3. Neural Semantic Transformer (all-MiniLM-L6-v2, 384-d embeddings, local_files_only)

The neural model warms up in a non-blocking background thread so Flask starts in <1s
and answers immediately with Rule + ML until MiniLM is ready.
"""

import os
import re
import threading
import time
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import FeatureUnion, Pipeline

# Rich multi-paraphrase training corpus (English + Hinglish + zero-keyword-overlap variants)
TRAINING_DATA = {
    "greeting": [
        "hello", "hi there", "hey", "good morning", "good evening", "good afternoon",
        "namaste", "hola", "hey helpvani", "hi assistant", "anyone there",
        "greetings", "hello friend", "namaskar", "hii",
    ],
    "place_order": [
        "how to place order", "how do I place an order", "how to buy something",
        "how do I purchase a product", "steps to order online", "walk me through checkout",
        "I want to buy an item", "how to add to cart and pay", "guide me to shop here",
        "how can I make a new purchase", "buying process", "order kaise kare",
        "product kaise kharide", "checkout process", "where do I buy from",
        "help me complete my order",
    ],
    "modify_order": [
        "change my delivery address", "update shipping address", "I entered the wrong address",
        "edit my order details", "modify my existing order", "update my phone number on order",
        "can I change where it ships to", "sent to old house address", "need to fix my street address",
        "reroute my parcel to a new location", "address change karna hai", "pata badalna hai",
        "update delivery contact", "change recipient details",
    ],
    "discounts": [
        "do you have any discount codes", "any promo code available", "where do I apply a coupon",
        "any offers or deals today", "voucher code", "is there a sale going on",
        "how to get cashback", "student discount", "first order offer", "coupon kaha lagaye",
        "koi offer chal raha hai kya", "save money on checkout", "promotional code",
    ],
    "order_status": [
        "where is my order", "track my order", "order status", "where is my parcel",
        "track my shipment", "when will my package arrive", "delivery status check",
        "the courier never arrived", "has my package been dispatched", "is it out for delivery",
        "where's my stuff", "haven't received my package yet", "mera order kaha hai",
        "parcel track karna hai", "order kab tak aayega", "check shipping progress",
        "tracking update please",
    ],
    "refund": [
        "refund policy", "I want a refund", "I want my money back", "when will I get reimbursed",
        "I didn't receive the cash I spent", "return my money", "I was charged twice",
        "double charge on my credit card", "refund status", "money not credited back",
        "take my money back", "refund kab milega", "paise wapas chahiye", "do baar paise kat gaye",
        "need reimbursement", "waiting for my refund",
    ],
    "returns": [
        "return policy", "how do I return an item", "I want to exchange this",
        "can I swap this shirt for a bigger size", "send this product back",
        "I got the wrong item", "product arrived damaged", "replace this item",
        "received a different color", "want a replacement", "return window",
        "item wapas karna hai", "size exchange karna hai", "galat saman aa gaya",
        "broken box item replacement",
    ],
    "shipping": [
        "shipping times", "how long does delivery take", "express delivery options",
        "standard shipping duration", "when do you dispatch orders", "shipping charges",
        "is shipping free", "same day shipping", "delivery fee", "how many days to deliver",
        "kitne din me delivery hoti hai", "shipping charge kitna hai", "fast delivery available",
    ],
    "payment": [
        "payment failed", "my payment failed and money was deducted", "what payment methods do you accept",
        "can I pay with UPI", "credit card declined", "debit card payment issue",
        "cash on delivery available", "net banking error", "billing invoice request",
        "transaction failed but debited", "can I pay on delivery", "payment atak gaya",
        "upi se payment fail ho gaya", "need my bill or receipt", "download invoice",
    ],
    "cancel_order": [
        "cancel my order", "I want to cancel", "stop my order", "cancellation policy",
        "ordered by mistake cancel it", "how to abort my purchase", "don't ship it anymore",
        "cancel before dispatch", "order cancel karna hai", "galti se order ho gaya",
        "stop shipment", "revoke my order",
    ],
    "account": [
        "I forgot my password", "reset password", "cannot log into my account",
        "I forgot my secret code to sign in", "account locked out", "change my email address",
        "login problem", "update my profile", "sign in issue", "password bhul gaya",
        "account access nahi mil raha", "how to recover my login", "unable to sign in",
    ],
    "warranty": [
        "warranty policy", "how long is the warranty", "is it under guarantee",
        "this gadget stopped functioning", "my screen broke after buying", "device not working",
        "defective electronics repair", "claim manufacturer warranty", "needs repair",
        "product kharab ho gaya", "warranty claim kaise kare", "hardware defect",
        "item stopped turning on",
    ],
    "hours": [
        "support hours", "when are you open", "what are your timings",
        "customer care hours", "contact email", "are you open on Sunday",
        "how to contact support", "office timing", "kab tak open rehta hai",
        "support contact number or email", "working hours",
    ],
    "human": [
        "talk to a human", "connect to a live agent", "I want to speak to a real person",
        "escalate to manager", "transfer me to support team", "representative please",
        "no bot real person", "agent se baat karni hai", "kisi insaan se baat karao",
        "customer care executive", "speak with specialist",
    ],
    "thanks": [
        "thank you", "thanks a lot", "that was helpful", "awesome thanks",
        "perfect appreciate it", "great help", "shukriya", "dhanyawad", "bahut badhiya",
        "cheers thanks", "you helped a lot",
    ],
    "goodbye": [
        "goodbye", "bye", "see you later", "that's all for now", "no thanks I am done",
        "alvida", "have a nice day", "nothing else bye", "talk later",
    ],
    # Hospital & Clinic Patient Helpdesk training examples
    "book_appointment": [
        "how to book an appointment", "book a doctor visit", "schedule OPD slot",
        "I want to consult a doctor", "how to book a blood test", "make an appointment",
        "doctor appointment book karna hai", "test book kaise kare", "visit specialist tomorrow",
    ],
    "appointment_status": [
        "check my lab report status", "when will my blood report be ready", "is my test result out",
        "track my appointment", "status of my lab test", "where is my pathology report",
        "meri lab report kab aayegi", "report ready hai kya", "check apt status",
    ],
    "doctors_list": [
        "which doctors are available", "list of specialists", "do you have a cardiologist",
        "skin doctor available today", "pediatrician for my child", "bachche ke doctor kab milenge",
        "show orthopedic doctor timings", "who is the general physician", "doctor availability",
    ],
    "clinic_timings": [
        "what are clinic timings", "hospital OPD hours", "is the hospital open on Sunday",
        "ICU visiting hours", "what time does OPD close", "hospital kab khulta hai",
        "when can I visit a patient", "timing of the clinic",
    ],
    "insurance_tpa": [
        "does Star Health cover hospitalization", "is cashless insurance accepted",
        "which TPA partners do you support", "HDFC ERGO mediclaim process",
        "Ayushman Bharat PM-JAY accepted", "documents needed for cashless claim",
        "health insurance chalega kya", "mediclaim kaise apply kare",
    ],
    "lab_preparation": [
        "should I eat before blood test", "do I need fasting for lipid profile",
        "can I drink water before fasting sugar", "how to prepare for ultrasound",
        "thyroid test empty stomach", "blood test se pehle khana kha sakte hain",
        "pre test instructions", "fasting duration for blood work",
    ],
    "pharmacy": [
        "is the pharmacy open 24 hours", "do you deliver medicines home",
        "where is the medical store", "hospital chemist location",
        "dawai ghar pe deliver hogi kya", "buy prescription tablets",
    ],
    "emergency": [
        "medical emergency", "I need an ambulance right now", "my chest hurts need urgent doctor",
        "someone is having a heart attack", "severe bleeding accident help",
        "patient is unconscious", "emergency ward number", "bahut tez seene me dard hai",
        "ambulance bhejo jaldi", "urgent cardiac care",
    ],
}

# Negative / out-of-scope anchors used to calibrate the neural fallback gate
OUT_OF_SCOPE_ANCHORS = [
    "what is the weather today in Mumbai",
    "tell me a funny joke",
    "who is the prime minister of India",
    "write a python program to sort a list",
    "solve this math equation two plus two",
    "recommend a good Bollywood movie",
    "what is the capital of France",
    "recipe for making pasta at home",
    "who won the cricket match yesterday",
    "sing me a song or poem",
]

MODEL_LOCK = threading.Lock()


class EnsembleEngine:
    def __init__(self):
        self.ml_pipeline = None
        self.ml_classes = []
        self.ml_ready = False
        self.ml_train_ms = 0

        self.neural_model = None
        self.neural_status = "idle"  # idle | loading | ready | unavailable
        self.neural_load_sec = None
        self.intent_names = []
        self.intent_matrix = None  # normalized prototype embeddings (N, 384)
        self.oos_matrix = None     # out-of-scope embeddings for fallback calibration
        self._chunk_cache = {}     # hash -> normalized embedding vector
        self._init_ml()

    def _init_ml(self):
        t0 = time.monotonic()
        texts, labels = [], []
        for intent, samples in TRAINING_DATA.items():
            for s in samples:
                texts.append(s.lower())
                labels.append(intent)
        # Also include out-of-scope examples explicitly as 'fallback' class
        for s in OUT_OF_SCOPE_ANCHORS:
            texts.append(s.lower())
            labels.append("fallback")

        features = FeatureUnion([
            ("word", TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, token_pattern=r"(?u)\b\w{2,}\b")),
            ("char", TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)),
        ])
        pipe = Pipeline([
            ("features", features),
            ("clf", LogisticRegression(C=4.0, max_iter=500)),
        ])
        pipe.fit(texts, labels)
        self.ml_pipeline = pipe
        self.ml_classes = list(pipe.classes_)
        self.ml_ready = True
        self.ml_train_ms = round((time.monotonic() - t0) * 1000)

    def start_neural_warmup(self):
        """Start loading cached all-MiniLM-L6-v2 on a background daemon thread."""
        if os.environ.get("HELPVANI_DISABLE_NEURAL") == "1":
            self.neural_status = "unavailable"
            return
        with MODEL_LOCK:
            if self.neural_status in ("loading", "ready"):
                return
            self.neural_status = "loading"
        t = threading.Thread(target=self._load_neural_worker, daemon=True, name="minilm-loader")
        t.start()

    def _load_neural_worker(self):
        t0 = time.monotonic()
        try:
            from sentence_transformers import SentenceTransformer
            model = SentenceTransformer("all-MiniLM-L6-v2", local_files_only=True)
            names = list(TRAINING_DATA.keys())
            proto_vecs = []
            for intent in names:
                emb = model.encode(TRAINING_DATA[intent], normalize_embeddings=True, show_progress_bar=False)
                mean_vec = np.mean(emb, axis=0)
                norm = np.linalg.norm(mean_vec)
                proto_vecs.append(mean_vec / (norm if norm > 0 else 1.0))
            oos_emb = model.encode(OUT_OF_SCOPE_ANCHORS, normalize_embeddings=True, show_progress_bar=False)

            with MODEL_LOCK:
                self.neural_model = model
                self.intent_names = names
                self.intent_matrix = np.vstack(proto_vecs)
                self.oos_matrix = oos_emb
                self.neural_load_sec = round(time.monotonic() - t0, 1)
                self.neural_status = "ready"
        except Exception:
            with MODEL_LOCK:
                self.neural_status = "unavailable"

    def status_info(self) -> dict:
        models = [
            {"id": "rule_nlp", "name": "Rule & Fuzzy NLP", "status": "ready"},
            {"id": "ml_clf", "name": "TF-IDF + LogisticRegression", "status": "ready" if self.ml_ready else "idle", "train_ms": self.ml_train_ms},
            {"id": "neural", "name": "all-MiniLM-L6-v2 (384-d)", "status": self.neural_status, "load_sec": self.neural_load_sec},
        ]
        ready_count = sum(1 for m in models if m["status"] == "ready")
        return {
            "mode": "ensemble",
            "models_ready": ready_count,
            "models_total": len(models),
            "neural_status": self.neural_status,
            "models": models,
        }

    def predict_ml(self, text: str) -> dict:
        if not self.ml_ready or not text.strip():
            return {"intent": "fallback", "confidence": 0.0, "probs": {}}
        probs = self.ml_pipeline.predict_proba([text.lower()])[0]
        prob_map = {cls: float(p) for cls, p in zip(self.ml_classes, probs)}
        best_intent = max(prob_map, key=prob_map.get)
        best_prob = prob_map[best_intent]
        return {"intent": best_intent, "confidence": round(best_prob, 3), "probs": prob_map}

    def predict_neural(self, text: str) -> dict:
        if self.neural_status != "ready" or self.neural_model is None or not text.strip():
            return {"intent": None, "confidence": 0.0, "available": False, "scores": {}}
        try:
            q_vec = self.neural_model.encode([text], normalize_embeddings=True, show_progress_bar=False)[0]
            sims = self.intent_matrix @ q_vec
            oos_max = float(np.max(self.oos_matrix @ q_vec)) if self.oos_matrix is not None else 0.0
            best_idx = int(np.argmax(sims))
            best_sim = float(sims[best_idx])
            score_map = {name: max(0.0, float(s)) for name, s in zip(self.intent_names, sims)}
            # Calibrate against out-of-scope anchors
            if best_sim < 0.30 or (oos_max >= best_sim - 0.02 and best_sim < 0.48):
                return {"intent": "fallback", "confidence": round(max(0.0, best_sim), 3), "available": True, "scores": score_map, "oos_sim": round(oos_max, 3)}
            return {"intent": self.intent_names[best_idx], "confidence": round(best_sim, 3), "available": True, "scores": score_map, "oos_sim": round(oos_max, 3)}
        except Exception:
            return {"intent": None, "confidence": 0.0, "available": False, "scores": {}}

    def encode_texts(self, texts: list[str]):
        """Return normalized 384-d embeddings for texts using cache, or None if neural model isn't ready."""
        if self.neural_status != "ready" or self.neural_model is None or not texts:
            return None
        missing = [t for t in texts if t not in self._chunk_cache]
        if missing:
            try:
                embs = self.neural_model.encode(missing, normalize_embeddings=True, show_progress_bar=False)
                for txt, vec in zip(missing, embs):
                    self._chunk_cache[txt] = vec
            except Exception:
                return None
        return np.vstack([self._chunk_cache[t] for t in texts])

    def fuse_votes(self, text: str, rule_intent: str, rule_conf: float):
        """Combine Rule NLP + ML Classifier + MiniLM Neural Transformer into one ensemble decision."""
        ml = self.predict_ml(text)
        neural = self.predict_neural(text)

        # Normalize confidence scores across all candidate intents
        candidates = set(TRAINING_DATA.keys()) | {"fallback"}
        if rule_intent:
            candidates.add(rule_intent)

        # Weights adapt cleanly when MiniLM is still warming up
        if neural["available"]:
            w_rule, w_ml, w_neural = 0.34, 0.28, 0.38
        else:
            w_rule, w_ml, w_neural = 0.56, 0.44, 0.0

        combined = {}
        for intent in candidates:
            s_rule = rule_conf if intent == rule_intent else 0.0
            s_ml = ml["probs"].get(intent, 0.0)
            s_neu = (
                neural["scores"].get(intent, 0.0)
                if (neural["available"] and intent != "fallback")
                else (0.55 if (neural["available"] and intent == "fallback" and neural["intent"] == "fallback") else 0.0)
            )
            combined[intent] = w_rule * s_rule + w_ml * s_ml + w_neural * s_neu

        best_intent = max(combined, key=combined.get)
        best_score = combined[best_intent]

        # Strong exact rule match should never be overridden by a weak ML guess
        if rule_intent != "fallback" and rule_conf >= 0.78 and best_intent == "fallback":
            best_intent = rule_intent
            best_score = max(best_score, rule_conf * 0.85)

        # If Rule says fallback AND neither ML nor Neural is confident -> stay honestly on fallback
        if rule_intent == "fallback":
            ml_ok = (ml["intent"] != "fallback" and ml["confidence"] >= 0.28)
            neu_ok = (neural["available"] and neural["intent"] not in (None, "fallback") and neural["confidence"] >= 0.38)
            if not ml_ok and not neu_ok:
                best_intent = "fallback"
                best_score = 0.25
            elif best_intent == "fallback" and (ml_ok or neu_ok):
                non_fb = {k: v for k, v in combined.items() if k != "fallback"}
                best_intent = max(non_fb, key=non_fb.get)
                best_score = non_fb[best_intent]

        # Count model agreement
        votes = [
            {"model": "Rule & Fuzzy NLP", "intent": rule_intent, "confidence": round(rule_conf, 2), "weight": w_rule},
            {"model": "ML Classifier", "intent": ml["intent"], "confidence": round(ml["confidence"], 2), "weight": w_ml},
        ]
        if neural["available"]:
            votes.append({"model": "MiniLM-L6-v2 Neural", "intent": neural["intent"], "confidence": round(neural["confidence"], 2), "weight": w_neural})
        else:
            votes.append({"model": "MiniLM-L6-v2 Neural", "intent": self.neural_status, "confidence": 0.0, "weight": 0.0})

        active_votes = [v for v in votes if v["weight"] > 0]
        agree_count = sum(1 for v in active_votes if v["intent"] == best_intent)
        final_conf = 0.25 if best_intent == "fallback" else round(max(0.52, min(0.98, 0.42 + best_score * 0.72)), 2)

        return {
            "intent": best_intent,
            "confidence": final_conf,
            "agreement": f"{agree_count}/{len(active_votes)}",
            "models_active": len(active_votes),
            "models_total": 3,
            "neural_status": self.neural_status,
            "model_votes": votes,
        }


# Singleton engine instance
engine = EnsembleEngine()
