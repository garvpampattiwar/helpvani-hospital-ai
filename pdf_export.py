"""Generate downloadable PDF chat transcripts using ReportLab."""

import io
from xml.sax.saxutils import escape
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, HRFlowable


def build_transcript_pdf(session_id, title, messages, summary=None):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=44,
        rightMargin=44,
        topMargin=46,
        bottomMargin=46,
        title=f"Helpvani Transcript {session_id}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleCustom",
        parent=styles["Heading1"],
        fontSize=18,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "Meta",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#64748B"),
        spaceAfter=12,
    )
    label_user = ParagraphStyle(
        "LabelUser",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#2563EB"),
        spaceBefore=8,
        spaceAfter=2,
    )
    label_bot = ParagraphStyle(
        "LabelBot",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#059669"),
        spaceBefore=8,
        spaceAfter=2,
    )
    body_style = ParagraphStyle(
        "MsgBody",
        parent=styles["Normal"],
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#1E293B"),
        spaceAfter=4,
    )

    story = [
        Paragraph("Helpvani — Conversation Transcript", title_style),
        Paragraph(f"Title: {escape(title or 'Support Conversation')} &nbsp;|&nbsp; Session: {escape(session_id)}", meta_style),
        HRFlowable(width="100%", thickness=1, color=colors.HexColor("#E2E8F0")),
        Spacer(1, 10),
    ]

    if summary:
        story.append(Paragraph("<b>Summary</b>", styles["Heading4"]))
        story.append(Paragraph(escape(summary).replace("\n", "<br/>"), body_style))
        story.append(Spacer(1, 10))
        story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#E2E8F0")))
        story.append(Spacer(1, 6))

    if not messages:
        story.append(Paragraph("No messages recorded in this conversation.", body_style))
    else:
        for msg in messages:
            role = msg.get("role", "assistant")
            who = "Customer" if role == "user" else ("Support Agent" if role == "agent" else "Helpvani AI")
            ts = str(msg.get("created_at", ""))[:19].replace("T", " ")
            intent = msg.get("intent")
            extra = f" · {escape(intent)}" if intent else ""
            style = label_user if role == "user" else label_bot
            story.append(Paragraph(f"<b>{who}</b> &nbsp; {escape(ts)}{extra}", style))
            text = escape(str(msg.get("message", ""))).replace("\n", "<br/>")
            story.append(Paragraph(text, body_style))

    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()
