import hashlib
from pathlib import Path
from uuid import uuid4

from docling.chunking import HybridChunker
from docling.document_converter import DocumentConverter

from app.core.config import get_settings
from app.rag.database import (
    create_document,
    find_document_by_hash,
    mark_document_failed,
    store_chunks,
)
from app.rag.openai_service import embed_texts
from app.rag.text import ParsedChunk, extract_chunk_metadata


def ingest_upload(filename: str, content_type: str | None, data: bytes) -> tuple[str, int]:
    settings = get_settings()
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise ValueError(f"Tệp vượt quá giới hạn {settings.max_upload_mb} MB")

    file_hash = hashlib.sha256(data).hexdigest()
    existing = find_document_by_hash(file_hash)
    if existing and existing["status"] == "ready":
        return str(existing["id"]), int(existing["chunk_count"])
    if existing:
        raise ValueError(f"Tệp đã tồn tại với trạng thái {existing['status']}")

    document_id = str(uuid4())
    suffix = Path(filename).suffix.lower()
    storage_path = settings.upload_dir / f"{document_id}{suffix}"
    storage_path.write_bytes(data)
    create_document(document_id, filename, content_type, file_hash, str(storage_path))

    try:
        document = DocumentConverter().convert(storage_path).document
        chunker = HybridChunker()
        chunks: list[ParsedChunk] = []
        for chunk in chunker.chunk(dl_doc=document):
            content = chunker.contextualize(chunk=chunk).strip()
            if not content:
                continue
            page_number, section_title, metadata = extract_chunk_metadata(chunk)
            chunks.append(
                ParsedChunk(
                    content=content,
                    page_number=page_number,
                    section_title=section_title,
                    metadata=metadata,
                )
            )

        if not chunks:
            raise ValueError("Docling không trích xuất được nội dung từ tệp")

        embeddings = embed_texts(chunk.content for chunk in chunks)
        store_chunks(document_id, chunks, embeddings)
        return document_id, len(chunks)
    except Exception as exc:
        mark_document_failed(document_id, str(exc))
        raise
