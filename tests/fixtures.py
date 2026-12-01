"""Programmatic fixture builders for extractor tests (no binary files on disk)."""

import io
import zipfile
from pathlib import Path

from bs4 import BeautifulSoup

FB2_NS = "http://www.gribuser.ru/xml/fictionbook/2.0"
FONT_OBFUSCATION_ALG = "http://www.idpf.org/2008/embedding"


def build_pdf_bytes(lines: list[str]) -> bytes:
    """Minimal single-page PDF with one Helvetica text run per line."""
    content = "\n".join(
        f"BT /F1 12 Tf 72 {720 - 24 * i} Td ({line}) Tj ET"
        for i, line in enumerate(lines)
    ).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref_pos = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        xref_pos,
    )
    return bytes(out)


ODT_CONTENT_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<office:document-content
  xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
  xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">
  <office:body>
    <office:text>
      <text:h>Chapter heading words</text:h>
      <text:p>Body paragraph with several words.</text:p>
    </office:text>
  </office:body>
</office:document-content>
"""


def build_odt_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        zf.writestr("content.xml", ODT_CONTENT_XML)
    return buf.getvalue()


CONTAINER_XML = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""

OPF_XML = """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <manifest>
    <item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="c1"/><itemref idref="c2"/></spine>
</package>
"""

CH1_XHTML = "<html><body><h2>First chapter begins</h2><p>Alpha beta gamma.</p></body></html>"
CH2_XHTML = "<html><body><h2>Second chapter</h2><p>Delta epsilon.</p></body></html>"


def build_epub_bytes(with_drm: bool = False, font_obfuscation_only: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("OEBPS/content.opf", OPF_XML)
        zf.writestr("OEBPS/ch1.xhtml", CH1_XHTML)
        zf.writestr("OEBPS/ch2.xhtml", CH2_XHTML)
        if with_drm:
            alg = FONT_OBFUSCATION_ALG if font_obfuscation_only else (
                "http://www.w3.org/2001/04/xmlenc#aes128-cbc"
            )
            encryption = (
                '<?xml version="1.0"?><encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                f'<EncryptedData><EncryptionMethod Algorithm="{alg}"/>'
                "<CipherData><CipherReference URI='OEBPS/ch1.xhtml'/></CipherData>"
                "</EncryptedData></encryption>"
            )
            zf.writestr("META-INF/encryption.xml", encryption)
    return buf.getvalue()


FB2_XML = f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="{FB2_NS}">
  <body>
    <title><p>Book title words</p></title>
    <section>
      <p>First paragraph has words.</p>
      <p>Second paragraph too.</p>
    </section>
  </body>
</FictionBook>
"""


def epub_text() -> str:
    return " ".join(
        BeautifulSoup(html, "lxml").get_text(separator=" ")
        for html in (CH1_XHTML, CH2_XHTML)
    )
