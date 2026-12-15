from __future__ import annotations

from pathlib import Path
from pypdf import PdfReader


def extract_resume_text(file_path: Path) -> str:
    """Extract plain text from a PDF, TXT, or Markdown resume file."""
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        reader = PdfReader(str(file_path))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n".join(p.strip() for p in pages if p.strip()).strip()
    if suffix in {".txt", ".md"}:
        return file_path.read_text(encoding="utf-8", errors="replace").strip()
    raise ValueError(f"Unsupported resume file format: {suffix}. Please upload PDF, TXT, or MD.")
