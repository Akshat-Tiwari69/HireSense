"""Read a resume and assess it against one job: the slow part of an application.

Runs in background tasks (task_handlers.py), never in a request: it reads the
document in a limited child process and makes up to three AI calls. Every AI
step falls back to local rules, so only reading the file can fail, with
document_text.DocumentTextError.
"""

from __future__ import annotations

import logging

from db_config import db_connection
from resume_analyzer import ResumeAnalyzer, analyze_resume
from resume_redaction import blind_screening
from resume_parser import calculate_match_score, job_skill_list, read_resume_text

logger = logging.getLogger(__name__)

# Shorter text than this is treated as a resume whose text could not be found
# (a scan, or an image-only PDF).
MIN_RESUME_TEXT_CHARS = 50

UNAVAILABLE_ANALYSIS = {
    "pros": ["Resume uploaded successfully"],
    "cons": ["AI analysis unavailable - manual review recommended"],
    "overall_assessment": "AI analysis failed. Manual review required.",
    "recommendation": "Pending Review",
    "confidence_score": 0,
}

NO_REQUIREMENTS = {
    "skills": [],
    "preferred_skills": [],
    "min_experience": 0,
    "title": "",
    "department": "",
}


def job_requirements(job_id, *, open_only=False):
    """The job's title, skills and minimum experience, or None when it is gone.

    Applications keep their job after it closes, so analysis reads closed jobs
    too unless ``open_only``.
    """
    if job_id is None:
        return None
    open_clause = (
        " AND status = 'active' AND (closes_at IS NULL OR closes_at > CURRENT_TIMESTAMP)"
        if open_only
        else ""
    )
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, title, department, required_skills, preferred_skills, min_experience "
            f"FROM job_descriptions WHERE id = %s{open_clause}",  # noqa: S608 - fixed clause
            (int(job_id),),
        )
        row = cursor.fetchone()
    if not row:
        return None
    # Preferred skills inform evidence but must not count as missing requirements.
    return {
        "id": row[0],
        "title": row[1],
        "department": row[2],
        "skills": job_skill_list(row[3]),
        "preferred_skills": job_skill_list(row[4]),
        "min_experience": row[5] or 0,
    }


def score_breakdown(parsed, requirements, rule_score, ai_reason):
    """What the match score is made of, for staff to check it (#96).

    ``rule_score`` comes from the required skills and experience alone.
    ``ai_reason`` is the AI's reason for the final score, or None when the
    rules' score stands.
    """
    held = {skill.casefold() for skill in parsed["skills"]}
    required = requirements.get("skills", [])
    experience = parsed["experience"] or 0
    minimum = requirements.get("min_experience", 0) or 0
    return {
        "rule_score": rule_score,
        "ai_reason": ai_reason,
        "matched_skills": [skill for skill in required if skill.casefold() in held],
        "missing_skills": [skill for skill in required if skill.casefold() not in held],
        "experience": experience,
        "min_experience": minimum,
        "experience_gap": max(0, round(minimum - experience, 1)),
        "blind": blind_screening(),
    }


def screen_resume(filepath, requirements, names=()):
    """Read the resume and assess it for the job.

    Returns ``{"text_found": bool, "parsed": {...}, "analysis": {...}}``. parsed
    holds name, email, phone, skills, experience, education and match_score.
    """
    return assess_resume_text(read_resume_text(filepath), requirements, names)


def assess_resume_text(resume_text, requirements, names=()):
    """screen_resume for text that has already been read. ``names`` came with the application."""
    requirements = requirements or NO_REQUIREMENTS
    parsed = {"skills": [], "experience": 0, "education": "", "name": "", "email": "", "phone": ""}
    if len(resume_text.strip()) < MIN_RESUME_TEXT_CHARS:
        parsed["match_score"] = 0
        return {"text_found": False, "parsed": parsed, "analysis": None}

    try:
        extracted = ResumeAnalyzer(names).extract_resume_data(
            resume_text,
            requirements.get("skills", []) + requirements.get("preferred_skills", []),
        )
    except Exception as error:
        logger.warning("Resume extraction failed (%s)", type(error).__name__)
        extracted = None
    if extracted:
        for field in ("skills", "education", "name", "email", "phone"):
            if extracted.get(field):
                parsed[field] = extracted[field]
        if (extracted.get("experience") or 0) > 0:
            parsed["experience"] = extracted["experience"]
    parsed["match_score"] = calculate_match_score(
        parsed.get("skills", []),
        parsed.get("experience", 0),
        requirements.get("skills", []),
        requirements.get("min_experience", 0),
    )
    rule_score = parsed["match_score"]

    try:
        analysis = analyze_resume(
            resume_text=resume_text,
            parsed_data=parsed,
            job_requirements=requirements,
            enhance_score=True,
            names=(*names, parsed.get("name")),
        )
        if "enhanced_match_score" in analysis:
            parsed["match_score"] = analysis["enhanced_match_score"]
    except Exception as error:
        logger.warning("Resume analysis failed (%s)", type(error).__name__)
        analysis = dict(UNAVAILABLE_ANALYSIS)
    parsed["screening_breakdown"] = score_breakdown(
        parsed, requirements, rule_score, analysis.get("score_reason")
    )
    return {"text_found": True, "parsed": parsed, "analysis": analysis}
