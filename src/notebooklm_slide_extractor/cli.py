"""Command-line interface for notebooklm-slide-extractor."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .extractor import DEFAULT_LONG_EDGE, extract_pdf
from .server import DEFAULT_PORT, run_server


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="notebooklm-slides",
        description=(
            "Split NotebookLM PDF slides or infographics into high-resolution "
            "PNGs, a ZIP, and an offline gallery. Runs entirely on your computer."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  notebooklm-slides deck.pdf -o ./slides --zip --gallery\n"
            "  notebooklm-slides deck.pdf --pages 1-5 --long-edge 2400\n"
            "  notebooklm-slides --ui\n"
            "  notebooklm-slides --ui --port 8765 --no-open\n"
        ),
    )
    parser.add_argument(
        "pdf",
        nargs="?",
        metavar="DECK.pdf",
        help="PDF exported from NotebookLM (or any PDF).",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="DIR",
        help="Output directory (default: ./<deck>-slides).",
    )
    parser.add_argument(
        "--pages",
        metavar="SPEC",
        help="Pages to extract, e.g. '1-3,5', '4-', or '-3'. Default: all.",
    )
    parser.add_argument(
        "--long-edge",
        type=int,
        default=None,
        metavar="PX",
        help=f"Longest edge of each PNG in pixels (default: {DEFAULT_LONG_EDGE}).",
    )
    parser.add_argument(
        "--dpi",
        type=float,
        default=None,
        metavar="DPI",
        help="Render at a fixed DPI instead of a target long edge.",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "pypdfium2", "pdftoppm"),
        default="auto",
        help="Rendering backend (default: auto).",
    )
    parser.add_argument(
        "--zip",
        action="store_true",
        dest="make_zip",
        help="Also write <deck>-slides.zip.",
    )
    parser.add_argument(
        "--manifest",
        action="store_true",
        help="Write manifest.json with page dimensions and byte sizes.",
    )
    parser.add_argument(
        "--gallery",
        action="store_true",
        help="Write an offline gallery.html with thumbnails and a lightbox.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print a machine-readable JSON summary to stdout.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress the human-readable summary.",
    )
    parser.add_argument(
        "--ui",
        action="store_true",
        help="Start the local web interface instead of extracting a file.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        metavar="PORT",
        help=f"Port for --ui (default: {DEFAULT_PORT}; 0 picks a free port).",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="With --ui, do not open a browser automatically.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.ui:
        if args.pdf:
            parser.error("DECK.pdf cannot be combined with --ui.")
        if not 0 <= args.port <= 65535:
            parser.error("--port must be between 0 and 65535.")
        run_server(port=args.port, open_browser=not args.no_open)
        return 0

    if not args.pdf:
        parser.error("a PDF path is required (or use --ui).")
    if args.dpi is not None and args.dpi <= 0:
        parser.error("--dpi must be greater than zero.")
    if args.long_edge is not None and args.long_edge <= 0:
        parser.error("--long-edge must be greater than zero.")

    try:
        result = extract_pdf(
            args.pdf,
            args.output,
            pages=args.pages,
            long_edge=args.long_edge,
            dpi=args.dpi,
            backend=args.backend,
            make_zip=args.make_zip,
            manifest=args.manifest,
            gallery=args.gallery,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return 0

    if args.quiet:
        return 0

    print(
        f"Extracted {len(result.pages)} page"
        f"{'' if len(result.pages) == 1 else 's'} to {result.output_dir}"
    )
    for page in result.pages:
        print(
            f"  {page.file:<14} {page.width}x{page.height} px"
            f"  {_human_size(page.bytes)}"
        )
    if result.zip_path:
        print(f"ZIP:      {result.zip_path}")
    if result.manifest_path:
        print(f"Manifest: {result.manifest_path}")
    if result.gallery_path:
        print(f"Gallery:  {result.gallery_path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
