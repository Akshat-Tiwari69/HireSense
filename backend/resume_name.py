"""Finds the candidate's name at the top of a resume without the AI provider.

A wrong name is worse than none: staff see and email a candidate under it, and
nothing marks it as a guess. So this only accepts a line that looks like a
name, and returns None when unsure, which makes staff fill it in.
"""

from __future__ import annotations

import re
import unicodedata
from itertools import groupby
from typing import Optional

# The name is at the very top; anything further down is other content.
MAX_LINES = 8
# A crafted line without spaces makes the patterns below take minutes, so only
# this much of a line is read. The longest accepted name is 80 characters.
MAX_LINE_CHARS = 300

_SEPARATORS = re.compile(r"[|•·●▪,;/]|\s[-–—]\s|\t")
_NAME_LABEL = re.compile(r"(?i)^(?:full\s+|candidate\s+)?name\s*[:\-–]\s*")
_CONTACT = re.compile(r"(?i)\S+@\S+|(?:https?://|www\.)\S+|\S+\.(?:com|in|org|net|io|dev)(?:/\S*)?|\+?\d[\d\s().-]*")
_CONTACT_LABELS = {
    "email", "e-mail", "mail", "phone", "mobile", "mob", "tel", "telephone", "cell", "contact",
    "linkedin", "github", "portfolio", "website", "web", "no", "number", "id",
}

_DOCUMENT_TITLES = {"resume", "résumé", "curriculum vitae", "cv", "biodata", "bio data", "bio-data"}

# A line made only of these words (and joiners) starts a section.
_HEADING_WORDS = {
    "about", "academic", "accomplishments", "achievements", "activities", "additional", "areas",
    "awards", "background", "biography", "career", "certificates", "certifications", "competencies",
    "contact", "core", "courses", "coursework", "declaration", "details", "education", "educational",
    "employment", "experience", "expertise", "extracurricular", "highlights", "history", "hobbies",
    "information", "interests", "internship", "internships", "key", "languages", "me", "objective",
    "overview", "personal", "professional", "profile", "projects", "publications", "qualifications",
    "references", "relevant", "skill", "skills", "strengths", "summary", "technical", "technologies",
    "tools", "training", "volunteer", "volunteering", "work",
}
_JOINERS = {"and", "&", "of", "the", "in", "for", "to"}

# Words of job titles, fields and qualifications. None is a common name.
_NOT_NAME_WORDS = _HEADING_WORDS | _JOINERS | {
    "accountant", "administrator", "administration", "ai", "analyst", "analytics", "applicant",
    "applying", "apis", "architect", "architecture", "artificial", "assistant", "associate", "aws",
    "bachelor", "backend", "back-end", "business", "candidate", "certified", "chief", "cloud",
    "coach", "college", "computer", "computing", "consultant", "consulting", "coordinator",
    "counsel", "css", "customer", "cyber", "data", "database", "deep", "degree", "design",
    "designer", "developer", "development", "devops", "digital", "director", "docker",
    "economics", "electrical", "electronics", "embedded", "engineer", "engineering", "executive",
    "expert", "finance", "financial", "fresher", "frontend", "front-end", "fullstack",
    "full-stack", "generation", "graduate", "graphic", "head", "hr", "html", "human", "india",
    "institute", "intelligence", "intern", "java", "javascript", "junior", "kubernetes",
    "language", "lead", "leader", "learning", "machine", "management", "manager", "marketing",
    "master", "mechanical", "ml", "mobile", "natural", "network", "node", "officer", "operations",
    "position", "postgresql", "president", "principal", "processing", "product", "program",
    "programmer", "programming", "project", "python", "quality", "react", "recruiter",
    "representative", "research", "researcher", "resources", "resume", "role", "sales",
    "school", "science", "scientist", "scrum", "security", "senior", "seo", "services",
    "software", "specialist", "sql", "staff", "statistics", "strategist", "student", "supervisor",
    "support", "system", "systems", "teacher", "team", "technician", "technology", "test",
    "tester", "testing", "trainee", "university", "user", "ux", "vice", "vitae", "web", "writer",
    "years",
}

# Lower-case parts of names, as in "Ludwig van der Berg".
_PARTICLES = {
    "af", "al", "ap", "av", "bin", "bint", "da", "das", "de", "del", "della", "den", "der", "di",
    "do", "dos", "du", "el", "ibn", "la", "le", "ten", "ter", "van", "von", "y", "zu",
}


def _plain(word: str) -> str:
    return word.casefold().strip(".:")


def _is_section_heading(line: str) -> bool:
    words = [_plain(word) for word in re.split(r"[\s/]+", line) if word]
    return (
        any(word in _HEADING_WORDS for word in words)
        and all(word in _HEADING_WORDS or word in _JOINERS for word in words)
    )


def _is_name_word(word: str) -> bool:
    if not any(unicodedata.category(character)[0] == "L" for character in word):
        return False
    # Letters and their marks (Devanagari vowels, accents), with . - and '
    if not all(unicodedata.category(character)[0] in "LM" or character in ".-'’" for character in word):
        return False
    return _plain(word) not in _NOT_NAME_WORDS


def _as_name(text: str) -> Optional[str]:
    text = " ".join(text.split())
    words = text.split(" ")
    if not 2 <= len(words) <= 5 or len(text) > 80:
        return None
    if not all(map(_is_name_word, words)):
        return None
    # "worked at" is prose. Scripts without capitals (Hindi, Chinese) are never islower().
    if any(word.islower() and _plain(word) not in _PARTICLES for word in words):
        return None
    if words[-1].islower() or all(len(_plain(word)) == 1 for word in words):
        return None
    return text


def find_name(resume_text: str) -> Optional[str]:
    """The name on one of the resume's first lines, or None when none looks like one."""
    lines = [line.strip()[:MAX_LINE_CHARS] for line in resume_text.splitlines() if line.strip()][:MAX_LINES]
    for line in lines:
        label = _NAME_LABEL.match(line)
        if label:
            line = line[label.end():]
        parts = [part.strip() for part in _SEPARATORS.split(line) if part.strip()]
        while parts and parts[0].casefold().rstrip(":") in _DOCUMENT_TITLES:
            parts.pop(0)
        if not parts:
            continue  # "Resume", or only separators
        if _is_section_heading(parts[0]):
            return None
        # "Jane Doe +91 98765 43210" and "Jane Doe (jane@example.com)"
        name = _as_name(_CONTACT.sub(" ", parts[0]).replace("()", " "))
        if name:
            return name
        if ":" in line and not _CONTACT.search(line):
            return None  # "Skills: React, Docker": the content has started
        leftover = [
            word for word in re.findall(r"[^\W\d_][\w'’.-]*", _CONTACT.sub(" ", line))
            if _plain(word) not in _CONTACT_LABELS
        ]
        if leftover and _CONTACT.search(line):
            # The header line with the contact details has no name we can read, so
            # a later line would be a job title or an address, not the name.
            return None
    return None


def is_common_word(word: str) -> bool:
    """Whether a word belongs to headings, job titles or skills rather than names."""
    return _plain(word) in _NOT_NAME_WORDS


def header_names(resume_text: str) -> list[str]:
    """Everything in the first lines that could be a name, for when find_name is not sure.

    Too much rather than too little: it is used to hide names, never to show one.
    """
    found = []
    lines = [line.strip()[:MAX_LINE_CHARS] for line in resume_text.splitlines() if line.strip()][:MAX_LINES]
    for line in lines:
        label = _NAME_LABEL.match(line)
        if label:
            line = line[label.end():]
        elif _is_section_heading(line):
            break
        elif ":" in line and all(map(is_common_word, line.partition(":")[0].split())):
            break  # "Skills: Flask, Redis" holds no names
        for part in _SEPARATORS.split(_CONTACT.sub(" ", line)):
            words = part.split()
            # Every run of name-like words, as in "Rahul Kumar Backend Developer".
            for name_like, run in groupby(words, key=_is_name_word):
                run = list(run)
                if not name_like or not any(len(_plain(word)) > 1 for word in run):
                    continue
                capitals = not any(word.islower() and _plain(word) not in _PARTICLES for word in run)
                # One word alone may be a name, but "B.Tech" is not.
                if (len(run) == len(words) == 1 and "." not in run[0][:-1]) or (2 <= len(run) <= 5 and capitals):
                    found.append(" ".join(run))
    return found
