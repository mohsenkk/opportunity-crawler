"""Optional offline OCR for PDF pages that have no usable text layer."""

import re
from functools import lru_cache
from pathlib import Path
from statistics import median
from threading import Lock


_OCR_LOCK = Lock()


@lru_cache(maxsize=1)
def engine():
    from rapidocr import RapidOCR

    return RapidOCR(params={"EngineConfig.onnxruntime.intra_op_num_threads": 2,
                            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                            "Global.log_level": "warning"})


def page_layout(detections) -> str:
    items = []
    for box, text, confidence in detections or []:
        if confidence < .50 or not text.strip():
            continue
        left, right = min(point[0] for point in box), max(point[0] for point in box)
        top, bottom = min(point[1] for point in box), max(point[1] for point in box)
        items.append(((top + bottom) / 2, left, right, bottom - top, text.strip()))
    if not items:
        return ""
    height = median(item[3] for item in items)
    width = median((item[2] - item[1]) / len(item[4]) for item in items)
    rows = []
    for item in sorted(items):
        if not rows or item[0] - rows[-1][0][0] > height * .65:
            rows.append([])
        rows[-1].append(item)
    boundary = None
    for row in rows:
        headers = sorted(item[1] for item in row if re.match(r"(?:course|subject)\s+(?:title|name)\b", item[4], re.I))
        if len(headers) >= 2 and headers[1] - headers[0] > width * 12:
            boundary = headers[1] - width * 2
            break

    def as_line(row):
        parts, edge = [], None
        for _, left, right, _, text in sorted(row, key=lambda item: item[1]):
            if edge is not None:
                parts.append("  " if left - edge > width * 1.8 else " ")
            parts.append(text)
            edge = right
        return "".join(parts)

    if boundary is not None:
        lines = [as_line([item for item in row if item[1] < boundary]) for row in rows]
        lines.extend(as_line([item for item in row if item[1] >= boundary]) for row in rows)
    else:
        lines = [as_line(row) for row in rows]
    return "\n".join(lines)


def ocr_pdf_pages(source: Path | bytes, indices: list[int]) -> dict[int, str]:
    if not indices:
        return {}
    try:
        import pypdfium2
    except ImportError:
        return {}
    result = {}
    with _OCR_LOCK:
        try:
            ocr = engine()
        except ImportError:
            return {}
        with pypdfium2.PdfDocument(source) as document:
            for index in indices:
                page = document[index]
                try:
                    scale = min(3.0, 2200 / max(page.get_size()))
                    bitmap = page.render(scale=scale)
                    try:
                        recognition = ocr(bitmap.to_numpy().copy())
                        if recognition.boxes is not None and recognition.txts is not None and recognition.scores is not None:
                            result[index] = page_layout(list(zip(recognition.boxes, recognition.txts, recognition.scores)))
                    finally:
                        bitmap.close()
                finally:
                    page.close()
    return result
