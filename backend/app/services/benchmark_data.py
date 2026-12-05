"""Validate and persist original benchmark files outside the public web root."""
from io import BytesIO
import json
from pathlib import Path
import re
import warnings

from PIL import Image, UnidentifiedImageError

from app.config import settings

MAX_BYTES = 20 * 1024 * 1024
IMAGE_FORMATS = {"PNG": {".png"}, "JPEG": {".jpg", ".jpeg"}, "WEBP": {".webp"}, "GIF": {".gif"}, "BMP": {".bmp"}}


def filename_for(raw):
    name = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or len(name) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise ValueError("请上传文件名有效的 JSON 文件或图片")
    return name


def validate_file(filename, content):
    if not content:
        raise ValueError("上传文件不能为空")
    if len(content) > MAX_BYTES:
        raise ValueError("文件不能超过 20 MB")
    suffix = Path(filename).suffix.lower()
    if suffix == ".json":
        def invalid_constant(value):
            raise ValueError("invalid JSON constant")
        try:
            json.loads(content.decode("utf-8-sig"), parse_constant=invalid_constant)
        except (UnicodeError, ValueError, RecursionError):
            raise ValueError("JSON 文件内容无效，请上传 UTF-8 编码的标准 JSON 文件") from None
        return {"kind": "json", "content_type": "application/json", "width": None, "height": None}
    if suffix not in set().union(*IMAGE_FORMATS.values()):
        raise ValueError("支持 JSON、PNG、JPG、JPEG、WEBP、GIF、BMP 文件")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as image:
                if suffix not in IMAGE_FORMATS.get(image.format, set()):
                    raise ValueError("图片内容与文件扩展名不符")
                if image.width * image.height > 30_000_000:
                    raise ValueError("图片分辨率不能超过 3000 万像素")
                result = {"kind": "image", "content_type": Image.MIME[image.format], "width": image.width, "height": image.height}
                image.verify()
                return result
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError("图片内容无效或无法读取，请重新上传") from None


def file_path(key):
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("无效的基准数据文件标识")
    return Path(settings.benchmark_data_dir).resolve() / key


def store_file(key, content):
    path = file_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)


def remove_file(key):
    file_path(key).unlink(missing_ok=True)
