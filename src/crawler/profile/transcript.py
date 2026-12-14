"""Local extraction and conservative comparison of text-based transcripts."""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pypdf.errors import PyPdfError

from crawler.models.extraction import FactModel
from crawler.profile.parser import read_resume


GradeScale = Literal["de", "gpa4", "out_of_20", "percent"]


class Requirement(FactModel):
    name: str = Field(min_length=2, max_length=140)
    quote: str = Field(min_length=8, max_length=400)
    minimum_grade: float | None = Field(default=None, ge=0, le=100)
    grade_scale: GradeScale | None = None


class AcademicRequirements(FactModel):
    subjects: list[Requirement] = Field(default_factory=list, max_length=25)
    prior_fields: list[Requirement] = Field(default_factory=list, max_length=15)
    grade_threshold: float | None = Field(default=None, ge=0, le=100)
    grade_scale: GradeScale | None = None
    grade_quote: str | None = Field(default=None, max_length=400)


class TranscriptMetadata(FactModel):
    degree_field: str | None = Field(default=None, min_length=2, max_length=150)
    overall_grade: float | None = Field(default=None, ge=0, le=100)
    grade_scale: GradeScale | None = None


@dataclass(frozen=True)
class Transcript:
    courses: tuple[str, ...]
    degree_field: str | None = None
    grade: float | None = None
    scale: GradeScale | None = None
    course_grades: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class Compatibility:
    percent: int | None = None
    status: Literal["compatible", "partial", "not_compatible", "unknown"] = "unknown"
    notes: tuple[str, ...] = ()


_NUMBER = r"\d{1,3}(?:[.,]\d{1,2})?"
_COURSE = re.compile(
    rf"^(?:[A-Z]{{1,6}}[- ]?\d{{2,8}}\s+|\d{{3,8}}\s+)?(?P<name>[^\d\W][^|\n]{{2,120}}?)"
    rf"(?:\s*\|\s*|\t+|\s{{2,}}|\s+(?={_NUMBER}\s+{_NUMBER}))"
    rf"(?P<values>{_NUMBER}(?:(?:\s*\|\s*|\s+){_NUMBER}){{0,3}})\s*$", re.I,
)
_NON_COURSE = re.compile(r"\b(?:credits|gpa|average|semester|year|total|overall|cumulative|student|birth|grade|grades|grading|transcript|page)\b", re.I)
_SCALES: tuple[tuple[GradeScale, str], ...] = (
    ("de", r"german (?:grade|grading|scale)|deutsche[nr]? (?:note|notenskala)|notenskala.{0,20}1[.,]0.{0,15}[45][.,]0"),
    ("gpa4", r"(?:out of|/|scale\s*[:=]?)\s*4(?:[.,]0+)?(?![\d.,])"),
    ("out_of_20", r"(?:out of|/|scale\s*[:=]?|full mark is)\s*20(?:[.,]0+)?(?![\d.,])"),
    ("percent", r"\b(?:percent|percentage)\b|%"),
)


def grade_scale(text: str) -> GradeScale | None:
    detected = {scale for scale, pattern in _SCALES if re.search(pattern, text, re.I)}
    return detected.pop() if len(detected) == 1 else None


def parse_transcript(text: str) -> Transcript:
    text = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789."))
    field = re.search(r"(?im)\b(?:field\s+of\s+study|major|degree\s+field|studienfach)\s*[:|]\s*([^|\n]+?)\s*(?:$|\s{2,})", text)
    if field is None:
        field = re.search(r"(?im)^\s*(?:degree\s*:\s*)?(?:bachelor(?: of (?:science|arts|engineering))?|b\.?sc\.?)\s+in\s+([^|\n]+)", text)
    overall = re.search(rf"(?i)\b(?:(?:overall|cumulative|final|total)\s+(?:gpa|grade point average|grade|average)|gesamtnote)"
                        rf"[^\S\n]*[:=|]?[^\S\n]*({_NUMBER})(?![\d.,])([^\n]*)", text)
    if overall is None:
        overall = re.search(rf"(?im)^\s*gpa\s*[:=|]\s*({_NUMBER})(?![\d.,])([^\n]*)", text)
    scale = (grade_scale(overall[0]) if overall else None)
    if scale is None:
        labels = "\n".join(line for line in text.splitlines() if re.search(r"grading scale|grade scale|full mark|notenskala", line, re.I))
        scale = grade_scale(labels)
    grade = float(overall[1].replace(",", ".")) if overall else None
    courses = []
    course_grades = []
    grade_column = None
    for line in text.splitlines():
        line = line.strip()
        columns = re.split(r"\s*\|\s*|\t+|\s{2,}", line)
        if len(columns) >= 2 and any(re.search(r"\b(?:course|module|fach|modul)[ -]?(?:name|title)?\b", col, re.I) for col in columns):
            positions = [i for i, value in enumerate(columns) if re.fullmatch(r"grade|note|mark|final grade", value, re.I)]
            grade_column = positions[0] if len(positions) == 1 else None
            continue
        match = _COURSE.fullmatch(line)
        if match and not _NON_COURSE.search(match["name"]):
            courses.append(match["name"].strip())
            if grade_column is not None and grade_column < len(columns) and re.fullmatch(_NUMBER, columns[grade_column]):
                course_grades.append((match["name"].strip(), float(columns[grade_column].replace(",", "."))))
    return Transcript(tuple(dict.fromkeys(courses)), field[1].strip() if field else None, grade, scale, tuple(course_grades))


def parse_markdown_transcript(text: str) -> Transcript:
    # Structured tables keep course labels intact and distinguish excluded attempts.
    grade_table = ("course title", "credits", "grade", "effect")
    rows = []
    header_seen = False
    in_table = False
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")] if line.lstrip().startswith("|") else []
        if tuple(cell.casefold() for cell in cells) == grade_table:
            in_table = header_seen = True
        elif len(cells) != len(grade_table):
            in_table = False
        elif in_table:
            title, _, grade, effect = cells
            if title and effect in {"", "2"} and re.fullmatch(_NUMBER, grade) and float(grade.replace(",", ".")) > 0:
                rows.append((title, float(grade.replace(",", "."))))
    profile = parse_transcript(text)
    if not header_seen:
        return profile
    return Transcript(tuple(dict.fromkeys(title for title, _ in rows)), profile.degree_field, profile.grade,
                      profile.scale, tuple(dict.fromkeys(rows)))


def read_transcript(path: Path) -> Transcript:
    signature = path.stat()
    return _read_transcript(path, signature.st_mtime_ns, signature.st_size)


@lru_cache(maxsize=8)
def _read_transcript(path: Path, modified_ns: int, byte_count: int) -> Transcript:
    # Cache parsed academic fields, not the OCR text. File metadata invalidates edits.
    try:
        return parse_transcript(read_resume(path, pdf_layout=True, scanned_ocr=True))
    except (PyPdfError, ValueError):
        raise ValueError("Transcript PDF has no readable text; install the ocr extra or OCR it locally first") from None
    except RuntimeError:
        raise ValueError("Local OCR could not read the transcript; use a text-readable PDF") from None


_TERMS = {"mathematik": "mathematics", "statistik": "statistics", "informatik": "computing",
          "programming": "programming", "programmierung": "programming", "datenbanken": "databases",
          "database": "databases", "regression": "regression", "ریاضی": "mathematics", "امار": "statistics",
          "احتمال": "probability", "انگلیسی": "english", "پایتون": "python"}
_STOP = {"of", "and", "in", "to", "the", "i", "ii", "introductory", "introduction", "advanced", "grundlagen",
         "und", "der", "die", "das", "im", "course", "module", "science"}


def tokens(text: str) -> set[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    plain = re.sub(r"computer science", "computing", plain)
    plain = re.sub(r"برنامه[\s\u200c]+نویسی", "programming", plain)
    plain = re.sub(r"پایگاه[\s\u200c]+داده(?:[\s\u200c]+ها)?", "databases", plain)
    return {_TERMS.get(word, word) for word in re.findall(r"[^\W\d_]+", plain) if word not in _STOP}


def meets_grade(grade: float | None, threshold: float, scale: GradeScale | None,
                transcript_scale: GradeScale | None) -> bool | None:
    if scale is None or scale != transcript_scale or grade is None:
        return None
    lo, hi = {"de": (1, 5), "gpa4": (0, 4), "out_of_20": (0, 20), "percent": (0, 100)}[scale]
    if not (lo <= grade <= hi and lo <= threshold <= hi):
        return None
    return grade <= threshold if scale == "de" else grade >= threshold


def compare_transcript(transcript: Transcript, requirements: AcademicRequirements) -> Compatibility:
    names = {tuple(sorted(tokens(item.name))): item.name for item in requirements.subjects if tokens(item.name)}
    course_tokens = [tokens(course) for course in transcript.courses]
    matched = {key for key in names if any(set(key) <= available for available in course_tokens)}
    percent = round(100 * len(matched) / len(names)) if names and course_tokens else None
    checks: list[bool | None] = []
    notes = []
    if names:
        checks.append(None if percent is None else percent == 100)
        notes.append(f"Documented subject coverage: {len(matched)}/{len(names)}" if percent is not None
                     else "No course rows could be read from the transcript")
        if percent is not None:
            notes.extend(f"Subject not matched: {label}" for key, label in names.items() if key not in matched)
    for subject in requirements.subjects:
        if subject.minimum_grade is None:
            continue
        needed = tokens(subject.name)
        grades = {grade for name, grade in transcript.course_grades if needed and needed <= tokens(name)}
        grade = next(iter(grades)) if len(grades) == 1 else None
        result = meets_grade(grade, subject.minimum_grade, subject.grade_scale, transcript.scale)
        if result is False:
            return Compatibility(percent, "not_compatible", tuple(notes + [f"Grade threshold not met: {subject.name}"]))
        checks.append(result)
        notes.append(f"Grade threshold met: {subject.name}" if result else f"Grade threshold not comparable: {subject.name}")
    if requirements.prior_fields:
        field = tokens(transcript.degree_field or "")
        field_match = any(bool(needed := tokens(item.name)) and needed <= field for item in requirements.prior_fields) if field else None
        checks.append(True if field_match else None)
        notes.append("Prior degree field matches a listed field" if field_match else "Prior degree field could not be confirmed")
    if requirements.grade_threshold is not None:
        passes = meets_grade(transcript.grade, requirements.grade_threshold, requirements.grade_scale, transcript.scale)
        if passes is None:
            checks.append(None)
            notes.append("Grade threshold not comparable on the same documented scale; no conversion was applied")
        else:
            if not passes:
                return Compatibility(percent, "not_compatible", tuple(notes + ["Documented overall-grade threshold not met"]))
            checks.append(True)
            notes.append("Documented overall-grade threshold met on the same scale")
    if not checks or all(check is None for check in checks):
        return Compatibility(percent, "unknown", tuple(notes or ["No comparable admission requirements were documented"]))
    return Compatibility(percent, "compatible" if all(check is True for check in checks) else "partial", tuple(notes))
