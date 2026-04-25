"""Deterministic job-description vs resume keyword coverage (complement to LLM ATS reports)."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

# Compact English stopword list; JD-specific noise trimmed.
_STOPWORDS = frozenset(
    """
    a an the and or but if then else for while with without from to of in on at by as is are was
    were been be being have has had do does did will would could should may might must can
    this that these those we you our your they their them it its i my me us about into over
    out up down all any some more most other not no yes so than too very just also only both
    each few such same own between through during before after above below under again further
    once here there when where why how what which who whom whose work working opportunity
    looking seeking candidate applicants application apply applications role position company
    team environment including include includes preferred plus etc e g i e well strong
    excellent great good new senior junior level years year experience required requirement
    responsibilities responsibility qualifications skills ability able ideally plus bonus
    """.split()
)


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def _resume_blob(resume: str) -> str:
    """Lowercase haystack for substring checks; collapse whitespace."""
    return _norm_ws(resume).lower()


def _jd_tokens(jd: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9+#.\-]*", jd or "")


def _extract_title_case_phrases(jd: str, max_phrases: int = 40) -> list[str]:
    """Multi-word Title Case spans (common for product names / frameworks in postings)."""
    text = jd or ""
    found: list[str] = []
    for m in re.finditer(
        r"\b(?:[A-Z][a-z0-9]+(?:['-][A-Za-z]+)?)(?:\s+(?:[A-Z][a-z0-9]+(?:['-][A-Za-z]+)?)){1,4}\b",
        text,
    ):
        phrase = m.group(0).strip()
        if len(phrase) < 4:
            continue
        lw = phrase.lower()
        if lw in _STOPWORDS or all(w.lower() in _STOPWORDS for w in phrase.split()):
            continue
        found.append(lw)
    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for p in found:
        if p not in seen:
            seen.add(p)
            out.append(p)
        if len(out) >= max_phrases:
            break
    return out


def _extract_acronyms(jd: str) -> list[str]:
    out: list[str] = []
    for m in re.finditer(r"\b[A-Z]{2,}\b", jd or ""):
        t = m.group(0)
        if t in {"US", "UK", "EU", "NY", "CA", "TX", "IT", "HR", "PR"}:  # keep tech-relevant only loosely
            pass
        out.append(t.lower())
    seen: set[str] = set()
    deduped: list[str] = []
    for a in out:
        if a not in seen:
            seen.add(a)
            deduped.append(a)
    return deduped[:30]


def _bigrams_from_jd(jd: str, max_bg: int = 50) -> list[str]:
    tokens = [t.lower() for t in _jd_tokens(jd) if len(t) >= 3 and t.lower() not in _STOPWORDS]
    pairs: Counter[str] = Counter()
    for a, b in zip(tokens, tokens[1:]):
        pairs[f"{a} {b}"] += 1
    return [p for p, _ in pairs.most_common(max_bg)]


def _important_unigrams(jd: str, max_terms: int = 80) -> list[str]:
    c: Counter[str] = Counter()
    for t in _jd_tokens(jd):
        w = t.lower()
        if len(w) < 3 or w in _STOPWORDS:
            continue
        if w.isdigit():
            continue
        c[w] += 1
    return [w for w, _ in c.most_common(max_terms)]


def _present_in_resume(needle: str, hay: str) -> bool:
    n = needle.strip().lower()
    if not n:
        return False
    if re.search(r"\W", n):
        return n in hay
    boundary = re.compile(rf"(?<!\w){re.escape(n)}(?!\w)", re.IGNORECASE)
    return boundary.search(hay) is not None


def build_deterministic_ats_analysis(job_description: str, resume_text: str) -> dict[str, Any]:
    """
    Build structured coverage stats and markdown suitable for LLM task prompts.

    Returns dict with keys: json (serializable object), markdown (str).
    """
    jd = job_description or ""
    resume = resume_text or ""
    hay = _resume_blob(resume)

    unigrams = _important_unigrams(jd)
    phrases_tc = _extract_title_case_phrases(jd)
    acronyms = _extract_acronyms(jd)
    bigrams = _bigrams_from_jd(jd)

    # Ordered keyword list: phrases and bigrams first (higher signal), then unigrams, acronyms.
    ordered_keywords: list[str] = []
    seen: set[str] = set()

    def add_many(items: list[str]) -> None:
        for x in items:
            k = x.strip().lower()
            if not k or k in seen:
                continue
            seen.add(k)
            ordered_keywords.append(k)

    add_many(phrases_tc)
    add_many(bigrams)
    add_many(unigrams)
    add_many(acronyms)

    matched: list[str] = []
    missing: list[str] = []
    for kw in ordered_keywords:
        if _present_in_resume(kw, hay):
            matched.append(kw)
        else:
            missing.append(kw)

    total = len(ordered_keywords)
    ratio = (len(matched) / total) if total else 1.0

    payload: dict[str, Any] = {
        "coverage_ratio": round(ratio, 4),
        "keyword_count": total,
        "matched_count": len(matched),
        "missing_count": len(missing),
        "matched_keywords": matched[:120],
        "missing_keywords": missing[:120],
        "method": "deterministic_token_and_phrase_match",
    }

    md_lines = [
        "## Deterministic keyword coverage",
        "",
        f"- **Coverage ratio**: {payload['coverage_ratio']:.0%} ({len(matched)}/{total} tracked terms)",
        f"- **Method**: token / phrase boundary match against resume (case-insensitive).",
        "",
        "### Missing (highest priority to address with honest rephrasing)",
        "",
    ]
    if missing:
        for m in missing[:40]:
            md_lines.append(f"- `{m}`")
    else:
        md_lines.append("- *(none in tracked set)*")
    md_lines.extend(["", "### Matched (sample)", ""])
    if matched:
        for m in matched[:25]:
            md_lines.append(f"- `{m}`")
    else:
        md_lines.append("- *(none)*")

    return {"json": payload, "markdown": "\n".join(md_lines)}


def write_deterministic_artifacts(
    output_dir: Path,
    job_description: str,
    resume_text: str,
) -> tuple[Path, dict[str, Any]]:
    """Write `ats_keywords.json`; return path and full analysis dict (includes markdown)."""
    analysis = build_deterministic_ats_analysis(job_description, resume_text)
    path = output_dir / "ats_keywords.json"
    output_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(analysis["json"], indent=2) + "\n", encoding="utf-8")
    return path, analysis
