"""Secure document ingestion and TF-IDF semantic search / RAG engine."""

import re
import uuid
from pathlib import Path
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from werkzeug.utils import secure_filename

import db

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt"}
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB


def extract_text(file_path: Path, ext: str) -> str:
    ext = ext.lower()
    if ext == ".txt":
        return file_path.read_text(encoding="utf-8", errors="ignore")
    if ext == ".pdf":
        import pymupdf
        parts = []
        with pymupdf.open(str(file_path)) as doc:
            for page in doc:
                parts.append(page.get_text("text"))
        return "\n".join(parts)
    if ext == ".docx":
        from docx import Document
        d = Document(str(file_path))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for table in d.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        return "\n".join(parts)
    raise ValueError(f"Unsupported file type: {ext}")


def chunk_text(text: str, chunk_size: int = 550, overlap: int = 90) -> list[str]:
    clean = re.sub(r"[ \t]+", " ", text.replace("\r\n", "\n")).strip()
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    if not clean:
        return []
    words = clean.split()
    if len(words) <= 90:
        return [clean]
    chunks = []
    step = max(40, int(chunk_size / 5) - int(overlap / 5))
    size = max(60, int(chunk_size / 5))
    for i in range(0, len(words), step):
        piece = " ".join(words[i:i + size]).strip()
        if len(piece) > 25:
            chunks.append(piece)
        if i + size >= len(words):
            break
    return chunks


def ingest_document(file_storage, uploaded_by=None):
    original_raw = file_storage.filename or ""
    original_name = secure_filename(original_raw) or "document.txt"
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Only PDF, DOCX, and TXT files are allowed.")

    db.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}{ext}"
    dest = db.UPLOAD_DIR / stored_name
    file_storage.save(str(dest))

    size_bytes = dest.stat().st_size
    if size_bytes == 0:
        dest.unlink(missing_ok=True)
        raise ValueError("Uploaded file is empty.")
    if size_bytes > MAX_FILE_BYTES:
        dest.unlink(missing_ok=True)
        raise ValueError("File exceeds maximum allowed size of 10 MB.")

    try:
        text = extract_text(dest, ext)
        chunks = chunk_text(text)
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise ValueError(f"Could not process document: {exc}")

    if not chunks:
        dest.unlink(missing_ok=True)
        raise ValueError("No readable text found in the uploaded document.")

    ts = db.now_iso()
    with db.get_db() as conn:
        cur = conn.execute(
            """INSERT INTO kb_documents (original_name, stored_name, file_type, size_bytes, chunk_count, is_active, uploaded_by, created_at)
               VALUES (?, ?, ?, ?, ?, 1, ?, ?)""",
            (original_name, stored_name, ext.lstrip("."), size_bytes, len(chunks), uploaded_by, ts),
        )
        doc_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO kb_chunks (document_id, chunk_index, content) VALUES (?, ?, ?)",
            [(doc_id, idx, content) for idx, content in enumerate(chunks)],
        )
    return {
        "id": doc_id,
        "original_name": original_name,
        "file_type": ext.lstrip("."),
        "size_bytes": size_bytes,
        "chunk_count": len(chunks),
        "is_active": 1,
        "created_at": ts,
    }


def delete_document(doc_id: int) -> bool:
    with db.get_db() as conn:
        row = conn.execute("SELECT stored_name FROM kb_documents WHERE id = ?", (doc_id,)).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM kb_documents WHERE id = ?", (doc_id,))
    (db.UPLOAD_DIR / row["stored_name"]).unlink(missing_ok=True)
    return True


def semantic_search(query: str, top_k: int = 3, min_score: float = 0.14, include_faqs: bool = False):
    query = (query or "").strip()
    if not query:
        return []

    corpus = []
    meta = []

    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT c.id, c.content, c.chunk_index, d.id AS doc_id, d.original_name, d.file_type
            FROM kb_chunks c
            JOIN kb_documents d ON d.id = c.document_id
            WHERE d.is_active = 1
        """).fetchall()
        for r in rows:
            corpus.append(r["content"])
            meta.append({
                "source_type": "document",
                "document_id": r["doc_id"],
                "title": r["original_name"],
                "file_type": r["file_type"],
                "chunk_index": r["chunk_index"],
                "content": r["content"],
            })

        if include_faqs:
            faq_rows = conn.execute("SELECT intent, category, keywords, answer_en, answer_hi FROM faqs WHERE is_active = 1").fetchall()
            for r in faq_rows:
                corpus.append(f"{r['category']} {r['keywords']} {r['answer_en']} {r['answer_hi']}")
                meta.append({
                    "source_type": "faq",
                    "intent": r["intent"],
                    "title": f"FAQ · {r['intent'].replace('_', ' ').title()}",
                    "file_type": "faq",
                    "content": r["answer_en"],
                })

    if not corpus:
        return []

    try:
        vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, stop_words="english", token_pattern=r"(?u)\b\w{2,}\b")
        matrix = vectorizer.fit_transform(corpus)
        q_vec = vectorizer.transform([query])
        sparse_scores = cosine_similarity(q_vec, matrix).ravel()
    except ValueError:
        return []

    # Hybrid Dense + Sparse RAG: fuse MiniLM-L6-v2 neural embeddings when ready
    try:
        import ensemble
        q_emb = ensemble.engine.encode_texts([query])
        doc_embs = ensemble.engine.encode_texts(corpus)
        if q_emb is not None and doc_embs is not None:
            dense_scores = np.clip(doc_embs @ q_emb[0], 0.0, 1.0)
            scores = 0.45 * sparse_scores + 0.55 * dense_scores
            retrieval_mode = "hybrid-neural"
        else:
            scores = sparse_scores
            retrieval_mode = "tfidf"
    except Exception:
        scores = sparse_scores
        retrieval_mode = "tfidf"

    top_idx = np.argsort(scores)[::-1][:top_k]
    results = []
    for idx in top_idx:
        score = float(scores[idx])
        if score < min_score:
            continue
        item = dict(meta[idx])
        item["score"] = round(score, 3)
        item["retrieval"] = retrieval_mode
        results.append(item)
    return results
