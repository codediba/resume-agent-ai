"""Convert generated Markdown outputs to PDF (resume + cover letter) using PyMuPDF."""

from __future__ import annotations

from pathlib import Path


def markdown_file_to_pdf(md_path: Path, pdf_path: Path) -> None:
    """Render a Markdown file to PDF via HTML + PyMuPDF Story (no system Cairo)."""
    import fitz  # PyMuPDF
    from markdown import markdown

    md_text = md_path.read_text(encoding="utf-8")
    body = markdown(md_text, extensions=["extra", "nl2br", "tables"])
    css = """
    body { font-family: Helvetica, Arial, sans-serif; font-size: 11pt; line-height: 1.35; color: #111; }
    h1 { font-size: 18pt; margin: 0 0 12pt 0; }
    h2 { font-size: 13pt; margin: 14pt 0 6pt 0; }
    h3 { font-size: 11pt; margin: 10pt 0 4pt 0; }
    p { margin: 6pt 0; }
    ul, ol { margin: 6pt 0; padding-left: 18pt; }
    li { margin: 2pt 0; }
    code { font-size: 10pt; font-family: Courier, monospace; }
    blockquote { margin: 8pt 0; padding-left: 10pt; border-left: 2pt solid #ccc; }
    """
    html = (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\" />"
        f"<style>{css}</style></head><body>{body}</body></html>"
    )

    mediabox = fitz.paper_rect("letter")
    where = mediabox + (36, 36, -36, -36)
    story = fitz.Story(html)

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    writer = fitz.DocumentWriter(pdf_path)
    more = True
    while more:
        device = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(device)
        writer.end_page()
    writer.close()


def export_resume_and_cover_letter_pdf(output_dir: Path) -> None:
    """
    Write `tailored_resume.pdf` and `cover_letter.pdf` from Markdown using HTML + PyMuPDF.
    Lower quality than LaTeX → PDF; use LaTeX output mode for publication-quality PDFs.
    """
    for stem in ("tailored_resume", "cover_letter"):
        md = output_dir / f"{stem}.md"
        pdf = output_dir / f"{stem}.pdf"
        if md.is_file():
            markdown_file_to_pdf(md, pdf)
