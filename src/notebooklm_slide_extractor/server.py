"""Zero-dependency local web interface for the slide extractor.

Everything runs on ``127.0.0.1``.  Uploaded PDFs are handled in memory, written
to a private temporary job directory, and never sent anywhere else.
"""

from __future__ import annotations

import json
import mimetypes
import re
import shutil
import sys
import tempfile
import threading
import traceback
import uuid
import webbrowser
from datetime import datetime, timezone
from email import policy
from email.parser import BytesHeaderParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from . import __version__
from .extractor import MAX_LONG_EDGE, extract_pdf

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_UPLOAD_BYTES = 150 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 2 * 1024 * 1024
MAX_FORM_PARTS = 32
MAX_HEADER_BYTES = 16 * 1024

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>NotebookLM Slide Extractor</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f6f7f9;
      --surface: #ffffff;
      --surface-2: #f0f2f5;
      --text: #181a1f;
      --muted: #626873;
      --line: #e1e5ea;
      --accent: #1f6feb;
      --accent-hover: #195cc2;
      --accent-fg: #ffffff;
      --danger: #b42318;
      --ok: #177245;
      --shadow: 0 12px 40px rgba(20, 25, 35, 0.10);
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0f1115;
        --surface: #181b21;
        --surface-2: #20242c;
        --text: #eef0f3;
        --muted: #9aa1ab;
        --line: #2a2f38;
        --accent: #78a9ff;
        --accent-hover: #9abfff;
        --accent-fg: #0b1322;
        --danger: #ff8a80;
        --ok: #6fd39b;
        --shadow: 0 12px 40px rgba(0, 0, 0, 0.35);
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font: 15px/1.55 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    header {
      max-width: 1120px;
      margin: 0 auto;
      padding: 44px 24px 10px;
    }
    h1 { margin: 0; font-size: clamp(24px, 4vw, 38px); letter-spacing: -0.03em; }
    header p { margin: 8px 0 0; color: var(--muted); max-width: 720px; }
    .badge {
      display: inline-block;
      margin-top: 14px;
      padding: 5px 10px;
      border: 1px solid var(--line);
      border-radius: 999px;
      color: var(--muted);
      font-size: 12px;
      letter-spacing: 0.02em;
    }
    main { max-width: 1120px; margin: 0 auto; padding: 18px 24px 72px; }
    .panel {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 18px;
      box-shadow: var(--shadow);
      padding: 22px;
    }
    #drop {
      border: 2px dashed var(--line);
      border-radius: 14px;
      padding: 34px 22px;
      text-align: center;
      cursor: pointer;
      transition: border-color 140ms ease, background 140ms ease;
      background: var(--surface-2);
    }
    #drop:hover, #drop.dragover { border-color: var(--accent); }
    #drop strong { display: block; font-size: 17px; }
    #drop span { color: var(--muted); font-size: 14px; }
    #drop .file {
      display: block;
      margin-top: 12px;
      color: var(--accent);
      font-weight: 600;
      word-break: break-word;
    }
    .controls {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
      gap: 16px;
      margin-top: 20px;
      align-items: end;
    }
    label.field { display: grid; gap: 6px; font-size: 13px; color: var(--muted); }
    select, input[type=text] {
      width: 100%;
      padding: 10px 12px;
      border: 1px solid var(--line);
      border-radius: 9px;
      background: var(--surface);
      color: var(--text);
      font: inherit;
    }
    button {
      font: inherit;
      border: 0;
      border-radius: 9px;
      padding: 11px 17px;
      cursor: pointer;
      background: var(--surface-2);
      color: var(--text);
    }
    button:hover { filter: brightness(0.97); }
    button.primary { background: var(--accent); color: var(--accent-fg); font-weight: 650; }
    button.primary:hover { background: var(--accent-hover); filter: none; }
    button:disabled { opacity: 0.55; cursor: not-allowed; }
    .status { min-height: 24px; margin: 16px 2px 0; color: var(--muted); font-size: 14px; }
    .status.error { color: var(--danger); }
    .status.ok { color: var(--ok); }
    #results { margin-top: 26px; display: none; }
    #results.visible { display: block; }
    .results-head {
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 16px;
    }
    .results-head h2 { margin: 0; font-size: 20px; }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
      gap: 16px;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 13px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
    }
    .card .image-wrap { background: #fff; }
    .card img { display: block; width: 100%; height: auto; }
    .card .body { padding: 10px 12px 12px; display: grid; gap: 6px; }
    .card .row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
    .card .name { font-weight: 650; font-size: 13px; overflow-wrap: anywhere; }
    .card .meta { color: var(--muted); font-size: 12px; }
    .card .download { color: var(--accent); font-size: 12px; text-decoration: none; }
    .card .download:hover { text-decoration: underline; }
    .check { display: inline-flex; align-items: center; gap: 6px; color: var(--muted); font-size: 12px; }
    .check input { accent-color: var(--accent); }
    footer { max-width: 1120px; margin: 0 auto; padding: 0 24px 36px; color: var(--muted); font-size: 12px; }
    @media (max-width: 520px) {
      header { padding-top: 28px; }
      main { padding-left: 14px; padding-right: 14px; }
      .panel { padding: 15px; }
    }
  </style>
</head>
<body>
  <header>
    <h1>NotebookLM Slide Extractor</h1>
    <p>Turn a NotebookLM PDF slide deck or infographic into crisp per-page PNGs, a ZIP, and an offline gallery. Processing happens on this computer only.</p>
    <span class="badge">100% local &middot; no uploads &middot; no telemetry</span>
  </header>
  <main>
    <section class="panel" aria-labelledby="form-title">
      <h2 id="form-title" style="margin:0 0 16px;font-size:18px">Choose a PDF</h2>
      <div id="drop" tabindex="0" role="button" aria-label="Choose or drop a PDF file">
        <strong>Drop a PDF here</strong>
        <span>or click to browse &middot; up to 150 MB</span>
        <span class="file" id="file-name">No file selected</span>
      </div>
      <input id="file-input" type="file" accept="application/pdf,.pdf" hidden>

      <div class="controls">
        <label class="field" for="resolution">Resolution (long edge)
          <select id="resolution">
            <option value="1600">1600 px &middot; compact</option>
            <option value="2400" selected>2400 px &middot; recommended</option>
            <option value="3200">3200 px &middot; extra sharp</option>
          </select>
        </label>
        <label class="field" for="pages">Pages (optional)
          <input id="pages" type="text" placeholder="All pages, or 1-5,8" autocomplete="off" spellcheck="false">
        </label>
        <button id="extract" class="primary" type="button" disabled>Extract slides</button>
      </div>
      <p id="status" class="status" role="status" aria-live="polite"></p>
    </section>

    <section id="results" aria-labelledby="results-title">
      <div class="results-head">
        <h2 id="results-title">Slides</h2>
        <div class="actions">
          <button id="select-all" type="button">Select all</button>
          <button id="download-all" type="button">Download all PNGs</button>
          <button id="download-selected" type="button">Download selected PNGs</button>
          <button id="download-zip" class="primary" type="button">Download ZIP</button>
        </div>
      </div>
      <div id="grid" class="grid"></div>
    </section>
  </main>
  <footer>No CDNs, fonts, analytics, accounts, API keys, or watermarks. Close this tab and the local server can be stopped with Ctrl+C.</footer>

  <script>
    (function () {
      "use strict";
      const drop = document.getElementById("drop");
      const input = document.getElementById("file-input");
      const fileName = document.getElementById("file-name");
      const extractButton = document.getElementById("extract");
      const resolution = document.getElementById("resolution");
      const pages = document.getElementById("pages");
      const status = document.getElementById("status");
      const results = document.getElementById("results");
      const grid = document.getElementById("grid");
      const selectAll = document.getElementById("select-all");
      const downloadAll = document.getElementById("download-all");
      const downloadSelected = document.getElementById("download-selected");
      const downloadZip = document.getElementById("download-zip");

      let selectedFile = null;
      let lastResult = null;

      function setStatus(text, kind) {
        status.textContent = text;
        status.className = "status" + (kind ? " " + kind : "");
      }

      function formatBytes(bytes) {
        if (!Number.isFinite(bytes) || bytes < 0) return "";
        if (bytes < 1024) return bytes + " B";
        if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
        return (bytes / (1024 * 1024)).toFixed(1) + " MB";
      }

      function choose(file) {
        if (!file) return;
        const looksLikePdf = file.type === "application/pdf" || /\\.pdf$/i.test(file.name);
        if (!looksLikePdf) {
          setStatus("Please choose a PDF file.", "error");
          return;
        }
        if (file.size > 150 * 1024 * 1024) {
          setStatus("That PDF is larger than the 150 MB limit.", "error");
          return;
        }
        selectedFile = file;
        fileName.textContent = file.name;
        extractButton.disabled = false;
        results.classList.remove("visible");
        setStatus("Ready. Choose a resolution and extract.", "");
      }

      drop.addEventListener("click", function () { input.click(); });
      drop.addEventListener("keydown", function (event) {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          input.click();
        }
      });
      input.addEventListener("change", function () {
        if (input.files && input.files.length) choose(input.files[0]);
      });
      ["dragenter", "dragover"].forEach(function (name) {
        drop.addEventListener(name, function (event) {
          event.preventDefault();
          drop.classList.add("dragover");
        });
      });
      ["dragleave", "drop"].forEach(function (name) {
        drop.addEventListener(name, function (event) {
          event.preventDefault();
          drop.classList.remove("dragover");
        });
      });
      drop.addEventListener("drop", function (event) {
        if (event.dataTransfer && event.dataTransfer.files.length) {
          choose(event.dataTransfer.files[0]);
        }
      });

      function makeCard(page) {
        const card = document.createElement("article");
        card.className = "card";

        const imageWrap = document.createElement("div");
        imageWrap.className = "image-wrap";
        const image = document.createElement("img");
        image.src = page.url;
        image.alt = "Rendered slide " + page.name;
        image.loading = "lazy";
        image.width = page.width;
        image.height = page.height;
        imageWrap.appendChild(image);

        const body = document.createElement("div");
        body.className = "body";

        const row = document.createElement("div");
        row.className = "row";
        const checkLabel = document.createElement("label");
        checkLabel.className = "check";
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = true;
        checkbox.setAttribute("aria-label", "Select " + page.name);
        checkbox.dataset.url = page.url;
        checkbox.dataset.name = page.name;
        const checkText = document.createElement("span");
        checkText.textContent = "Select";
        checkLabel.appendChild(checkbox);
        checkLabel.appendChild(checkText);

        const download = document.createElement("a");
        download.className = "download";
        download.href = page.url;
        download.download = page.name;
        download.textContent = "Download PNG";

        row.appendChild(checkLabel);
        row.appendChild(download);

        const name = document.createElement("div");
        name.className = "name";
        name.textContent = page.name;

        const meta = document.createElement("div");
        meta.className = "meta";
        meta.textContent = page.width + " × " + page.height + " px · " + formatBytes(page.size);

        body.appendChild(row);
        body.appendChild(name);
        body.appendChild(meta);
        card.appendChild(imageWrap);
        card.appendChild(body);
        return card;
      }

      function showResult(data) {
        lastResult = data;
        grid.replaceChildren();
        data.pages.forEach(function (page) {
          grid.appendChild(makeCard(page));
        });
        results.classList.add("visible");
        const total = data.pages.reduce(function (sum, page) { return sum + page.size; }, 0);
        setStatus("Extracted " + data.pages.length + " page" +
          (data.pages.length === 1 ? "" : "s") + " with " + data.backend +
          " (" + formatBytes(total) + " of PNGs).", "ok");
      }

      extractButton.addEventListener("click", async function () {
        if (!selectedFile) return;
        extractButton.disabled = true;
        setStatus("Extracting slides locally. Large decks can take a moment...", "");
        const form = new FormData();
        form.append("file", selectedFile, selectedFile.name);
        form.append("long_edge", resolution.value);
        if (pages.value.trim()) form.append("pages", pages.value.trim());

        try {
          const response = await fetch("/api/extract", { method: "POST", body: form });
          let data = null;
          try { data = await response.json(); } catch (error) { data = null; }
          if (!response.ok) {
            throw new Error((data && data.error) || ("Request failed with status " + response.status));
          }
          showResult(data);
        } catch (error) {
          setStatus(error && error.message ? error.message : "Extraction failed.", "error");
        } finally {
          extractButton.disabled = false;
        }
      });

      selectAll.addEventListener("click", function () {
        const boxes = grid.querySelectorAll("input[type=checkbox]");
        const shouldCheck = Array.prototype.some.call(boxes, function (box) { return !box.checked; });
        boxes.forEach(function (box) { box.checked = shouldCheck; });
      });

      function downloadPages(pages) {
        pages.forEach(function (page) {
          const link = document.createElement("a");
          link.href = page.url;
          link.download = page.name;
          document.body.appendChild(link);
          link.click();
          link.remove();
        });
      }

      downloadAll.addEventListener("click", function () {
        if (!lastResult || !lastResult.pages.length) return;
        downloadPages(lastResult.pages);
      });

      downloadSelected.addEventListener("click", function () {
        const boxes = grid.querySelectorAll("input[type=checkbox]:checked");
        if (!boxes.length) {
          setStatus("Select at least one slide first.", "error");
          return;
        }
        downloadPages(Array.prototype.map.call(boxes, function (box) {
          return { url: box.dataset.url, name: box.dataset.name };
        }));
      });

      downloadZip.addEventListener("click", function () {
        if (!lastResult || !lastResult.zip_url) return;
        const link = document.createElement("a");
        link.href = lastResult.zip_url;
        link.download = lastResult.zip_name || "slides.zip";
        document.body.appendChild(link);
        link.click();
        link.remove();
      });
    })();
  </script>
</body>
</html>
"""


def _parse_multipart(
    body: bytes, boundary: str
) -> tuple[dict[str, bytes], dict[str, tuple[str, bytes]]]:
    """Parse a multipart/form-data body without the removed ``cgi`` module."""

    if not boundary or len(boundary) > 200:
        raise ValueError("Missing or invalid multipart boundary.")
    try:
        delimiter = b"--" + boundary.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Invalid multipart boundary.") from exc
    if delimiter not in body:
        raise ValueError("Malformed multipart body.")

    fields: dict[str, bytes] = {}
    files: dict[str, tuple[str, bytes]] = {}
    parts = body.split(delimiter)

    for raw_part in parts[1:]:
        if raw_part.startswith(b"--"):
            break
        part = raw_part
        if part.startswith(b"\r\n"):
            part = part[2:]
        elif part.startswith(b"\n"):
            part = part[1:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        elif part.endswith(b"\n"):
            part = part[:-1]
        if not part:
            continue

        header_blob, separator, payload = part.partition(b"\r\n\r\n")
        if not separator:
            header_blob, separator, payload = part.partition(b"\n\n")
        if not separator:
            raise ValueError("Malformed multipart part.")
        if len(header_blob) > MAX_HEADER_BYTES:
            raise ValueError("Multipart headers are too large.")

        message = BytesHeaderParser(policy=policy.default).parsebytes(
            header_blob + b"\r\n\r\n"
        )
        field_name = message.get_param("name", header="content-disposition")
        if not field_name:
            continue
        filename = message.get_filename()

        if filename is not None:
            if field_name in files:
                raise ValueError("Only one uploaded file is supported.")
            files[field_name] = (str(filename), payload)
        else:
            fields[field_name] = payload

        if len(fields) + len(files) > MAX_FORM_PARTS:
            raise ValueError("Too many form fields.")

    return fields, files


def _decode_field(value: bytes) -> str:
    return value.decode("utf-8", errors="replace").strip()


def _safe_upload_name(raw_name: str) -> str:
    name = Path(raw_name.replace("\\", "/")).name
    name = CONTROL_CHARS_RE.sub("", name).strip()
    stem = name[:-4] if name.lower().endswith(".pdf") else name
    stem = stem.replace("\\", "_").replace("/", "_").replace('"', "_")
    stem = re.sub(r"[<>:\"|?*]", "_", stem)
    stem = re.sub(r"\.{2,}", ".", stem)
    stem = stem.strip(" .")
    if not stem:
        stem = "slides"
    stem = stem[:100]
    return stem + ".pdf"


def _safe_download_name(name: str) -> str | None:
    if not isinstance(name, str) or not name or len(name) > 200:
        return None
    if Path(name).name != name:
        return None
    if name in {".", ".."} or ".." in name:
        return None
    if "/" in name or "\\" in name or "\x00" in name:
        return None
    if CONTROL_CHARS_RE.search(name):
        return None
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return name


class LocalSlideServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self, server_address: tuple[str, int], output_root: str | Path
    ) -> None:
        self.output_root = Path(output_root)
        self.output_root.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, dict[str, Any]] = {}
        self.jobs_lock = threading.Lock()
        super().__init__(server_address, SlideRequestHandler)


class SlideRequestHandler(BaseHTTPRequestHandler):
    server_version = "NotebookLMSlideExtractor/0.1"
    protocol_version = "HTTP/1.1"

    # -- small response helpers -------------------------------------------------

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'",
        )

    def _send_bytes(
        self,
        status: int,
        payload: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
        head_only: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        if not head_only:
            self.wfile.write(payload)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status, body, "application/json; charset=utf-8"
        )

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"ok": False, "error": message})

    def _send_text(self, status: int, message: str) -> None:
        self._send_bytes(
            status,
            (message + "\n").encode("utf-8"),
            "text/plain; charset=utf-8",
        )

    # -- routing ----------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        path = urlsplit(self.path).path
        if path == "/":
            self._send_bytes(
                HTTPStatus.OK,
                INDEX_HTML.encode("utf-8"),
                "text/html; charset=utf-8",
            )
            return
        if path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "name": "notebooklm-slide-extractor",
                    "version": __version__,
                    "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
                },
            )
            return
        if path == "/favicon.ico":
            self._send_bytes(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
            return
        if path.startswith("/api/download/"):
            self._handle_download(path)
            return
        if path.startswith("/api/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "Unknown API route.")
            return
        self._send_text(HTTPStatus.NOT_FOUND, "Not found.")

    def do_HEAD(self) -> None:  # noqa: N802 - stdlib naming
        path = urlsplit(self.path).path
        if path == "/":
            self._send_bytes(
                HTTPStatus.OK,
                INDEX_HTML.encode("utf-8"),
                "text/html; charset=utf-8",
                head_only=True,
            )
            return
        self._send_text(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed.")

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        path = urlsplit(self.path).path
        if path == "/api/extract":
            self._handle_extract()
            return
        self._send_error_json(HTTPStatus.NOT_FOUND, "Unknown API route.")

    # -- downloads --------------------------------------------------------------

    def _handle_download(self, path: str) -> None:
        parts = [unquote(part) for part in path.split("/") if part]
        if len(parts) != 4 or parts[0] != "api" or parts[1] != "download":
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid download path.")
            return

        job_id, filename = parts[2], parts[3]
        if not JOB_ID_RE.fullmatch(job_id):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid job id.")
            return
        safe_name = _safe_download_name(filename)
        if safe_name is None:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Invalid file name."
            )
            return

        with self.server.jobs_lock:  # type: ignore[attr-defined]
            job = self.server.jobs.get(job_id)  # type: ignore[attr-defined]

        if job is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Job not found.")
            return
        if safe_name not in job["files"]:
            self._send_error_json(HTTPStatus.NOT_FOUND, "File not found.")
            return

        job_dir = Path(job["dir"]).resolve()
        candidate = (job_dir / safe_name).resolve()
        if candidate.parent != job_dir or not candidate.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, "File not found.")
            return

        try:
            payload = candidate.read_bytes()
        except OSError:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR, "Could not read the file."
            )
            return

        content_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        if safe_name.endswith(".zip"):
            ascii_name = (
                safe_name.encode("ascii", "ignore")
                .decode("ascii")
                .replace('"', "_")
                .strip(" .")
            )
            if not ascii_name.endswith(".zip") or ascii_name == ".zip":
                ascii_name = "slides.zip"
            disposition = (
                f'attachment; filename="{ascii_name}"; '
                f"filename*=UTF-8''{quote(safe_name)}"
            )
        else:
            disposition = "inline"
        self._send_bytes(
            HTTPStatus.OK,
            payload,
            content_type,
            extra_headers={"Content-Disposition": disposition},
        )

    # -- upload / extraction ----------------------------------------------------

    def _handle_extract(self) -> None:
        content_type = self.headers.get_content_type()
        if content_type != "multipart/form-data":
            self.close_connection = True
            self._send_error_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "Expected multipart/form-data.",
            )
            return

        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self.close_connection = True
            self._send_error_json(
                HTTPStatus.LENGTH_REQUIRED, "Content-Length is required."
            )
            return
        try:
            length = int(length_header)
        except ValueError:
            self.close_connection = True
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Invalid Content-Length."
            )
            return
        if length <= 0:
            self.close_connection = True
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Empty request body.")
            return
        if length > MAX_REQUEST_BYTES:
            self.close_connection = True
            self._send_error_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "Upload is too large. The limit is 150 MB.",
            )
            return

        body = self.rfile.read(length)
        if len(body) != length:
            self.close_connection = True
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Incomplete request body."
            )
            return

        boundary = self.headers.get_param("boundary")
        if not boundary:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Missing multipart boundary."
            )
            return
        try:
            fields, files = _parse_multipart(body, boundary)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            return

        uploaded = files.get("file") or files.get("pdf")
        if uploaded is None:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "No PDF file was uploaded."
            )
            return
        original_name, data = uploaded
        if not data:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "The PDF is empty.")
            return
        if len(data) > MAX_UPLOAD_BYTES:
            self._send_error_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "Upload is too large. The limit is 150 MB.",
            )
            return
        if b"%PDF-" not in data[:1024]:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "The uploaded file does not look like a valid PDF.",
            )
            return

        long_edge_text = _decode_field(
            fields.get("long_edge") or fields.get("resolution") or b"2400"
        )
        try:
            long_edge = int(long_edge_text)
        except ValueError:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Resolution must be a whole number."
            )
            return
        if long_edge < 200 or long_edge > MAX_LONG_EDGE:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                f"Resolution must be between 200 and {MAX_LONG_EDGE} pixels.",
            )
            return

        page_spec = _decode_field(fields.get("pages", b""))
        if page_spec.lower() == "all":
            page_spec = ""
        upload_name = _safe_upload_name(original_name)

        job_id = uuid.uuid4().hex
        job_dir = self.server.output_root / job_id  # type: ignore[attr-defined]
        job_dir.mkdir(parents=True, exist_ok=False)
        source_path = job_dir / upload_name

        try:
            source_path.write_bytes(data)
            result = extract_pdf(
                source_path,
                job_dir,
                pages=page_spec or None,
                long_edge=long_edge,
                make_zip=True,
                manifest=True,
                gallery=True,
                backend="auto",
            )
        except (ValueError, FileNotFoundError) as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            return
        except RuntimeError as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                f"Extraction backend is unavailable: {exc}",
            )
            return
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            traceback.print_exc(file=sys.stderr)
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "Extraction failed unexpectedly.",
            )
            return
        finally:
            try:
                source_path.unlink(missing_ok=True)
            except OSError:
                pass

        job_files = [page.file for page in result.pages]
        if result.zip_path:
            job_files.append(Path(result.zip_path).name)
        if result.manifest_path:
            job_files.append(Path(result.manifest_path).name)
        if result.gallery_path:
            job_files.append(Path(result.gallery_path).name)

        with self.server.jobs_lock:  # type: ignore[attr-defined]
            self.server.jobs[job_id] = {  # type: ignore[attr-defined]
                "dir": str(job_dir),
                "files": set(job_files),
                "created": datetime.now(timezone.utc).isoformat(),
                "pages": len(result.pages),
            }

        def url_for(name: str) -> str:
            return f"/api/download/{job_id}/{quote(name)}"

        response_pages = []
        for page in result.pages:
            response_pages.append(
                {
                    "page": page.page,
                    "name": page.file,
                    "url": url_for(page.file),
                    "width": page.width,
                    "height": page.height,
                    "size": page.bytes,
                }
            )

        payload: dict[str, Any] = {
            "ok": True,
            "job_id": job_id,
            "backend": result.backend,
            "pages": response_pages,
            "zip_url": url_for(Path(result.zip_path).name) if result.zip_path else None,
            "zip_name": Path(result.zip_path).name if result.zip_path else None,
            "gallery_url": (
                url_for(Path(result.gallery_path).name)
                if result.gallery_path
                else None
            ),
            "manifest_url": (
                url_for(Path(result.manifest_path).name)
                if result.manifest_path
                else None
            ),
        }
        self._send_json(HTTPStatus.OK, payload)

    # -- logging ----------------------------------------------------------------

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(
            f"{self.log_date_time_string()} {self.address_string()} {format % args}\n"
        )


def create_server(
    host: str = HOST,
    port: int = DEFAULT_PORT,
    output_dir: str | Path | None = None,
) -> LocalSlideServer:
    """Create (but do not start) the local HTTP server.

    The host is intentionally fixed to loopback.  Passing ``port=0`` asks the
    operating system for a free port, which is useful in tests.
    """

    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("The web UI only binds to loopback addresses.")
    if host == "::1":
        raise ValueError("Only 127.0.0.1 is supported for the local web UI.")
    if output_dir is None:
        output_root = Path(tempfile.mkdtemp(prefix="notebooklm-slides-web-"))
    else:
        output_root = Path(output_dir)
    return LocalSlideServer((HOST, int(port)), output_root)


def run_server(port: int = DEFAULT_PORT, open_browser: bool = True) -> None:
    """Run the local UI until interrupted."""

    temp_root = Path(tempfile.mkdtemp(prefix="notebooklm-slides-web-"))
    server = create_server(port=port, output_dir=temp_root)
    host, actual_port = server.server_address[:2]
    url = f"http://{host}:{actual_port}/"
    print(f"NotebookLM Slide Extractor is running at {url}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.")
    finally:
        server.server_close()
        shutil.rmtree(temp_root, ignore_errors=True)


__all__ = [
    "DEFAULT_PORT",
    "INDEX_HTML",
    "MAX_UPLOAD_BYTES",
    "LocalSlideServer",
    "create_server",
    "run_server",
]
