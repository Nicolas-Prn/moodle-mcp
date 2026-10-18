"""Turn Moodle HTML and downloaded files into plain text for the model."""
from __future__ import annotations

import html
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

TEXT_SUFFIXES = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml", ".tex", ".bib", ".log", ".ini", ".toml",
    ".py", ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".js", ".ts", ".go", ".rs", ".rb", ".php", ".sh",
    ".sql", ".r", ".m", ".jl", ".scala", ".kt", ".swift", ".hs", ".ml", ".asm", ".s", ".vhd", ".vhdl", ".v",
    ".sv", ".ipynb", ".css", ".makefile", ".mk", ".g4", ".y", ".l", ".lex",
}
HTML_SUFFIXES = {".html", ".htm", ".xhtml"}


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol", "section"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self._href: str | None = None
        self._skip = 0
        self._pre = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        if tag == "pre":
            self._pre += 1
        if tag in self.BLOCK or tag == "pre":
            self.out.append("\n")
        if tag == "li":
            self.out.append("- ")
        if tag in ("td", "th"):
            self.out.append(" | ")
        if tag == "a":
            self._href = dict(attrs).get("href")
            if self._href:
                self.out.append("[")
        if tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self.out.append(f"[image: {alt}]")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        if tag == "pre":
            self._pre = max(0, self._pre - 1)
            self.out.append("\n")
        if tag == "a" and self._href:
            self.out.append(f"]({self._href})")
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        # Outside <pre>, HTML whitespace (including newlines) is not significant.
        self.out.append(data if self._pre else re.sub(r"\s+", " ", data))


def html_to_text(markup: str | None) -> str:
    p = _Text()
    p.feed(markup or "")
    text = html.unescape("".join(p.out))
    text = re.sub(r"[ \t\xa0]+", " ", text)
    lines = [line.strip() for line in text.split("\n")]
    # Empty table cells leave lines made only of separators.
    text = "\n".join("" if re.fullmatch(r"[| ]*", line) else line.lstrip("| ").rstrip(" |") for line in lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse_pages(spec: str | None, total: int) -> list[int]:
    """'3', '2-5', '1,4,7-9' -> 0-based page indexes (clamped to the document)."""
    if not spec:
        return list(range(total))
    pages: list[int] = []
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        lo, dash, hi = part.partition("-")
        start = int(lo) if lo else 1
        end = int(hi) if hi else (total if dash else start)
        pages += [p - 1 for p in range(start, end + 1) if 1 <= p <= total]
    return pages


def _pdf(path: Path, pages: str | None) -> str:
    from pypdf import PdfReader

    reader = PdfReader(path)
    total = len(reader.pages)
    chunks = [f"[PDF, {total} pages]"]
    for i in parse_pages(pages, total):
        text = (reader.pages[i].extract_text() or "").strip()
        chunks.append(f"\n--- page {i + 1} ---\n{text or '(no extractable text: scanned page or image)'}")
    return "\n".join(chunks)


def _office(path: Path, pages: str | None) -> str:
    """docx / pptx / odt / odp: pull the text runs out of the XML parts."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if path.suffix.lower() == ".pptx":
            slides = sorted(
                (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[1]).group()),
            )
            out = [f"[PowerPoint, {len(slides)} slides]"]
            for i in parse_pages(pages, len(slides)):
                root = ElementTree.fromstring(z.read(slides[i]))
                paras = [
                    "".join(t.text or "" for t in p.iter() if t.tag.endswith("}t"))
                    for p in root.iter() if p.tag.endswith("}p")
                ]
                out.append(f"\n--- slide {i + 1} ---\n" + "\n".join(p for p in paras if p.strip()))
            return "\n".join(out)
        part = "word/document.xml" if "word/document.xml" in names else "content.xml"
        root = ElementTree.fromstring(z.read(part))
        paras = [
            "".join(t.text or "" for t in p.iter() if t.tag.endswith("}t") or t.tag.endswith("}span"))
            or (p.text or "")
            for p in root.iter() if p.tag.endswith("}p") or p.tag.endswith("}h")
        ]
        return "\n".join(p for p in paras if p.strip())


def extract(path: Path, pages: str | None = None) -> str:
    """Plain text of a file, or raise ValueError for formats we cannot read."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _pdf(path, pages)
    if suffix in (".docx", ".pptx", ".odt", ".odp"):
        return _office(path, pages)
    if suffix in HTML_SUFFIXES:
        return html_to_text(path.read_text(errors="replace"))
    raw = path.read_bytes()
    if suffix in TEXT_SUFFIXES or path.name.lower() in ("makefile", "dockerfile", "readme"):
        return raw.decode("utf-8", errors="replace")
    if b"\x00" not in raw[:4096]:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    raise ValueError(f"cannot extract text from {suffix or 'this'} files; use download_files instead")
