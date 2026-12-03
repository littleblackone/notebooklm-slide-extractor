"""Local, offline PDF slide extraction for NotebookLM exports."""

__version__ = "0.1.0"

from .extractor import (  # noqa: E402
    DEFAULT_LONG_EDGE,
    ExtractResult,
    PageInfo,
    extract,
    extract_pdf,
    parse_page_spec,
)

__all__ = [
    "__version__",
    "DEFAULT_LONG_EDGE",
    "ExtractResult",
    "PageInfo",
    "extract",
    "extract_pdf",
    "parse_page_spec",
]
