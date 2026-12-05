from __future__ import annotations

import io
import re
import zipfile
from pathlib import PurePosixPath

from defusedxml.ElementTree import fromstring

MAX_FILES = 1
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 30 * 1024 * 1024
MAX_TEXT_CHARS = 60000
EXTENSIONS = (".pdf", ".docx", ".xlsx", ".xls", ".md", ".txt", ".csv")


class DocumentError(ValueError):
    pass


def _office_archive(content: bytes):
    archive = zipfile.ZipFile(io.BytesIO(content))
    entries = archive.infolist()
    if len(entries) > 3000 or sum(item.file_size for item in entries) > 100 * 1024 * 1024:
        archive.close()
        raise DocumentError("文件解压后过大，请精简文档后上传")
    if any(item.file_size > 20 * 1024 * 1024 and item.filename.endswith(".xml") for item in entries):
        archive.close()
        raise DocumentError("文件中的 XML 内容过大，请拆分文档")
    return archive


def _text_blocks(lines, label, block_size=2500):
    collected, size, first, last, total = [], 0, 0, 0, 0
    for index, text in lines:
        text = str(text).strip()
        if not text:
            continue
        total += len(text)
        if total > MAX_TEXT_CHARS:
            raise DocumentError("提取文字超过 6 万字，请拆分文件")
        if collected and size + len(text) > block_size:
            yield label(first, last), "\n".join(collected)
            collected, size = [], 0
        if not collected:
            first = index
        last = index
        collected.append(text); size += len(text) + 1
    if collected:
        yield label(first, last), "\n".join(collected)


def extract_document(filename: str, content: bytes, file_id: str) -> tuple[dict, list[dict]]:
    name = PurePosixPath(filename.replace("\\", "/")).name[:255]
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in EXTENSIONS:
        raise DocumentError(f"{name}：不支持该格式，请上传 PDF、DOCX、Excel 或文本文件")
    if not content or len(content) > MAX_FILE_BYTES:
        raise DocumentError(f"{name}：文件为空或超过 10 MB")
    sections, warnings = [], []
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(content))
            if reader.is_encrypted:
                raise DocumentError("加密 PDF 请先解密后上传")
            if len(reader.pages) > 300:
                raise DocumentError("PDF 超过 300 页，请拆分后上传")
            total = 0
            for index, page in enumerate(reader.pages, 1):
                text = page.extract_text() or ""
                total += len(text)
                if total > MAX_TEXT_CHARS:
                    raise DocumentError("提取文字超过 6 万字，请拆分文件")
                if text.strip():
                    sections.append((f"第 {index} 页", text))
                else:
                    warnings.append(f"第 {index} 页未提取到文字，图片将作为多模态输入参与评审")
        elif suffix == ".docx":
            with _office_archive(content) as archive:
                parts = ["word/document.xml"] + sorted(item for item in archive.namelist() if re.fullmatch(r"word/(?:footnotes|endnotes|comments|header\d+|footer\d+)\.xml", item))
                for part in parts:
                    root = fromstring(archive.read(part))
                    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                    paragraphs = []
                    for index, paragraph in enumerate(root.iter(namespace + "p"), 1):
                        text = "".join(node.text or "" for node in paragraph.iter(namespace + "t"))
                        paragraphs.append((index, text))
                    prefix = "正文" if part == "word/document.xml" else PurePosixPath(part).stem
                    sections.extend(_text_blocks(paragraphs, lambda first, last, prefix=prefix: f"{prefix} · 第 {first}–{last} 段"))
                if any("/media/" in item for item in archive.namelist()):
                    warnings.append("文档中的图片已提取并作为多模态输入参与评审")
        elif suffix in {".xlsx", ".xls"}:
            if suffix == ".xlsx":
                from openpyxl import load_workbook
                with _office_archive(content):
                    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=False, keep_links=False)
                try:
                    if len(workbook.worksheets) > 30:
                        raise DocumentError("工作表超过 30 个，请拆分文件")
                    sheets = [(sheet.title, sheet.iter_rows(values_only=True)) for sheet in workbook.worksheets]
                    sections.extend(_spreadsheet_sections(sheets))
                finally:
                    workbook.close()
            else:
                import xlrd
                workbook = xlrd.open_workbook(file_contents=content, on_demand=True)
                try:
                    if workbook.nsheets > 30:
                        raise DocumentError("工作表超过 30 个，请拆分文件")
                    sections.extend(_spreadsheet_sections((sheet.name, (sheet.row_values(index) for index in range(sheet.nrows))) for sheet in workbook.sheets()))
                finally:
                    workbook.release_resources()
        else:
            try:
                text = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = content.decode("gb18030")
            if "\x00" in text:
                raise DocumentError("文件不是可读取的文本")
            sections.extend(_text_blocks(enumerate(text.splitlines(), 1), lambda first, last: f"第 {first}–{last} 行"))
        segments = []
        for location, text in sections:
            text = text.replace("\x00", "").strip()
            for offset in range(0, len(text), 6000):
                fragment = text[offset:offset + 6000]
                if fragment:
                    segments.append({"id": f"{file_id}-s{len(segments) + 1}", "file_id": file_id, "filename": name,
                                     "location": location + (f" · 片段 {offset // 6000 + 1}" if len(text) > 6000 else ""), "text": fragment})
        chars = sum(len(item["text"]) for item in segments)
        if chars > MAX_TEXT_CHARS:
            raise DocumentError("提取文字超过 6 万字，请拆分文件")
        metadata = {"id": file_id, "name": name, "size": len(content), "characters": chars, "segments": len(segments), "warnings": warnings[:30]}
        return metadata, segments
    except DocumentError as exc:
        raise DocumentError(f"{name}：{exc}") from None
    except Exception:
        raise DocumentError(f"{name}：文件解析失败，请检查文件是否损坏或格式是否正确") from None


def _spreadsheet_sections(sheets):
    from openpyxl.utils import get_column_letter
    cells, characters = 0, 0
    for name, rows in sheets:
        material = []
        for index, row in enumerate(rows, 1):
            cells += len(row)
            if cells > 100000:
                raise DocumentError("表格超过 10 万个单元格，请拆分文件")
            values = [f"{get_column_letter(column)}={str(value)}" for column, value in enumerate(row, 1) if value is not None and str(value).strip()]
            characters += sum(len(value) for value in values)
            if characters > MAX_TEXT_CHARS:
                raise DocumentError("提取文字超过 6 万字，请拆分文件")
            if values:
                material.append((index, f"第 {index} 行：" + " ｜ ".join(values)))
        yield from _text_blocks(material, lambda first, last, name=name: f"工作表 {name} · 第 {first}–{last} 行")
