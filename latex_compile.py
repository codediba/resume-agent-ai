"""Compile .tex to PDF using tectonic (preferred), pdflatex, or xelatex."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

LATEX_LOG_PATH = "latex_compile.log"


def strip_markdown_fences(text: str) -> str:
    """Remove optional ``` / ```latex wrappers around the whole document."""
    t = text.strip()
    if not t.startswith("```"):
        return t
    lines = t.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    while lines and lines[-1].strip() == "":
        lines = lines[:-1]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def md_task_output_to_tex(md_path: Path, tex_path: Path) -> None:
    """Read Crew task file (saved as .md), strip fences, write .tex."""
    raw = md_path.read_text(encoding="utf-8")
    body = strip_markdown_fences(raw)
    out = body if body.endswith("\n") else (body + "\n" if body else "")
    tex_path.write_text(out, encoding="utf-8")


def compile_tex_to_pdf(tex_path: Path) -> Path:
    """
    Compile TeX to PDF next to the source file.
    Prefers `tectonic`, then `pdflatex`. Raises RuntimeError with install hints if missing.
    """
    tex_path = tex_path.resolve()
    out_dir = tex_path.parent
    stem = tex_path.stem
    tex_name = tex_path.name

    if shutil.which("tectonic"):
        proc = subprocess.run(
            ["tectonic", tex_name],
            cwd=str(out_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "")[-4000:]
            _append_latex_log(out_dir, tex_name, "tectonic", proc.stdout, proc.stderr)
            raise RuntimeError(
                "tectonic failed while compiling "
                f"{tex_path.name}. stderr/stdout tail:\n{err}"
            )
        _append_latex_log(out_dir, tex_name, "tectonic", proc.stdout, proc.stderr)
        pdf = out_dir / f"{stem}.pdf"
        if not pdf.is_file():
            raise RuntimeError(
                f"tectonic reported success but {pdf.name} was not created."
            )
        _cleanup_pdflatex_artifacts(out_dir, stem)
        return pdf

    if shutil.which("pdflatex"):
        for _ in range(2):
            proc = subprocess.run(
                [
                    "pdflatex",
                    "-interaction=nonstopmode",
                    f"-output-directory={out_dir}",
                    tex_name,
                ],
                cwd=str(out_dir),
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "")[-4000:]
                _append_latex_log(out_dir, tex_name, "pdflatex", proc.stdout, proc.stderr)
                raise RuntimeError(
                    "pdflatex failed while compiling "
                    f"{tex_path.name}. Log tail:\n{err}"
                )
            _append_latex_log(out_dir, tex_name, "pdflatex", proc.stdout, proc.stderr)
        pdf = out_dir / f"{stem}.pdf"
        if not pdf.is_file():
            raise RuntimeError(
                f"pdflatex finished but {pdf.name} was not created."
            )
        _cleanup_pdflatex_artifacts(out_dir, stem)
        return pdf

    if shutil.which("xelatex"):
        for _ in range(2):
            proc = subprocess.run(
                [
                    "xelatex",
                    "-interaction=nonstopmode",
                    f"-output-directory={out_dir}",
                    tex_name,
                ],
                cwd=str(out_dir),
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "")[-4000:]
                _append_latex_log(out_dir, tex_name, "xelatex", proc.stdout, proc.stderr)
                raise RuntimeError(
                    "xelatex failed while compiling "
                    f"{tex_path.name}. Log tail:\n{err}"
                )
            _append_latex_log(out_dir, tex_name, "xelatex", proc.stdout, proc.stderr)
        pdf = out_dir / f"{stem}.pdf"
        if not pdf.is_file():
            raise RuntimeError(
                f"xelatex finished but {pdf.name} was not created."
            )
        _cleanup_pdflatex_artifacts(out_dir, stem)
        return pdf

    raise RuntimeError(
        "No LaTeX compiler on PATH. Install one of:\n"
        "  • Tectonic: https://tectonic-typesetting.org (recommended; single binary)\n"
        "  • TeX Live / MacTeX (provides pdflatex/xelatex)\n"
        "Then ensure `tectonic`, `pdflatex`, or `xelatex` is available in your shell PATH."
    )


def _cleanup_pdflatex_artifacts(out_dir: Path, stem: str) -> None:
    """Remove common LaTeX helper files after pdflatex (tectonic may leave fewer)."""
    for suffix in (".aux", ".log", ".out", ".toc", ".synctex.gz"):
        p = out_dir / f"{stem}{suffix}"
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass


def _append_latex_log(out_dir: Path, tex_name: str, engine: str, stdout: str, stderr: str) -> None:
    """Append compiler output to output/latex_compile.log for debugging."""
    path = out_dir / LATEX_LOG_PATH
    body = (
        f"\n=== {engine} : {tex_name} ===\n"
        f"[stdout]\n{(stdout or '').strip()}\n\n"
        f"[stderr]\n{(stderr or '').strip()}\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(body)


def materialize_and_compile_latex_outputs(output_dir: Path) -> list[Path]:
    """
    For stems tailored_resume and cover_letter: read output/{stem}.md, write .tex, compile PDF.
    Returns list of PDF paths created.
    """
    pdfs: list[Path] = []
    for stem in ("tailored_resume", "cover_letter"):
        md = output_dir / f"{stem}.md"
        if not md.is_file():
            continue
        tex = output_dir / f"{stem}.tex"
        md_task_output_to_tex(md, tex)
        pdfs.append(compile_tex_to_pdf(tex))
    return pdfs
