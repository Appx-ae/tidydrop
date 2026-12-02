# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""Reading details about a downloaded file: which website it came from and
what's inside it (document text, photo date, video resolution and length)."""
from __future__ import annotations

import html
import json
import logging
import os
import plistlib
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from .naming import split_name

log = logging.getLogger(__name__)
logging.getLogger("pypdf").setLevel(logging.ERROR)

# Browsers write to these while a download is still running.
TEMP_EXTENSIONS = (
    "crdownload", "part", "partial", "download", "opdownload", "tmp", "filepart",
    "aria2", "!ut", "!qb", "bc!", "td", "adadownload",
)
IGNORED_NAMES = {"desktop.ini", "thumbs.db", ".ds_store", ".localized", "icon\r"}
IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "avif", "bmp", "tif", "tiff"}
VIDEO_EXTS = {"mp4", "mov", "mkv", "avi", "webm", "m4v", "wmv", "flv"}
TEXT_EXTS = {"txt", "md", "csv", "tsv", "json", "xml", "html", "htm", "log", "yaml", "yml", "rtf", "eml"}
MAX_TEXT = 4000
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW

_TAG = re.compile(r"<[^>]+>")


def is_temp_name(name: str) -> bool:
    lower = name.lower()
    if lower.startswith(("~$", ".~lock")):  # Office lock files
        return True
    return any(lower.endswith("." + ext) for ext in TEMP_EXTENSIONS)


def domain_of(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


@dataclass
class FileInfo:
    path: Path
    size: int
    mtime: float
    category: str
    sources: list[str] = field(default_factory=list)  # page URL first, then file URL
    text: str = ""
    doc_title: str = ""
    taken: datetime | None = None
    extra: str = ""
    duration: float = 0.0  # videos, seconds

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def stem(self) -> str:
        return split_name(self.path.name)[0]

    @property
    def ext(self) -> str:
        return split_name(self.path.name)[1]

    @property
    def source_domain(self) -> str:
        return domain_of(self.sources[0]) if self.sources else ""

    @property
    def date(self) -> datetime:
        return self.taken or datetime.fromtimestamp(self.mtime)


def read_sources(path: Path) -> list[str]:
    """The web addresses the OS recorded for a download.

    Windows keeps them in the file's hidden "Zone.Identifier" stream,
    macOS in the "kMDItemWhereFroms" extended attribute.
    """
    urls: list[str] = []
    try:
        if sys.platform == "win32":
            with open(f"{path}:Zone.Identifier", encoding="utf-8", errors="ignore") as handle:
                found = {}
                for line in handle:
                    key, _, value = line.strip().partition("=")
                    if key in ("ReferrerUrl", "HostUrl") and value:
                        found[key] = value
                urls = [found[k] for k in ("ReferrerUrl", "HostUrl") if k in found]
        elif sys.platform == "darwin":
            out = subprocess.run(
                ["xattr", "-px", "com.apple.metadata:kMDItemWhereFroms", str(path)],
                capture_output=True, text=True, timeout=5,
            )
            if out.returncode == 0 and out.stdout.strip():
                data = plistlib.loads(bytes.fromhex("".join(out.stdout.split())))
                urls = [u for u in data if isinstance(u, str)][::-1]  # macOS lists the file URL first
    except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
        pass
    return [u for u in urls if u.startswith(("http://", "https://"))]


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _pdf_text(path: Path) -> tuple[str, str]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                return "", ""
        except Exception:
            return "", ""
    title = ""
    try:
        if reader.metadata and reader.metadata.title:
            title = str(reader.metadata.title)
    except Exception:
        pass
    parts: list[str] = []
    for page in reader.pages[:2]:
        try:
            parts.append(page.extract_text() or "")
        except Exception:
            continue
        if sum(map(len, parts)) >= MAX_TEXT:
            break
    return _tidy("\n".join(parts))[:MAX_TEXT], title


def _xml_to_text(xml: str) -> str:
    xml = re.sub(r"</(?:w:p|a:p)>", "\n", xml)
    return html.unescape(_TAG.sub("", xml))


def _core_title(archive: zipfile.ZipFile) -> str:
    try:
        core = archive.read("docProps/core.xml").decode("utf-8", "ignore")
    except KeyError:
        return ""
    match = re.search(r"<dc:title>(.*?)</dc:title>", core, re.S)
    return html.unescape(match.group(1)).strip() if match else ""


def _docx_text(path: Path) -> tuple[str, str]:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml")[:2_000_000].decode("utf-8", "ignore")
        return _tidy(_xml_to_text(xml))[:MAX_TEXT], _core_title(archive)


def _pptx_text(path: Path) -> tuple[str, str]:
    with zipfile.ZipFile(path) as archive:
        slides = [n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        slides.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        parts = [_xml_to_text(archive.read(n)[:500_000].decode("utf-8", "ignore")) for n in slides[:3]]
        return _tidy("\n".join(parts))[:MAX_TEXT], _core_title(archive)


def _xlsx_text(path: Path) -> tuple[str, str]:
    """Cell values from the first rows of the first sheet, one row per line."""
    with zipfile.ZipFile(path) as archive:
        shared: list[str] = []
        try:
            xml = archive.read("xl/sharedStrings.xml")[:3_000_000].decode("utf-8", "ignore")
            shared = [html.unescape(_TAG.sub("", si)) for si in re.findall(r"<si>(.*?)</si>", xml, re.S)]
        except KeyError:
            pass
        sheets = [n for n in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]
        if not sheets:
            return "", _core_title(archive)
        sheets.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        xml = archive.read(sheets[0])[:2_000_000].decode("utf-8", "ignore")
        rows: list[str] = []
        for row in re.findall(r"<row\b[^>]*>(.*?)</row>", xml, re.S)[:60]:
            cells: list[str] = []
            for attrs, body in re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                kind = re.search(r'\bt="(\w+)"', attrs)
                value = re.search(r"<v>(.*?)</v>", body or "", re.S)
                if kind and kind.group(1) == "s" and value:
                    index = int(value.group(1)) if value.group(1).isdigit() else -1
                    cells.append(shared[index] if 0 <= index < len(shared) else "")
                elif kind and kind.group(1) == "inlineStr":
                    cells.append(html.unescape(_TAG.sub("", body or "")))
                elif value:
                    cells.append(html.unescape(value.group(1)))
            line = " | ".join(c.strip() for c in cells if c.strip())
            if line:
                rows.append(line)
            if sum(map(len, rows)) >= MAX_TEXT:
                break
        return _tidy("\n".join(rows))[:MAX_TEXT], _core_title(archive)


def _plain_text(path: Path, ext: str) -> str:
    with open(path, "rb") as handle:
        text = handle.read(16384).decode("utf-8", "ignore")
    if ext in ("html", "htm"):
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = html.unescape(_TAG.sub(" ", text))
    return _tidy(text)[:MAX_TEXT]


def _image_taken(path: Path) -> datetime | None:
    from PIL import Image

    with Image.open(path) as image:
        exif = image.getexif()
        raw = None
        try:
            raw = exif.get_ifd(0x8769).get(36867)  # DateTimeOriginal
        except Exception:
            raw = None
        raw = raw or exif.get(306)  # DateTime
    if not raw:
        return None
    try:
        return datetime.strptime(str(raw).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def _find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for folder in ("/opt/homebrew/bin", "/usr/local/bin"):  # GUI apps on macOS have a short PATH
        candidate = os.path.join(folder, name)
        if os.path.exists(candidate):
            return candidate
    return None


def _find_ffprobe() -> str | None:
    return _find_tool("ffprobe")


def _find_ffmpeg() -> str | None:
    return _find_tool("ffmpeg")


# ---------------------------------------------------------------- pictures for the AI
PREVIEW_SIDE = 768                     # plenty for a model to recognise what's shown
MAX_PICTURE_BYTES = 80 * 1024 * 1024   # bigger "pictures" are skipped (posters, scans)


SCAN_SIDE = 1280                       # scanned pages: big enough to read numbers on an invoice


def _to_jpeg(image, side: int = PREVIEW_SIDE) -> bytes:
    import io

    from PIL import Image, ImageOps

    image = ImageOps.exif_transpose(image)  # phone photos taken sideways
    image.thumbnail((side, side))
    if image.mode in ("RGBA", "LA", "P", "PA"):  # see-through parts become white, not black
        image = image.convert("RGBA")
        flat = Image.new("RGB", image.size, (255, 255, 255))
        flat.paste(image, mask=image.getchannel("A"))
        image = flat
    elif image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()


def picture_preview(path: Path) -> bytes | None:
    """A small JPEG of a picture for the AI to look at, or None if it can't be read."""
    try:
        if path.stat().st_size > MAX_PICTURE_BYTES:
            return None
        from PIL import Image

        with Image.open(path) as image:
            image.draft("RGB", (PREVIEW_SIDE, PREVIEW_SIDE))  # fast for big JPEGs
            image.seek(0)                                      # first frame of a GIF
            return _to_jpeg(image)
    except Exception as exc:
        log.debug("No preview of %s with Pillow: %s", path.name, exc)
    if sys.platform == "darwin":  # HEIC and friends: macOS can convert them itself
        return _sips_preview(path)
    return None


def looks_scanned(text: str) -> bool:
    """A PDF with (almost) no text is a scan: its pages are pictures.
    A scanner app's one-line watermark doesn't count as text."""
    return len(re.sub(r"[^A-Za-z]", "", text or "")) < 40


def pdf_page_picture(path: Path) -> bytes | None:
    """The scanned picture on a PDF's first page as a JPEG, or None."""
    try:
        if path.stat().st_size > MAX_PICTURE_BYTES:
            return None
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            return None
        page = reader.pages[0]
        best = None
        for embedded in page.images:
            picture = embedded.image
            if picture is not None and (best is None or picture.width * picture.height > best.width * best.height):
                best = picture
        if best is None or min(best.size) < 200:  # logos and icons, not a scanned page
            return None
        turn = int(getattr(page, "rotation", 0) or 0) % 360
        if turn:
            best = best.rotate(-turn, expand=True)
        return _to_jpeg(best, SCAN_SIDE)
    except Exception as exc:
        log.debug("No page picture in %s: %s", path.name, exc)
        return None


def _sips_preview(path: Path) -> bytes | None:
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "preview.jpg"
        try:
            subprocess.run(["sips", "-s", "format", "jpeg", "-Z", str(PREVIEW_SIDE), str(path), "--out", str(out)],
                           capture_output=True, timeout=30, check=True)
            return out.read_bytes()
        except (OSError, subprocess.SubprocessError):
            return None


def video_frame(path: Path, duration: float = 0.0) -> bytes | None:
    """One small JPEG frame from the middle of a video (needs ffmpeg), or None."""
    exe = _find_ffmpeg()
    if not exe:
        log.info("ffmpeg not found - videos keep normal names")
        return None
    for at in ([duration * 0.4] if duration >= 2 else []) + [1.0, 0.0]:
        try:
            out = subprocess.run(
                [exe, "-v", "error", "-nostdin", "-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1",
                 "-vf", f"scale='min({PREVIEW_SIDE},iw)':-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4",
                 "pipe:1"],
                capture_output=True, timeout=60, creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("ffmpeg failed on %s: %s", path.name, exc)
            return None
        if out.returncode == 0 and out.stdout[:2] == b"\xff\xd8":
            return out.stdout
    return None


def resolution_label(width: int, height: int) -> str:
    side = min(width, height)  # portrait 1080x1920 is still "1080p"
    if side <= 0:
        return ""
    for limit, label in ((2160, "4K"), (1440, "1440p"), (1080, "1080p"), (720, "720p"), (480, "480p")):
        if side >= limit:
            return label
    return f"{side}p"


def duration_label(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds <= 0:
        return ""
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{round(seconds / 60)}min"
    hours, rest = divmod(seconds, 3600)
    return f"{hours}h{rest // 60:02d}m"


def _video_extra(path: Path) -> str:
    return _video_probe(path)[0]


def _video_probe(path: Path) -> tuple[str, float]:
    """('1080p 3min', length in seconds) - empty without ffprobe."""
    exe = _find_ffprobe()
    if not exe:
        return "", 0.0
    out = subprocess.run(
        [exe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW,
    )
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams") or [{}]
    width, height = int(streams[0].get("width") or 0), int(streams[0].get("height") or 0)
    duration = float((data.get("format") or {}).get("duration") or 0)
    return " ".join(p for p in (resolution_label(width, height), duration_label(duration)) if p), duration


def gather(path: Path, cfg) -> FileInfo:
    """Collect everything the rules and the renamer may need. Never raises
    for unreadable content - you just get fewer details."""
    st = path.stat()
    ext = split_name(path.name)[1].lower()
    info = FileInfo(
        path=path,
        size=st.st_size,
        mtime=st.st_mtime,
        category=cfg.category_for(ext) if ext else cfg.fallback_category,
    )
    info.sources = read_sources(path)
    kind = ext.rsplit(".", 1)[-1]
    try:
        if kind == "pdf":
            info.text, info.doc_title = _pdf_text(path)
        elif kind == "docx":
            info.text, info.doc_title = _docx_text(path)
        elif kind == "pptx":
            info.text, info.doc_title = _pptx_text(path)
        elif kind in ("xlsx", "xlsm"):
            info.text, info.doc_title = _xlsx_text(path)
        elif kind in TEXT_EXTS and st.st_size <= 5 * 1024 * 1024:
            info.text = _plain_text(path, kind)
        elif kind in IMAGE_EXTS:
            info.taken = _image_taken(path)
        elif kind in VIDEO_EXTS:
            info.extra, info.duration = _video_probe(path)
    except Exception as exc:  # a broken file must never stop the organizer
        log.debug("Could not read details of %s: %s", path.name, exc)
    return info
