"""Image and document forensics. Files stay on disk; nothing is uploaded."""

from __future__ import annotations

import math
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps
from PIL.ExifTags import GPSTAGS, IFD, TAGS

from backend.app.sanitize import sanitize_text


def _rational(value) -> float:
    if hasattr(value, "numerator") and hasattr(value, "denominator"):
        den = value.denominator or 1
        return float(value.numerator) / float(den)
    if isinstance(value, tuple) and len(value) == 2 and not isinstance(value[0], (tuple, list)):
        den = value[1] or 1
        return float(value[0]) / float(den)
    return float(value)


def _serialize(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace").strip("\x00")
    if isinstance(value, tuple):
        return [_serialize(item) for item in value]
    if hasattr(value, "numerator") and hasattr(value, "denominator"):
        return _rational(value)
    if isinstance(value, (int, float, str)) or value is None:
        return value
    return str(value)


def _dms_to_degrees(values, ref) -> float | None:
    if not values or len(values) < 3:
        return None
    try:
        degrees = _rational(values[0]) + _rational(values[1]) / 60.0 + _rational(values[2]) / 3600.0
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if str(ref).upper() in {"S", "W"}:
        degrees = -degrees
    return degrees


def read_exif(path: Path) -> dict:
    with Image.open(path) as image:
        width, height = image.size
        exif = image.getexif()
        tags = {}
        gps_raw = {}
        coordinate = None
        if exif:
            for key, value in exif.items():
                tags[str(TAGS.get(key, key))] = _serialize(value)
            try:
                gps_ifd = exif.get_ifd(IFD.GPSInfo)
            except Exception:
                gps_ifd = {}
            for key, value in gps_ifd.items():
                gps_raw[str(GPSTAGS.get(key, key))] = _serialize(value)
            lat = _dms_to_degrees(gps_ifd.get(2), gps_ifd.get(1))
            lon = _dms_to_degrees(gps_ifd.get(4), gps_ifd.get(3))
            if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
                coordinate = [lat, lon]
        return {
            "width": width,
            "height": height,
            "format": image.format or "",
            "tags": tags,
            "gps": gps_raw,
            "coordinate": coordinate,
        }


def error_level(path: Path, quality: int = 75, scale: int = 18) -> Image.Image:
    """Recompress and amplify the JPEG residual. Edited regions usually score higher."""
    with Image.open(path) as image:
        original = image.convert("RGB")
    buffer = BytesIO()
    original.save(buffer, format="JPEG", quality=quality)
    buffer.seek(0)
    with Image.open(buffer) as compressed:
        residual = ImageChops.difference(original, compressed.convert("RGB"))
    factor = max(1, int(scale))
    return residual.point(lambda band: min(255, band * factor))


def save_ela(path: Path, dest: Path) -> None:
    ela = error_level(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    ela.save(dest, format="PNG")


def enhance_image(path: Path, mode: str) -> Image.Image:
    """Luminance stretch or edge enhancement. The original file is not modified."""
    with Image.open(path) as image:
        rgb = image.convert("RGB")
    if mode == "edge":
        edges = rgb.convert("L").filter(ImageFilter.FIND_EDGES)
        return ImageOps.autocontrast(edges).convert("RGB")
    gray = ImageOps.grayscale(rgb)
    return ImageOps.autocontrast(gray).convert("RGB")


def save_enhance(path: Path, dest: Path, mode: str) -> None:
    image = enhance_image(path, "edge" if mode == "edge" else "luma")
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest, format="PNG")


def embedded_strings(data: bytes, limit: int = 80) -> list[str]:
    import re

    found = []
    seen = set()
    for match in re.finditer(rb"[\x20-\x7e]{5,}", data or b""):
        text = match.group(0).decode("ascii", "ignore").strip()
        if text and text not in seen:
            seen.add(text)
            found.append(text)
        if len(found) >= limit:
            break
    return found


def _dct(vector: list[float]) -> list[float]:
    count = len(vector)
    output = []
    for k in range(count):
        total = 0.0
        for n, sample in enumerate(vector):
            total += sample * math.cos(math.pi * k * (2 * n + 1) / (2 * count))
        output.append(total)
    return output


def phash(image: Image.Image) -> int:
    """64-bit DCT perceptual hash. Identical files hash equal; near-duplicates stay close."""
    gray = image.convert("L").resize((32, 32), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())
    rows = [pixels[i * 32 : (i + 1) * 32] for i in range(32)]
    transformed = [_dct([float(v) for v in row]) for row in rows]
    coeffs = []
    columns = []
    for col in range(8):
        columns.append(_dct([transformed[row][col] for row in range(32)]))
    for row in range(8):
        for col in range(8):
            coeffs.append(columns[col][row])
    ac = sorted(coeffs[1:])
    median = ac[len(ac) // 2]
    bits = 0
    for index, value in enumerate(coeffs):
        if value > median:
            bits |= 1 << index
    return bits


def phash_file(path: Path) -> int:
    with Image.open(path) as image:
        return phash(image)


def hamming(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def run_ocr(path: Path) -> dict:
    binary = shutil.which("tesseract")
    if not binary:
        return {
            "available": False,
            "text": "",
            "languages": [],
            "error": "tesseract is not installed",
        }
    installed: list[str] = []
    try:
        listing = subprocess.run([binary, "--list-langs"], capture_output=True, text=True, timeout=20, check=False)
        installed = [line.strip() for line in (listing.stdout or "").splitlines() if line.strip() and "available" not in line.lower()]
    except (OSError, subprocess.TimeoutExpired):
        installed = []
    if "heb" in installed and "eng" in installed:
        lang = "heb+eng"
    elif "heb" in installed:
        lang = "heb"
    else:
        lang = "eng"
    try:
        proc = subprocess.run(
            [binary, str(path), "stdout", "-l", lang],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"available": True, "text": "", "languages": installed, "error": "timeout"}
    except OSError as exc:
        return {"available": False, "text": "", "languages": installed, "error": str(exc)}
    if proc.returncode != 0:
        return {"available": True, "text": "", "languages": installed, "error": (proc.stderr or "")[:300]}
    return {"available": True, "text": sanitize_text(proc.stdout or "", 20_000), "languages": installed, "error": ""}


def read_pdf(path: Path) -> dict:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    meta = {}
    if reader.metadata:
        for key, value in reader.metadata.items():
            meta[str(key)] = "" if value is None else str(value)
    pages = []
    for page in reader.pages[:30]:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")
    text = sanitize_text("\n\n".join(pages), 100_000)
    return {
        "metadata": meta,
        "text": text,
        "page_count": len(reader.pages),
        "truncated": len(reader.pages) > 30,
        "tables": _guess_tables(text),
    }


def read_text_file(path: Path, mime: str) -> dict:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig", "replace")
    if "json" in mime:
        import json

        try:
            parsed = json.loads(text)
            text = json.dumps(parsed, ensure_ascii=False, indent=2)
        except json.JSONDecodeError:
            pass
    text = sanitize_text(text, 100_000)
    return {"metadata": {"bytes": len(raw), "mime": mime}, "text": text, "page_count": 1, "tables": _guess_tables(text)}


def _guess_tables(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        if "  " not in line and "\t" not in line:
            continue
        cells = [cell.strip() for cell in __import__("re").split(r"\t+|\s{2,}", line) if cell.strip()]
        if len(cells) >= 2:
            rows.append(cells)
    if len(rows) < 2:
        return []
    width = max(len(row) for row in rows)
    return [{"columns": width, "rows": rows[:25]}]
