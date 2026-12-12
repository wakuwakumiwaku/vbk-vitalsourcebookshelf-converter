import io
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import build_epub


class NavigationTests(unittest.TestCase):
    def build(self, points):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            package = source / "OEBPS"
            (package / "text").mkdir(parents=True)
            for path in ("text/A & B.xhtml", "nav.xhtml"):
                (package / path).write_text('<html><body id="intro">Chapter</body></html>')
            (source / "opf.xml").write_text(
                '<package><manifest>'
                '<item id="a" href="text/A%20%26%20B.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="b" href="nav.xhtml" media-type="application/xhtml+xml"/>'
                '</manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>'
            )
            ncx = ('<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>'
                   + points + '</navMap></ncx>').encode()
            (source / "ncx.xml").write_bytes(ncx)
            output = root / "book.epub"
            with (mock.patch.multiple(build_epub, OUT_ROOT=str(source), OEBPS=str(package),
                                      BUILD=str(root / "build")),
                  mock.patch.object(sys, "argv", ["build_epub", "--out", str(output)]),
                  redirect_stdout(io.StringIO())):
                build_epub.main()
            with zipfile.ZipFile(output) as archive:
                opf = ET.fromstring(archive.read("OEBPS/content.opf"))
                nav = opf.findall("{*}manifest/{*}item[@properties='nav']")
                self.assertEqual(len(nav), 1)
                self.assertEqual(nav[0].get("media-type"), "application/xhtml+xml")
                self.assertEqual(archive.read("OEBPS/toc.ncx"), ncx)
                self.assertIn(b"Chapter", archive.read("OEBPS/nav.xhtml"))
                document = ET.fromstring(archive.read("OEBPS/" + nav[0].attrib["href"]))
                self.assertEqual(document.tag, "{http://www.w3.org/1999/xhtml}html")
                toc = document.find("{*}body/{*}nav")
                assert toc is not None
                self.assertEqual(toc.get("{http://www.idpf.org/2007/ops}type"), "toc")
                return toc

    def test_nested_local_targets_and_fragments(self):
        toc = self.build("""
          <navPoint><navLabel><text>A &amp; B</text></navLabel>
            <content src="./text/A%20&amp;%20B.xhtml#intro"/>
            <navPoint><navLabel><text>Missing</text></navLabel><content src="gone.xhtml"/>
              <navPoint><navLabel><text>Next</text></navLabel><content src="nav.xhtml"/></navPoint>
            </navPoint>
          </navPoint>
          <navPoint><navLabel><text>Web</text></navLabel><content src="https://example.org/nav.xhtml"/></navPoint>
          <navPoint><navLabel><text>Outside</text></navLabel><content src="../nav.xhtml"/></navPoint>
        """)
        links = toc.findall(".//{*}a")
        self.assertEqual([(e.text, e.get("href")) for e in links],
                         [("A & B", "text/A%20%26%20B.xhtml#intro"), ("Next", "nav.xhtml")])
        self.assertEqual(toc.findtext("{*}ol/{*}li/{*}ol/{*}li/{*}a"), "Next")

    def test_empty_or_unusable_ncx_falls_back_to_spine_order(self):
        for points in ("", '<navPoint><navLabel><text>X</text></navLabel>'
                           '<content src="unknown.xhtml"/></navPoint>'):
            with self.subTest(points=points):
                toc = self.build(points)
                self.assertEqual([e.get("href") for e in toc.findall(".//{*}a")],
                                 ["text/A%20%26%20B.xhtml", "nav.xhtml"])
