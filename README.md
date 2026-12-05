# notebooklm-slide-extractor

Split NotebookLM PDF slide decks and infographics into high-resolution,
per-page PNGs — plus an optional ZIP, a JSON manifest, and a fully offline
gallery. Everything runs on your own computer.

> **Unofficial helper disclaimer:** This project is not affiliated with,
> endorsed by, or sponsored by Google or NotebookLM. NotebookLM is a trademark
> of Google LLC. This is an independent utility for PDFs you already have.

## Why this exists

NotebookLM can export a slide deck or infographic as a PDF. That PDF is often
exactly what you want — except every slide is trapped in one file. This tool
turns each page into a clean PNG at the resolution you choose, so you can drop
individual slides into docs, chats, blog posts, or social posts without
screenshotting them one by one.

- **100% local.** No cloud service, no account, and no upload.
- **Zero telemetry, zero watermarks, no API keys.**
- **Two rendering backends.** `pypdfium2` by default, or Poppler's
  `pdftoppm` if that is what you already have.
- **Python CLI and a localhost web UI.** The browser interface is served from
  `127.0.0.1` by Python's standard library; there is no CDN, no external font,
  and no third-party JavaScript. (Prefer not to install Python? There is also a
  free, zero-upload Chrome extension — [Unraster: PDF Slide Splitter & Image to
  PPTX (v0.2.0)](https://chromewebstore.google.com/detail/unraster-pdf-slide-splitt/gdfminncknendhagkngepkgbijnicahh) — that splits slide PDFs locally in your browser with bundled `pdfjs-dist`.)
- **Practical output.** Individual PNGs, a ZIP, a manifest with dimensions and
  byte sizes, and an offline `gallery.html` with a lightbox.
- **Transparent PDFs are flattened onto white,** so slides with alpha do not
  turn into a dark checkerboard.

## Install

Requires Python 3.10 or newer.

```bash
# From PyPI, once published
pip install notebooklm-slide-extractor

# Or run it without a permanent install
uvx --from notebooklm-slide-extractor notebooklm-slides deck.pdf -o ./slides --zip

# From a clone (editable development install)
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

The default backend uses [`pypdfium2`](https://pypi.org/project/pypdfium2/),
which is installed as a dependency. If you prefer Poppler, install
`poppler-utils` and pass `--backend pdftoppm`.

## Quick start

```bash
# Split every page at 2400 px on the long edge
notebooklm-slides deck.pdf -o ./slides

# Add a ZIP, manifest, and offline gallery
notebooklm-slides deck.pdf -o ./slides --zip --manifest --gallery

# Only pages 1–5 and 8, at 3200 px
notebooklm-slides deck.pdf --pages "1-5,8" --long-edge 3200

# Fixed DPI instead of a target long edge
notebooklm-slides deck.pdf --dpi 300

# Machine-readable summary
notebooklm-slides deck.pdf --zip --json

# Start the local browser UI (opens http://127.0.0.1:8765/)
notebooklm-slides --ui
notebooklm-slides --ui --port 8765 --no-open
```

Output looks like this:

```text
slides/
  slide-01.png
  slide-02.png
  slide-03.png
  deck-slides.zip       # with --zip
  manifest.json         # with --manifest
  gallery.html          # with --gallery
```

Page specs use 1-based numbers and can be combined:

| Spec | Meaning |
| --- | --- |
| `all` or omitted | Every page |
| `1-3,5` | Pages 1, 2, 3, and 5 |
| `4-` | Page 4 through the last page |
| `-3` | Pages 1 through 3 |
| `3,1,3` | Pages 3 and 1, de-duplicated, in that order |

## CLI options

| Option | Description |
| --- | --- |
| `DECK.pdf` | Input PDF. Required unless you use `--ui`. |
| `-o, --output DIR` | Output directory. Default: `./<deck>-slides`. |
| `--pages SPEC` | Pages to render. Default: all pages. |
| `--long-edge PX` | Longest edge of each PNG. Default: `2400`. |
| `--dpi DPI` | Fixed DPI, overriding `--long-edge`. |
| `--backend {auto,pypdfium2,pdftoppm}` | Renderer. `auto` prefers `pypdfium2`. |
| `--zip` | Write `<deck>-slides.zip` (PNG files only). |
| `--manifest` | Write `manifest.json` with dimensions and byte sizes. |
| `--gallery` | Write an offline `gallery.html` with thumbnails and a lightbox. |
| `--json` | Print a JSON summary to stdout. |
| `-q, --quiet` | Suppress the human-readable summary. |
| `--ui` | Start the local web interface. |
| `--port PORT` | Port for `--ui`. Default: `8765`; `0` picks a free port. |
| `--no-open` | Do not open a browser automatically with `--ui`. |
| `--version` | Print the version. |

## Local web UI

```bash
notebooklm-slides --ui
```

The server binds only to `127.0.0.1`. Upload a PDF by drag-and-drop or file
picker, choose `1600`, `2400`, or `3200` px, optionally enter a page range, and
extract. The page shows thumbnails with dimensions and file sizes, per-slide
checkboxes, individual PNG downloads, and a one-click ZIP.

Implementation notes:

- Standard library only: `http.server`, `email.parser`, `urllib.parse`,
  `zipfile`, `json`. No `cgi` module (it was removed in newer Python versions).
- Uploads are capped at 150 MB, filenames are reduced with `Path(name).name`,
  and download routes validate both the hex job id and the requested filename
  against a whitelist.
- The front end inserts all server-provided names with `textContent`, not HTML.
- Uploaded source PDFs are deleted after processing. Rendered output lives in
  a per-job temporary directory for the life of the server process.

## How rendering works

`pypdfium2` opens the PDF, reads each page's point size, and computes a scale
factor so the longest edge lands at `--long-edge`. A pixel-count guard rejects
requests that would allocate an unreasonable bitmap. Pages are flattened onto
white when they contain alpha and saved as lossless PNG.

With `--backend pdftoppm`, the tool calls Poppler's `pdftoppm -png` (using
`-scale-to` or `-r`), then normalizes page names to `slide-01.png`,
`slide-02.png`, and so on. If `pypdfium2` is not installed, `auto` selects
`pdftoppm` automatically.

## PNG splitting vs. editable PowerPoint: an honest comparison

NotebookLM exports flat pages. Splitting the PDF is the right, lossless step
if you want to **view, cite, archive, or share** those pages. It is not the
same task as rebuilding the content as editable PowerPoint objects.

| You need… | Local PDF-to-PNG splitting (this tool, browser splitters) | Turning slides into an editable `.pptx` |
| --- | --- | --- |
| A quick, sharp image of each slide | Yes — this is exactly the use case | Also possible, but more machinery than needed |
| Static viewing, embedding, or social sharing | Yes — PNG is universal and lossless | Usually export back to an image anyway |
| Original layout preserved pixel-for-pixel | Yes | Rebuilt text and shapes can shift slightly |
| Edit a typo, number, or chart inside PowerPoint | No — text in a PNG is pixels | Yes, if text boxes and vector shapes are reconstructed |
| Keep everything offline and simple | Yes — no account, API key, or upload | Depends on the approach |
| Reduce manual screenshotting | Yes | Yes, with a different output format |

If your goal is the right-hand column — native editable text boxes and vector
shapes in a `.pptx` — a PDF-to-PNG splitter is the wrong tool, and that is worth
saying plainly. A public five-solution benchmark of NotebookLM-to-PowerPoint
approaches is available at
[unraster.ai/notebooklm-ppt-benchmark](https://unraster.ai/notebooklm-ppt-benchmark),
and the broader project is at [unraster.ai](https://unraster.ai). If you prefer
splitting PDFs inside Chrome without installing Python (or right-clicking any
web image to open it on Unraster), the companion Chrome extension is available on
the Chrome Web Store:
[Unraster: PDF Slide Splitter & Image to PPTX (v0.2.0)](https://chromewebstore.google.com/detail/unraster-pdf-slide-splitt/gdfminncknendhagkngepkgbijnicahh).
It is useful context for choosing an editable-PowerPoint workflow; the PNG
splitter in this repository stays deliberately focused on flat, high-quality
images.

## Limitations

- PDF input only. This is not an OCR tool, and scanned pages are rendered as
  images of scanned pages.
- No `.pptx` export, no vector reconstruction, and no editing of slide text.
- Password-protected PDFs are rejected with an error.
- Very large decks at very high resolutions can be memory-hungry; the pixel
  guard will ask you to lower `--long-edge` or `--dpi`.
- The web UI is a local convenience, not a hardened multi-user server. Do not
  expose it to a network.

## Development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

The test suite generates its own multi-page PDFs with Pillow, so no binary
fixtures are checked into the repository.

## License

MIT — see [LICENSE](LICENSE). Copyright 2026 Unraster Contributors.
