"""Fills in the application form from a resume and suggests open roles for it.

Runs while the applicant waits, so it only uses the local text reader and fixed
rules: no AI provider, and nothing is stored. The applicant checks every value,
and the suggestions decide nothing: the team sees the analysis of the submitted
application instead.
"""

import logging
import re

from psycopg2.extras import RealDictCursor

from db_config import db_connection
from document_text import DocumentTextError, read_document
from job_matcher import JobMatcher
from resume_analyzer import MAX_RESUME_CHARS, local_resume_facts

logger = logging.getLogger(__name__)

MAX_SUGGESTIONS = 3
MAX_JOBS = 500
MAX_NAMED_SKILLS = 4
# Someone is waiting: with both readers busy, they type their details instead.
READER_WAIT_SECONDS = 5

EMPTY_DETAILS = {'name': '', 'email': '', 'phone': ''}


def _open_jobs():
    with db_connection() as conn:
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute(
            """
            SELECT id, title, required_skills, preferred_skills,
                   min_experience, max_experience, experience_level
            FROM job_descriptions
            WHERE status = 'active' AND (closes_at IS NULL OR closes_at > CURRENT_TIMESTAMP)
            ORDER BY id DESC
            LIMIT %s
            """,
            (MAX_JOBS,),
        )
        return cursor.fetchall()


def _skill_finder(text, listed_skills):
    """A function telling whether the resume names a skill, remembering its answers."""
    lowered = text.casefold()
    listed = {JobMatcher._normalise_skill(skill) for skill in listed_skills} - {''}
    known = {}

    def has(skill):
        folded = skill.casefold()
        if folded not in known:
            known[folded] = JobMatcher._normalise_skill(skill) in listed or (
                folded in lowered
                # "Java" is not in "JavaScript", nor "C" in "C++".
                and re.search(rf'(?<![\w+#]){re.escape(folded)}(?![\w+#])', lowered) is not None
            )
        return known[folded]

    return has


def _sentence_list(items):
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _reasons(job, matched, experience, experience_fits):
    named = matched[:MAX_NAMED_SKILLS]
    more = len(matched) - len(named)
    if more:
        named = [*named, f'{more} more']
    reasons = [f'Your resume mentions {_sentence_list(named)}.']
    minimum = job.get('min_experience') or 0
    if minimum and experience_fits:
        reasons.append(
            f"It mentions {experience:g} years of experience, and the role asks for {minimum:g} or more."
        )
    return reasons


def suggest_roles(text, facts, jobs):
    """Up to three open roles whose skills the resume names, best first, with reasons."""
    matcher = JobMatcher()
    has = _skill_finder(text, facts['skills'])
    suggestions = []
    for job in jobs:
        wanted = [
            *matcher._parse_skills(job.get('required_skills')),
            *matcher._parse_skills(job.get('preferred_skills')),
        ]
        matched = [skill for skill in dict.fromkeys(wanted) if has(skill)]
        if not matched:
            continue
        score = matcher._rule_based_score(matched, facts['experience'], job)
        fits = score['experience_match_score'] == 100
        suggestions.append((score['match_score'], {
            'job_id': job['id'],
            'title': job['title'],
            'reasons': _reasons(job, matched, facts['experience'], fits),
        }))
    suggestions.sort(key=lambda item: item[0], reverse=True)
    return [suggestion for _score, suggestion in suggestions[:MAX_SUGGESTIONS]]


def prefill_from_resume(path):
    """``{read, details, suggestions}`` for a validated resume file.

    ``read`` is False when no text could be read (a scan, or a busy server): the
    applicant can still type their details and apply.
    """
    try:
        text = '\n'.join(
            read_document(path, max_chars=MAX_RESUME_CHARS, wait_seconds=READER_WAIT_SECONDS).blocks
        )
    except DocumentTextError as error:
        logger.info('[PREFILL] Resume not read (%s)', error.reason)
        text = ''
    if not text.strip():
        return {'read': False, 'details': dict(EMPTY_DETAILS), 'suggestions': []}

    facts = local_resume_facts(text)
    try:
        suggestions = suggest_roles(text, facts, _open_jobs())
    except Exception:
        # The details are still useful, and the applicant can pick a role from the list.
        logger.exception('[PREFILL] Could not suggest roles')
        suggestions = []
    return {
        'read': True,
        'details': {field: facts[field] or '' for field in EMPTY_DETAILS},
        'suggestions': suggestions,
    }
