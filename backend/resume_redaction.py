"""Remove what identifies a person from resume text before an AI model reads it (#96).

A model that scores resumes should not see who the person is. ``redact`` takes
out the name, email addresses, phone numbers, links, addresses, dates of birth,
ages, identity numbers, honorifics, gendered words and pronouns, and lines about
gender, marital status, family, religion, caste, nationality or a photo. Photos
themselves are never sent: only text is read from a resume.

It works line by line with bounded patterns, because anyone can upload a file
that is one endless line. It finds direct identifiers, not every hint: a college
or a hobby can still suggest something about a person.

On unless AI_BLIND_SCREENING is false. Turned on, the name, email and phone of an
application come from the form or the local rules, never from the AI.
"""

from __future__ import annotations

import os
import re

from resume_name import find_name, header_names, is_common_word

MAX_LINE_CHARS = 2_000
NAME_MARK = "[name]"
MARK = "[removed]"

_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w.-]{1,190}")
_LINK = re.compile(
    r"(?i)(?:https?://|www\.)\S{1,500}"
    r"|(?<![\w.])(?:[a-z]{2,3}\.)?(?:linkedin|github|gitlab|facebook|instagram|twitter|x|medium|behance)"
    r"\.com/\S{1,200}"
)
# Digits with separators: 8 or more digits, checked below.
_PHONE = re.compile(r"(?<![\w.])\+?\(?\d[\d\s().-]{6,24}\d(?!\w)")
_YEARS_ONLY = re.compile(r"\(?(?:19|20)\d\d\)?(?:[\s().-]+(?:19|20)\d\d)*\)?")
_AGE = re.compile(r"(?i)\b(?:\d{2}[\s-]*(?:years?|yrs?)[\s-]*old|aged?\s*[:\-]?\s*\d{2}\b)")
_BORN = re.compile(r"(?i)\bborn\s+(?:on|in)\s+[\w ,./-]{1,30}")
_HONORIFIC = re.compile(r"(?<!\w)(?:Mr|Mrs|Ms|Miss|Mx|Shri|Smt|Kumari|MR|MRS|MS|SHRI|SMT)\.?\s+(?=[A-Z\[])")
# Lines that only say who the person is, when they start with one of these.
_PERSONAL_LINE = re.compile(
    r"(?i)^[\W_]{0,5}(?:(?:date|place|year)\s+of\s+birth|d\.?\s?o\.?\s?b\b|birth\s*(?:date|place|day)|age"
    r"|gender|sex|pronouns?|marital\s+status|married|unmarried|single$|nationality|citizenship|religion"
    r"|caste|category\s*:|(?:father|mother|husband|wife|spouse|guardian|parent)(?:['’]?s)?(?:\s+name|\s*:)"
    r"|[swd]/o\b|blood\s+group|photo(?:graph)?\b|passport|aadhaa?r|pan\s*(?:no|number|card|:)"
    r"|(?:current|permanent|present|residential|home|postal|correspondence)?\s*address\b)"
)
_ADDRESS_WORDS = re.compile(
    r"(?i)\b(?:flat|floor|street|road|lane|nagar|colony|apartments?|apt|society|marg|sector|block"
    r"|house\s+no|h\.?\s?no|plot|near|opp|dist(?:rict)?|taluka?|village|pin(?:code)?|avenue|p\.?o)\b"
)
# An address line ends with its postcode, give or take a country.
_POSTCODE = re.compile(r"(?<!\d)[1-9]\d{2}\s?\d{3}(?!\d)[^\d]{0,12}$")
_COLLEGE = re.compile(r"(?i)\b(?:wom[ea]n|girl|lad(?:y|ie)|boy|m[ea]n)['’]?s?['’]?(?=\s+(?:college|school|university|hostel|institute))")
_PRONOUNS = {
    "he": "they", "she": "they", "him": "them", "her": "their", "his": "their", "hers": "theirs",
    "himself": "themself", "herself": "themself",
    "male": MARK, "female": MARK, "woman": "person", "lady": "person", "gentleman": "person",
    "businesswoman": "businessperson", "businessman": "businessperson",
    "chairwoman": "chairperson", "chairman": "chairperson",
    "salesman": "salesperson", "saleswoman": "salesperson",
}
_PRONOUN = re.compile(r"(?i)\b(?:" + "|".join(_PRONOUNS) + r")\b")


def blind_screening() -> bool:
    return (os.environ.get("AI_BLIND_SCREENING") or "").strip().lower() not in {"0", "false", "no", "off"}


def _neutral(match) -> str:
    word = match.group(0)
    if len(word) > 1 and word.isupper():
        return word  # HIS is a hospital information system
    neutral = _PRONOUNS[word.casefold()]
    return neutral.capitalize() if word[0].isupper() else neutral


def _without_phone(match) -> str:
    text = match.group(0)
    if sum(character.isdigit() for character in text) < 8 or _YEARS_ONLY.fullmatch(text.strip()):
        return text  # "2018 - 2022" and other short numbers
    return MARK


def _name_pattern(names):
    """Matches each full name, and its parts where they are written like names."""
    whole, parts = set(), set()
    for name in names:
        words = [word.strip(".,'’") for word in str(name or "").split()]
        words = [word for word in words if word]
        if not words or len(words) > 8:
            continue
        whole.add(r"[\s.,]{1,3}".join(re.escape(word) for word in words))
        if len(words) > 1:
            whole.add(r"[\s.,]{1,3}".join(re.escape(word) for word in reversed(words)))
        for word in words:
            if len(word) >= 3 and not is_common_word(word):
                parts.update({re.escape(word.capitalize()), re.escape(word.upper()), re.escape(word)})
    longest_first = [sorted(group, key=len, reverse=True) for group in (whole, parts)]
    options = [f"(?i:{'|'.join(longest_first[0])})"] if whole else []
    options += ["|".join(longest_first[1])] if parts else []
    return re.compile(rf"(?<!\w)(?:{'|'.join(options)})(?:['’]s)?(?!\w)") if options else None


def redact(text: str, names=()) -> str:
    """``text`` without direct identifiers. ``names`` are names already known, as from the form."""
    text = str(text or "")
    known = [name for name in (*names, find_name(text)) if name]
    pattern = _name_pattern(known or header_names(text))
    result = []
    for line in text.splitlines():
        line = line[:MAX_LINE_CHARS]
        if _PERSONAL_LINE.match(line) or (
            _ADDRESS_WORDS.search(line) and ("," in line or ":" in line) and _POSTCODE.search(line)
        ):
            if not result or result[-1] != MARK:
                result.append(MARK)
            continue
        line = _EMAIL.sub(MARK, line)
        line = _LINK.sub(MARK, line)
        line = _PHONE.sub(_without_phone, line)
        line = _AGE.sub(MARK, _BORN.sub(MARK, line))
        if pattern:
            line = pattern.sub(NAME_MARK, line)
        line = _HONORIFIC.sub("", line)
        line = re.sub(r"\[name\](?:\s{1,3}\[name\]){1,8}", NAME_MARK, line)
        line = _PRONOUN.sub(_neutral, _COLLEGE.sub("", line))
        result.append(line)
    return "\n".join(result)
