"""Personal RAG service: upload, extract, chunk, search, and delete user documents."""

from __future__ import annotations

import hashlib
import re
import unicodedata
import io
import os
import uuid
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.db.models import Document, DocumentChunk
from backend.app.services.document_processing import (
    DATA_DIR,
    DocumentProcessingError,
    SUPPORTED_EXTENSIONS,
    process_document,
)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB per file
MAX_PERSONAL_DOCUMENTS_PER_USER = 30
MAX_PERSONAL_STORAGE_BYTES_PER_USER = 50 * 1024 * 1024  # 50 MB total per user
MAX_DOCX_ZIP_ENTRIES = 500
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB uncompressed cap
MAX_DOCX_COMPRESSION_RATIO = 100.0
EXTENSION_TO_TYPE = {ext: doc_type for doc_type, ext in SUPPORTED_EXTENSIONS.items()}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _validate_docx_zip_safety(file_bytes: bytes) -> None:
    """Inspect DOCX archive metadata before extraction to block zip bombs."""
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes), "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ZIP_ENTRIES:
                raise PersonalDocumentValidationError(
                    "Tệp DOCX chứa quá nhiều thành phần lồng nhau và bị từ chối vì lý do bảo mật."
                )

            total_uncompressed = 0
            total_compressed = 0
            for info in infos:
                if info.file_size < 0 or info.compress_size < 0:
                    raise PersonalDocumentValidationError("Tệp DOCX có cấu trúc nén không hợp lệ.")
                total_uncompressed += info.file_size
                total_compressed += info.compress_size
                if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise PersonalDocumentValidationError(
                        "Tệp DOCX vượt quá giới hạn giải nén an toàn (50 MB)."
                    )

            if total_compressed > 0 and (total_uncompressed / total_compressed) > MAX_DOCX_COMPRESSION_RATIO:
                raise PersonalDocumentValidationError(
                    "Tệp DOCX có tỷ lệ nén bất thường (nghi ngờ zip bomb) và đã bị từ chối."
                )
    except PersonalDocumentValidationError:
        raise
    except zipfile.BadZipFile:
        raise PersonalDocumentValidationError(
            "Tệp DOCX không đúng định dạng hoặc bị hỏng."
        ) from None


def _check_user_storage_quota(
    session: Session,
    *,
    user_id: int,
    incoming_bytes: int,
    data_root: Path,
) -> None:
    """Enforce per-user document count and cumulative disk storage quotas."""
    max_docs = _env_int("MAX_PERSONAL_DOCUMENTS_PER_USER", MAX_PERSONAL_DOCUMENTS_PER_USER)
    max_bytes = _env_int(
        "MAX_PERSONAL_STORAGE_BYTES_PER_USER",
        MAX_PERSONAL_STORAGE_BYTES_PER_USER,
    )

    docs = session.scalars(
        select(Document).where(Document.owner_user_id == user_id)
    ).all()

    if len(docs) >= max_docs:
        raise PersonalDocumentValidationError(
            f"Bạn đã đạt giới hạn tối đa {max_docs} tài liệu cá nhân. "
            "Hãy xóa bớt tài liệu cũ trước khi tải lên."
        )

    used_bytes = 0
    for doc in docs:
        try:
            p = (data_root / Path(doc.storage_path)).resolve()
            if p.is_relative_to(data_root) and p.is_file():
                used_bytes += p.stat().st_size
        except OSError:
            continue

    if used_bytes + incoming_bytes > max_bytes:
        limit_mb = round(max_bytes / (1024 * 1024), 1)
        raise PersonalDocumentValidationError(
            f"Tổng dung lượng kho tài liệu cá nhân vượt quá giới hạn {limit_mb} MB."
        )


class PersonalDocumentError(Exception):
    """Base error for personal document management."""


class PersonalDocumentValidationError(PersonalDocumentError):
    """Raised when uploaded file metadata, extension, or content is invalid."""


class PersonalDocumentDuplicateError(PersonalDocumentError):
    """Raised when the user already uploaded an identical file."""


class PersonalDocumentNotFoundError(PersonalDocumentError):
    """Raised when a document is missing or not owned by the user."""


def _sanitize_filename(filename: str) -> str:
    name = Path(filename).name.strip()
    if not name:
        return "document.txt"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    return safe[:120] or "document.txt"


def _normalize_for_search(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _tokenize(text: str) -> list[str]:
    norm = _normalize_for_search(text)
    if not norm:
        return []
    return [tok for tok in norm.split(" ") if len(tok) >= 2]


def _score_chunk(query: str, title: str, content: str) -> float:
    """Compute a lexical + phrase relevance score supporting English and Vietnamese."""
    q_norm = _normalize_for_search(query)
    if not q_norm:
        return 0.0

    c_norm = _normalize_for_search(content)
    t_norm = _normalize_for_search(title)
    if not c_norm and not t_norm:
        return 0.0

    q_ascii = _strip_accents(q_norm)
    c_ascii = _strip_accents(c_norm)
    t_ascii = _strip_accents(t_norm)

    score = 0.0

    # Exact phrase bonus
    if q_norm in c_norm:
        score += 8.0
    elif len(q_ascii) >= 3 and q_ascii in c_ascii:
        score += 5.5

    if q_norm in t_norm:
        score += 4.0
    elif len(q_ascii) >= 3 and q_ascii in t_ascii:
        score += 2.5

    # Token overlap (both accented and accent-insensitive)
    q_tokens = _tokenize(q_norm)
    if q_tokens:
        c_token_set = set(_tokenize(c_norm))
        t_token_set = set(_tokenize(t_norm))
        c_ascii_set = set(_tokenize(c_ascii))
        t_ascii_set = set(_tokenize(t_ascii))

        unique_q = list(dict.fromkeys(q_tokens))
        matched_exact = 0
        matched_ascii = 0

        for tok in unique_q:
            tok_ascii = _strip_accents(tok)
            if tok in c_token_set:
                matched_exact += 1
                score += 2.0
            elif tok_ascii in c_ascii_set:
                matched_ascii += 1
                score += 1.3

            if tok in t_token_set:
                score += 1.2
            elif tok_ascii in t_ascii_set:
                score += 0.8

        coverage = (matched_exact + matched_ascii) / len(unique_q)
        score += coverage * 3.0

        # Bigram match bonus for multi-word queries
        if len(q_tokens) >= 2:
            for idx in range(len(q_tokens) - 1):
                bigram = f"{q_tokens[idx]} {q_tokens[idx + 1]}"
                if bigram in c_norm:
                    score += 2.5
                elif _strip_accents(bigram) in c_ascii:
                    score += 1.5

    return round(score, 4)


def upload_and_index_personal_document(
    session: Session,
    *,
    user_id: int,
    filename: str,
    file_bytes: bytes,
    title: str | None = None,
    data_dir: Path = DATA_DIR,
) -> dict[str, Any]:
    """Store, extract, chunk, and index a personal document for one student."""
    if not filename or not filename.strip():
        raise PersonalDocumentValidationError("Tên tệp không hợp lệ.")

    ext = Path(filename).suffix.lower()
    doc_type = EXTENSION_TO_TYPE.get(ext)
    if doc_type is None:
        supported = ", ".join(sorted(EXTENSION_TO_TYPE.keys()))
        raise PersonalDocumentValidationError(
            f"Định dạng tệp không được hỗ trợ. Chỉ chấp nhận: {supported}."
        )

    if not file_bytes:
        raise PersonalDocumentValidationError("Tệp tải lên đang trống.")

    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise PersonalDocumentValidationError(
            "Kích thước tệp vượt quá giới hạn 10 MB."
        )

    if doc_type == "docx":
        _validate_docx_zip_safety(file_bytes)

    data_root = Path(data_dir).resolve()
    _check_user_storage_quota(
        session,
        user_id=user_id,
        incoming_bytes=len(file_bytes),
        data_root=data_root,
    )

    content_hash = hashlib.sha256(file_bytes).hexdigest()

    existing = session.scalar(
        select(Document).where(
            Document.owner_user_id == user_id,
            Document.content_hash == content_hash,
        )
    )
    if existing is not None:
        raise PersonalDocumentDuplicateError(
            f"Tài liệu này đã tồn tại trong kho của bạn ('{existing.title}')."
        )

    safe_name = _sanitize_filename(filename)
    doc_title = (title or "").strip() or Path(filename).stem.strip() or safe_name
    doc_title = doc_title[:255]

    relative_path = Path("personal_documents") / f"user_{user_id}" / f"{uuid.uuid4().hex[:12]}_{safe_name}"
    full_path = (data_root / relative_path).resolve()
    if not full_path.is_relative_to(data_root):
        raise PersonalDocumentValidationError("Đường dẫn lưu trữ không hợp lệ.")

    full_path.parent.mkdir(parents=True, exist_ok=True)
    full_path.write_bytes(file_bytes)

    document = Document(
        owner_user_id=user_id,
        title=doc_title,
        original_filename=Path(filename).name[:255],
        document_type=doc_type,
        storage_path=relative_path.as_posix(),
        content_hash=content_hash,
        source_name="Personal Upload",
        usage_permission_status="granted",
        processing_status="pending",
    )
    session.add(document)

    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        full_path.unlink(missing_ok=True)
        raise PersonalDocumentDuplicateError(
            "Tài liệu này đã tồn tại trong kho của bạn."
        ) from None
    except Exception:
        session.rollback()
        full_path.unlink(missing_ok=True)
        raise

    session.refresh(document)

    try:
        chunk_count = process_document(
            session=session,
            document_id=document.id,
            data_dir=data_root,
        )
    except DocumentProcessingError as exc:
        # Remove broken upload so user can retry with a readable file
        failed_doc = session.get(Document, document.id)
        if failed_doc is not None:
            session.delete(failed_doc)
            session.commit()
        full_path.unlink(missing_ok=True)
        raise PersonalDocumentValidationError(
            f"Không thể trích xuất nội dung từ tệp: {exc}"
        ) from None

    indexed_doc = session.get(Document, document.id)
    assert indexed_doc is not None
    indexed_doc.processing_status = "indexed"
    indexed_doc.embedding_model = "lexical-keyword-v1"
    indexed_doc.processing_error = None
    session.commit()
    session.refresh(indexed_doc)

    return {
        "id": indexed_doc.id,
        "title": indexed_doc.title,
        "original_filename": indexed_doc.original_filename,
        "document_type": indexed_doc.document_type,
        "processing_status": indexed_doc.processing_status,
        "chunk_count": chunk_count,
        "created_at": indexed_doc.created_at,
    }


def list_personal_documents(
    session: Session,
    *,
    user_id: int,
) -> dict[str, Any]:
    """List all personal documents owned by the user with chunk counts."""
    chunk_count_subq = (
        select(func.count(DocumentChunk.id))
        .where(DocumentChunk.document_id == Document.id)
        .correlate(Document)
        .scalar_subquery()
    )

    rows = session.execute(
        select(Document, chunk_count_subq.label("chunk_count"))
        .where(Document.owner_user_id == user_id)
        .order_by(Document.created_at.desc(), Document.id.desc())
    ).all()

    items = [
        {
            "id": doc.id,
            "title": doc.title,
            "original_filename": doc.original_filename,
            "document_type": doc.document_type,
            "processing_status": doc.processing_status,
            "chunk_count": int(count or 0),
            "created_at": doc.created_at,
        }
        for doc, count in rows
    ]
    total_chunks = sum(item["chunk_count"] for item in items)
    return {
        "total": len(items),
        "total_chunks": total_chunks,
        "items": items,
    }


def get_personal_document_chunks(
    session: Session,
    *,
    user_id: int,
    document_id: int,
    limit: int = 50,
) -> dict[str, Any]:
    """Return extracted text chunks for an owned document."""
    doc = session.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.owner_user_id == user_id,
        )
    )
    if doc is None:
        raise PersonalDocumentNotFoundError("Không tìm thấy tài liệu cá nhân.")

    chunks = session.scalars(
        select(DocumentChunk)
        .where(DocumentChunk.document_id == doc.id)
        .order_by(DocumentChunk.chunk_index.asc())
        .limit(limit)
    ).all()

    return {
        "document_id": doc.id,
        "title": doc.title,
        "original_filename": doc.original_filename,
        "items": [
            {
                "chunk_index": ch.chunk_index,
                "page_number": ch.page_number,
                "content": ch.content,
            }
            for ch in chunks
        ],
    }


def delete_personal_document(
    session: Session,
    *,
    user_id: int,
    document_id: int,
    data_dir: Path = DATA_DIR,
) -> None:
    """Delete an owned personal document from DB and disk."""
    doc = session.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.owner_user_id == user_id,
        )
    )
    if doc is None:
        raise PersonalDocumentNotFoundError("Không tìm thấy tài liệu cá nhân.")

    storage_path = doc.storage_path
    session.delete(doc)
    session.commit()

    try:
        data_root = Path(data_dir).resolve()
        full_path = (data_root / Path(storage_path)).resolve()
        if full_path.is_relative_to(data_root) and full_path.is_file():
            full_path.unlink(missing_ok=True)
    except Exception:
        pass


def search_personal_documents(
    session: Session,
    *,
    user_id: int,
    query: str,
    top_k: int = 5,
    document_id: int | None = None,
) -> list[dict[str, Any]]:
    """Retrieve the most relevant chunks strictly from the user's indexed personal documents."""
    cleaned_query = query.strip()
    if not cleaned_query:
        return []

    filters = [
        Document.owner_user_id == user_id,
        Document.processing_status == "indexed",
    ]
    if document_id is not None:
        filters.append(Document.id == document_id)

    rows = session.execute(
        select(DocumentChunk, Document)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(*filters)
    ).all()

    scored: list[tuple[float, DocumentChunk, Document]] = []
    for chunk, doc in rows:
        score = _score_chunk(cleaned_query, doc.title, chunk.content)
        if score > 0:
            scored.append((score, chunk, doc))

    scored.sort(key=lambda item: (-item[0], item[1].document_id, item[1].chunk_index))

    results: list[dict[str, Any]] = []
    for score, chunk, doc in scored[:top_k]:
        results.append(
            {
                "document_id": doc.id,
                "document_title": doc.title,
                "original_filename": doc.original_filename,
                "chunk_index": chunk.chunk_index,
                "page_number": chunk.page_number,
                "content": chunk.content,
                "score": score,
            }
        )
    return results
