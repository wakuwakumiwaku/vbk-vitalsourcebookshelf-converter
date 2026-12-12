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


class MetadataTests(unittest.TestCase):
    def build(self, metadata="", rendered=False, text="Chapter"):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            package = source / "OEBPS"
            package.mkdir(parents=True)
            (package / "a.xhtml").write_text(f"<html><body>{text}</body></html>", encoding="utf-8")
            opf = (
                '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="isbn">'
                '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">' + metadata + '</metadata>'
                '<manifest><item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
                '</manifest><spine><itemref idref="a"/></spine></package>'
            )
            if rendered:
                opf = '<html><body><?xml version="1.0"?>' + opf + '</body></html>'
            (source / "opf.xml").write_text(opf, encoding="utf-8")
            (source / "ncx.xml").write_text("<ncx><navMap/></ncx>", encoding="utf-8")
            output = root / "book.epub"
            with (mock.patch.multiple(build_epub, OUT_ROOT=str(source), OEBPS=str(package),
                                      BUILD=str(root / "build")),
                  mock.patch.object(sys, "argv", ["build_epub", "--out", str(output)]),
                  redirect_stdout(io.StringIO())):
                build_epub.main()
            with zipfile.ZipFile(output) as archive:
                return ET.fromstring(archive.read("OEBPS/content.opf"))

    def test_source_identity_in_xml_and_rendered_packages(self):
        for rendered in (False, True):
            with self.subTest(rendered=rendered):
                opf = self.build(
                    '<dc:identifier>secondary</dc:identifier>'
                    '<dc:identifier id="isbn">urn:example:a&amp;b</dc:identifier>'
                    '<dc:title>Éléments &amp; &lt;exemples&gt;</dc:title>'
                    '<dc:language>fr-CH</dc:language><dc:creator>A</dc:creator>'
                    '<dc:creator>B &amp; C</dc:creator><dc:publisher>Éditions</dc:publisher>'
                    '<dc:date>2019</dc:date><meta property="unrelated">omit</meta>', rendered
                )
                metadata = opf.find("{*}metadata")
                uid = opf.get("unique-identifier")
                self.assertEqual(metadata.findtext(f"{{*}}identifier[@id='{uid}']"), "urn:example:a&b")
                self.assertEqual(metadata.findtext("{*}title"), "Éléments & <exemples>")
                self.assertEqual(metadata.findtext("{*}language"), "fr-CH")
                self.assertEqual(opf.get("{http://www.w3.org/XML/1998/namespace}lang"), "fr-CH")
                self.assertEqual([e.text for e in metadata.findall("{*}creator")], ["A", "B & C"])
                self.assertEqual(metadata.findtext("{*}publisher"), "Éditions")
                self.assertEqual(metadata.findtext("{*}date"), "2019")
                self.assertIsNone(metadata.find("{*}meta[@property='unrelated']"))

    def test_missing_metadata_does_not_assign_another_books_identity(self):
        def identity(text):
            metadata = self.build(text=text).find("{*}metadata")
            self.assertEqual(metadata.findtext("{*}language"), "und")
            self.assertEqual(metadata.findtext("{*}title"), "Untitled")
            self.assertIsNone(metadata.find("{*}creator"))
            return metadata.findtext("{*}identifier")

        self.assertEqual(identity("First"), identity("First"))
        self.assertNotEqual(identity("First"), identity("Second"))
