import re
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePath

from pypdf import PdfReader

from app.errors import ApiError

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 400_000
MAX_PDF_PAGES = 250
TOKEN_PART = re.compile(r"\w+|[^\w\s]", re.UNICODE)
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+)$")


@dataclass(frozen=True)
class ParsedDocument:
    content: str
    page_starts: list[list[int]]


@dataclass(frozen=True)
class ChunkText:
    content: str
    section_title: str | None
    page: int | None
    token_count: int


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text.removeprefix("\ufeff")).replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return re.sub(r"\n{4,}", "\n\n\n", text).strip()


def validate_text(content: str) -> str:
    content = normalize(content)
    if not content or not content.replace("\u200b", "").strip():
        raise ApiError(422, "DOCUMENT_EMPTY", "Документ не содержит текста")
    if len(content) > MAX_TEXT_CHARS or any(ord(char) < 32 and char not in "\t\n" for char in content):
        raise ApiError(422, "DOCUMENT_INVALID", "Недопустимый размер текста или управляющие символы")
    return content


def parse_upload(data: bytes, filename: str, media_type: str | None = None) -> ParsedDocument:
    if len(data) > MAX_FILE_BYTES:
        raise ApiError(413, "DOCUMENT_TOO_LARGE", "Максимальный размер файла — 10 МиБ")
    suffix = PurePath(filename).suffix.lower()
    generic_types = {None, "", "application/octet-stream"}
    if suffix in {".txt", ".md", ".markdown"} and media_type in generic_types | {"text/plain", "text/markdown", "text/x-markdown"}:
        try:
            return ParsedDocument(validate_text(data.decode("utf-8-sig")), [])
        except UnicodeDecodeError:
            raise ApiError(422, "DOCUMENT_ENCODING", "Сохраните текстовый файл в UTF-8") from None
    if suffix != ".pdf" or media_type not in generic_types | {"application/pdf"} or not data.startswith(b"%PDF-"):
        raise ApiError(415, "DOCUMENT_FORMAT", "Поддерживаются TXT, Markdown и PDF с текстовым слоем")
    try:
        reader = PdfReader(BytesIO(data), strict=False)
        if reader.is_encrypted or len(reader.pages) > MAX_PDF_PAGES:
            raise ApiError(422, "DOCUMENT_PDF_LIMIT", "PDF зашифрован или содержит более 250 страниц")
        texts = []
        starts = []
        offset = 0
        for number, page in enumerate(reader.pages, 1):
            chunk = normalize(page.extract_text() or "")
            if not chunk:
                continue
            starts.append([offset, number])
            offset += len(chunk) + 2
            if offset > MAX_TEXT_CHARS:
                raise ApiError(422, "DOCUMENT_PDF_LIMIT", "Извлечённый текст PDF превышает лимит")
            texts.append(chunk)
    except ApiError:
        raise
    except Exception:
        raise ApiError(422, "DOCUMENT_PDF_INVALID", "Не удалось прочитать PDF") from None
    if not any(texts):
        raise ApiError(422, "DOCUMENT_PDF_NO_TEXT", "В PDF отсутствует пригодный текстовый слой")
    return ParsedDocument(validate_text("\n\n".join(texts)), starts)


def token_spans(text: str):
    for match in TOKEN_PART.finditer(text):
        # Four UTF-8 bytes per unit plus a boundary for each word or punctuation mark.
        start = match.start()
        size = 0
        for position in range(start, match.end()):
            size += len(text[position].encode("utf-8"))
            if size >= 4:
                yield start, position + 1
                start = position + 1
                size = 0
        if start < match.end():
            yield start, match.end()


def estimate_tokens(text: str) -> int:
    return sum(1 for _ in token_spans(text))


def sections(content):
    position = 0
    start = 0
    title = None
    for line in content.splitlines(keepends=True):
        match = HEADING.match(line)
        if match:
            yield title, content[start:position]
            start = position
            title = match.group(1).strip()[:240]
        position += len(line)
    yield title, content[start:]


def chunk_text(content: str, starts: list[list[int]], size: int, overlap: int):
    offsets = starts or [[0, None]]
    for index, (offset, page) in enumerate(offsets):
        stop = offsets[index + 1][0] if index + 1 < len(offsets) else len(content)
        for title, section in sections(content[offset:stop]):
            spans = list(token_spans(section))
            start = 0
            while start < len(spans):
                end = min(start + size, len(spans))
                text = section[spans[start][0]:spans[end - 1][1]].strip()
                yield ChunkText(text, title, page, end - start)
                if end == len(spans):
                    break
                start = end - overlap
