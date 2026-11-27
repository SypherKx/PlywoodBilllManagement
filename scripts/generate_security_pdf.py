"""Generate high-quality client-facing Security & Audit Specification PDF for Plywood ERP."""

import os
import sys
from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    PageBreak,
    KeepTogether,
    HRFlowable,
)
from reportlab.pdfgen import canvas


class NumberedCanvas(canvas.Canvas):
    """Two-pass canvas to dynamically compute total pages and draw footer/header."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_header_footer(num_pages)
            super().showPage()
        super().save()

    def draw_header_footer(self, page_count):
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64666A"))

        # Header (pages after page 1)
        if self._pageNumber > 1:
            self.drawString(54, 750, "Plywood Bill & Profit Management ERP — Security Architecture & Role Specification")
            self.setStrokeColor(colors.HexColor("#EBEBEC"))
            self.setLineWidth(0.5)
            self.line(54, 744, 558, 744)

        # Footer
        text = f"Page {self._pageNumber} of {page_count}"
        self.drawRightString(558, 36, text)
        self.drawString(54, 36, "CONFIDENTIAL — FOR CLIENT REVIEW & AUDIT PURPOSES")
        self.setStrokeColor(colors.HexColor("#EBEBEC"))
        self.setLineWidth(0.5)
        self.line(54, 46, 558, 46)

        self.restoreState()


def build_pdf(output_path: str):
    doc = SimpleDocTemplate(
        output_path,
        pagesize=letter,
        leftMargin=54,
        rightMargin=54,
        topMargin=54,
        bottomMargin=54,
    )

    styles = getSampleStyleSheet()

    # Custom styles
    title_style = ParagraphStyle(
        "DocTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=24,
        leading=28,
        textColor=colors.HexColor("#00482F"),
        spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "DocSubTitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=12,
        leading=16,
        textColor=colors.HexColor("#008254"),
        spaceAfter=14,
    )
    h1_style = ParagraphStyle(
        "Heading1_Custom",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=19,
        textColor=colors.HexColor("#00482F"),
        spaceBefore=14,
        spaceAfter=6,
        keepWithNext=True,
    )
    h2_style = ParagraphStyle(
        "Heading2_Custom",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=15,
        textColor=colors.HexColor("#1A1A1A"),
        spaceBefore=10,
        spaceAfter=4,
        keepWithNext=True,
    )
    body_style = ParagraphStyle(
        "Body_Custom",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13.5,
        textColor=colors.HexColor("#2D3748"),
        spaceAfter=6,
    )
    bullet_style = ParagraphStyle(
        "Bullet_Custom",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#2D3748"),
        leftIndent=14,
        firstLineIndent=-10,
        spaceAfter=3,
    )
    callout_style = ParagraphStyle(
        "Callout_Text",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#1A202C"),
    )
    meta_label_style = ParagraphStyle(
        "MetaLabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#006642"),
    )
    meta_val_style = ParagraphStyle(
        "MetaVal",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#333333"),
    )

    story = []

    # Title & Header
    story.append(Paragraph("PLYWOOD BILL & PROFIT MANAGEMENT ERP", title_style))
    story.append(Paragraph("System Architecture, Role-Based Governance & Security Audit Specification", subtitle_style))
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#008254"), spaceAfter=12))

    # Meta Box Table
    meta_data = [
        [
            Paragraph("Prepared For:", meta_label_style),
            Paragraph("Showroom Owner & Management Stakeholders", meta_val_style),
            Paragraph("Document Date:", meta_label_style),
            Paragraph("November 2026", meta_val_style),
        ],
        [
            Paragraph("Software Type:", meta_label_style),
            Paragraph("Role-Based ERP Billing & Profit Engine", meta_val_style),
            Paragraph("Target Environment:", meta_label_style),
            Paragraph("Production (PostgreSQL / Supabase Ready)", meta_val_style),
        ],
    ]
    meta_table = Table(meta_data, colWidths=[100, 180, 100, 124])
    meta_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#EFFCF8")),
            ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#B7ECDA")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E3FAF2")),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ])
    )
    story.append(meta_table)
    story.append(Spacer(1, 14))

    # 1. Executive Summary
    story.append(Paragraph("1. Executive Summary & Why Security Matters in Plywood Retail", h1_style))
    story.append(
        Paragraph(
            "In a traditional Indian plywood, timber, and hardware showroom, sales invoices often have dynamic prices, discounts, multiple units (Pieces, Square Feet, Running Feet), and variable purchase costs. Without a dedicated governance system, showroom owners suffer from two catastrophic issues: <b>(1) Profit Leakage</b> (employees mistakenly selling below cost, entering wrong supplier rates, or duplicate calculations) and <b>(2) Malicious Tampering / Fake Billing</b> (re-uploading altered invoices or falsifying purchase costs).",
            body_style,
        )
    )
    story.append(
        Paragraph(
            "This application bridges that gap with a strictly partitioned <b>Dual-Role Architecture</b> (Employee vs. Master Admin), an <b>Automated Digital PDF Ingestion Pipeline</b>, a <b>Zero-Margin-Exposure Protocol</b>, and an <b>Immutable Quarantine & Audit Alert Engine</b>. Below is the complete functional and security breakdown.",
            body_style,
        )
    )

    story.append(Spacer(1, 10))

    # 2. Employee Perspective
    story.append(Paragraph("2. From Employee Point of View: Workflow, Safeguards & Error Mitigation", h1_style))
    story.append(
        Paragraph(
            "The Employee role is engineered for <b>frictionless operational speed</b> while maintaining <b>total financial isolation</b>. The employee can perform tasks without knowing the showroom owner's profit margins or overall profitability.",
            body_style,
        )
    )

    story.append(Paragraph("Key Employee Features:", h2_style))
    story.append(Paragraph("• <b>Bulk / Drag-and-Drop Ingestion:</b> Drop single or multi-page digital sales invoice PDFs. Automatic extraction of customer name, bill number, items, and dual units (Pcs/Sq Ft).", bullet_style))
    story.append(Paragraph("• <b>Side-by-Side Original Document Preview:</b> Every line item row has a real-time high-resolution rendering of the original invoice page right beside it, eliminating paper shuffling.", bullet_style))
    story.append(Paragraph("• <b>Keyboard-Optimized CP Entry:</b> Fast data entry with Tab/Enter auto-advance. Every keystroke is saved immediately to the server.", bullet_style))
    story.append(Paragraph("• <b>Historical Memory Suggestions:</b> Automatically pre-fills previous purchase rates for non-truncated catalog products as a helpful reference.", bullet_style))

    story.append(Paragraph("Mistakes an Employee Can Make & How the System Prevents / Catches Them:", h2_style))

    mistakes_data = [
        [
            Paragraph("Potential Employee Mistake", ParagraphStyle("Hdr1", parent=meta_label_style, textColor=colors.white)),
            Paragraph("Real-World Consequence", ParagraphStyle("Hdr2", parent=meta_label_style, textColor=colors.white)),
            Paragraph("Built-in System Safeguard & Defense", ParagraphStyle("Hdr3", parent=meta_label_style, textColor=colors.white)),
        ],
        [
            Paragraph("<b>Re-uploading duplicate or fake bill</b><br/><font color='#666'>e.g. Uploading Bill #379 again with altered prices</font>", body_style),
            Paragraph("Could inflate sales, alter approved records, or mask fraudulent transactions.", body_style),
            Paragraph("<b>Immediate Quarantine:</b> Original verified record remains untouched. The new bill is quarantined (0% effect on profit) and flagged with a high-visibility Audit Alert for Admin review.", body_style),
        ],
        [
            Paragraph("<b>Entering Cost > Selling Price (Loss)</b><br/><font color='#666'>e.g. CP ₹1,800 on SP ₹1,500</font>", body_style),
            Paragraph("Unnoticed cash-bleed on items sold below supplier purchase rates.", body_style),
            Paragraph("<b>Visual Loss Alert:</b> Automatically tagged with <code>⚠ CP > SP (Loss)</code> and flagged for the owner to cross-check supplier invoice.", body_style),
        ],
        [
            Paragraph("<b>Typing Negative or Invalid Values</b><br/><font color='#666'>e.g. -500, abc, or corrupt syntax</font>", body_style),
            Paragraph("Corrupted accounting calculations and database errors.", body_style),
            Paragraph("<b>Strict Decimal Validation:</b> Server rejects negative or malformed inputs instantly before database write.", body_style),
        ],
        [
            Paragraph("<b>Leaving Lines Incomplete</b><br/><font color='#666'>e.g. Pricing 8 out of 10 items</font>", body_style),
            Paragraph("Premature or misleading profit assumptions.", body_style),
            Paragraph("<b>Quarantined Profit Calculation:</b> Bill remains in <code>Pending</code> status. Excluded from day reports and profit summaries until 100% priced.", body_style),
        ],
        [
            Paragraph("<b>Attempting to Snoop Showroom Profits</b><br/><font color='#666'>e.g. Inspecting margins or net earnings</font>", body_style),
            Paragraph("Internal business leakage, competitor spying, salary discontent.", body_style),
            Paragraph("<b>Zero Profit Visibility:</b> Margin %, profit figures, and financial dashboards are completely stripped from employee HTTP responses and DOM.", body_style),
        ],
    ]
    mistakes_table = Table(mistakes_data, colWidths=[150, 160, 194])
    mistakes_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#00482F")),
            ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#CBD5E0")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7FAFC")]),
        ])
    )
    story.append(mistakes_table)

    story.append(PageBreak())

    # 3. Master Admin Perspective
    story.append(Paragraph("3. From Master Admin Point of View: Governance, Audit & Analytics", h1_style))
    story.append(
        Paragraph(
            "The Master Admin (Showroom Owner / General Manager) has <b>complete operational oversight</b>, forensic audit capabilities, and executive analytics.",
            body_style,
        )
    )

    story.append(Paragraph("Core Admin Capabilities:", h2_style))
    story.append(Paragraph("• <b>Verification & OCR Inspection:</b> Examine extracted values against original PDF scan. Line-by-line checks for quantities, taxes (CGST/SGST), and ledger reconciliation.", bullet_style))
    story.append(Paragraph("• <b>One-Click Verification Override:</b> If OCR flags an unusual item, owner inspects the scanned bill and clicks <i>'Mark as Verified'</i>. This records owner accountability.", bullet_style))
    story.append(Paragraph("• <b>Quarantine Resolution:</b> When a duplicate or re-uploaded bill is flagged, Admin sees side-by-side details of the original upload and decides whether to keep original or replace.", bullet_style))
    story.append(Paragraph("• <b>Dual Analytics Hubs:</b> Dedicated single-PDF Profit Statement (`/report/`) for immediate bill settlement, and centralized Business Hub (`/reports/`) for Day, Monthly, and Category trends.", bullet_style))
    story.append(Paragraph("• <b>ERP-Grade Excel Export:</b> Generates `.xlsx` spreadsheets with live Excel formulas (`=SUM(...)`), clean headers, customer metadata, and tax breakdowns.", bullet_style))

    story.append(Paragraph("Security Architecture & Fraud Prevention Safeguards:", h2_style))

    sec_data = [
        [
            Paragraph("Security Dimension", ParagraphStyle("HdrS1", parent=meta_label_style, textColor=colors.white)),
            Paragraph("Technical Implementation", ParagraphStyle("HdrS2", parent=meta_label_style, textColor=colors.white)),
            Paragraph("Owner Benefit", ParagraphStyle("HdrS3", parent=meta_label_style, textColor=colors.white)),
        ],
        [
            Paragraph("<b>Role Separation (RBAC)</b>", body_style),
            Paragraph("Enforced via <code>@master_admin_required</code> decorator and custom Context Processor.", body_style),
            Paragraph("Employees cannot access reports, settings, employee creation, or profit figures.", body_style),
        ],
        [
            Paragraph("<b>Audit Trail & Origin Stamping</b>", body_style),
            Paragraph("Every PDF and bill logs <code>uploaded_by</code>, <code>upload_date</code>, <code>source_file</code>, and SHA-256 hash.", body_style),
            Paragraph("Complete forensic traceability of who uploaded what file at what exact timestamp.", body_style),
        ],
        [
            Paragraph("<b>Non-Destructive Quarantining</b>", body_style),
            Paragraph("Duplicate bills receive <code>is_active=False</code> and are linked via <code>duplicate_of</code> foreign key.", body_style),
            Paragraph("Accidental or unauthorized re-uploads can never corrupt past sales or profit records.", body_style),
        ],
        [
            Paragraph("<b>Customer PII Redaction</b>", body_style),
            Paragraph("Custom <code>RedactingFilter</code> regex masks customer phone numbers from server logs.", body_style),
            Paragraph("Ensures customer privacy compliance and prevents leaks in server console outputs.", body_style),
        ],
        [
            Paragraph("<b>Enterprise Cloud Security</b>", body_style),
            Paragraph("PostgreSQL SSL encryption (`sslmode=require`), proxy headers, secure session/CSRF cookies.", body_style),
            Paragraph("Bank-grade connection security between application and Supabase database.", body_style),
        ],
    ]
    sec_table = Table(sec_data, colWidths=[140, 180, 184])
    sec_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#006642")),
            ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#CBD5E0")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7FAFC")]),
        ])
    )
    story.append(sec_table)

    story.append(Spacer(1, 14))

    # 4. Real-Life Showroom Example Walkthrough
    story.append(PageBreak())
    story.append(Paragraph("4. Real-Life Showroom Case Study & Incident Walkthrough", h1_style))
    story.append(
        Paragraph(
            "<b>Showroom:</b> <i>Shree Balaji Plywood &amp; Laminates, Indore</i><br/>"
            "<b>Actors:</b> Ramesh (Showroom Owner / Master Admin), Ajay (Sales Staff / Employee)<br/>"
            "<b>Incident Date:</b> 27 November 2026",
            body_style,
        )
    )

    story.append(Spacer(1, 6))

    case_steps = [
        ("Step 1 — Morning Billing Ingestion",
         "Ajay uploads a digital sales invoice PDF for client <i>'Mr. Nikhil (Rudra Green)'</i>. The parser extracts Bill EST #379 with 1 item: <code>FEVICOL MARINE (20 KG)</code>, SP = Rs. 6,410.00."),
        ("Step 2 — Side-by-Side Cost Entry",
         "Ajay opens Step 2 (Cost Entry). Right beside the row, the system renders Page 1 of the original scanned bill. Ajay enters CP = Rs. 5,000.00. The system automatically saves it and displays <i>'Saved'</i>. Ajay cannot see the margin or profit."),
        ("Step 3 — Accidental Duplicate / Altered Re-upload",
         "Later in the afternoon, Ajay accidentally re-uploads an older invoice containing EST #379 with modified quantities or pricing."),
        ("Step 4 — Immediate System Defense & Quarantining",
         "The ERP security engine intercepts the bill. Rather than overwriting the verified morning record, it places the new bill in <b>Quarantine Mode</b> (<code>is_active=False</code>). The bill is strictly excluded from day sales and profit totals."),
        ("Step 5 — Owner Forensic Alert & Verification",
         "Ramesh logs in to his Master Admin account and reviews Step 2. A prominent Red Audit Alert appears:<br/>"
         "<i>'Security Alert: EST. No. 379 was already uploaded on 26-11-2026 in Batch 26-11-2026 (Source: Rudra_Green.pdf). Confirm with employee before approving.'</i>"),
        ("Step 6 — Cross-Examination & Resolution",
         "Ramesh asks Ajay why EST #379 was re-uploaded. Realizing it was an accidental duplicate, Ramesh rejects the duplicate and preserves the verified original. His profit report for the day remains 100% accurate, safe, and ready for chartered accountant export."),
    ]
    for title, desc in case_steps:
        story.append(Paragraph(f"<b>&bull; {title}:</b> {desc}", bullet_style))
        story.append(Spacer(1, 3))

    story.append(Spacer(1, 10))

    # Summary Callout Box
    summary_box_data = [[
        Paragraph(
            "<b>Summary for Client Presentation:</b><br/>"
            "By implementing this dual-role security architecture, the showroom owner gains 100% mathematical peace of mind. Staff can enter data without friction, human errors are stopped before they affect accounting, fake or duplicate bills cannot sneak into reports, and business margins remain completely confidential.",
            callout_style,
        )
    ]]
    summary_box = Table(summary_box_data, colWidths=[504])
    summary_box.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#EFFCF8")),
            ("BOX", (0, 0), (-1, -1), 1.5, colors.HexColor("#008254")),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ])
    )
    story.append(summary_box)

    doc.build(story, canvasmaker=NumberedCanvas)
    print(f"Successfully generated PDF: {output_path}")


if __name__ == "__main__":
    out_file = sys.argv[1] if len(sys.argv) > 1 else "Plywood_ERP_Security_and_Audit_Specification.pdf"
    build_pdf(out_file)
