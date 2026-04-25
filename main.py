#!/usr/bin/env python
from __future__ import annotations

import datetime
import difflib
import json
import os
import re
import shutil
import traceback
import uuid
from pathlib import Path
from typing import Any

import gradio as gr

from resume_builder.ats_deterministic import write_deterministic_artifacts
from resume_builder.crew import ResumeBuilderCrew, ResumeBuilderPhase2Crew
from resume_builder.latex_compile import materialize_and_compile_latex_outputs, strip_markdown_fences
from resume_builder.pdf_export import export_resume_and_cover_letter_pdf
from resume_builder.sqlite_store import init_db, save_run
from resume_builder.word_export import write_application_word_doc, write_standalone_tailored_resume_docx

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLES_DIR = PROJECT_ROOT / "samples"
OUTPUT_DIR = PROJECT_ROOT / "output"
SQLITE_DB_PATH = OUTPUT_DIR / "resume_builder.sqlite3"

TAILORED_DRAFT_PATH = OUTPUT_DIR / "tailored_resume_draft.md"
TAILORED_FINAL_MD_PATH = OUTPUT_DIR / "tailored_resume.md"
TAILORED_FINAL_TEX_PATH = OUTPUT_DIR / "tailored_resume.tex"
COVER_FINAL_MD_PATH = OUTPUT_DIR / "cover_letter.md"
COVER_FINAL_TEX_PATH = OUTPUT_DIR / "cover_letter.tex"
EMAIL_PATH = OUTPUT_DIR / "recruiter_email.txt"
CLAIM_CHECK_PATH = OUTPUT_DIR / "claim_check.json"
CLAIM_CHECK_AFTER_HUMANIZE_PATH = OUTPUT_DIR / "claim_check_after_humanize.json"
ATS_REPORT_PATH = OUTPUT_DIR / "ats_report.md"
DIFF_PATH = OUTPUT_DIR / "resume_diff.md"
BULLET_CHECKLIST_PATH = OUTPUT_DIR / "bullet_approval_checklist.md"
CONSISTENCY_REPORT_PATH = OUTPUT_DIR / "consistency_report.md"
ATS_KEYWORDS_PATH = OUTPUT_DIR / "ats_keywords.json"
RECRUITER_RUBRIC_PATH = OUTPUT_DIR / "recruiter_rubric.md"


def _load_dotenv() -> None:
    env_path = PROJECT_ROOT / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _read_sample(name: str, fallback: str) -> str:
    path = SAMPLES_DIR / name
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return fallback


def _require_openai_key() -> None:
    _load_dotenv()
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError(
            "Missing OPENAI_API_KEY. Add it to 3_crew/resume_builder/.env "
            "(or export it in your shell). Example: OPENAI_API_KEY=sk-..."
        )


def _extract_pdf_text(path: Path) -> str:
    """Extract plain text from a PDF (requires a text layer; scanned pages may be empty)."""
    try:
        import fitz  # PyMuPDF (via crewai-tools)
    except ImportError as exc:
        raise RuntimeError(
            "PDF support requires PyMuPDF. From the project folder run: uv add pymupdf"
        ) from exc

    doc = fitz.open(path)
    try:
        parts: list[str] = []
        for page in doc:
            t = page.get_text()
            if t and t.strip():
                parts.append(t.strip())
        out = "\n\n".join(parts).strip()
        if not out:
            raise RuntimeError(
                "This PDF has no extractable text—it may be scanned images only. "
                "Export/save as a PDF with selectable text, or paste text manually."
            )
        return out
    finally:
        doc.close()


def load_uploaded_file_as_text(path: Path) -> str:
    """Load text from .md/.txt/.tex or extract text from .pdf."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf_text(path)
    try:
        return path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as exc:
        raise RuntimeError(
            f"Could not decode {path.name} as UTF-8. Save as .txt/.md/.tex/.pdf or paste text."
        ) from exc


def resolve_text_or_file(text: str, file_path: str | None) -> str:
    """Prefer uploaded file contents when present; otherwise use trimmed text."""
    if file_path:
        path = Path(file_path)
        if path.is_file():
            return load_uploaded_file_as_text(path)
    return (text or "").strip()


def normalize_resume_io_format(resume_io_format: str) -> str:
    v = (resume_io_format or "markdown").strip().lower()
    return "latex" if v in ("latex", "tex") else "markdown"


def normalize_humanization_level(level: str) -> str:
    v = (level or "balanced").strip().lower()
    return v if v in {"conservative", "balanced", "conversational"} else "balanced"


def normalize_truth_strictness(level: str) -> str:
    v = (level or "strict").strip().lower()
    return v if v in {"strict", "balanced"} else "strict"


def normalize_latex_template(template: str) -> str:
    v = (template or "ats_simple").strip().lower()
    allowed = {"ats_simple", "modern_clean", "compact_classic", "custom"}
    return v if v in allowed else "ats_simple"


def build_inputs(
    *,
    original_resume: str,
    general_additions: str,
    job_description: str,
    company_name: str,
    job_title: str,
    candidate_name: str,
    resume_io_format: str = "markdown",
    latex_notes: str = "",
    writing_sample: str = "",
    humanization_level: str = "balanced",
    truth_strictness: str = "strict",
    include_skill_levels: bool = False,
    latex_template: str = "ats_simple",
) -> dict[str, str]:
    return {
        "original_resume": original_resume.strip()
        or "Paste your original resume in the form or upload a file.",
        "general_resume_additions": (general_additions.strip() or "(none provided)"),
        "job_description": job_description.strip() or "Paste the job description in the form.",
        "company_name": (company_name.strip() or "Company"),
        "job_title": (job_title.strip() or "Role"),
        "candidate_name": candidate_name.strip(),
        "resume_io_format": normalize_resume_io_format(resume_io_format),
        "latex_notes": (latex_notes.strip() or "(none)"),
        "writing_sample": (writing_sample.strip() or "(none)"),
        "humanization_level": normalize_humanization_level(humanization_level),
        "truth_strictness": normalize_truth_strictness(truth_strictness),
        "include_skill_levels": "true" if include_skill_levels else "false",
        "latex_template": normalize_latex_template(latex_template),
    }


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _read_resume_output(fmt: str) -> str:
    if fmt == "latex" and TAILORED_FINAL_TEX_PATH.is_file():
        return _read_text(TAILORED_FINAL_TEX_PATH)
    return _read_text(TAILORED_FINAL_MD_PATH)


def _read_cover_output(fmt: str) -> str:
    if fmt == "latex" and COVER_FINAL_TEX_PATH.is_file():
        return _read_text(COVER_FINAL_TEX_PATH)
    return _read_text(COVER_FINAL_MD_PATH)


def sanitize_correspondence_templates(text: str) -> str:
    """
    Replace frequent LLM template slips in cover letters / emails before validation and export.
    Does not alter resume body (handled separately for markdown links).
    """
    t = text or ""
    subs: list[tuple[str, str]] = [
        (r"(?i)\[Recipient(?:'s)?\s+Name\]", "Hiring Team"),
        (r"(?i)\[Recipient[^\]]*\]", "Hiring Team"),
        (r"(?i)\[\s*Hiring\s+Manager[^\]]*\]", "Hiring Team"),
        (r"(?i)\[\s*Date[^\]]*\]", ""),
        (r"(?i)\[\s*Address[^\]]*\]", ""),
        (r"(?i)\[\s*City[^\]]*\]", ""),
    ]
    for pat, repl in subs:
        t = re.sub(pat, repl, t)
    # Collapse excessive blank lines left by removals
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


def _text_for_placeholder_scan(text: str) -> str:
    """Strip markdown links/images so `[label](url)` is not treated as a `[placeholder]`."""
    t = text or ""
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[[^\]]*\]\([^)]*\)", "", t)
    return t


# Bracketed template tokens (after stripping markdown links). Avoid `\[[^\]]+\]` — it flags
# honest uses like tool names; we match common cover-letter / mail-merge placeholders.
_BRACKET_PLACEHOLDER = re.compile(
    r"\[\s*(?:"
    r"date|address|city|state|zip|postal|country|"
    r"recipient|hiring\s+manager|recruiter|interviewer|"
    r"your\s+name|name\s+here|company|organization|role|title|position|"
    r"phone|email|insert|tbd|todo|xx+|n/a"
    r")[^]]*\]",
    re.IGNORECASE,
)


def _contains_placeholder(text: str) -> bool:
    if not text:
        return False
    scanned = _text_for_placeholder_scan(text)
    if _BRACKET_PLACEHOLDER.search(scanned):
        return True
    patterns = [
        r"<[^>]+>",
        r"\{(?:company|job|role|name|recipient|hiring manager)[^}]*\}",
    ]
    return any(re.search(p, scanned, flags=re.IGNORECASE) for p in patterns)


def _assert_no_placeholders(label: str, text: str) -> None:
    if _contains_placeholder(text):
        raise RuntimeError(
            f"{label} contains placeholder text (e.g., [Recipient Name] or <...>). "
            "Please run again or tighten inputs."
        )


def _load_claim_check_json() -> dict[str, Any]:
    raw = _read_text(CLAIM_CHECK_PATH).strip()
    if not raw:
        return {}
    raw = strip_markdown_fences(raw)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end <= start:
            raise RuntimeError("Claim-check output is not valid JSON (no object found).") from None
        try:
            parsed = json.loads(raw[start : end + 1])
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Claim-check output is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("Claim-check output must be a JSON object.")
    return parsed


def _validate_claim_check(parsed: dict[str, Any], truth_strictness: str) -> None:
    claims = parsed.get("claims")
    if not isinstance(claims, list):
        return
    unsupported = []
    weak = []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        status = str(claim.get("status", "")).strip().lower()
        text = str(claim.get("claim", "")).strip()
        if status == "unsupported":
            unsupported.append(text or "(unnamed claim)")
        if status == "weakly_supported":
            weak.append(text or "(unnamed claim)")
    if unsupported:
        raise RuntimeError(
            "Claim-check found unsupported resume claims. Fix or re-run.\n\n"
            + "\n".join(f"- {x}" for x in unsupported[:8])
        )
    if truth_strictness == "strict" and weak:
        raise RuntimeError(
            "Strict mode: claim-check found weakly supported claims.\n\n"
            + "\n".join(f"- {x}" for x in weak[:8])
        )


def _load_ats_keywords_json() -> dict[str, Any]:
    raw = _read_text(ATS_KEYWORDS_PATH).strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ats_keywords.json is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("ats_keywords.json must be a JSON object.")
    return parsed


def _extract_required_terms(job_description: str) -> list[str]:
    """
    Pull likely must-have phrases from JD lines containing required/must/minimum.
    """
    out: list[str] = []
    seen: set[str] = set()
    for raw in (job_description or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if not any(k in low for k in ("required", "requirements", "must", "minimum", "need to", "you have")):
            continue
        cleaned = re.sub(r"^[\-\*\d\.\)\s]+", "", line)
        chunks = re.split(r"[,:;]\s*", cleaned)
        for c in chunks:
            c = c.strip()
            if len(c) < 4:
                continue
            c = re.sub(r"\s+", " ", c)
            key = c.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(c)
            if len(out) >= 25:
                return out
    return out


def _keyword_present(text: str, term: str) -> bool:
    t = (text or "").lower()
    n = term.lower().strip()
    if not n:
        return False
    if re.search(r"\W", n):
        return n in t
    return re.search(rf"(?<!\w){re.escape(n)}(?!\w)", t) is not None


def _write_recruiter_rubric(
    *,
    job_description: str,
    final_resume: str,
    cover_letter: str,
    claim_check: dict[str, Any],
    ats_payload: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    required_terms = _extract_required_terms(job_description)
    present_required = [t for t in required_terms if _keyword_present(final_resume, t)]
    missing_required = [t for t in required_terms if t not in present_required]

    claims = claim_check.get("claims") if isinstance(claim_check.get("claims"), list) else []
    unsupported = 0
    weak = 0
    for c in claims:
        if not isinstance(c, dict):
            continue
        status = str(c.get("status", "")).strip().lower()
        if status == "unsupported":
            unsupported += 1
        elif status == "weakly_supported":
            weak += 1

    coverage_ratio = float(ats_payload.get("coverage_ratio", 0.0) or 0.0)
    bullet_count = len(_extract_bullets(final_resume))
    filler_hits = len(
        re.findall(
            r"\b(passionate|self-starter|team player|hard-working|results-oriented)\b",
            (cover_letter or "").lower(),
        )
    )

    must_have_score = 5.0
    if required_terms:
        must_have_score = max(0.0, 5.0 * (len(present_required) / len(required_terms)))
    evidence_score = max(0.0, 5.0 - unsupported * 2.0 - weak * 0.75)
    ats_score = min(5.0, max(0.0, coverage_ratio * 5.0))
    structure_score = 5.0
    if bullet_count < 4:
        structure_score -= 1.5
    if filler_hits > 0:
        structure_score -= min(2.0, float(filler_hits))
    structure_score = max(0.0, structure_score)
    clarity_score = 5.0 if not _contains_placeholder(final_resume + "\n" + cover_letter) else 1.0

    categories = {
        "must_have_match": round(must_have_score, 2),
        "evidence_quality": round(evidence_score, 2),
        "ats_keyword_alignment": round(ats_score, 2),
        "structure_and_scannability": round(structure_score, 2),
        "clarity_and_professional_tone": round(clarity_score, 2),
    }
    overall = round(sum(categories.values()) / len(categories), 2)
    verdict = "strong" if overall >= 4.0 else "moderate" if overall >= 3.0 else "weak"

    lines = [
        "# Recruiter Rubric",
        "",
        f"Overall score: **{overall}/5.0** ({verdict})",
        "",
        "## Category scores",
        "",
    ]
    for k, v in categories.items():
        lines.append(f"- {k.replace('_', ' ').title()}: **{v}/5.0**")
    lines.extend(["", "## Required-term checks", ""])
    if required_terms:
        lines.append(f"- Required-term lines detected: {len(required_terms)}")
        lines.append(f"- Present: {len(present_required)}")
        lines.append(f"- Missing: {len(missing_required)}")
        if missing_required:
            lines.append("")
            lines.append("### Missing required-like terms (review manually)")
            lines.extend(f"- {x}" for x in missing_required[:15])
    else:
        lines.append("- No explicit required-term lines detected in JD.")
    lines.extend(["", "## Risk signals", "", f"- Unsupported claims: {unsupported}", f"- Weakly supported claims: {weak}"])
    report = "\n".join(lines)
    RECRUITER_RUBRIC_PATH.write_text(report + "\n", encoding="utf-8")
    return {
        "overall_score": overall,
        "verdict": verdict,
        "categories": categories,
        "missing_required_terms": missing_required,
        "unsupported_claims": unsupported,
        "weakly_supported_claims": weak,
    }, report


def _enforce_quality_gates(
    *,
    ats_payload: dict[str, Any],
    rubric_payload: dict[str, Any],
) -> None:
    min_coverage = float(os.getenv("RESUME_BUILDER_MIN_COVERAGE", "0.55"))
    min_rubric = float(os.getenv("RESUME_BUILDER_MIN_RUBRIC_SCORE", "3.2"))
    coverage_ratio = float(ats_payload.get("coverage_ratio", 0.0) or 0.0)
    overall_score = float(rubric_payload.get("overall_score", 0.0) or 0.0)
    missing_required = rubric_payload.get("missing_required_terms") or []

    if coverage_ratio < min_coverage:
        raise RuntimeError(
            f"ATS gate failed: coverage_ratio={coverage_ratio:.2f} is below minimum {min_coverage:.2f}. "
            "Improve JD-aligned wording while keeping claims truthful."
        )
    if overall_score < min_rubric:
        raise RuntimeError(
            f"Recruiter-rubric gate failed: overall_score={overall_score:.2f}/5 is below minimum {min_rubric:.2f}/5."
        )
    if len(missing_required) >= 3:
        raise RuntimeError(
            "Recruiter gate failed: too many missing required-like JD terms. "
            "Review recruiter_rubric.md and adjust resume wording truthfully."
        )


def _write_resume_diff(original_resume: str, final_resume: str) -> str:
    before = original_resume.strip().splitlines()
    after = final_resume.strip().splitlines()
    diff_lines = list(
        difflib.unified_diff(
            before,
            after,
            fromfile="original_resume",
            tofile="tailored_resume",
            lineterm="",
        )
    )
    body = "\n".join(diff_lines) if diff_lines else "(No textual diff detected.)"
    rendered = f"```diff\n{body}\n```"
    DIFF_PATH.write_text(rendered + "\n", encoding="utf-8")
    return rendered


def _extract_bullets(text: str) -> list[str]:
    bullets: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(("- ", "* ", "• ")):
            bullets.append(s[2:].strip())
        elif s.startswith("\\item "):
            bullets.append(s.replace("\\item", "", 1).strip())
    return bullets


def _write_bullet_checklist(final_resume: str) -> str:
    bullets = _extract_bullets(final_resume)
    if not bullets:
        content = (
            "# Bullet Approval Checklist\n\n"
            "No standard bullets were detected automatically. Manually review the final resume."
        )
        BULLET_CHECKLIST_PATH.write_text(content + "\n", encoding="utf-8")
        return content
    lines = ["# Bullet Approval Checklist", "", "Review each bullet before sending:", ""]
    lines.extend(f"- [ ] {b}" for b in bullets)
    content = "\n".join(lines)
    BULLET_CHECKLIST_PATH.write_text(content + "\n", encoding="utf-8")
    return content


def _write_consistency_report(final_resume: str, cover_letter: str, email_text: str) -> str:
    issues: list[str] = []

    # Placeholder checks
    if _contains_placeholder(final_resume):
        issues.append("Resume still contains placeholder-like tokens.")
    if _contains_placeholder(cover_letter):
        issues.append("Cover letter still contains placeholder-like tokens.")
    if _contains_placeholder(email_text):
        issues.append("Recruiter email still contains placeholder-like tokens.")

    # Duplicate bullet checks
    bullets = _extract_bullets(final_resume)
    dupes = sorted({b for b in bullets if bullets.count(b) > 1})
    if dupes:
        issues.append(f"Duplicate resume bullets found ({len(dupes)} duplicates).")

    # Year range sanity checks
    for match in re.finditer(r"\b(19|20)\d{2}\s*[-–]\s*((19|20)\d{2}|Present)\b", final_resume):
        token = match.group(0)
        parts = re.split(r"\s*[-–]\s*", token)
        if len(parts) != 2:
            continue
        start = int(parts[0])
        end_raw = parts[1]
        if end_raw.lower() != "present":
            end = int(end_raw)
            if end < start:
                issues.append(f"Invalid date range: {token}.")

    status = "PASS" if not issues else "WARN"
    lines = [
        "# Consistency Report",
        "",
        f"Status: **{status}**",
        "",
    ]
    if not issues:
        lines.append("- No obvious placeholder, duplicate-bullet, or date-range issues detected.")
    else:
        lines.extend(f"- {x}" for x in issues)
    content = "\n".join(lines)
    CONSISTENCY_REPORT_PATH.write_text(content + "\n", encoding="utf-8")
    return content


def run_crew_with_inputs(
    *,
    inputs: dict[str, str],
    application_date: str,
    require_manual_approval: bool = False,
) -> tuple[str, Path | None, Path | None]:
    """
    Run phase-1 and phase-2 crews, deterministic ATS analysis, quality gates, and exports.

    Returns (combined raw crew output, optional application package .docx, optional standalone resume .docx).
    """
    _require_openai_key()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    init_db(SQLITE_DB_PATH)
    run_id = str(uuid.uuid4())
    prev = os.getcwd()
    try:
        os.chdir(PROJECT_ROOT)
        result1 = ResumeBuilderCrew().crew().kickoff(inputs=inputs)

        if CLAIM_CHECK_PATH.is_file():
            shutil.copyfile(CLAIM_CHECK_PATH, CLAIM_CHECK_AFTER_HUMANIZE_PATH)

        fmt = inputs.get("resume_io_format", "markdown")
        resume_pre = _read_resume_output(fmt)
        _, det_analysis = write_deterministic_artifacts(
            OUTPUT_DIR,
            inputs.get("job_description", ""),
            resume_pre,
        )

        phase2_inputs = {
            **inputs,
            "resume_text_pre_ats": resume_pre,
            "deterministic_ats_analysis": det_analysis["markdown"],
        }
        result2 = ResumeBuilderPhase2Crew().crew().kickoff(inputs=phase2_inputs)

        cover_txt = sanitize_correspondence_templates(_read_text(COVER_FINAL_MD_PATH))
        email_txt = sanitize_correspondence_templates(_read_text(EMAIL_PATH))
        COVER_FINAL_MD_PATH.write_text(cover_txt + "\n", encoding="utf-8")
        EMAIL_PATH.write_text(email_txt + "\n", encoding="utf-8")

        if fmt == "latex":
            materialize_and_compile_latex_outputs(OUTPUT_DIR)
        else:
            export_resume_and_cover_letter_pdf(OUTPUT_DIR)

        resume_txt = _read_resume_output(fmt)
        claim_check_raw = _read_text(CLAIM_CHECK_PATH)
        ats_llm = _read_text(ATS_REPORT_PATH)
        det_md = det_analysis["markdown"]
        ats_report = f"{det_md}\n\n---\n\n{ats_llm}" if ats_llm.strip() else det_md
        ATS_REPORT_PATH.write_text(ats_report + "\n", encoding="utf-8")

        _assert_no_placeholders("Final resume", resume_txt)
        _assert_no_placeholders("Cover letter", cover_txt)
        _assert_no_placeholders("Recruiter email", email_txt)

        parsed_claims = _load_claim_check_json()
        _validate_claim_check(parsed_claims, inputs.get("truth_strictness", "balanced"))
        ats_payload = _load_ats_keywords_json()
        rubric_payload, _ = _write_recruiter_rubric(
            job_description=inputs.get("job_description", ""),
            final_resume=resume_txt,
            cover_letter=cover_txt,
            claim_check=parsed_claims,
            ats_payload=ats_payload,
        )
        _enforce_quality_gates(ats_payload=ats_payload, rubric_payload=rubric_payload)

        _write_resume_diff(inputs.get("original_resume", ""), resume_txt)
        _write_bullet_checklist(resume_txt)
        consistency_report = _write_consistency_report(resume_txt, cover_txt, email_txt)

        docx_path: Path | None = None
        resume_docx_path: Path | None = None
        if not require_manual_approval:
            date_applied = application_date.strip() or datetime.date.today().isoformat()
            docx_path = write_application_word_doc(
                output_dir=OUTPUT_DIR,
                company_name=inputs["company_name"],
                job_title=inputs["job_title"],
                job_description=inputs["job_description"],
                candidate_name=inputs.get("candidate_name", ""),
                application_date=date_applied,
                tailored_resume=resume_txt,
                cover_letter=cover_txt,
                recruiter_email=email_txt,
                claim_check_json=claim_check_raw,
                ats_report=ats_report,
                consistency_report=consistency_report,
            )
            resume_docx_path = write_standalone_tailored_resume_docx(
                output_dir=OUTPUT_DIR,
                resume_text=resume_txt,
                candidate_name=inputs.get("candidate_name", ""),
                target_role=inputs.get("job_title", ""),
                target_company=inputs.get("company_name", ""),
            )
        raw = f"{result1.raw}\n\n--- Phase 2 (ATS align + correspondence) ---\n\n{result2.raw}"
        save_run(
            db_path=SQLITE_DB_PATH,
            run_id=run_id,
            status="pending_manual_review" if require_manual_approval else "success",
            inputs=inputs,
            resume_text=resume_txt,
            cover_letter_text=cover_txt,
            recruiter_email_text=email_txt,
            claim_check_json=claim_check_raw,
            ats_report_text=ats_report,
            application_docx_path=str(docx_path) if docx_path else "",
            resume_docx_path=str(resume_docx_path) if resume_docx_path else "",
        )
        return str(raw), docx_path, resume_docx_path
    except Exception as exc:
        save_run(
            db_path=SQLITE_DB_PATH,
            run_id=run_id,
            status="failed",
            inputs=inputs,
            error_message=str(exc),
        )
        raise
    finally:
        os.chdir(prev)


def run() -> None:
    """CLI entrypoint."""
    _load_dotenv()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    inputs = build_inputs(
        original_resume=os.getenv(
            "RESUME_BUILDER_ORIGINAL",
            _read_sample(
                "example_resume.md",
                "Paste your original resume here or set RESUME_BUILDER_ORIGINAL.",
            ),
        ),
        general_additions=os.getenv(
            "RESUME_BUILDER_GENERAL",
            _read_sample("example_general_additions.md", ""),
        ),
        job_description=os.getenv(
            "RESUME_BUILDER_JOB",
            _read_sample(
                "example_job_description.txt",
                "Paste the job description here or set RESUME_BUILDER_JOB.",
            ),
        ),
        company_name=os.getenv("RESUME_BUILDER_COMPANY", "Example Corp"),
        job_title=os.getenv("RESUME_BUILDER_JOB_TITLE", "Software Engineer"),
        candidate_name=os.getenv("RESUME_BUILDER_CANDIDATE_NAME", ""),
        resume_io_format=os.getenv("RESUME_BUILDER_IO_FORMAT", "markdown"),
        latex_notes=os.getenv("RESUME_BUILDER_LATEX_NOTES", ""),
        writing_sample=os.getenv("RESUME_BUILDER_WRITING_SAMPLE", ""),
        humanization_level=os.getenv("RESUME_BUILDER_HUMANIZATION_LEVEL", "balanced"),
        truth_strictness=os.getenv("RESUME_BUILDER_TRUTH_STRICTNESS", "strict"),
        include_skill_levels=os.getenv("RESUME_BUILDER_INCLUDE_SKILL_LEVELS", "false").lower()
        in {"1", "true", "yes"},
        latex_template=os.getenv("RESUME_BUILDER_LATEX_TEMPLATE", "ats_simple"),
    )
    application_date = os.getenv("RESUME_BUILDER_DATE_APPLIED", datetime.date.today().isoformat())
    raw, docx_path, resume_docx_path = run_crew_with_inputs(
        inputs=inputs, application_date=application_date
    )
    print(raw)
    print(f"Application package (Word): {docx_path}")
    print(f"Tailored resume only (Word, ATS-oriented): {resume_docx_path}")


def run_gradio_handler(
    original_text: str,
    original_file: str | None,
    general_text: str,
    general_file: str | None,
    job_text: str,
    job_file: str | None,
    company_name: str,
    job_title: str,
    candidate_name: str,
    application_date: str,
    resume_io_format: str,
    latex_notes: str,
    writing_sample: str,
    humanization_level: str,
    truth_strictness: str,
    include_skill_levels: bool,
    latex_template: str,
) -> tuple[str, str, str, str, str | None, str | None, str, str, str, str, str, str]:
    """Gradio callback: returns status + 11 downstream fields (two may be None on error)."""
    try:
        inputs = build_inputs(
            original_resume=resolve_text_or_file(original_text, original_file),
            general_additions=resolve_text_or_file(general_text, general_file),
            job_description=resolve_text_or_file(job_text, job_file),
            company_name=company_name,
            job_title=job_title,
            candidate_name=candidate_name,
            resume_io_format=resume_io_format,
            latex_notes=latex_notes,
            writing_sample=writing_sample,
            humanization_level=humanization_level,
            truth_strictness=truth_strictness,
            include_skill_levels=include_skill_levels,
            latex_template=latex_template,
        )
        date_applied = application_date.strip() or datetime.date.today().isoformat()
        _, docx_path, resume_docx_path = run_crew_with_inputs(
            inputs=inputs, application_date=date_applied, require_manual_approval=True
        )

        fmt = inputs["resume_io_format"]
        resume_out = _read_resume_output(fmt)
        cover_out = _read_cover_output(fmt)
        email_out = _read_text(EMAIL_PATH)
        claim_out = _read_text(CLAIM_CHECK_PATH)
        ats_out = _read_text(ATS_REPORT_PATH)
        diff_out = _read_text(DIFF_PATH)
        checklist_out = _read_text(BULLET_CHECKLIST_PATH)
        consistency_out = _read_text(CONSISTENCY_REPORT_PATH)
        recruiter_rubric_out = _read_text(RECRUITER_RUBRIC_PATH)

        mode_note = (
            "LaTeX mode (.tex + compiled PDF)"
            if fmt == "latex"
            else "Markdown mode (.md + quick PDF)"
        )
        status = (
            f"Drafts ready ({mode_note}). Phase 1: tailor → claim check → humanize. "
            f"Phase 2: ATS report + ATS-align resume → post-align claim check → cover letter → email. "
            "Gates passed: factuality + ATS minimum + recruiter rubric. "
            "Now manually review/edit outputs, check the approval box, and click Export Final Version."
        )
        return (
            status,
            resume_out,
            cover_out,
            email_out,
            str(docx_path) if docx_path else None,
            str(resume_docx_path) if resume_docx_path else None,
            claim_out,
            ats_out,
            diff_out,
            checklist_out,
            consistency_out,
            recruiter_rubric_out,
        )
    except RuntimeError as exc:
        return str(exc), "", "", "", None, None, "", "", "", "", "", ""
    except Exception:
        return (
            "Run failed:\n\n" + traceback.format_exc(),
            "",
            "",
            "",
            None,
            None,
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        )


def export_after_review_handler(
    approved: bool,
    edited_resume: str,
    edited_cover: str,
    edited_email: str,
    company_name: str,
    job_title: str,
    candidate_name: str,
    application_date: str,
    resume_io_format: str,
    job_text: str,
    job_file: str | None,
) -> tuple[str, str | None, str | None]:
    if not approved:
        return (
            "Export blocked: please manually review all outputs and check the approval box first.",
            None,
            None,
        )

    fmt = normalize_resume_io_format(resume_io_format)
    resume_txt = (edited_resume or "").strip()
    cover_txt = sanitize_correspondence_templates((edited_cover or "").strip())
    email_txt = sanitize_correspondence_templates((edited_email or "").strip())

    if not resume_txt or not cover_txt or not email_txt:
        return ("Export blocked: resume, cover letter, and email cannot be empty.", None, None)
    job_description = resolve_text_or_file(job_text, job_file)
    if not job_description:
        return ("Export blocked: job description is missing.", None, None)

    _assert_no_placeholders("Final resume", resume_txt)
    _assert_no_placeholders("Cover letter", cover_txt)
    _assert_no_placeholders("Recruiter email", email_txt)

    if fmt == "latex":
        TAILORED_FINAL_TEX_PATH.write_text(resume_txt + "\n", encoding="utf-8")
        COVER_FINAL_TEX_PATH.write_text(cover_txt + "\n", encoding="utf-8")
    else:
        TAILORED_FINAL_MD_PATH.write_text(resume_txt + "\n", encoding="utf-8")
        COVER_FINAL_MD_PATH.write_text(cover_txt + "\n", encoding="utf-8")
    EMAIL_PATH.write_text(email_txt + "\n", encoding="utf-8")

    claim_check_raw = _read_text(CLAIM_CHECK_PATH)
    parsed_claims = _load_claim_check_json()
    ats_payload = _load_ats_keywords_json()
    rubric_payload, _ = _write_recruiter_rubric(
        job_description=job_description,
        final_resume=resume_txt,
        cover_letter=cover_txt,
        claim_check=parsed_claims,
        ats_payload=ats_payload,
    )
    _enforce_quality_gates(ats_payload=ats_payload, rubric_payload=rubric_payload)
    consistency_report = _write_consistency_report(resume_txt, cover_txt, email_txt)
    ats_report = _read_text(ATS_REPORT_PATH)

    date_applied = application_date.strip() or datetime.date.today().isoformat()
    docx_path = write_application_word_doc(
        output_dir=OUTPUT_DIR,
        company_name=company_name,
        job_title=job_title,
        job_description=job_description,
        candidate_name=candidate_name,
        application_date=date_applied,
        tailored_resume=resume_txt,
        cover_letter=cover_txt,
        recruiter_email=email_txt,
        claim_check_json=claim_check_raw,
        ats_report=ats_report,
        consistency_report=consistency_report,
    )
    resume_docx_path = write_standalone_tailored_resume_docx(
        output_dir=OUTPUT_DIR,
        resume_text=resume_txt,
        candidate_name=candidate_name,
        target_role=job_title,
        target_company=company_name,
    )
    return (
        "Manual review approved. Final export completed.",
        str(docx_path),
        str(resume_docx_path),
    )


def load_example_resume() -> str:
    return _read_sample("example_resume.md", "")


def load_example_general() -> str:
    return _read_sample("example_general_additions.md", "")


def load_example_job() -> str:
    return _read_sample("example_job_description.txt", "")


def build_gradio_app() -> gr.Blocks:
    with gr.Blocks(title="Resume Builder") as app:
        gr.Markdown(
            "# Resume Builder\n"
            "Upload or paste resume inputs, choose output mode, and generate a factual, human-like package.\n\n"
            "- **markdown**: quick flow with `.md` outputs and preview PDFs.\n"
            "- **latex**: `.tex` outputs with PDF compiled by `tectonic`/`pdflatex` (installed locally).\n"
            "- **Pipeline**: tailor → claim check → humanize → deterministic keyword JSON → "
            "ATS report + ATS-align resume → post-align claim check → cover letter → email.\n"
            "- **Downloads**: full application record `.docx` plus a standalone tailored resume `.docx` "
            "for ATS uploads.\n"
            "- Also writes `ats_keywords.json`, merged ATS report, diff, bullet checklist, and consistency report."
        )
        with gr.Row():
            with gr.Column():
                original_resume = gr.Textbox(
                    label="Original resume",
                    placeholder="Paste full resume (plain/markdown/latex text)...",
                    lines=16,
                )
                original_file = gr.File(
                    label="Or upload resume (.pdf, .md, .tex, .txt)",
                    file_types=[".pdf", ".md", ".tex", ".txt"],
                    type="filepath",
                )
                btn_ex_res = gr.Button("Load example resume", size="sm")
            with gr.Column():
                general_additions = gr.Textbox(
                    label="General resume additions (optional)",
                    placeholder="Extra skills, projects, education to merge when relevant...",
                    lines=8,
                )
                general_file = gr.File(
                    label="Or upload additions (.pdf, .md, .tex, .txt)",
                    file_types=[".pdf", ".md", ".tex", ".txt"],
                    type="filepath",
                )
                btn_ex_gen = gr.Button("Load example additions", size="sm")
            with gr.Column():
                job_description = gr.Textbox(
                    label="Job description",
                    placeholder="Paste the job posting...",
                    lines=16,
                )
                job_file = gr.File(
                    label="Or upload job description (.pdf, .md, .tex, .txt)",
                    file_types=[".pdf", ".md", ".tex", ".txt"],
                    type="filepath",
                )
                btn_ex_job = gr.Button("Load example job", size="sm")

        with gr.Row():
            company_name = gr.Textbox(label="Company name", placeholder="e.g. Acme Inc.")
            job_title = gr.Textbox(label="Job title", placeholder="e.g. Senior Backend Engineer")
            candidate_name = gr.Textbox(
                label="Your name (optional, for sign-off)",
                placeholder="Jordan Lee",
            )

        with gr.Row():
            application_date = gr.Textbox(
                label="Date applied",
                value=datetime.date.today().isoformat(),
                placeholder="YYYY-MM-DD",
            )
            resume_io_format = gr.Radio(
                label="Resume & cover letter output format",
                choices=["markdown", "latex"],
                value="markdown",
            )
            latex_template = gr.Dropdown(
                label="LaTeX template style",
                choices=["ats_simple", "modern_clean", "compact_classic", "custom"],
                value="ats_simple",
            )

        with gr.Row():
            humanization_level = gr.Radio(
                label="Humanization level",
                choices=["conservative", "balanced", "conversational"],
                value="balanced",
            )
            truth_strictness = gr.Radio(
                label="Truth strictness",
                choices=["strict", "balanced"],
                value="strict",
            )
            include_skill_levels = gr.Checkbox(
                label="Include skill proficiency labels",
                value=False,
            )

        latex_notes = gr.Textbox(
            label="LaTeX notes (optional)",
            placeholder=(
                "Package/class hints, spacing, preferred style. "
                "Used when output format is latex."
            ),
            lines=3,
        )
        writing_sample = gr.Textbox(
            label="Writing sample (optional; used to mimic your voice)",
            placeholder="Paste a short email or paragraph you wrote.",
            lines=4,
        )

        run_btn = gr.Button("Generate full application package", variant="primary")
        manual_approval = gr.Checkbox(
            label="I manually reviewed and approve these outputs for export",
            value=False,
        )
        export_btn = gr.Button("Export Final Version", variant="secondary")
        status = gr.Textbox(label="Status", lines=3)
        word_file = gr.File(label="Download application package (Word)", interactive=False)
        resume_word_file = gr.File(
            label="Download tailored resume only (Word, ATS-oriented)",
            interactive=False,
        )

        with gr.Tabs():
            with gr.Tab("Final Resume"):
                out_resume = gr.Textbox(lines=22)
            with gr.Tab("Cover Letter"):
                out_cover = gr.Textbox(lines=22)
            with gr.Tab("Recruiter Email"):
                out_email = gr.Textbox(lines=12)
            with gr.Tab("Claim Check JSON"):
                out_claim = gr.Textbox(lines=18)
            with gr.Tab("ATS Report"):
                out_ats = gr.Textbox(lines=18)
            with gr.Tab("Before/After Diff"):
                out_diff = gr.Textbox(lines=18)
            with gr.Tab("Bullet Approval Checklist"):
                out_checklist = gr.Textbox(lines=18)
            with gr.Tab("Consistency Report"):
                out_consistency = gr.Textbox(lines=12)
            with gr.Tab("Recruiter Rubric"):
                out_recruiter_rubric = gr.Textbox(lines=18)

        run_btn.click(
            fn=run_gradio_handler,
            inputs=[
                original_resume,
                original_file,
                general_additions,
                general_file,
                job_description,
                job_file,
                company_name,
                job_title,
                candidate_name,
                application_date,
                resume_io_format,
                latex_notes,
                writing_sample,
                humanization_level,
                truth_strictness,
                include_skill_levels,
                latex_template,
            ],
            outputs=[
                status,
                out_resume,
                out_cover,
                out_email,
                word_file,
                resume_word_file,
                out_claim,
                out_ats,
                out_diff,
                out_checklist,
                out_consistency,
                out_recruiter_rubric,
            ],
        )

        export_btn.click(
            fn=export_after_review_handler,
            inputs=[
                manual_approval,
                out_resume,
                out_cover,
                out_email,
                company_name,
                job_title,
                candidate_name,
                application_date,
                resume_io_format,
                job_description,
                job_file,
            ],
            outputs=[status, word_file, resume_word_file],
        )

        btn_ex_res.click(fn=load_example_resume, outputs=[original_resume])
        btn_ex_gen.click(fn=load_example_general, outputs=[general_additions])
        btn_ex_job.click(fn=load_example_job, outputs=[job_description])
    return app


def launch_gradio() -> None:
    _load_dotenv()
    build_gradio_app().launch()


def train() -> None:
    raise NotImplementedError("Use the CrewAI CLI: `crewai train`.")


def replay() -> None:
    raise NotImplementedError("Use the CrewAI CLI: `crewai replay -t <task_id>`.")


def test() -> None:
    raise NotImplementedError("Use the CrewAI CLI: `crewai test`.")


if __name__ == "__main__":
    launch_gradio()
