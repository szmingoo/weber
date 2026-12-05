"""Extract embedded document images for multimodal AI calls.

Flowcharts, prototypes and screenshots are often stored as pictures inside
DOCX/PDF/XLSX files.  Plain-text extraction ignores them, so we normalize a
bounded set of images into data URLs that can be sent to an OpenAI-compatible
vision model alongside the extracted text.
"""
from __future__ import annotations

import base64
import io
import zipfile
from pathlib import PurePosixPath

from PIL import Image, ImageOps

MAX_IMAGES = 12
MAX_SOURCE_IMAGE_BYTES = 12 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 12 * 1024 * 1024
MAX_SIDE = 1400
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}


def _normalized(data: bytes, name: str, location: str, index: int) -> dict | None:
    if not data or len(data) > MAX_SOURCE_IMAGE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source)
            if image.mode in {"RGBA", "LA", "P"}:
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=78, optimize=True)
            normalized = buffer.getvalue()
    except Exception:
        return None
    if not normalized or len(normalized) > MAX_SOURCE_IMAGE_BYTES:
        return None
    return {
        "id": f"img-{index + 1}",
        "name": name[:120],
        "location": location[:120],
        "mime": "image/jpeg",
        "size": len(normalized),
        "url": "data:image/jpeg;base64," + base64.b64encode(normalized).decode("ascii"),
    }


def extract_images(filename: str, content: bytes) -> list[dict]:
    """Return bounded, normalized images embedded in a document."""
    if not content:
        return []
    name = PurePosixPath(filename.replace("\\", "/")).name
    suffix = PurePosixPath(name).suffix.lower()
    found: list[dict] = []
    try:
        if suffix in {".docx", ".xlsx"}:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                entries = [item for item in archive.infolist()
                           if (item.filename.startswith(("word/media/", "xl/media/"))
                               and PurePosixPath(item.filename).suffix.lower() in IMAGE_SUFFIXES)]
                for item in entries[:MAX_IMAGES * 3]:
                    image = _normalized(archive.read(item), PurePosixPath(item.filename).name,
                                        "文档内嵌图片", len(found))
                    if image:
                        found.append(image)
        elif suffix == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(content))
            if reader.is_encrypted:
                return []
            for page_number, page in enumerate(reader.pages, 1):
                for item in page.images:
                    image = _normalized(item.data, getattr(item, "name", f"第{page_number}页图片"),
                                        f"PDF 第 {page_number} 页", len(found))
                    if image:
                        found.append(image)
                    if len(found) >= MAX_IMAGES * 3:
                        break
                if len(found) >= MAX_IMAGES * 3:
                    break
    except Exception:
        return []

    total, kept = 0, []
    for image in found:
        if len(kept) >= MAX_IMAGES or total + image["size"] > MAX_TOTAL_IMAGE_BYTES:
            break
        kept.append(image)
        total += image["size"]
    return kept
