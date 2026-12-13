"""Profession-agnostic, evidence-based ATS-friendly CV generation.

The generator only selects and reorders candidate-provided facts. It does not
invent qualifications, employers, dates, skills, responsibilities or results.
"""
from __future__ import annotations

import re
import html
from collections import Counter
from io import BytesIO
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "into",
    "is", "it", "of", "on", "or", "our", "the", "to", "with", "will", "you",
    "your", "we", "this", "that", "their", "they", "our", "years", "year",
    "experience", "work", "working", "role", "job", "candidate", "ability",
    "skills", "knowledge", "responsibilities", "requirements", "including",
    "preferred", "required", "must", "should", "within", "across", "using",
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return "; ".join(filter(None, (_text(v) for v in value)))
    return re.sub(r"\s+", " ", str(value)).strip()


def _tokens(value: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-zA-Z][a-zA-Z0-9+#.-]{1,}", value.lower())
        if token not in STOP_WORDS and len(token) > 2
    }


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [line.strip(" •\t-") for line in value.splitlines() if line.strip(" •\t-")]
    return []


def _job_text(job: dict) -> str:
    fields = ("title", "industry", "description", "location", "employment_type")
    raw = " ".join(_text(job.get(key)) for key in fields if job.get(key))
    raw = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", raw)


def _rank_text_items(items: list[str], job_tokens: set[str], limit: int | None = None) -> list[str]:
    cleaned = list(dict.fromkeys(_text(item) for item in items if _text(item)))
    ranked = sorted(
        enumerate(cleaned),
        key=lambda pair: (len(_tokens(pair[1]) & job_tokens), -pair[0]),
        reverse=True,
    )
    result = [item for _, item in ranked]
    return result[:limit] if limit is not None else result


def _employment_items(profile: dict) -> list[dict]:
    return [item for item in _as_list(profile.get("employment_history")) if isinstance(item, dict)]


def _qualification_items(profile: dict) -> list[dict]:
    # Older profile versions used `education`; current app stores `qualifications`.
    values = profile.get("qualifications") or profile.get("education") or []
    return [item for item in _as_list(values) if isinstance(item, dict)]


def _entry_bullets(item: dict) -> list[str]:
    responsibilities = _as_list(item.get("responsibilities"))
    achievements = _as_list(item.get("achievements"))
    # Preserve achievement wording, but do not manufacture metrics or outcomes.
    return list(dict.fromkeys([_text(x) for x in achievements + responsibilities if _text(x)]))


def _format_date(value: Any) -> str:
    value = _text(value)
    if not value:
        return ""
    if value.lower() in {"present", "current", "currently employed", "ongoing"}:
        return "Present"
    return value


def _date_range(item: dict) -> str:
    start = _format_date(item.get("start_date") or item.get("start"))
    end = _format_date(item.get("end_date") or item.get("end"))
    if item.get("currently_employed") or item.get("current"):
        end = "Present"
    if start and end:
        return f"{start} - {end}"
    return start or end


def _build_summary(profile: dict, job: dict, matched_skills: list[str]) -> str:
    existing = _text(profile.get("professional_summary"))
    headline = _text(profile.get("headline"))
    target = _text(job.get("title"))
    parts = []
    if existing:
        parts.append(existing)
    elif headline:
        parts.append(headline)
    if target:
        # This describes the application target, not a claim of experience.
        parts.append(f"Applying for the {target} position at {_text(job.get('company')) or 'the advertised organisation'}.")
    if matched_skills:
        parts.append("Relevant capabilities include " + ", ".join(matched_skills[:8]) + ".")
    return " ".join(parts)


def _set_keep_with_next(paragraph) -> None:
    ppr = paragraph._p.get_or_add_pPr()
    keep = OxmlElement("w:keepNext")
    ppr.append(keep)


def _add_section(doc: Document, title: str):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(9)
    p.paragraph_format.space_after = Pt(3)
    run = p.add_run(title.upper())
    run.bold = True
    run.font.name = "Arial"
    run.font.size = Pt(11)
    _set_keep_with_next(p)
    return p


def _add_bullet(doc: Document, text: str):
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.left_indent = Inches(0.22)
    p.paragraph_format.first_line_indent = Inches(-0.14)
    p.paragraph_format.space_after = Pt(1)
    p.add_run(text)
    return p


def generate_tailored_cv(
    profile: dict,
    job: dict,
    candidate_email: str = "",
    confirmed_skills: list[str] | None = None,
) -> tuple[BytesIO, dict]:
    """Generate a CV using profile facts plus skills explicitly confirmed by the candidate.

    Confirmed skills are added to Core Skills only. They do not create experience,
    qualifications, certifications, achievements, or employment claims.
    """
    job_text = _job_text(job)
    job_tokens = _tokens(job_text)
    skills = [_text(s) for s in _as_list(profile.get("skills")) if _text(s)]
    # These additions are assertions made by the candidate in the review step.
    # The API separately validates them against this job's stored missing-skills list.
    existing_norm = {re.sub(r"\s+", " ", item).casefold() for item in skills}
    for item in (confirmed_skills or []):
        cleaned = _text(item)
        key = re.sub(r"\s+", " ", cleaned).casefold()
        if cleaned and key not in existing_norm:
            skills.append(cleaned)
            existing_norm.add(key)
    ranked_skills = _rank_text_items(skills, job_tokens)
    matched_skills = [s for s in ranked_skills if _tokens(s) & job_tokens]
    unmatched_skills = [s for s in ranked_skills if s not in matched_skills]
    ordered_skills = matched_skills + unmatched_skills

    employment = _employment_items(profile)
    ranked_employment = []
    all_candidate_evidence = []
    for original_index, item in enumerate(employment):
        bullets = _entry_bullets(item)
        relevance = len(_tokens(" ".join([
            _text(item.get("job_title")), _text(item.get("company")), *bullets
        ])) & job_tokens)
        ranked_employment.append((relevance, original_index, item, _rank_text_items(bullets, job_tokens)))
        all_candidate_evidence.extend(bullets)
    # Keep chronological order in the final document. Within each role, put most relevant bullets first.
    ranked_employment.sort(key=lambda row: row[1])

    qualifications = _qualification_items(profile)
    certifications = [_text(x) for x in _as_list(profile.get("certifications")) if _text(x)]
    memberships = [_text(x) for x in _as_list(profile.get("professional_memberships")) if _text(x)]
    languages = [_text(x) for x in _as_list(profile.get("languages")) if _text(x)]

    doc = Document()
    section = doc.sections[0]
    section.top_margin = Inches(0.62)
    section.bottom_margin = Inches(0.62)
    section.left_margin = Inches(0.72)
    section.right_margin = Inches(0.72)

    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(2)
    normal.paragraph_format.line_spacing = 1.0
    for style_name in ("List Bullet",):
        style = doc.styles[style_name]
        style.font.name = "Arial"
        style.font.size = Pt(10.5)

    name = _text(profile.get("full_name")) or "Candidate"
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(2)
    run = p.add_run(name)
    run.bold = True
    run.font.name = "Arial"
    run.font.size = Pt(17)

    contact = [candidate_email, _text(profile.get("phone")), _text(profile.get("location"))]
    contact += [_text(profile.get("linkedin_url")), _text(profile.get("portfolio_url"))]
    contact = [x for x in contact if x]
    if contact:
        p = doc.add_paragraph(" | ".join(contact))
        p.paragraph_format.space_after = Pt(4)

    summary = _build_summary(profile, job, matched_skills)
    if summary:
        _add_section(doc, "Professional Summary")
        doc.add_paragraph(summary)

    if ordered_skills:
        _add_section(doc, "Core Skills")
        doc.add_paragraph(", ".join(ordered_skills))

    if employment:
        _add_section(doc, "Professional Experience")
        for _, _, item, bullets in ranked_employment:
            title = _text(item.get("job_title") or item.get("title"))
            company = _text(item.get("company"))
            location = _text(item.get("location"))
            date_range = _date_range(item)
            heading = " | ".join(x for x in [title, company] if x)
            if heading:
                p = doc.add_paragraph()
                p.paragraph_format.space_before = Pt(4)
                p.paragraph_format.space_after = Pt(1)
                r = p.add_run(heading)
                r.bold = True
                _set_keep_with_next(p)
            meta = " | ".join(x for x in [location, date_range] if x)
            if meta:
                p = doc.add_paragraph(meta)
                p.paragraph_format.space_after = Pt(1)
                _set_keep_with_next(p)
            # Include all verified content, prioritised by relevance, avoiding silent omission.
            for bullet in bullets:
                _add_bullet(doc, bullet)

    if qualifications:
        _add_section(doc, "Education and Qualifications")
        for item in qualifications:
            qualification = _text(item.get("qualification") or item.get("degree") or item.get("title"))
            institution = _text(item.get("institution") or item.get("school"))
            field = _text(item.get("field_of_study") or item.get("field"))
            year = _text(item.get("year") or item.get("completion_year") or item.get("end_date"))
            line = " | ".join(x for x in [qualification, field, institution, year] if x)
            if line:
                _add_bullet(doc, line)
            description = _text(item.get("description"))
            if description:
                doc.add_paragraph(description)

    if certifications:
        _add_section(doc, "Certifications")
        for item in certifications:
            _add_bullet(doc, item)
    if memberships:
        _add_section(doc, "Professional Memberships")
        for item in memberships:
            _add_bullet(doc, item)
    if languages:
        _add_section(doc, "Languages")
        doc.add_paragraph(", ".join(languages))

    # Save and re-open the DOCX to verify its text is extractable in reading order.
    stream = BytesIO()
    doc.save(stream)
    stream.seek(0)
    check = Document(stream)
    extracted = "\n".join(p.text for p in check.paragraphs)
    expected_headings = []
    if employment:
        expected_headings.append("PROFESSIONAL EXPERIENCE")
    if qualifications:
        expected_headings.append("EDUCATION AND QUALIFICATIONS")
    if skills:
        expected_headings.append("CORE SKILLS")
    required_checks = {
        "candidate_name": bool(_text(profile.get("full_name")) and _text(profile.get("full_name")) in extracted),
        "contact_details": bool(contact and any(value in extracted for value in contact)),
        "standard_headings": bool(expected_headings) and all(h in extracted for h in expected_headings),
        "single_column_no_tables": len(check.tables) == 0,
        "readable_text": len(extracted.strip()) >= 80,
        "job_title_in_document": bool(_text(job.get("title")) and _text(job.get("title")).lower() in extracted.lower()),
    }
    # This is a deterministic formatting/parseability checklist, not a vendor ATS score.
    compatibility_score = round(100 * sum(required_checks.values()) / max(len(required_checks), 1))

    candidate_text = " ".join([
        _text(profile.get("professional_summary")), _text(profile.get("headline")),
        " ".join(skills), " ".join(all_candidate_evidence),
        " ".join(_text(v) for q in qualifications for v in q.values()),
        " ".join(certifications),
    ])
    candidate_tokens = _tokens(candidate_text)
    # Alignment score is based on overlap of advert terms and user-supplied evidence.
    # It is not a probability of passing an employer's screening.
    alignment_score = round(100 * len(job_tokens & candidate_tokens) / max(len(job_tokens), 1))
    alignment_score = min(alignment_score, 100)

    qa = {
        "ats_compatibility_score": compatibility_score,
        "job_alignment_score": alignment_score,
        "scores_are_vendor_ats_guarantees": False,
        "checks": required_checks,
        "matched_profile_skills": matched_skills,
        "candidate_confirmed_skills": [_text(s) for s in (confirmed_skills or [])],
        "job_terms_found_in_profile": sorted(job_tokens & candidate_tokens),
        "job_terms_not_found_in_profile": sorted(job_tokens - candidate_tokens),
        "warnings": [],
    }
    if compatibility_score < 80:
        qa["warnings"].append("Document did not meet the internal ATS-formatting target of 80%.")
    if alignment_score < 80:
        qa["warnings"].append("Job alignment is below 80%; do not add unsupported keywords to inflate the score.")
    stream.seek(0)
    return stream, qa
