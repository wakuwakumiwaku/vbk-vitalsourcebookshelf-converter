# vbk-vitalsourcebookshelf-converter
# vbk vitalsource bookshelf to epub converter 

Converts ebooks from the ClinicalKey Student / VitalSource Bookshelf web
reader into a clean, offline EPUB (and optionally a PDF).

If you have a book in your ClinicalKey Student library, you can read it in
the browser — but the underlying `.vbk` file is a proprietary, license-bound
format that no generic reader can open. This project captures what the
official web reader actually displays (text and figures) and repackages it
into a standard EPUB3 you can open anywhere, offline.

The result is the digital equivalent of screenshotting every page and
rebuilding a document — except the text layer stays real text and the images
stay at full resolution.

> Use this only for books you are personally licensed to read (e.g. through
> your institution's ClinicalKey Student access). Keep the output for your
> own study use. The `.vbk` file itself is never modified or decrypted.

---

## What you get

- A complete **EPUB3** (reflowable — the reading app decides pagination)
- All chapters in the publisher's reading order
- All figures at original resolution (no resizing, no re-encoding)
- A clickable table of contents (from the publisher's NCX)
- Optionally, a print-approximating **PDF** (170×240 mm, compact typography)

---

## What you need

- Python 3.10+
  - `pip install websocket-client pypdf pillow`
- A Chromium/Chrome browser (any recent build)
- A logged-in ClinicalKey Student session with the book in your library

---

## Step-by-step

### 1. Start the browser with remote debugging

```bash
chromium --remote-debugging-port=9224 \
         --user-data-dir=~/.local/share/clinicalkey-profile \
         --remote-allow-origins=http://127.0.0.1:9224 \
         "https://www.clinicalkey.com/student/content/toc/<TOC-ID>"
```

Log in to ClinicalKey Student and open the book. The reader tab URL looks
like this:

```
https://clinicalkeymeded.elsevier.com/reader/books/<ISBN>/epubcfi/6/2[...]!/4/2
```

### 2. Configure the scripts

Open each script and set the two values at the top:

```python
BOOK_ID   = "<ISBN>"          # the book's ISBN / bookshelf id
OUT_ROOT  = "<your work dir>" # where the captured files go
```

### 3. Fetch the publisher's manifest

The book's spine (reading order) and table of contents are served to your
logged-in session. From the reader's content frame, fetch these two files
and save them into `OUT_ROOT`:

```
https://jigsaw.elsevier.com/books/<ISBN>/epub/OEBPS/content.opf   -> opf.xml
https://jigsaw.elsevier.com/books/<ISBN>/epub/OEBPS/toc.ncx       -> ncx.xml
```

(Any same-origin fetch from the content frame works — the session cookies
make it authorized.)

### 4. Walk the spine

```bash
python3 walk_spine.py
```

This navigates the reader through every chapter and saves the rendered
XHTML. It is resumable: run it again to pick up where it left off.

### 5. Mirror the assets

```bash
python3 mirror_assets.py
```

Downloads all images, CSS, and fonts used by the book — byte-identical
copies, full resolution.

### 6. Build the EPUB

```bash
python3 build_epub.py
```

Produces `Neuroanatomie_9._Auflage_Trepel_offline.epub` (or whatever you
set as `EPUB_OUT`). Open it in any EPUB reader — Calibre, KOReader, Apple
Books, Tolino, the VitalSource Bookshelf app itself, etc.

Library metadata comes from the source OPF, including its primary identifier,
creators, title, language, date and publisher. Missing titles and languages
fall back to `Untitled` and `und`. Without a source identifier the builder
uses a digest of the OPF and sanitized chapters, not a sample book's ISBN.

Archive writing is staged beside the destination. Only a completed archive
replaces the output, using an atomic rename after ZIP close and readback.
Write, readback or replacement errors leave an existing EPUB untouched and
remove the temporary archive. A failed first build leaves no partial output.
Keep `--out` outside the source `OEBPS` tree and separate from `opf.xml`,
`ncx.xml` and captured chapters. Aliases of those inputs are rejected too.
The output must be outside `BUILD` and must not depend on entries within it,
including directory or file symlinks that lead out of the build tree and
external aliases that traverse those links. Overlapping paths are rejected
before the build directory is cleared. Empty spines are rejected. Before
publication the builder checks the exact ZIP inventory, the first uncompressed
`mimetype` entry and each member's bytes against staging. This catches missing,
extra, duplicate or corrupt entries, but is not a full EPUB conformance check.

Every declared OPF spine `itemref` must have an `idref` that resolves to a
manifest item with an href and media type. Missing/empty or unresolved idrefs
raise `ValueError` with the zero-based spine index instead of silently dropping
chapters. This applies to XML and rendered-HTML OPF captures. Rejection happens
before build cleanup or output replacement, preserving any previous build and
EPUB. Correct or recapture the OPF and retry; existing chapter captures are not
modified.

### 7. (Optional) Build a PDF instead / as well

```bash
python3 build_pdf.py
python3 merge_pdf.py
```

Prints each chapter with headless Chromium and merges them into one PDF with
bookmarks.

---

## Scripts

| Script | What it does |
|---|---|
| `cdp_helper.py` | Minimal Chrome DevTools Protocol client used by the others |
| `walk_spine.py` | Steps through every chapter in the reader, saves the rendered XHTML |
| `mirror_assets.py` | Downloads all images / CSS / fonts at original quality |
| `sanitize_xhtml.py` | Cleans reader-specific markup out of the captured chapters |
| `build_epub.py` | Packages everything into an EPUB3 |
| `build_pdf.py` | Prints chapters to PDF via Chromium |
| `merge_pdf.py` | Merges the PDF parts and adds the table of contents |

---

## How it works

The reader is a web app whose innermost frame contains the decrypted,
rendered book. Fetching the raw chapter URLs directly returns ciphertext —
only the rendered frame holds the actual text. So the scripts:

1. navigate the reader to each chapter (spine item) via its `epubcfi` URL,
2. read the rendered DOM (text + image references),
3. download the images through the logged-in session,
4. strip reader-specific scripts and styles,
5. package the result as a standard EPUB.

Two things to know if something looks off:

- **Wait for content, not just the URL.** The reader swaps the frame URL
  immediately, then injects the text a moment later. The scripts poll until
  real content is present — this is why `walk_spine.py` takes a few seconds
  per chapter.
- **Page counts differ from the print edition.** The EPUB is reflowable: it
  has no fixed pages, so the reading app decides. The printed page count
  only exists in the typeset edition.

---

## Notes

- The captured HTML contains a hidden print-blocking style ("use the
  application to print"). `sanitize_xhtml.py` removes it — if you ever print
  a raw capture, this is why you get a single page with that message.
- Empty divs with `id` or `xml:id` are preserved during cleanup, even without
  visible content: chapter links and NCX entries may target those fragments.
- EPUB 3 readers get a navigation document built from local NCX entries,
  including nested sections and fragment links. If none point to captured
  chapters, the contents list uses filenames in spine order. The publisher's
  `toc.ncx` remains available to older readers.
- All scripts are resumable and skip work that is already done, so
  interrupted runs can simply be restarted.

### PDF output publication

`merge_pdf.py` stages the completed PDF beside its destination and replaces
the output only after the write stream closes successfully. Write and rename
errors propagate, remove staging files, and preserve an existing output; a
failed first write leaves no partial PDF. Destination symlinks are followed
and existing target permission bits are preserved. Replacement is atomic
per path, not a power-loss durability guarantee; other hardlinks keep the
old inode. This does not validate completeness of the selected chapter set.

### Unique OPF manifest identifiers

OPF manifest IDs must be unique, in both XML and rendered-HTML captures.
`parse_opf()` raises `ValueError` naming a duplicate rather than silently
redirecting spine references to the last item. Identical duplicate entries
and duplicates with missing metadata are rejected too. Distinct IDs that
reference the same package file remain supported.

### Complete PDF merges

`merge_pdf.py` refuses an empty spine, missing per-spine PDF files, and PDF
parts with no pages. Missing parts are listed before the merge is rejected;
an existing output is not replaced. Valid small PDF parts are accepted based
on their pages, not a file-size threshold. Rebuild missing parts before retrying.
