"""Write a single Word document with job details, date applied, resume, cover letter, and email."""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT
from docx.shared import Pt


def _safe_filename_part(raw: str, max_len: int = 72) -> str:
    """Sanitize a string for use in a filename segment."""
    s = raw.strip() or "unknown"
    s = re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", s)
    s = "_".join(s.split())
    s = re.sub(r"_+", "_", s).strip("._")
    return s[:max_len].rstrip("._") or "unknown"


def application_docx_path(output_dir: Path, company_name: str, job_title: str) -> Path:
    """Path like `{Company}_{JobTitle}_application.docx`."""
    a = _safe_filename_part(company_name)
    b = _safe_filename_part(job_title)
    return output_dir / f"{a}_{b}_application.docx"


def write_application_word_doc(
    *,
    output_dir: Path,
    company_name: str,
    job_title: str,
    job_description: str,
    candidate_name: str,
    application_date: str,
    tailored_resume: str,
    cover_letter: str,
    recruiter_email: str,
    claim_check_json: str = "",
    ats_report: str = "",
    consistency_report: str = "",
) -> Path:
    """Create a .docx with all application details. Returns the written path."""
    output_dir.mkdir(parents=True, exist_ok=True)
    path = application_docx_path(output_dir, company_name, job_title)

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    title = doc.add_heading("Job application record", level=0)
    title.alignment = WD_PARAGRAPH_ALIGNMENT.LEFT

    doc.add_paragraph(f"Date applied: {application_date.strip() or '(not set)'}")
    doc.add_paragraph(f"Company: {company_name.strip() or '(not set)'}")
    doc.add_paragraph(f"Job title: {job_title.strip() or '(not set)'}")
    if candidate_name.strip():
        doc.add_paragraph(f"Candidate: {candidate_name.strip()}")

    def section(heading: str, body: str) -> None:
        doc.add_heading(heading, level=1)
        text = body if body.strip() else "(empty)"
        for line in text.splitlines():
            doc.add_paragraph(line)

    section("Job description (full posting)", job_description)
    section("Tailored resume (exact generated text)", tailored_resume)
    section("Cover letter (exact generated text)", cover_letter)
    section("Recruiter email (exact generated text)", recruiter_email)
    section("Claim check report (JSON)", claim_check_json)
    section("ATS report", ats_report)
    section("Consistency report", consistency_report)

    doc.save(path)
    return path


def standalone_resume_docx_path(output_dir: Path, candidate_name: str) -> Path:
    """Filename for upload-ready resume only, e.g. `Jordan_Lee_resume_ats.docx`."""
    stem = _safe_filename_part(candidate_name or "Candidate")
    return output_dir / f"{stem}_resume_ats.docx"


def _looks_like_latex_resume(text: str) -> bool:
    head = (text or "").lstrip()[:800].lower()
    return "\\documentclass" in head or head.startswith("\\")


def _latex_to_plain_text(text: str) -> str:
    """
    Best-effort conversion from LaTeX resume source to ATS-friendly plain text.
    Keeps content words, removes most structural commands.
    """
    t = text or ""
    t = re.sub(r"(?s)%.*?$", "", t, flags=re.MULTILINE)
    t = re.sub(r"\\begin\{[^}]+\}|\\end\{[^}]+\}", "\n", t)
    t = re.sub(r"\\(?:item|section|subsection|subsubsection)\*?\{", "\n", t)
    t = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?(?:\{[^{}]*\})?", " ", t)
    t = t.replace("{", " ").replace("}", " ")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    return "\n".join(lines).strip()


def write_standalone_tailored_resume_docx(
    *,
    output_dir: Path,
    resume_text: str,
    candidate_name: str,
    target_role: str = "",
    target_company: str = "",
) -> Path:
    """
    Single-column Word resume for ATS uploads: Calibri 11, headings and bullets only (no tables).
    Markdown-style `#` / `##` / bullets are mapped to Word styles; LaTeX is emitted as plain lines.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    path = standalone_resume_docx_path(output_dir, candidate_name)

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    title = doc.add_heading("Resume", level=0)
    title.alignment = WD_PARAGRAPH_ALIGNMENT.LEFT

    if candidate_name.strip():
        doc.add_paragraph(candidate_name.strip())
    if target_role.strip() or target_company.strip():
        sub = " — ".join(p for p in (target_role.strip(), target_company.strip()) if p)
        if sub:
            doc.add_paragraph(sub)

    body = resume_text if resume_text.strip() else "(empty)"
    if _looks_like_latex_resume(body):
        plain = _latex_to_plain_text(body)
        doc.add_paragraph(
            "Converted from LaTeX source to plain text for better ATS parsing. "
            "Review formatting and headings before submitting."
        )
        for line in plain.splitlines():
            s = line.rstrip()
            if s.strip():
                doc.add_paragraph(s)
        doc.save(path)
        return path

    for raw in body.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.startswith("#### "):
            doc.add_heading(line[5:].strip(), level=3)
        elif line.startswith("### "):
            doc.add_heading(line[4:].strip(), level=2)
        elif line.startswith("## "):
            doc.add_heading(line[3:].strip(), level=1)
        elif line.startswith("# "):
            doc.add_heading(line[2:].strip(), level=0)
        elif line.startswith(("- ", "* ", "• ")):
            p = doc.add_paragraph(line[2:].strip(), style="List Bullet")
            p.paragraph_format.space_after = Pt(2)
        elif re.match(r"^\d+\.\s+", line):
            p = doc.add_paragraph(re.sub(r"^\d+\.\s+", "", line).strip(), style="List Number")
            p.paragraph_format.space_after = Pt(2)
        else:
            doc.add_paragraph(line.strip())

    doc.save(path)
    return path
