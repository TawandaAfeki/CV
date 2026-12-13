"""Generate profession-agnostic tailored CVs using the Tawanda Afeki Resume layout.

Only candidate-provided information and skills explicitly confirmed by the
candidate are included. The generator does not invent experience or credentials.
"""
from __future__ import annotations

import html
import re
from io import BytesIO
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return "; ".join(filter(None, (_text(v) for v in value)))
    return re.sub(r"\s+", " ", str(value)).strip()


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [line.strip(" •\t-") for line in value.splitlines() if line.strip(" •\t-")]
    return []


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[a-zA-Z][a-zA-Z0-9+#.-]{1,}", value.lower()))


def _job_text(job: dict) -> str:
    raw = " ".join(_text(job.get(k)) for k in ("title", "industry", "description", "location"))
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw)))


def _employment_items(profile: dict) -> list[dict]:
    return [x for x in _as_list(profile.get("employment_history")) if isinstance(x, dict)]


def _qualification_items(profile: dict) -> list[dict]:
    values = profile.get("qualifications") or profile.get("education") or []
    return [x for x in _as_list(values) if isinstance(x, dict)]


def _entry_bullets(item: dict) -> list[str]:
    values = _as_list(item.get("responsibilities")) + _as_list(item.get("achievements"))
    return list(dict.fromkeys(_text(x) for x in values if _text(x)))


def _date_range(item: dict) -> str:
    # Support both the current form's free-text dates and older structured dates.
    dates = _text(item.get("dates"))
    if dates:
        return dates
    start = _text(item.get("start_date") or item.get("start"))
    end = _text(item.get("end_date") or item.get("end"))
    if item.get("currently_employed") or item.get("current"):
        end = "Present"
    if end.lower() in {"present", "current", "ongoing"}:
        end = "Present"
    return f"{start} – {end}" if start and end else start or end


def _set_cell_shading(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def _set_cell_margins(cell, top=35, start=45, bottom=35, end=45) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for m, v in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{m}"))
        if node is None:
            node = OxmlElement(f"w:{m}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(v))
        node.set(qn("w:type"), "dxa")


def _remove_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.first_child_found_in("w:tblBorders")
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        tag = f"w:{edge}"
        element = borders.find(qn(tag))
        if element is None:
            element = OxmlElement(tag)
            borders.append(element)
        element.set(qn("w:val"), "nil")


def _add_section_heading(doc: Document, title: str):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(9)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(_text(title).upper())
    r.bold = True
    r.font.name = "Arial"
    r.font.size = Pt(10.5)
    r.font.color.rgb = RGBColor(31, 48, 73)
    return p


def _add_competency_grid(doc: Document, values: list[str]) -> None:
    values = list(dict.fromkeys(_text(v) for v in values if _text(v)))
    if not values:
        return
    columns = 4
    rows = (len(values) + columns - 1) // columns
    table = doc.add_table(rows=rows, cols=columns)
    table.autofit = False
    _remove_table_borders(table)
    usable_width = 7.2
    for col in table.columns:
        col.width = Inches(usable_width / columns)
    for index, value in enumerate(values):
        row_index, col_index = divmod(index, columns)
        cell = table.cell(row_index, col_index)
        _set_cell_margins(cell)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(1)
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.keep_together = True
        run = p.add_run(value)
        run.font.name = "Arial"
        run.font.size = Pt(9)
    # Ensure the table is followed by a normal paragraph for Word layout stability.
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def _add_bullet(doc: Document, text: str) -> None:
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.left_indent = Inches(0.22)
    p.paragraph_format.first_line_indent = Inches(-0.14)
    p.paragraph_format.space_after = Pt(1)
    p.add_run(text)


def _add_experience_header(doc: Document, item: dict) -> None:
    title = _text(item.get("job_title") or item.get("title"))
    company = _text(item.get("company"))
    location = _text(item.get("location"))
    dates = _date_range(item)
    left = " | ".join(x for x in (title, company) if x)
    right = dates
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(5)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.keep_with_next = True
    if left:
        r = p.add_run(left.upper())
        r.bold = True
        r.font.name = "Arial"
        r.font.size = Pt(9.5)
    if right:
        # Right-aligned tab stop keeps dates visually separate without a layout table.
        p.paragraph_format.tab_stops.add_tab_stop(Inches(6.8), 2)
        r = p.add_run("\t" + right)
        r.bold = True
        r.font.name = "Arial"
        r.font.size = Pt(9)
    if location:
        meta = doc.add_paragraph(location)
        meta.paragraph_format.space_after = Pt(1)
        meta.paragraph_format.keep_with_next = True


def _add_custom_sections(doc: Document, sections: list) -> None:
    for section in sections:
        if not isinstance(section, dict):
            continue
        heading = _text(section.get("heading"))
        if not heading:
            continue
        _add_section_heading(doc, heading)
        subheadings = section.get("subheadings") or []
        for sub in subheadings:
            if not isinstance(sub, dict):
                continue
            sub_title = _text(sub.get("title") or sub.get("subheading"))
            content = sub.get("content", "")
            if sub_title:
                p = doc.add_paragraph()
                p.paragraph_format.space_before = Pt(3)
                p.paragraph_format.space_after = Pt(1)
                p.paragraph_format.keep_with_next = True
                r = p.add_run(sub_title)
                r.bold = True
                r.font.name = "Arial"
                r.font.size = Pt(9.5)
            if isinstance(content, str):
                content_lines = [line.strip() for line in content.splitlines() if line.strip()]
            else:
                content_lines = [_text(line) for line in _as_list(content) if _text(line)]
            if len(content_lines) == 1 and not content_lines[0].startswith(("•", "-")):
                p = doc.add_paragraph(content_lines[0])
                p.paragraph_format.space_after = Pt(2)
            else:
                for line in content_lines:
                    _add_bullet(doc, line.lstrip("•- ").strip())


def generate_tailored_cv(
    profile: dict,
    job: dict,
    candidate_email: str = "",
    confirmed_skills: list[str] | None = None,
) -> tuple[BytesIO, dict]:
    """Generate a tailored CV in the supplied reference resume's visual structure."""
    confirmed = [_text(s) for s in (confirmed_skills or []) if _text(s)]
    core = [_text(s) for s in _as_list(profile.get("core_competencies")) if _text(s)]
    if not core:
        core = [_text(s) for s in _as_list(profile.get("skills")) if _text(s)]
    existing = {s.casefold() for s in core}
    for skill in confirmed:
        if skill.casefold() not in existing:
            core.append(skill)
            existing.add(skill.casefold())

    technical = [_text(s) for s in _as_list(profile.get("technical_proficiency")) if _text(s)]
    if not technical:
        # Backwards-compatible fallback for profiles created before this field existed.
        technical = [_text(s) for s in _as_list(profile.get("skills")) if _text(s)]

    employment = _employment_items(profile)
    qualifications = _qualification_items(profile)
    certifications = [_text(x) for x in _as_list(profile.get("certifications")) if _text(x)]
    memberships = [_text(x) for x in _as_list(profile.get("professional_memberships")) if _text(x)]
    custom_sections = _as_list(profile.get("custom_sections"))

    doc = Document()
    sec = doc.sections[0]
    sec.top_margin = Inches(0.55)
    sec.bottom_margin = Inches(0.55)
    sec.left_margin = Inches(0.65)
    sec.right_margin = Inches(0.65)

    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(9.5)
    normal.paragraph_format.space_after = Pt(2)
    normal.paragraph_format.line_spacing = 1.0
    doc.styles["List Bullet"].font.name = "Arial"
    doc.styles["List Bullet"].font.size = Pt(9.5)

    name_p = doc.add_paragraph()
    name_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    name_p.paragraph_format.space_after = Pt(0)
    name_run = name_p.add_run(_text(profile.get("full_name")) or "Candidate")
    name_run.bold = True
    name_run.font.name = "Arial"
    name_run.font.size = Pt(16)

    headline = _text(profile.get("headline"))
    if headline:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(1)
        r = p.add_run(headline.upper())
        r.bold = True
        r.font.name = "Arial"
        r.font.size = Pt(10)

    contact = [candidate_email, _text(profile.get("phone")), _text(profile.get("location")),
               _text(profile.get("portfolio_url")), _text(profile.get("linkedin_url"))]
    contact = [x for x in contact if x]
    if contact:
        p = doc.add_paragraph(" | ".join(contact))
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(5)

    # Professional profile is strictly the candidate's own summary. No job-target
    # sentence or automatically appended "relevant capabilities" is added.
    summary = _text(profile.get("professional_summary"))
    if summary:
        _add_section_heading(doc, "Professional Profile")
        doc.add_paragraph(summary)

    if core:
        _add_section_heading(doc, "Core Competencies")
        _add_competency_grid(doc, core)

    if technical:
        _add_section_heading(doc, "Technical Proficiency")
        # Intentionally identical four-column grid styling to Core Competencies.
        _add_competency_grid(doc, technical)

    if employment:
        _add_section_heading(doc, "Professional Experience")
        for item in employment:
            _add_experience_header(doc, item)
            for bullet in _entry_bullets(item):
                _add_bullet(doc, bullet)

    if qualifications:
        _add_section_heading(doc, "Education")
        for item in qualifications:
            qualification = _text(item.get("qualification") or item.get("degree") or item.get("title"))
            institution = _text(item.get("institution") or item.get("school"))
            field = _text(item.get("field_of_study") or item.get("field"))
            year = _text(item.get("year") or item.get("completion_year") or item.get("end_date"))
            line = " | ".join(x for x in (qualification, field, institution, year) if x)
            if line:
                p = doc.add_paragraph(line)
                p.paragraph_format.space_after = Pt(2)
            description = _text(item.get("description"))
            if description:
                doc.add_paragraph(description)

    if memberships or certifications:
        _add_section_heading(doc, "Professional Registration & Certifications")
        for item in memberships + certifications:
            _add_bullet(doc, item)

    _add_custom_sections(doc, custom_sections)

    stream = BytesIO()
    doc.save(stream)
    stream.seek(0)
    check = Document(stream)
    extracted_parts = [p.text for p in check.paragraphs]
    for table in check.tables:
        for row in table.rows:
            extracted_parts.extend(cell.text for cell in row.cells)
    extracted = "\n".join(extracted_parts)
    expected = [_text(profile.get("full_name")) or "Candidate"]
    required_checks = {
        "candidate_name": expected[0] in extracted,
        "contact_details": not contact or any(value in extracted for value in contact),
        "profile_summary_not_augmented": not summary or summary in extracted,
        "competencies_present": not core or all(x in extracted for x in core),
        "technical_proficiency_present": not technical or all(x in extracted for x in technical),
        "experience_present": not employment or any(_text(x.get("company")).casefold() in extracted.casefold() for x in employment if _text(x.get("company"))),
        "education_present": not qualifications or "EDUCATION" in extracted.upper(),
        "custom_sections_present": all(_text(s.get("heading")) in extracted for s in custom_sections if isinstance(s, dict) and _text(s.get("heading"))),
    }
    compatibility_score = round(100 * sum(required_checks.values()) / max(1, len(required_checks)))

    job_tokens = _tokens(_job_text(job))
    candidate_text = " ".join([
        summary, headline, " ".join(core), " ".join(technical),
        " ".join(_text(v) for item in employment for v in item.values()),
        " ".join(_text(v) for item in qualifications for v in item.values()),
        " ".join(certifications), " ".join(memberships),
    ])
    candidate_tokens = _tokens(candidate_text)
    alignment_score = round(100 * len(job_tokens & candidate_tokens) / max(1, len(job_tokens)))
    qa = {
        "ats_compatibility_score": compatibility_score,
        "job_alignment_score": min(alignment_score, 100),
        "scores_are_vendor_ats_guarantees": False,
        "checks": required_checks,
        "candidate_confirmed_skills": confirmed,
        "warnings": [],
    }
    if compatibility_score < 80:
        qa["warnings"].append("The document did not meet the internal formatting checklist target of 80%.")
    if alignment_score < 80:
        qa["warnings"].append("Job alignment is below 80%; do not add unsupported claims to inflate it.")
    stream.seek(0)
    return stream, qa
