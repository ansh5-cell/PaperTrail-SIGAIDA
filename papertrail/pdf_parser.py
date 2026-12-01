"""Download arXiv PDFs and split full text into section-aware chunks."""

import re
from http.client import HTTPException
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from papertrail.config import CHUNK_OVERLAP, CHUNK_SIZE, MAX_PDF_PAGES, PDF_CACHE_DIR
from papertrail.schema import Paper, PaperChunk

SECTION_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.\s+)?"
    r"(abstract|introduction|related work|background|preliminaries|"
    r"method|methodology|approach|architecture|model|framework|"
    r"experiments?|experimental setup|evaluation|results?|analysis|"
    r"discussion|limitations?|conclusion|conclusions|future work)\s*:?\s*$",
    re.IGNORECASE,
)
# Papers title the same section differently ("Method", "Approach", "Result"), but the section filter
# is an exact match and the web page offers one name for each. Store that one name.
CANONICAL_SECTION = {
    "method": "methodology",
    "approach": "methodology",
    "experiment": "experiments",
    "result": "results",
    "limitation": "limitations",
    "conclusions": "conclusion",
}
MAX_PDF_BYTES = 40_000_000  # arXiv's own limit for a submission is of this order
MAX_PDF_TEXT_CHARS = 400_000  # about three times the text of 25 dense pages
REFERENCES_RE = re.compile(r"^(?:\d+\.?\s+)?(references|bibliography|acknowledg(?:e)?ments?)\s*$", re.IGNORECASE)


ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}
# New ids ("2401.00001", "2401.00001v2") and old ones ("hep-th/9901001", "math.GT/0309136v1")
ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z-]*(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?")


def arxiv_id(url: str) -> str | None:
    """The arXiv id in an arXiv abs or pdf URL, or None if the URL is anything else.

    Paper URLs come from the upstream sources, so they are untrusted. Checking for the text
    "arxiv.org" anywhere let through http://169.254.169.254/?x=arxiv.org, file:///etc/hosts#arxiv.org
    and https://evil.example/arxiv.org/2401.00001. The URL is parsed instead: it must be a web URL
    whose host is arXiv itself and whose path is an arXiv id.
    """
    try:
        parts = urlsplit((url or "").strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or host not in ARXIV_HOSTS or port or parts.username:
        return None
    path = parts.path.removesuffix(".pdf")
    for prefix in ("/abs/", "/pdf/"):
        if path.startswith(prefix) and ARXIV_ID.fullmatch(path.removeprefix(prefix)):
            return path.removeprefix(prefix)
    return None


def arxiv_pdf_url(url: str) -> str | None:
    """Normalize an arXiv abs or pdf URL to a direct .pdf download URL.

    The result is rebuilt from the id, so nothing else from the original URL (scheme, host, query
    string, fragment) survives into the request.
    """
    paper = arxiv_id(url)
    return f"https://arxiv.org/pdf/{paper}.pdf" if paper else None


def cache_filename(paper: str) -> str:
    """One cache file per arXiv id.

    The name used to be the last part of the URL, so "hep-th/9901001" and "cs/9901001" shared
    9901001.pdf, and any URL ending in 2401.00001.pdf could plant the file that paper 2401.00001
    was later read from. The whole id is used, and only an arXiv id gets this far.
    """
    return paper.replace("/", "_") + ".pdf"


class ArxivOnlyRedirects(HTTPRedirectHandler):
    """Follow a redirect only if it stays on arXiv over HTTPS."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.hostname not in ARXIV_HOSTS:
            raise URLError(f"refused redirect away from arXiv: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(request: Request, timeout: float):
    return build_opener(ArxivOnlyRedirects).open(request, timeout=timeout)


def download_pdf(pdf_url: str, cache_dir: Path = PDF_CACHE_DIR, timeout: float = 15.0) -> Path | None:
    """Download an arXiv PDF to local cache if not already present."""
    paper = arxiv_id(pdf_url)  # refuses anything that isn't an arXiv paper
    if not paper:
        return None
    pdf_url = f"https://arxiv.org/pdf/{paper}.pdf"
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / cache_filename(paper)
    if dest.exists() and dest.stat().st_size > 1024:
        return dest

    # Network and disk failures skip this paper's full text, and say so. Catching everything
    # silently made a build that lost all its full text look the same as one that worked.
    try:
        req = Request(pdf_url, headers={"User-Agent": "PaperTrail-SIGAIDA/1.0"})
        with open_url(req, timeout=timeout) as resp:
            data = resp.read(MAX_PDF_BYTES + 1)  # never hold more than the limit in memory
        if len(data) > MAX_PDF_BYTES:
            print(f"  skipped {pdf_url}: larger than {MAX_PDF_BYTES // 1_000_000} MB")
            return None
        if not data.startswith(b"%PDF"):
            print(f"  skipped {pdf_url}: the response is not a PDF")
            return None
        # Write beside the destination and rename, so a failure can't leave half a file in the cache
        partial = dest.with_name(dest.name + ".part")
        partial.write_bytes(data)
        partial.replace(dest)
        return dest
    except (OSError, HTTPException) as error:
        print(f"  could not download {pdf_url}: {type(error).__name__}: {error}")
        return None


def extract_sections(pdf_path: Path, max_pages: int = MAX_PDF_PAGES) -> list[tuple[str, str]]:
    """Extract (section_name, section_text) pairs from a PDF using PyMuPDF."""
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return []

    sections: list[tuple[str, str]] = []
    current_section = "body"
    buffer: list[str] = []

    # The file comes from the internet. PyMuPDF raises on a damaged or hostile one, and one bad
    # PDF must not stop the whole index build: that paper keeps its abstract and nothing else.
    # A small file can also unpack into a huge amount of text, so reading stops at a generous
    # paper's worth.
    pages: list[str] = []
    text_budget = MAX_PDF_TEXT_CHARS
    try:
        with fitz.open(pdf_path) as doc:
            for page in doc[:max_pages]:
                if text_budget <= 0:
                    break
                pages.append(page.get_text("text")[:text_budget])
                text_budget -= len(pages[-1])
    except Exception as error:  # PyMuPDF has no single base error for unreadable files
        print(f"  could not read {pdf_path.name}: {type(error).__name__}: {error}")
        return []

    for text in pages:
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if REFERENCES_RE.match(line):
                if buffer:
                    sections.append((current_section, " ".join(buffer)))
                return sections
            if len(line) < 60 and SECTION_RE.match(line):
                if buffer:
                    sections.append((current_section, " ".join(buffer)))
                    buffer = []
                heading = SECTION_RE.match(line).group(1).lower()
                current_section = CANONICAL_SECTION.get(heading, heading)
            else:
                # De-hyphenate line breaks
                if buffer and buffer[-1].endswith("-"):
                    buffer[-1] = buffer[-1][:-1] + line
                else:
                    buffer.append(line)

    if buffer:
        sections.append((current_section, " ".join(buffer)))
    return sections


def split_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Split text into overlapping character windows aligned on sentence/word boundaries."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(start + chunk_size, len(cleaned))
        if end < len(cleaned):
            # Prefer breaking at a period or space near the end of the window
            period = cleaned.rfind(". ", start + chunk_size // 2, end)
            space = cleaned.rfind(" ", start + chunk_size // 2, end)
            cut = period + 1 if period != -1 else (space if space != -1 else end)
            end = cut
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(cleaned):
            break
        start = max(end - overlap, start + 1)
    return chunks


def chunk_paper(paper: Paper, pid: str, use_full_text: bool = True) -> list[PaperChunk]:
    """Turn a Paper into an abstract chunk plus full-text PDF section chunks when available."""
    chunks: list[PaperChunk] = [
        PaperChunk(
            chunk_id=f"{pid}:0",
            paper_id=pid,
            text=paper.abstract,
            section="abstract",
            chunk_index=0,
            title=paper.title,
            abstract=paper.abstract,
            authors=paper.authors,
            year=paper.year,
            source=paper.source,
            citation_count=paper.citation_count,
            url=paper.url,
        )
    ]

    if not use_full_text:
        return chunks

    pdf_url = arxiv_pdf_url(paper.url)
    if not pdf_url:
        return chunks

    pdf_path = download_pdf(pdf_url)
    if not pdf_path:
        return chunks

    idx = 1
    for section_name, section_text in extract_sections(pdf_path):
        if section_name == "abstract":
            continue
        for piece in split_text(section_text):
            chunks.append(
                PaperChunk(
                    chunk_id=f"{pid}:{idx}",
                    paper_id=pid,
                    text=piece,
                    section=section_name,
                    chunk_index=idx,
                    title=paper.title,
                    abstract=paper.abstract,
                    authors=paper.authors,
                    year=paper.year,
                    source=paper.source,
                    citation_count=paper.citation_count,
                    url=paper.url,
                )
            )
            idx += 1

    return chunks