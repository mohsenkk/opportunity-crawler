import re
from pathlib import Path

from docx import Document
from pypdf import PdfReader

from crawler.profile.pdf_ocr import ocr_pdf_pages

SUPPORTED = {".pdf", ".docx", ".md", ".txt"}
DEFAULT_TRANSCRIPT = "bachelor_graddes.pdf"
TRANSCRIPT_FILENAMES = (DEFAULT_TRANSCRIPT, "bachelor_grades.pdf", "bachelor-grades.pdf")
_TRANSCRIPT_HEADING = re.compile(r"(?im)^##[ \t]+Bachelor(?:'|’)s transcript[ \t]*$")

_PII = tuple(re.compile(pattern, re.I | re.M) for pattern in (
    r"\b[\w.+-]+@[\w.-]+\.[A-Z]{2,}\b",
    r"\b(?:https?://|www\.)\S+",
    r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?|\d{2,4}[\s.-]?)\d{3}[\s.-]?\d{4}(?!\w)",
    r"^[ \t#*]*(?:full name|name|email|telephone|phone|mobile|address|date of birth|birth date|dob|passport(?: (?:number|no\.?))?|(?:national |personal |government )?id(?: (?:number|no\.?))?|ssn)\s*:[^\n]*",
    r"\b(?:passport|national id|ssn|social security(?: number)?)\s*(?:no\.?|number|#)?\s*[:=-]?\s*[\w-]*\d[\w-]*",
    r"\b\d{3}-\d{2}-\d{4}\b",
    r"\b\d{1,6}\s+(?:[\w.'-]+\s+){0,6}(?:street|st\.?|avenue|ave\.?|road|rd\.?|lane|ln\.?|drive|dr\.?|boulevard|blvd\.?|court|ct\.?|way)\b[^\n]*",
))


def find_resume(root: Path, path: Path | None, transcript: Path | None = None) -> Path:
    if path is not None:
        resume = path if path.is_absolute() else root / path
        if resume.is_file() and resume.suffix.lower() in SUPPORTED:
            return resume
        raise ValueError("resume path must point to a readable PDF, DOCX, Markdown, or TXT file")
    folder = root / "data/input"
    options = (
        [item for item in folder.iterdir() if item.is_file() and item.suffix.lower() in SUPPORTED
         and item.name.casefold() not in TRANSCRIPT_FILENAMES
         and (transcript is None or item.resolve() != transcript)]
        if folder.is_dir() else []
    )
    if len(options) != 1:
        raise ValueError("place one resume in data/input or pass --resume explicitly")
    return options[0]


def split_academic_markdown(text: str) -> tuple[str, str | None]:
    marker = _TRANSCRIPT_HEADING.search(text)
    if marker is None:
        return text, None
    transcript = text[marker.end():].strip()
    if not transcript:
        raise ValueError("Markdown transcript heading must be followed by transcript data")
    return text[:marker.start()].rstrip(), transcript


def embedded_transcript(path: Path) -> str | None:
    if path.suffix.lower() != ".md":
        return None
    return split_academic_markdown(path.read_text(encoding="utf-8-sig"))[1]


def read_resume(path: Path, *, pdf_layout: bool = False, scanned_ocr: bool = False) -> str:
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError("resume must be PDF, DOCX, Markdown, or TXT")
    if suffix == ".pdf":
        reader = PdfReader(path)
        pages = [page.extract_text(extraction_mode="layout" if pdf_layout else "plain") or "" for page in reader.pages]
        if scanned_ocr:
            ocr = ocr_pdf_pages(path, [i for i, text in enumerate(pages) if not text.strip()][:15])
            pages = [text if text.strip() else ocr.get(i, "") for i, text in enumerate(pages)]
        result = "\n".join(pages)
    elif suffix == ".docx":
        doc = Document(path)
        lines = [para.text for para in doc.paragraphs]
        lines.extend(cell.text for table in doc.tables for row in table.rows for cell in row.cells)
        result = "\n".join(lines)
    else:
        result = path.read_text(encoding="utf-8-sig")
        if suffix == ".md":
            result, _ = split_academic_markdown(result)
    if not result.strip():
        raise ValueError("resume contains no readable text; OCR scanned PDFs locally first")
    return result


def redact_pii(text: str) -> str:
    # Contact headings often start with an unlabeled two- to five-word name.
    lines = text.splitlines()
    for index, line in enumerate(lines[:5]):
        heading = line.strip(" #*\t")
        words = heading.split()
        if (2 <= len(words) <= 5 and all(re.fullmatch(r"[^\W\d_][^\W\d_.'’-]*", w)
                                             for w in words)
                and not re.search(r"\b(resume|curriculum|vitae|profile|summary|engineer|scientist|analyst|developer|experience|education|research|skills)\b", heading, re.I)):
            lines[index] = "[REDACTED]"
            break
    text = "\n".join(lines)
    for pattern in _PII:
        text = pattern.sub("[REDACTED]", text)
    return text
