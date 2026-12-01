"""Tests for DocumentExtractor across all FR-03 formats (spec §8.7)."""

from pathlib import Path

import pytest

from doccondenser.domain.errors import (
    EmptyDocumentError,
    ExtractionError,
    UnsupportedFormatError,
)
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.text.word_counter import VisibleWordCounter

from tests.fixtures import (
    build_epub_bytes,
    build_odt_bytes,
    build_pdf_bytes,
    epub_text,
)


@pytest.fixture()
def extractor():
    return DocumentExtractor(VisibleWordCounter())


def write(path: Path, data: bytes | str) -> Path:
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")
    return path


class TestPlainTextFormats:
    @pytest.mark.parametrize("ext", [".txt", ".rst", ".tex", ".org", ".adoc"])
    def test_plain_text_formats(self, extractor, tmp_path, ext):
        path = write(tmp_path / f"doc{ext}", "Several visible words here.")
        result = extractor.extract(path)
        assert result.source_visible_words == 4
        assert "Several visible words here." in result.plain_text

    def test_latin1_fallback(self, extractor, tmp_path):
        raw = b"caf\xe9 cr\xe8me br\xfbl\xe9e words"  # latin-1 bytes, invalid utf-8
        path = tmp_path / "legacy.txt"
        path.write_bytes(raw)
        result = extractor.extract(path)
        assert result.source_visible_words >= 4


class TestMarkup:
    def test_md_counts_visible_not_syntax(self, extractor, tmp_path):
        path = write(tmp_path / "notes.md", "# Title words\n\n[link](https://x.example) body")
        result = extractor.extract(path)
        assert result.source_visible_words == 4  # Title words link body

    def test_html_strips_script(self, extractor, tmp_path):
        html = "<html><head><style>.q{}</style></head><body><p>visible prose only</p><script>var x=1;</script></body></html>"
        path = write(tmp_path / "page.html", html)
        result = extractor.extract(path)
        assert result.source_visible_words == 3
        assert "var x" not in result.plain_text

    def test_htm_extension(self, extractor, tmp_path):
        path = write(tmp_path / "old.htm", "<p>two words</p>")
        assert extractor.extract(path).source_visible_words == 2


class TestPdf:
    def test_pdf_text_layer(self, extractor, tmp_path):
        path = write(tmp_path / "doc.pdf", build_pdf_bytes(["Hello pdf world", "Second line here"]))
        result = extractor.extract(path)
        assert result.source_visible_words >= 6
        assert "Hello" in result.plain_text

    def test_pdf_encrypted_raises(self, extractor, tmp_path):
        import io

        from pypdf import PdfReader, PdfWriter

        source = io.BytesIO(build_pdf_bytes(["secret words inside"]))
        writer = PdfWriter(clone_from=PdfReader(source))
        writer.encrypt(user_password="owner-secret", owner_password="owner-secret")
        encrypted = io.BytesIO()
        writer.write(encrypted)
        path = tmp_path / "locked.pdf"
        path.write_bytes(encrypted.getvalue())
        with pytest.raises(ExtractionError, match="[Pp]assword"):
            extractor.extract(path)

    def test_pdf_empty_raises_empty_document(self, extractor, tmp_path):
        path = write(tmp_path / "blank.pdf", build_pdf_bytes([]))
        with pytest.raises(EmptyDocumentError):
            extractor.extract(path)


class TestDocx:
    def test_docx_paragraphs_and_tables(self, extractor, tmp_path):
        import docx

        path = tmp_path / "doc.docx"
        document = docx.Document()
        document.add_paragraph("Intro paragraph words.")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "cell one text"
        table.cell(0, 1).text = "cell two text"
        document.save(str(path))

        result = extractor.extract(path)
        assert result.source_visible_words >= 9
        assert "cell one text" in result.plain_text


class TestOdt:
    def test_odt_headings_and_paragraphs(self, extractor, tmp_path):
        path = write(tmp_path / "doc.odt", build_odt_bytes())
        result = extractor.extract(path)
        assert result.source_visible_words == 8  # "Chapter heading words" + "Body paragraph with several words."
        assert "Chapter heading words" in result.plain_text


class TestRtf:
    def test_rtf_stripped(self, extractor, tmp_path):
        rtf = r"{\rtf1\ansi\deff0 Hello from rich text.}"
        path = write(tmp_path / "doc.rtf", rtf)
        result = extractor.extract(path)
        assert result.source_visible_words == 4


class TestEpub:
    def test_epub_spine_order(self, extractor, tmp_path):
        path = write(tmp_path / "book.epub", build_epub_bytes())
        result = extractor.extract(path)
        words = result.plain_text.split()
        assert result.source_visible_words == VisibleWordCounter().count_plain_words(
            epub_text()
        )
        assert words.index("First") < words.index("Second")

    def test_epub_drm_raises(self, extractor, tmp_path):
        path = write(tmp_path / "book.epub", build_epub_bytes(with_drm=True))
        with pytest.raises(ExtractionError, match="DRM"):
            extractor.extract(path)

    def test_epub_font_obfuscation_not_drm(self, extractor, tmp_path):
        path = write(
            tmp_path / "book.epub", build_epub_bytes(with_drm=True, font_obfuscation_only=True)
        )
        result = extractor.extract(path)
        assert result.source_visible_words > 0


class TestFb2:
    def test_fb2_body_text(self, extractor, tmp_path):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<body><title><p>Book title words</p></title>"
            "<section><p>First paragraph has words.</p>"
            "<p>Second paragraph too.</p></section></body></FictionBook>"
        )
        path = write(tmp_path / "book.fb2", fb2)
        result = extractor.extract(path)
        assert result.source_visible_words == 10
        assert "Book title words" in result.plain_text


class TestErrorCases:
    def test_unsupported_extension(self, extractor, tmp_path):
        path = write(tmp_path / "sheet.xlsx", "bytes")
        with pytest.raises(UnsupportedFormatError):
            extractor.extract(path)

    def test_missing_file(self, extractor, tmp_path):
        with pytest.raises(ExtractionError):
            extractor.extract(tmp_path / "gone.txt")

    def test_empty_txt_raises_empty_document(self, extractor, tmp_path):
        path = write(tmp_path / "empty.txt", "")
        with pytest.raises(EmptyDocumentError):
            extractor.extract(path)

    def test_corrupt_docx(self, extractor, tmp_path):
        path = write(tmp_path / "broken.docx", b"PK\x03\x04garbage")
        with pytest.raises(ExtractionError):
            extractor.extract(path)

    def test_corrupt_epub(self, extractor, tmp_path):
        path = write(tmp_path / "broken.epub", b"PK\x03\x04garbage")
        with pytest.raises(ExtractionError):
            extractor.extract(path)
