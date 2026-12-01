"""Pure-Python in-memory document extraction (tech spec §8.7; DD-04)."""

import posixpath
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import docx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError
try:  # striprtf >=0.0.35 nests the function in a submodule.
    from striprtf.striprtf import rtf_to_text  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - older striprtf layouts
    from striprtf import rtf_to_text  # type: ignore[attr-defined,no-redef]

from doccondenser.domain.errors import (
    EmptyDocumentError,
    ExtractionError,
    UnsupportedFormatError,
)
from doccondenser.domain.models import ExtractionResult
from doccondenser.text.word_counter import VisibleWordCounter

_ODT_TEXT_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
_FONT_OBFUSCATION_ALG = "http://www.idpf.org/2008/embedding"

_PLAIN_SUFFIXES = {".txt", ".rst", ".tex", ".org", ".adoc"}


class DocumentExtractor:
    def __init__(self, word_counter: VisibleWordCounter) -> None:
        self._words = word_counter

    def extract(self, path: Path) -> ExtractionResult:
        suffix = path.suffix.lower()
        try:
            plain_text, source_visible_words = self._extract_by_suffix(path, suffix)
        except ExtractionError:
            raise
        except (OSError, ET.ParseError, zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise ExtractionError(f"Could not extract {path.name}: {exc}") from exc

        if source_visible_words == 0:
            raise EmptyDocumentError(
                f"{path.name}: no extractable text (image-only or empty document)."
            )
        return ExtractionResult(
            plain_text=plain_text, source_visible_words=source_visible_words
        )

    def _extract_by_suffix(self, path: Path, suffix: str) -> tuple[str, int]:
        if suffix in _PLAIN_SUFFIXES:
            text = self._read_text(path)
            return text, self._words.count_plain_words(text)
        if suffix == ".md":
            text = self._read_text(path)
            return text, self._words.count_markdown_words(text)
        if suffix in (".html", ".htm"):
            return self._extract_html(path)
        if suffix == ".pdf":
            return self._extract_pdf(path)
        if suffix == ".docx":
            return self._extract_docx(path)
        if suffix == ".odt":
            return self._extract_odt(path)
        if suffix == ".rtf":
            return self._extract_rtf(path)
        if suffix == ".epub":
            return self._extract_epub(path)
        if suffix == ".fb2":
            return self._extract_fb2(path)
        raise UnsupportedFormatError(f"Unsupported document format: {path.name}")

    # -- format handlers ---------------------------------------------------

    @staticmethod
    def _read_text(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return path.read_text(encoding="latin-1")

    def _extract_html(self, path: Path) -> tuple[str, int]:
        soup = BeautifulSoup(self._read_text(path), "lxml")
        for element in soup.find_all(["script", "style"]):
            element.decompose()
        text = soup.get_text(separator=" ")
        return text, self._words.count_plain_words(text)

    def _extract_pdf(self, path: Path) -> tuple[str, int]:
        try:
            reader = PdfReader(str(path))
        except (PdfReadError, OSError, ValueError) as exc:
            raise ExtractionError(f"Corrupt PDF {path.name}: {exc}") from exc
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    raise ExtractionError(f"Password-protected PDF: {path.name}")
            except ExtractionError:
                raise
            except Exception as exc:  # pypdf internal crypto failures
                raise ExtractionError(
                    f"Password-protected PDF: {path.name} ({exc})"
                ) from exc
        try:
            pages = [(page.extract_text() or "") for page in reader.pages]
        except Exception as exc:  # corrupt structure mid-read
            raise ExtractionError(f"Corrupt PDF {path.name}: {exc}") from exc
        text = "\n".join(pages)
        return text, self._words.count_plain_words(text)

    def _extract_docx(self, path: Path) -> tuple[str, int]:
        try:
            document = docx.Document(str(path))
        except Exception as exc:
            raise ExtractionError(f"Corrupt DOCX {path.name}: {exc}") from exc
        parts = [paragraph.text for paragraph in document.paragraphs]
        for table in document.tables:
            for row in table.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        text = "\n".join(parts)
        return text, self._words.count_plain_words(text)

    def _extract_odt(self, path: Path) -> tuple[str, int]:
        with zipfile.ZipFile(path) as archive:
            content = archive.read("content.xml")
        root = ET.fromstring(content)
        paragraphs: list[str] = []
        for tag in (f"{{{_ODT_TEXT_NS}}}h", f"{{{_ODT_TEXT_NS}}}p"):
            for element in root.iter(tag):
                paragraphs.append("".join(element.itertext()))
        text = "\n".join(paragraphs)
        return text, self._words.count_plain_words(text)

    def _extract_rtf(self, path: Path) -> tuple[str, int]:
        try:
            text = rtf_to_text(self._read_text(path))
        except Exception as exc:
            raise ExtractionError(f"Corrupt RTF {path.name}: {exc}") from exc
        return text, self._words.count_plain_words(text)

    def _extract_epub(self, path: Path) -> tuple[str, int]:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "META-INF/encryption.xml" in names:
                self._check_epub_drm(archive.read("META-INF/encryption.xml"), path.name)
            try:
                container = ET.fromstring(archive.read("META-INF/container.xml"))
                rootfile = container.find(".//{*}rootfile")
                if rootfile is None:
                    raise ExtractionError(f"Corrupt EPUB {path.name}: no rootfile.")
                opf_path = rootfile.get("full-path", "")
                opf = ET.fromstring(archive.read(opf_path))
            except ExtractionError:
                raise
            except (ET.ParseError, KeyError) as exc:
                raise ExtractionError(f"Corrupt EPUB {path.name}: {exc}") from exc

            manifest: dict[str, str] = {}
            for item in opf.findall(".//{*}manifest/{*}item"):
                item_id, href = item.get("id"), item.get("href")
                if item_id and href:
                    manifest[item_id] = href

            spine_hrefs = [
                manifest[itemref.get("idref", "")]
                for itemref in opf.findall(".//{*}spine/{*}itemref")
                if itemref.get("idref", "") in manifest
            ]

            opf_dir = posixpath.dirname(opf_path)
            texts: list[str] = []
            for href in spine_hrefs:
                member = posixpath.normpath(
                    posixpath.join(opf_dir, href) if opf_dir else href
                )
                soup = BeautifulSoup(archive.read(member), "lxml")
                texts.append(soup.get_text(separator=" "))
        text = "\n".join(texts)
        return text, self._words.count_plain_words(text)

    @staticmethod
    def _check_epub_drm(encryption_xml: bytes, name: str) -> None:
        try:
            root = ET.fromstring(encryption_xml)
        except ET.ParseError as exc:
            raise ExtractionError(
                f"DRM-protected EPUB: {name} (unreadable encryption.xml)"
            ) from exc
        for encrypted in root.findall(".//{*}EncryptedData"):
            method = encrypted.find("{*}EncryptionMethod")
            algorithm = method.get("Algorithm") if method is not None else None
            if algorithm != _FONT_OBFUSCATION_ALG:
                raise ExtractionError(f"DRM-protected EPUB: {name}")

    def _extract_fb2(self, path: Path) -> tuple[str, int]:
        soup = BeautifulSoup(self._read_text(path), "lxml-xml")
        bodies = soup.find_all("body")
        if not bodies:
            raise ExtractionError(f"Corrupt FB2 {path.name}: no body element.")
        text = "\n".join(body.get_text(separator=" ") for body in bodies)
        return text, self._words.count_plain_words(text)
