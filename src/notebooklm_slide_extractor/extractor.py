"""PDF slide extraction for NotebookLM exports.

The module is deliberately small and dependency-light: ``pypdfium2`` renders
PDFs when available, and Poppler's ``pdftoppm`` is used as a fallback.  Both
produce ordinary PNG files, so the output works anywhere without a special
viewer.
"""

from __future__ import annotations

import html
import json
import math
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Sequence

from . import __version__

if TYPE_CHECKING:  # pragma: no cover - typing only
    from PIL import Image

DEFAULT_LONG_EDGE = 2400
MAX_LONG_EDGE = 12000
MAX_PAGE_PIXELS = 120_000_000
MAX_RENDER_SCALE = 32.0

Backend = Literal["auto", "pypdfium2", "pdftoppm"]


@dataclass
class PageInfo:
    """Details about one extracted PNG."""

    page: int
    file: str
    width: int
    height: int
    bytes: int

    def to_dict(self) -> dict[str, int | str]:
        return {
            "page": self.page,
            "file": self.file,
            "width": self.width,
            "height": self.height,
            "bytes": self.bytes,
        }


@dataclass
class ExtractResult:
    """Summary returned by :func:`extract_pdf`."""

    pdf: str
    output_dir: str
    backend: str
    pages: list[PageInfo] = field(default_factory=list)
    zip_path: str | None = None
    manifest_path: str | None = None
    gallery_path: str | None = None
    long_edge: int | None = None
    dpi: float | None = None

    def to_dict(self) -> dict:
        data: dict = {
            "pdf": self.pdf,
            "output_dir": self.output_dir,
            "backend": self.backend,
            "page_count": len(self.pages),
            "pages": [page.to_dict() for page in self.pages],
            "zip": self.zip_path,
            "manifest": self.manifest_path,
            "gallery": self.gallery_path,
        }
        if self.long_edge is not None:
            data["long_edge"] = self.long_edge
        if self.dpi is not None:
            data["dpi"] = self.dpi
        return data


def parse_page_spec(spec: str | None, total_pages: int) -> list[int]:
    """Turn a page specification into a de-duplicated list of 1-based pages.

    Accepted forms are ``None``/``all`` (every page), ``1-3,5``, ``4-`` (page
    four through the end), and ``-3`` (pages one through three).  Results keep
    the order in which pages first appear.
    """

    if not isinstance(total_pages, int) or isinstance(total_pages, bool):
        raise TypeError("total_pages must be an integer")
    if total_pages < 0:
        raise ValueError("total_pages must be zero or greater")

    if spec is None or not str(spec).strip() or str(spec).strip().lower() == "all":
        return list(range(1, total_pages + 1))

    pages: list[int] = []
    seen: set[int] = set()

    def add(page: int) -> None:
        if page not in seen:
            seen.add(page)
            pages.append(page)

    for raw_token in str(spec).split(","):
        token = raw_token.strip()
        if not token:
            raise ValueError(
                f"Invalid page specification {spec!r}: empty range near a comma."
            )

        range_match = re.fullmatch(r"(\d*)\s*-\s*(\d*)", token)
        if range_match:
            start_text, end_text = range_match.groups()
            if not start_text and not end_text:
                raise ValueError(f"Invalid page range {token!r}.")

            start = int(start_text) if start_text else 1
            end = int(end_text) if end_text else total_pages

            if start < 1 or end < 1:
                raise ValueError("Page numbers start at 1.")
            if start > end:
                raise ValueError(f"Page range {token!r} is reversed.")
            if end > total_pages:
                raise ValueError(
                    f"Page range {token!r} exceeds the document length "
                    f"({total_pages} page{'s' if total_pages != 1 else ''})."
                )
            for page in range(start, end + 1):
                add(page)
            continue

        if token.isdigit():
            page = int(token)
            if page < 1:
                raise ValueError("Page numbers start at 1.")
            if page > total_pages:
                raise ValueError(
                    f"Page {page} exceeds the document length "
                    f"({total_pages} page{'s' if total_pages != 1 else ''})."
                )
            add(page)
            continue

        raise ValueError(
            f"Invalid page specification {token!r}. Use forms like "
            "'1-3,5', '4-', or '-3'."
        )

    return pages


def _validate_pdf(pdf_path: str | Path) -> Path:
    pdf = Path(pdf_path).expanduser()
    if not pdf.exists():
        raise FileNotFoundError(f"PDF not found: {pdf}")
    if not pdf.is_file():
        raise ValueError(f"Not a file: {pdf}")
    if pdf.stat().st_size == 0:
        raise ValueError(f"PDF is empty: {pdf.name}")
    return pdf


def _to_rgb_white(image: "Image.Image") -> "Image.Image":
    """Flatten transparency onto white to avoid dark checkerboard backgrounds."""

    from PIL import Image

    if "transparency" in image.info:
        image = image.convert("RGBA")
    if image.mode == "RGB":
        return image
    if image.mode in {"RGBA", "LA", "PA"}:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def _pixels_for_page(
    width_pt: float,
    height_pt: float,
    *,
    long_edge: int | None,
    dpi: float | None,
) -> tuple[float, int, int]:
    """Return ``(scale, width_px, height_px)`` while guarding against OOM."""

    longest = max(float(width_pt), float(height_pt))
    if longest <= 0:
        raise ValueError("PDF page has an invalid size.")

    if dpi is not None:
        scale = float(dpi) / 72.0
    else:
        if long_edge is None:
            raise ValueError("Either long_edge or dpi must be provided.")
        scale = float(long_edge) / longest

    if scale <= 0:
        raise ValueError("Rendering scale must be positive.")
    if scale > MAX_RENDER_SCALE:
        scale = MAX_RENDER_SCALE

    width_px = max(1, int(math.ceil(width_pt * scale)))
    height_px = max(1, int(math.ceil(height_pt * scale)))
    if width_px * height_px > MAX_PAGE_PIXELS:
        raise ValueError(
            f"Requested resolution is too large for a {width_pt:.0f}x"
            f"{height_pt:.0f} pt page ({width_px}x{height_px} px). "
            "Use a smaller --long-edge or --dpi."
        )
    return scale, width_px, height_px


def _slide_name(index: int, total: int) -> str:
    width = max(2, len(str(max(1, total))))
    return f"slide-{index:0{width}d}.png"


def _contiguous_runs(pages: Sequence[int]) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    for page in pages:
        if runs and page == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], page)
        else:
            runs.append((page, page))
    return runs


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


def _render_pypdfium2(
    pdf: Path,
    output_dir: Path,
    pages: Sequence[int],
    *,
    long_edge: int | None,
    dpi: float | None,
) -> list[PageInfo]:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RuntimeError(
            "The pypdfium2 backend is not installed. Install pypdfium2 or use "
            "--backend pdftoppm."
        ) from exc
    try:
        from PIL import Image  # noqa: F401
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RuntimeError(
            "Pillow is required by the pypdfium2 backend. Install pillow."
        ) from exc

    try:
        document = pdfium.PdfDocument(str(pdf))
    except Exception as exc:
        raise ValueError(
            f"Could not open PDF {pdf.name!r}. The file may be corrupt or "
            "password-protected."
        ) from exc

    page_infos: list[PageInfo] = []
    try:
        total_pages = len(document)
        if total_pages == 0:
            raise ValueError(f"PDF has no pages: {pdf.name}")

        for index, page_number in enumerate(pages, start=1):
            page = document[page_number - 1]
            try:
                try:
                    width_pt, height_pt = page.get_size()
                    scale, expected_width, expected_height = _pixels_for_page(
                        width_pt, height_pt, long_edge=long_edge, dpi=dpi
                    )
                    bitmap = page.render(scale=scale)
                except ValueError:
                    raise
                except Exception as exc:
                    raise ValueError(
                        f"Failed to render page {page_number}: {exc}"
                    ) from exc
                try:
                    image = _to_rgb_white(bitmap.to_pil())
                    # Rotated pages may legally swap width and height.  Compare
                    # the sorted dimensions so harmless rotation is accepted
                    # while a genuinely wrong geometry still fails.
                    actual = sorted(image.size)
                    expected = sorted((expected_width, expected_height))
                    if (
                        abs(actual[0] - expected[0]) > 2
                        or abs(actual[1] - expected[1]) > 2
                    ):
                        raise ValueError(
                            f"Unexpected render size for page {page_number}: "
                            f"{image.width}x{image.height} px."
                        )
                    filename = _slide_name(index, len(pages))
                    destination = output_dir / filename
                    image.save(destination, format="PNG", optimize=True)
                finally:
                    try:
                        bitmap.close()
                    except Exception:
                        pass
                page_infos.append(
                    PageInfo(
                        page=page_number,
                        file=filename,
                        width=image.width,
                        height=image.height,
                        bytes=destination.stat().st_size,
                    )
                )
            finally:
                try:
                    page.close()
                except Exception:
                    pass
    finally:
        try:
            document.close()
        except Exception:
            pass

    return page_infos


def _pdftoppm_page_count(pdf: Path) -> int:
    pdfinfo = shutil.which("pdfinfo")
    if not pdfinfo:
        raise RuntimeError(
            "The pdftoppm backend needs Poppler's pdfinfo to count pages. "
            "Install poppler-utils or install pypdfium2."
        )
    completed = subprocess.run(
        [pdfinfo, str(pdf)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise ValueError(
            f"Could not read PDF {pdf.name!r}. The file may be corrupt or "
            "password-protected."
        )
    match = re.search(r"^Pages:\s+(\d+)\s*$", completed.stdout, re.MULTILINE)
    if not match:
        raise ValueError(f"Could not determine the page count of {pdf.name!r}.")
    return int(match.group(1))


def _render_pdftoppm(
    pdf: Path,
    output_dir: Path,
    pages: Sequence[int],
    *,
    total_pages: int,
    long_edge: int | None,
    dpi: float | None,
) -> list[PageInfo]:
    executable = shutil.which("pdftoppm")
    if not executable:
        raise RuntimeError(
            "pdftoppm was not found. Install poppler-utils or use the "
            "pypdfium2 backend."
        )

    rendered: dict[int, Path] = {}
    with tempfile.TemporaryDirectory(prefix="notebooklm-slides-pdftoppm-") as temp:
        temp_dir = Path(temp)
        for run_number, (first, last) in enumerate(_contiguous_runs(pages)):
            prefix = temp_dir / f"run{run_number:04d}"
            command = [executable, "-png"]
            if dpi is not None:
                command += ["-r", f"{float(dpi):g}"]
            elif long_edge is not None:
                command += ["-scale-to", str(int(long_edge))]
            command += ["-f", str(first), "-l", str(last), str(pdf), str(prefix)]

            completed = subprocess.run(
                command, capture_output=True, text=True, check=False
            )
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "").strip()
                if len(detail) > 400:
                    detail = detail[:400] + "..."
                raise ValueError(
                    f"pdftoppm failed for pages {first}-{last}"
                    + (f": {detail}" if detail else ".")
                )

            for candidate in sorted(temp_dir.glob(f"{prefix.name}-*.png")):
                match = re.search(r"-(\d+)\.png$", candidate.name)
                if match:
                    rendered[int(match.group(1))] = candidate

        try:
            from PIL import Image
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise RuntimeError(
                "Pillow is required to finish pdftoppm output. Install pillow."
            ) from exc

        page_infos: list[PageInfo] = []
        for index, page_number in enumerate(pages, start=1):
            if page_number not in rendered:
                raise ValueError(f"pdftoppm did not produce page {page_number}.")
            filename = _slide_name(index, len(pages))
            destination = output_dir / filename
            with Image.open(rendered[page_number]) as image:
                image.load()
                clean = _to_rgb_white(image)
                clean.save(destination, format="PNG", optimize=True)
                width, height = clean.size
            page_infos.append(
                PageInfo(
                    page=page_number,
                    file=filename,
                    width=width,
                    height=height,
                    bytes=destination.stat().st_size,
                )
            )

    return page_infos


def _write_manifest(
    pdf: Path,
    output_dir: Path,
    backend: str,
    page_infos: Sequence[PageInfo],
    selected_pages: Sequence[int],
    total_pages: int,
    *,
    long_edge: int | None,
    dpi: float | None,
    zip_path: Path | None,
    gallery_path: Path | None,
) -> Path:
    manifest = {
        "generator": "notebooklm-slide-extractor",
        "version": __version__,
        "source": pdf.name,
        "backend": backend,
        "page_count": len(page_infos),
        "document_pages": total_pages,
        "selected_pages": list(selected_pages),
        "long_edge": long_edge,
        "dpi": dpi,
        "pages": [page.to_dict() for page in page_infos],
        "zip": zip_path.name if zip_path else None,
        "gallery": gallery_path.name if gallery_path else None,
    }
    destination = output_dir / "manifest.json"
    destination.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return destination


def _write_gallery(
    pdf: Path,
    output_dir: Path,
    page_infos: Sequence[PageInfo],
    *,
    zip_name: str | None,
) -> Path:
    title = f"{pdf.name} - Slide Gallery"
    cards: list[str] = []
    for info in page_infos:
        filename = html.escape(info.file, quote=True)
        label = html.escape(f"Page {info.page}", quote=True)
        size = html.escape(_human_size(info.bytes), quote=True)
        cards.append(
            f"""        <figure class="card">
          <button class="thumb" type="button" data-lightbox aria-label="Open {label}">
            <img src="{filename}" alt="{label}" width="{info.width}" height="{info.height}" loading="lazy">
          </button>
          <figcaption>
            <span class="name">{label}</span>
            <span class="meta">{info.width} &times; {info.height} px &middot; {size}</span>
            <a class="download" href="{filename}" download="{filename}">Download PNG</a>
          </figcaption>
        </figure>"""
        )

    zip_link = ""
    if zip_name:
        escaped_zip = html.escape(zip_name, quote=True)
        zip_link = (
            f'<a class="zip" href="{escaped_zip}" download="{escaped_zip}">'
            "Download all as ZIP</a>"
        )

    document = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>{html.escape(title)}</title>
  <style>
    :root {{
      color-scheme: light dark;
      --bg: #f6f7f9;
      --surface: #ffffff;
      --text: #191b1f;
      --muted: #63676e;
      --line: #e3e6ea;
      --accent: #1f6feb;
      --accent-fg: #ffffff;
      --shadow: 0 8px 28px rgba(20, 25, 35, 0.10);
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #101216;
        --surface: #181b21;
        --text: #eef0f3;
        --muted: #9aa1ab;
        --line: #2a2f38;
        --accent: #78a9ff;
        --accent-fg: #0b1322;
        --shadow: 0 8px 28px rgba(0, 0, 0, 0.35);
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font: 15px/1.5 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }}
    header {{
      max-width: 1180px;
      margin: 0 auto;
      padding: 36px 24px 18px;
      display: flex;
      flex-wrap: wrap;
      gap: 12px 24px;
      align-items: end;
      justify-content: space-between;
    }}
    h1 {{ margin: 0; font-size: clamp(22px, 3vw, 32px); letter-spacing: -0.02em; }}
    p.sub {{ margin: 6px 0 0; color: var(--muted); }}
    a.zip {{
      display: inline-block;
      padding: 10px 16px;
      border-radius: 999px;
      background: var(--accent);
      color: var(--accent-fg);
      text-decoration: none;
      font-weight: 600;
    }}
    main {{
      max-width: 1180px;
      margin: 0 auto;
      padding: 8px 24px 64px;
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
      gap: 20px;
    }}
    .card {{
      margin: 0;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 14px;
      overflow: hidden;
      box-shadow: var(--shadow);
    }}
    .thumb {{
      display: block;
      width: 100%;
      padding: 0;
      border: 0;
      background: #fff;
      cursor: zoom-in;
    }}
    .thumb img {{ display: block; width: 100%; height: auto; }}
    figcaption {{ padding: 12px 14px 14px; display: grid; gap: 3px; }}
    .name {{ font-weight: 650; }}
    .meta {{ color: var(--muted); font-size: 13px; }}
    .download {{ color: var(--accent); font-size: 13px; text-decoration: none; }}
    .download:hover {{ text-decoration: underline; }}
    #lightbox {{
      position: fixed;
      inset: 0;
      z-index: 10;
      display: none;
      place-items: center;
      padding: 28px;
      background: rgba(8, 10, 14, 0.88);
      cursor: zoom-out;
    }}
    #lightbox.open {{ display: grid; }}
    #lightbox img {{
      max-width: 100%;
      max-height: calc(100vh - 56px);
      border-radius: 8px;
      box-shadow: 0 20px 70px rgba(0, 0, 0, 0.5);
    }}
    footer {{ max-width: 1180px; margin: 0 auto; padding: 0 24px 40px; color: var(--muted); font-size: 13px; }}
  </style>
</head>
<body>
  <header>
    <div>
      <h1>{html.escape(pdf.name)}</h1>
      <p class="sub">{len(page_infos)} page{'s' if len(page_infos) != 1 else ''} &middot; offline gallery</p>
    </div>
    {zip_link}
  </header>
  <main>
{chr(10).join(cards)}
  </main>
  <footer>Generated locally by notebooklm-slide-extractor. No network requests, fonts, or scripts are loaded from the internet.</footer>
  <div id="lightbox" role="dialog" aria-modal="true" aria-label="Slide preview">
    <img alt="">
  </div>
  <script>
    (function () {{
      const overlay = document.getElementById('lightbox');
      const preview = overlay.querySelector('img');
      document.querySelectorAll('[data-lightbox]').forEach(function (button) {{
        button.addEventListener('click', function () {{
          const image = button.querySelector('img');
          preview.src = image.src;
          preview.alt = image.alt;
          overlay.classList.add('open');
        }});
      }});
      overlay.addEventListener('click', function () {{
        overlay.classList.remove('open');
        preview.removeAttribute('src');
      }});
      document.addEventListener('keydown', function (event) {{
        if (event.key === 'Escape') {{
          overlay.classList.remove('open');
          preview.removeAttribute('src');
        }}
      }});
    }})();
  </script>
</body>
</html>
"""
    destination = output_dir / "gallery.html"
    destination.write_text(document, encoding="utf-8")
    return destination


def extract_pdf(
    pdf_path: str | Path,
    output_dir: str | Path | None = None,
    *,
    pages: str | None = None,
    long_edge: int | None = DEFAULT_LONG_EDGE,
    dpi: float | None = None,
    backend: Backend = "auto",
    make_zip: bool = False,
    manifest: bool = False,
    gallery: bool = False,
) -> ExtractResult:
    """Render selected PDF pages to PNG files.

    ``dpi`` overrides ``long_edge``.  By default each page's longest edge is
    scaled to 2400 pixels.  The output directory is created if needed.
    """

    pdf = _validate_pdf(pdf_path)
    if backend not in {"auto", "pypdfium2", "pdftoppm"}:
        raise ValueError(
            "backend must be one of 'auto', 'pypdfium2', or 'pdftoppm'."
        )
    if dpi is not None:
        if float(dpi) <= 0:
            raise ValueError("dpi must be greater than zero.")
        if float(dpi) > 2400:
            raise ValueError("dpi must be 2400 or lower.")
        resolved_long_edge = None
    else:
        if long_edge is None:
            long_edge = DEFAULT_LONG_EDGE
        long_edge = int(long_edge)
        if long_edge < 32:
            raise ValueError("long_edge must be at least 32 pixels.")
        if long_edge > MAX_LONG_EDGE:
            raise ValueError(
                f"long_edge must be {MAX_LONG_EDGE} pixels or lower."
            )
        resolved_long_edge = long_edge

    if output_dir is None:
        output_dir = Path.cwd() / f"{pdf.stem}-slides"
    output = Path(output_dir).expanduser()
    output.mkdir(parents=True, exist_ok=True)

    chosen_backend = backend
    if chosen_backend == "auto":
        try:
            import pypdfium2  # noqa: F401

            chosen_backend = "pypdfium2"
        except ImportError:
            chosen_backend = "pdftoppm"

    if chosen_backend == "pypdfium2":
        total_pages = _pypdfium2_page_count(pdf)
        selected_pages = parse_page_spec(pages, total_pages)
        if not selected_pages:
            raise ValueError(f"PDF has no pages: {pdf.name}")
        page_infos = _render_pypdfium2(
            pdf,
            output,
            selected_pages,
            long_edge=resolved_long_edge,
            dpi=dpi,
        )
    else:
        total_pages = _pdftoppm_page_count(pdf)
        selected_pages = parse_page_spec(pages, total_pages)
        if not selected_pages:
            raise ValueError(f"PDF has no pages: {pdf.name}")
        page_infos = _render_pdftoppm(
            pdf,
            output,
            selected_pages,
            total_pages=total_pages,
            long_edge=resolved_long_edge,
            dpi=dpi,
        )

    zip_path: Path | None = None
    if make_zip:
        zip_path = output / f"{pdf.stem}-slides.zip"
        with zipfile.ZipFile(
            zip_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for info in page_infos:
                archive.write(output / info.file, arcname=info.file)

    manifest_path: Path | None = None
    gallery_path: Path | None = None
    if gallery:
        gallery_path = _write_gallery(
            pdf, output, page_infos, zip_name=zip_path.name if zip_path else None
        )
    if manifest:
        manifest_path = _write_manifest(
            pdf,
            output,
            chosen_backend,
            page_infos,
            selected_pages,
            total_pages,
            long_edge=resolved_long_edge,
            dpi=dpi,
            zip_path=zip_path,
            gallery_path=gallery_path,
        )

    return ExtractResult(
        pdf=str(pdf),
        output_dir=str(output),
        backend=chosen_backend,
        pages=page_infos,
        zip_path=str(zip_path) if zip_path else None,
        manifest_path=str(manifest_path) if manifest_path else None,
        gallery_path=str(gallery_path) if gallery_path else None,
        long_edge=resolved_long_edge,
        dpi=dpi,
    )


def _pypdfium2_page_count(pdf: Path) -> int:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise RuntimeError(
            "The pypdfium2 backend is not installed. Install pypdfium2 or use "
            "--backend pdftoppm."
        ) from exc
    try:
        document = pdfium.PdfDocument(str(pdf))
    except Exception as exc:
        raise ValueError(
            f"Could not open PDF {pdf.name!r}. The file may be corrupt or "
            "password-protected."
        ) from exc
    try:
        count = len(document)
    finally:
        document.close()
    if count == 0:
        raise ValueError(f"PDF has no pages: {pdf.name}")
    return count


# A small, discoverable alias for callers that prefer the shorter spelling.
extract = extract_pdf


__all__ = [
    "DEFAULT_LONG_EDGE",
    "ExtractResult",
    "PageInfo",
    "extract",
    "extract_pdf",
    "parse_page_spec",
]
