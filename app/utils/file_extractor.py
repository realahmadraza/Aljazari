import io
import logging
from fastapi import UploadFile, HTTPException

logger = logging.getLogger(__name__)

SUPPORTED_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/msword": "doc",
    "text/plain": "txt",
}

MAX_FILE_SIZE_MB = 20


async def extract_text(file: UploadFile) -> tuple[str, str]:
    """
    Reads an uploaded file and returns (extracted_text, file_type).
    Raises HTTPException for unsupported formats or oversized files.
    """
    content_type = (file.content_type or "").split(";")[0].strip()
    raw_bytes = await file.read()

    size_mb = len(raw_bytes) / (1024 * 1024)
    if size_mb > MAX_FILE_SIZE_MB:
        raise HTTPException(
            status_code=413,
            detail=f"File too large ({size_mb:.1f} MB). Maximum allowed is {MAX_FILE_SIZE_MB} MB.",
        )

    # Detect by content_type first, then fall back to filename extension
    file_type = SUPPORTED_TYPES.get(content_type)
    if not file_type and file.filename:
        ext = file.filename.rsplit(".", 1)[-1].lower()
        file_type = ext if ext in {"pdf", "docx", "doc", "txt"} else None

    if not file_type:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '{content_type}'. Upload a PDF, DOCX, or TXT file.",
        )

    try:
        if file_type == "pdf":
            return _extract_pdf(raw_bytes), "pdf"
        elif file_type in ("docx", "doc"):
            return _extract_docx(raw_bytes), "docx"
        else:
            return raw_bytes.decode("utf-8", errors="replace").strip(), "txt"
    except Exception as e:
        logger.error(f"File extraction failed: {e}", exc_info=True)
        raise HTTPException(status_code=422, detail=f"Could not extract text from file: {e}")


def _extract_pdf(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    pages = []
    for page in reader.pages:
        text = page.extract_text()
        if text:
            pages.append(text.strip())
    full_text = "\n\n".join(pages)
    if not full_text.strip():
        raise ValueError("PDF appears to be empty or image-only (no extractable text).")
    return full_text


def _extract_docx(data: bytes) -> str:
    from docx import Document
    doc = Document(io.BytesIO(data))
    paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    full_text = "\n\n".join(paragraphs)
    if not full_text.strip():
        raise ValueError("DOCX file contains no readable text.")
    return full_text
