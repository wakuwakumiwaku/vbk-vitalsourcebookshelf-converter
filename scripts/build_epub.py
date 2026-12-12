#!/usr/bin/env python3
"""
Assemble a clean EPUB3 from the captured, sanitized book sources.

Use this only for books you are personally licensed to read; keep the output
for your own offline study. No DRM removal, no key extraction.

What it does
------------
1. copies + sanitizes every captured spine XHTML (sanitize_xhtml.py);
2. copies local XHTML references and mirrored manifest images/CSS/fonts,
   preserving the relative ../images/... structure - byte-identical copies,
   images are NOT resized or re-encoded;
3. writes META-INF/container.xml and the uncompressed first-entry mimetype;
4. rebuilds content.opf: metadata + a manifest limited to shipped files +
   the spine in the PUBLISHER's reading order (parsed from the original OPF);
5. reuses the publisher's toc.ncx for bookmarks;
6. zips everything with mimetype stored first (EPUB spec requirement).

Verification: reports entry count, mimetype placement/content, and checks
that every manifest item is resolvable inside the zip.
"""
import hashlib
import os
import posixpath
import sys
import shutil
import zipfile
import argparse
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from opf_parser import book_metadata, package_path, package_relative_path, parse_opf
from sanitize_xhtml import sanitize
from merge_pdf import build_outline

# --- configuration (adjust for your title) ---------------------------------
OUT_ROOT = "/mnt/h/WSL/vitalsource/book_src"   # working dir from walk_spine.py
OEBPS = os.path.join(OUT_ROOT, "OEBPS")
BUILD = "/tmp/epub_build"                      # staging dir
EPUB_OUT = "/mnt/h/WSL/vitalsource/Neuroanatomie_9._Auflage_Trepel_offline.epub"


class _AssetReferences(HTMLParser):
    """Read actual attributes, ignoring comments, script text and data-* lookalikes."""

    def __init__(self):
        super().__init__()
        self.refs = set()

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in {"src", "href", "xlink:href", "poster"} and value:
                self.refs.add(value)


def collect_assets(xhtml_files, manifest):
    """Collect local XHTML references and mirrored static manifest resources.

    CSS can import other stylesheets and reference fonts or background figures.
    Keep all mirrored CSS/images/fonts from the manifest so those indirect
    dependencies survive without parsing or rewriting the publisher's CSS.
    """
    assets = set()
    for href, media_type in manifest.values():
        if (
            media_type == "text/css"
            or media_type.startswith(("image/", "font/"))
            or media_type in {
                "application/font-woff", "application/font-sfnt", "application/vnd.ms-opentype"
            }
        ):
            # Validate the resolved source without changing its archive-relative name.
            if os.path.isfile(package_path(OEBPS, href)):
                assets.add(os.path.join(OEBPS, package_relative_path(href)))
    chapter_sources = set()
    package = Path(OEBPS).resolve()
    for xf in xhtml_files:
        rel = os.path.relpath(xf, os.path.join(BUILD, "OEBPS"))
        src_xf = os.path.join(OEBPS, rel)
        chapter_sources.add(os.path.normpath(src_xf))
        # Inspect the sanitized chapter we actually ship, not deleted reader markup.
        parser = _AssetReferences()
        parser.feed(Path(xf).read_text(encoding="utf-8"))
        parser.close()
        for value in parser.refs:
            try:
                ref = urlsplit(value)
                path = unquote(ref.path, errors="strict")
            except ValueError:
                continue
            if (ref.scheme or ref.netloc or not path or os.path.isabs(path)
                    or "\x00" in path or "\\" in path):
                continue
            candidate = os.path.normpath(os.path.join(os.path.dirname(src_xf), path))
            # Keep the URI's relative name, but never copy through an escaping link.
            if (Path(candidate).absolute().is_relative_to(Path(OEBPS).absolute())
                    and Path(candidate).resolve().is_relative_to(package)
                    and os.path.isfile(candidate)):
                assets.add(candidate)
    # Chapter links must not copy raw captures over the sanitized spine files.
    return assets - chapter_sources

def output_uses_build(destination, build_root):
    """Check resolved locations AND entries needed to traverse the output path."""
    pending = [destination]
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        if path.is_relative_to(build_root) or path.resolve().is_relative_to(build_root):
            return True
        if path.parent != path:
            pending.append(path.parent)
        if path.is_symlink():
            # resolve() alone erases an intermediate BUILD/redirect -> outside,
            # including when an external alias points to that redirect.
            pending.append(path.parent / path.readlink())
    return False


def make_package(opf_path, chapters):
    fields = book_metadata(opf_path)
    fields.setdefault("title", ["Untitled"])
    fields.setdefault("language", ["und"])
    if "identifier" not in fields:
        # Stable across rebuilds and relocations, even with a generic source OPF.
        digest = hashlib.sha256(Path(opf_path).read_bytes())
        for chapter in chapters:
            digest.update(hashlib.sha256(Path(chapter).read_bytes()).digest())
        fields["identifier"] = ["urn:sha256:" + digest.hexdigest()]

    package = ET.Element("package", {
        "xmlns": "http://www.idpf.org/2007/opf", "version": "3.0",
        "unique-identifier": "bookid", "xml:lang": fields["language"][0],
    })
    metadata = ET.SubElement(package, "metadata", {"xmlns:dc": "http://purl.org/dc/elements/1.1/"})
    for name, values in fields.items():
        for index, value in enumerate(values):
            entry = ET.SubElement(metadata, "dc:" + name)
            if name == "identifier" and index == 0:
                entry.set("id", "bookid")
            entry.text = value
    modified = ET.SubElement(metadata, "meta", property="dcterms:modified")
    modified.text = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return package


def write_navigation(directory, spine, ncx_path, language):
    """Build EPUB 3 navigation without replacing a publisher's own nav.xhtml."""
    path = directory / "nav.xhtml"
    suffix = 1
    while path.exists():
        path = directory / f"nav-{suffix}.xhtml"
        suffix += 1

    html = ET.Element("html", {
        "xmlns": "http://www.w3.org/1999/xhtml", "xmlns:epub": "http://www.idpf.org/2007/ops",
        "xml:lang": language,
    })
    ET.SubElement(ET.SubElement(html, "head"), "title").text = "Contents"
    nav = ET.SubElement(ET.SubElement(html, "body"), "nav", {"epub:type": "toc"})
    top = ET.SubElement(nav, "ol")
    chapters = [package_relative_path(item["href"]).as_posix() for item in spine]
    targets = set(chapters)
    parents = []
    for depth, label, href in build_outline(ncx_path):
        while parents and parents[-1][0] >= depth:
            parents.pop()
        try:
            ref = urlsplit(href)
            rel = posixpath.normpath(unquote(ref.path, errors="strict"))
        except ValueError:
            continue
        if ref.scheme or ref.netloc or rel not in targets:
            continue
        link = quote(rel, safe="/")
        if ref.fragment:
            link += "#" + quote(ref.fragment, safe="%")
        # Keep valid descendants of skipped points under their nearest valid parent.
        listing = top
        if parents:
            parent = parents[-1][1]
            listing = parent.find("ol")
            if listing is None:
                listing = ET.SubElement(parent, "ol")
        entry = ET.SubElement(listing, "li")
        ET.SubElement(entry, "a", href=link).text = label or Path(rel).stem
        parents.append((depth, entry))
    if not len(top):
        for rel in chapters:
            entry = ET.SubElement(top, "li")
            ET.SubElement(entry, "a", href=quote(rel, safe="/")).text = Path(rel).stem
    ET.indent(html)
    ET.ElementTree(html).write(path, encoding="utf-8", xml_declaration=True)
    return path.name


def verify_archive(path, expected):
    """Check the closed ZIP against the intended members before replacing a book."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        actual = set(names)
        if actual != expected or len(actual) != len(names):
            raise zipfile.BadZipFile(
                f"EPUB inventory mismatch: missing={sorted(expected - actual)}, "
                f"extra={sorted(actual - expected)}, duplicates={len(names) - len(actual)}"
            )
        first = archive.infolist()[0]
        if (first.filename != "mimetype" or first.compress_type != zipfile.ZIP_STORED
                or archive.read("mimetype") != b"application/epub+zip"):
            raise zipfile.BadZipFile("Invalid EPUB mimetype entry")
        # Streaming readback checks CRCs as well as content. A valid CRC alone
        # cannot detect a truncated or substituted file passed to the writer.
        for name in names:
            with archive.open(name) as member, (Path(BUILD) / name).open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    if member.read(len(chunk)) != chunk:
                        raise zipfile.BadZipFile(f"EPUB content mismatch: {name}")
                if member.read(1):
                    raise zipfile.BadZipFile(f"EPUB content mismatch: {name}")
        print("entries:", len(names))
        print("missing shipped files in zip:", len(expected - actual))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=EPUB_OUT)
    args = ap.parse_args()

    out_path = os.path.abspath(args.out)
    destination = Path(out_path)
    build_root = Path(BUILD).resolve()
    if output_uses_build(destination, build_root):
        raise ValueError("EPUB output must be outside the build directory.")

    # Never let staging cleanup delete captures or build files inside the source tree.
    source_oebps = Path(OEBPS).resolve()
    source_inputs = [Path(OEBPS), Path(OUT_ROOT) / "opf.xml", Path(OUT_ROOT) / "ncx.xml"]
    if build_root.is_relative_to(source_oebps) or any(
        output_uses_build(source.absolute(), build_root) for source in source_inputs
    ):
        raise ValueError("EPUB build directory must not overlap the source files.")

    # A publication can also destroy inputs without any staging overlap. Check
    # the directory entry being replaced as well as its final symlink target.
    output_entry = destination.parent.resolve() / destination.name
    if output_uses_build(destination, source_oebps) or any(
        output_entry == source.parent.resolve() / source.name
        or destination.resolve() == source.resolve()
        for source in source_inputs
    ):
        raise ValueError("EPUB output must not overlap the source files.")

    # A partial capture must not become a successful-looking, truncated EPUB.
    # Admit every source before clearing the previous build tree.
    manifest, spine = parse_opf(os.path.join(OUT_ROOT, "opf.xml"))
    if not spine:
        raise ValueError("Empty OPF spine: no chapters to package")
    captures = [(item, str(package_path(OEBPS, item["href"]))) for item in spine]
    missing = [item["href"] for item, source in captures if not os.path.isfile(source)]
    if missing:
        raise FileNotFoundError("Missing captured spine files:\n  " + "\n  ".join(missing))

    captured_files = source_inputs[1:] + [Path(path) for _, path in captures]
    if destination.exists() and any(
        source.exists() and destination.samefile(source) for source in captured_files
    ):
        raise ValueError("EPUB output must not alias a source file.")

    if os.path.lexists(BUILD):
        shutil.rmtree(BUILD)  # A failed cleanup must not mix books in staging.
    os.makedirs(os.path.join(BUILD, "META-INF"), exist_ok=True)
    os.makedirs(os.path.join(BUILD, "OEBPS"), exist_ok=True)

    print(f"spine items: {len(spine)}")

    # 1. copy + sanitize all xhtml
    build_oebps = os.path.join(BUILD, "OEBPS")
    xhtml_files = []
    for item, sp in captures:
        href = item["href"]
        with open(sp, encoding="utf-8") as source:
            html = source.read()
        html = sanitize(html)
        # EPUB xhtml must not contain absolute jigsaw URLs or vst chrome
        dp = str(package_path(build_oebps, href))
        os.makedirs(os.path.dirname(dp), exist_ok=True)
        with open(dp, "w", encoding="utf-8") as f:
            f.write(html)
        xhtml_files.append(dp)
    print(f"xhtml copied+sanitized: {len(xhtml_files)}")

    # 2. copy referenced and manifest assets preserving relative structure
    assets = collect_assets(xhtml_files, manifest)
    for a in sorted(assets):
        rel = os.path.relpath(a, OEBPS)
        dst = os.path.join(BUILD, "OEBPS", rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(a, dst)
    print(f"assets copied: {len(assets)}")

    # 3. write container.xml + mimetype
    with open(os.path.join(BUILD, "META-INF", "container.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
                '  <rootfiles>\n'
                '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
                '  </rootfiles>\n'
                '</container>\n')
    with open(os.path.join(BUILD, "mimetype"), "w", encoding="utf-8") as f:
        f.write("application/epub+zip")

    # 4. build content.opf with a manifest of all files we actually ship
    shipped = sorted(
        {package_relative_path(item["href"]).as_posix() for item in spine}
        | {Path(os.path.relpath(asset, OEBPS)).as_posix() for asset in assets}
    )
    reserved = {"content.opf", "toc.ncx"}.intersection(shipped)
    if reserved:
        raise ValueError(f"Captured files use reserved EPUB paths: {sorted(reserved)}")

    # Manifest media types are authoritative; URI extensions need not identify content.
    declared_types = {
        package_relative_path(href).as_posix(): declared_type
        for href, declared_type in manifest.values()
    }

    def media_type(rel):
        if rel in declared_types:
            return declared_types[rel]
        if rel.endswith(".xhtml"):
            return "application/xhtml+xml"
        if rel.endswith(".jpg") or rel.endswith(".jpeg"):
            return "image/jpeg"
        if rel.endswith(".png"):
            return "image/png"
        if rel.endswith(".gif"):
            return "image/gif"
        if rel.endswith(".svg"):
            return "image/svg+xml"
        if rel.endswith(".css"):
            return "text/css"
        if rel.endswith(".woff"):
            return "font/woff"
        if rel.endswith(".woff2"):
            return "font/woff2"
        if rel.endswith(".otf"):
            return "application/vnd.ms-opentype"
        if rel.endswith(".ttf"):
            return "font/ttf"
        if rel.endswith(".js"):
            return "application/javascript"
        if rel.endswith(".json"):
            return "application/json"
        return "application/octet-stream"

    package = make_package(Path(OUT_ROOT) / "opf.xml", xhtml_files)
    items = ET.SubElement(package, "manifest")
    ids = {}
    for i, rel in enumerate(shipped):
        ids[rel] = f"id{i:04d}"
        ET.SubElement(items, "item", {
            "id": ids[rel], "href": quote(rel, safe="/"), "media-type": media_type(rel),
        })
    ncx_rel = "toc.ncx"
    ET.SubElement(items, "item", {
        "id": "ncx", "href": ncx_rel, "media-type": "application/x-dtbncx+xml",
    })
    nav_rel = write_navigation(Path(build_oebps), spine, Path(OUT_ROOT) / "ncx.xml",
                               package.attrib["xml:lang"])
    ET.SubElement(items, "item", {
        "id": "nav", "href": nav_rel, "media-type": "application/xhtml+xml", "properties": "nav",
    })
    reading_order = ET.SubElement(package, "spine", toc="ncx")
    for item in spine:
        rel = package_relative_path(item["href"]).as_posix()
        ET.SubElement(reading_order, "itemref", idref=ids[rel])
    ET.indent(package)
    ET.ElementTree(package).write(Path(build_oebps) / "content.opf", encoding="utf-8",
                                  xml_declaration=True)

    # 5. copy NCX (with navPoints) — keep as-is
    with open(os.path.join(OUT_ROOT, "ncx.xml"), encoding="utf-8") as source:
        ncx = source.read()
    with open(os.path.join(BUILD, "OEBPS", "toc.ncx"), "w", encoding="utf-8") as f:
        f.write(ncx)

    # 6. Write beside the destination, then publish only after close/readback.
    # The private directory is on the same filesystem for atomic replacement.
    with tempfile.TemporaryDirectory(prefix=".epub-", dir=destination.parent) as staging:
        staged_output = os.path.join(staging, "book.epub")
        expected = {"mimetype", "META-INF/container.xml", "OEBPS/content.opf",
                    f"OEBPS/{ncx_rel}", f"OEBPS/{nav_rel}"}
        expected.update(f"OEBPS/{rel}" for rel in shipped)
        with zipfile.ZipFile(staged_output, "w") as z:
            z.write(Path(BUILD) / "mimetype", "mimetype", compress_type=zipfile.ZIP_STORED)
            for name in sorted(expected - {"mimetype"}):
                z.write(Path(BUILD) / name, name, compress_type=zipfile.ZIP_DEFLATED)
        verify_archive(staged_output, expected)
        os.replace(staged_output, out_path)
    print(f"\nWROTE {args.out}")

if __name__ == "__main__":
    main()
