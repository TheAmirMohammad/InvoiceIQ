"""Page text: native PDF text first, OCR only as a fallback."""

import io
from dataclasses import dataclass
from typing import Protocol

from PIL import Image
from pypdf import PdfReader

MIN_CHARS_PER_PAGE = 30


class OcrUnavailable(RuntimeError):
    pass


class OcrEngine(Protocol):
    def recognize(self, image: Image.Image) -> tuple[str, float]:
        """Return (text, mean word confidence 0..1)."""


class TesseractOcr:
    def __init__(self, lang: str = "eng+deu+fra+nld"):
        self.lang = lang

    def recognize(self, image: Image.Image) -> tuple[str, float]:
        import pytesseract

        try:
            data = pytesseract.image_to_data(
                image, lang=self.lang, output_type=pytesseract.Output.DICT
            )
        except pytesseract.TesseractNotFoundError as e:
            raise OcrUnavailable("tesseract binary not found") from e
        lines: dict[tuple[int, int, int], list[str]] = {}
        confs: list[float] = []
        for i, word in enumerate(data["text"]):
            if not word.strip():
                continue
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            lines.setdefault(key, []).append(word)
            if float(data["conf"][i]) >= 0:
                confs.append(float(data["conf"][i]) / 100)
        text = "\n".join(" ".join(w) for _, w in sorted(lines.items()))
        return text, (sum(confs) / len(confs) if confs else 0.0)


@dataclass
class PageText:
    text: str
    source: str  # pdf | ocr
    quality: float  # 1.0 for native text, mean OCR word confidence otherwise


def _ocr_images(images: list[Image.Image], ocr: OcrEngine) -> PageText:
    texts, quals = [], []
    for im in images:
        t, q = ocr.recognize(im)
        texts.append(t)
        quals.append(q)
    return PageText("\n\n".join(texts), "ocr", min(quals) if quals else 0.0)


def extract_text(data: bytes, content_type: str, ocr: OcrEngine) -> PageText:
    if content_type == "application/pdf":
        reader = PdfReader(io.BytesIO(data))
        pages = [(p.extract_text(extraction_mode="layout") or "") for p in reader.pages]
        if pages and all(len(p.strip()) >= MIN_CHARS_PER_PAGE for p in pages):
            return PageText("\n\n".join(pages), "pdf", 1.0)
        import pypdfium2

        pdf = pypdfium2.PdfDocument(data)
        images = [pdf[i].render(scale=300 / 72).to_pil() for i in range(len(pdf))]
        return _ocr_images(images, ocr)
    return _ocr_images([Image.open(io.BytesIO(data)).convert("RGB")], ocr)
