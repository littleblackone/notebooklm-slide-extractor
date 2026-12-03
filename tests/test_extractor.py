from __future__ import annotations

import io
import json
import shutil
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from notebooklm_slide_extractor import __version__, extract_pdf, parse_page_spec
from notebooklm_slide_extractor.cli import main as cli_main
from notebooklm_slide_extractor.server import create_server


def _make_pdf(path: Path, page_count: int = 3) -> Path:
    pages: list[Image.Image] = []
    colors = [(32, 82, 149), (17, 122, 101), (154, 68, 34), (92, 52, 140)]
    for index in range(page_count):
        image = Image.new("RGB", (1280, 720), (248, 249, 251))
        draw = ImageDraw.Draw(image)
        draw.rectangle(
            [0, 0, 1280, 110], fill=colors[index % len(colors)]
        )
        draw.text((60, 42), f"NotebookLM test slide {index + 1}", fill="white")
        draw.rectangle([60, 180, 1220, 650], outline=colors[index % len(colors)], width=6)
        draw.text((100, 220), f"Page {index + 1}", fill=(30, 30, 30))
        draw.text((100, 270), "Generated locally for tests.", fill=(80, 80, 80))
        pages.append(image)

    pages[0].save(
        path,
        format="PDF",
        save_all=True,
        append_images=pages[1:],
        resolution=72.0,
        quality=95,
    )
    return path


@pytest.fixture()
def sample_pdf(tmp_path: Path) -> Path:
    return _make_pdf(tmp_path / "deck.pdf", 3)


def _multipart(
    data: bytes,
    filename: str,
    *,
    fields: dict[str, str] | None = None,
    boundary: str = "----notebooklm-slide-extractor-test",
) -> tuple[bytes, str]:
    chunks: list[bytes] = []
    for name, value in (fields or {}).items():
        chunks.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; '
                f'name="{name}"\r\n\r\n{value}\r\n'
            ).encode("utf-8")
        )
    chunks.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: application/pdf\r\n\r\n'
        ).encode("utf-8")
    )
    chunks.append(data)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _get(url: str, timeout: float = 20.0) -> tuple[int, bytes, dict[str, str]]:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status, response.read(), dict(response.headers)


def _post(url: str, body: bytes, content_type: str) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": content_type},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30.0) as response:
        return response.status, response.read()


def test_version() -> None:
    assert __version__ == "0.1.0"


@pytest.mark.parametrize(
    ("spec", "total", "expected"),
    [
        (None, 5, [1, 2, 3, 4, 5]),
        ("all", 5, [1, 2, 3, 4, 5]),
        ("ALL", 3, [1, 2, 3]),
        ("", 3, [1, 2, 3]),
        ("1-3,5", 5, [1, 2, 3, 5]),
        ("4-", 6, [4, 5, 6]),
        ("-3", 6, [1, 2, 3]),
        ("3,1,3", 5, [3, 1]),
        (" 2 - 2 ", 4, [2]),
        ("5,1-2", 5, [5, 1, 2]),
    ],
)
def test_parse_page_spec_valid(
    spec: str | None, total: int, expected: list[int]
) -> None:
    assert parse_page_spec(spec, total) == expected


@pytest.mark.parametrize(
    "spec",
    ["0", "-0", "6", "4-2", "1-6", "a", "1,,2", "-", "1-2-3", "3 4"],
)
def test_parse_page_spec_invalid(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_page_spec(spec, 5)


def test_parse_page_spec_empty_document() -> None:
    assert parse_page_spec(None, 0) == []
    with pytest.raises(ValueError):
        parse_page_spec("1", 0)


def test_full_extraction_with_zip_manifest_and_gallery(
    sample_pdf: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out"
    result = extract_pdf(
        sample_pdf,
        output,
        long_edge=900,
        make_zip=True,
        manifest=True,
        gallery=True,
    )

    assert result.backend in {"pypdfium2", "pdftoppm"}
    assert len(result.pages) == 3
    assert result.zip_path is not None
    assert result.manifest_path is not None
    assert result.gallery_path is not None

    for index, page in enumerate(result.pages, start=1):
        assert page.page == index
        assert page.file == f"slide-{index:02d}.png"
        image_path = output / page.file
        assert image_path.is_file()
        with Image.open(image_path) as image:
            assert image.format == "PNG"
            assert image.mode == "RGB"
            assert max(image.size) == 900
            assert abs((image.width / image.height) - (1280 / 720)) < 0.02
            assert page.width == image.width
            assert page.height == image.height
        assert page.bytes == image_path.stat().st_size

    with zipfile.ZipFile(result.zip_path) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {
            "slide-01.png",
            "slide-02.png",
            "slide-03.png",
        }

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["page_count"] == 3
    assert manifest["source"] == "deck.pdf"
    assert [item["file"] for item in manifest["pages"]] == [
        "slide-01.png",
        "slide-02.png",
        "slide-03.png",
    ]
    assert all(item["width"] > 0 and item["height"] > 0 for item in manifest["pages"])
    assert all(item["bytes"] > 0 for item in manifest["pages"])

    gallery = (output / "gallery.html").read_text(encoding="utf-8")
    assert "slide-01.png" in gallery
    assert "deck.pdf" in gallery
    assert "http://" not in gallery
    assert "https://" not in gallery
    assert "<script" in gallery


def test_subset_extraction(sample_pdf: Path, tmp_path: Path) -> None:
    output = tmp_path / "subset"
    result = extract_pdf(sample_pdf, output, pages="1,3", long_edge=600)

    assert [page.page for page in result.pages] == [1, 3]
    assert [page.file for page in result.pages] == ["slide-01.png", "slide-02.png"]
    assert sorted(item.name for item in output.glob("slide-*.png")) == [
        "slide-01.png",
        "slide-02.png",
    ]
    for page in result.pages:
        with Image.open(output / page.file) as image:
            assert max(image.size) == 600


def test_dpi_override(sample_pdf: Path, tmp_path: Path) -> None:
    result = extract_pdf(
        sample_pdf, tmp_path / "dpi", dpi=72, pages="1", long_edge=900
    )
    assert result.dpi == 72
    assert result.long_edge is None
    with Image.open(Path(result.output_dir) / result.pages[0].file) as image:
        assert image.size == (1280, 720)


def test_missing_pdf(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        extract_pdf(tmp_path / "missing.pdf", tmp_path / "out")


def test_empty_pdf(tmp_path: Path) -> None:
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    with pytest.raises(ValueError):
        extract_pdf(empty, tmp_path / "out")


def test_corrupt_pdf(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"this is not a PDF")
    with pytest.raises(ValueError):
        extract_pdf(corrupt, tmp_path / "out")


def test_server_routes_and_download_protection(
    sample_pdf: Path, tmp_path: Path
) -> None:
    server = create_server(port=0, output_dir=tmp_path / "server")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    try:
        status, body, headers = _get(base + "/")
        assert status == 200
        assert b"NotebookLM Slide Extractor" in body
        assert headers.get("Content-Security-Policy")

        status, body, _ = _get(base + "/api/health")
        assert status == 200
        health = json.loads(body)
        assert health["ok"] is True
        assert health["version"] == __version__
        assert health["max_upload_mb"] == 150

        payload, content_type = _multipart(
            sample_pdf.read_bytes(),
            "deck.pdf",
            fields={"long_edge": "800", "pages": "1-3"},
        )
        status, body = _post(base + "/api/extract", payload, content_type)
        assert status == 200
        data = json.loads(body)
        assert data["ok"] is True
        assert len(data["pages"]) == 3
        assert data["zip_url"]
        assert data["gallery_url"]
        assert data["manifest_url"]
        job_id = data["job_id"]

        first = data["pages"][0]
        status, image_bytes, image_headers = _get(base + first["url"])
        assert status == 200
        assert image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        assert image_headers.get("Content-Type") == "image/png"
        with Image.open(io.BytesIO(image_bytes)) as image:
            assert max(image.size) == 800

        status, zip_bytes, _ = _get(base + data["zip_url"])
        assert status == 200
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            assert archive.testzip() is None
            assert len(archive.namelist()) == 3

        status, gallery_bytes, _ = _get(base + data["gallery_url"])
        assert status == 200
        assert b"Slide Gallery" in gallery_bytes

        for attack in (
            f"/api/download/{job_id}/..%2Fmanifest.json",
            f"/api/download/{job_id}/%2E%2E%2Fmanifest.json",
            f"/api/download/{job_id}/..%5Cmanifest.json",
        ):
            with pytest.raises(urllib.error.HTTPError) as error:
                _get(base + attack)
            assert error.value.code in {400, 404}

        with pytest.raises(urllib.error.HTTPError) as error:
            _get(f"{base}/api/download/not-a-job/{first['name']}")
        assert error.value.code == 400

        with pytest.raises(urllib.error.HTTPError) as error:
            _get(f"{base}/api/download/{job_id}/missing.png")
        assert error.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_server_handles_unicode_and_spaces_in_filename(
    sample_pdf: Path, tmp_path: Path
) -> None:
    server = create_server(port=0, output_dir=tmp_path / "server")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        payload, content_type = _multipart(
            sample_pdf.read_bytes(),
            'NotebookLM 幻灯片 "Deck" (1).pdf',
            fields={"long_edge": "600", "pages": "1-2"},
        )
        status, body = _post(base + "/api/extract", payload, content_type)
        assert status == 200
        data = json.loads(body)
        assert len(data["pages"]) == 2
        zip_status, zip_bytes, zip_headers = _get(base + data["zip_url"])
        assert zip_status == 200
        assert "attachment;" in zip_headers.get("Content-Disposition", "")
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            assert archive.testzip() is None
            assert len(archive.namelist()) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_cli_json_output(
    sample_pdf: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "cli-out"
    code = cli_main(
        [
            str(sample_pdf),
            "-o",
            str(out_dir),
            "--long-edge",
            "640",
            "--zip",
            "--manifest",
            "--gallery",
            "--json",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert summary["page_count"] == 3
    assert Path(summary["zip"]).is_file()
    assert Path(summary["manifest"]).is_file()
    assert Path(summary["gallery"]).is_file()


@pytest.mark.skipif(
    not (shutil.which("pdftoppm") and shutil.which("pdfinfo")),
    reason="Poppler pdftoppm/pdfinfo not installed",
)
def test_pdftoppm_backend(sample_pdf: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "poppler-out"
    result = extract_pdf(
        sample_pdf,
        out_dir,
        pages="1,3",
        long_edge=700,
        backend="pdftoppm",
        make_zip=True,
    )
    assert result.backend == "pdftoppm"
    assert [page.page for page in result.pages] == [1, 3]
    for page in result.pages:
        with Image.open(out_dir / page.file) as image:
            assert image.format == "PNG"
            assert max(image.size) == 700


def test_server_rejects_non_pdf_upload(tmp_path: Path) -> None:
    server = create_server(port=0, output_dir=tmp_path / "server")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        payload, content_type = _multipart(
            b"not a pdf", "note.txt", fields={"long_edge": "800"}
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            _post(base + "/api/extract", payload, content_type)
        assert error.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
