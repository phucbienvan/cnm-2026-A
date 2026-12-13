from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.rag.text import ParsedChunk


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provide a SQLAlchemy ORM session with commit/rollback handling."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def find_document_by_hash(file_hash: str) -> dict[str, Any] | None:
    with session_scope() as db:
        document = db.scalar(select(Document).where(Document.file_hash == file_hash))
        if document is None:
            return None
        return {"id": document.id, "status": document.status, "chunk_count": document.chunk_count}


def create_document(
    document_id: str,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    with session_scope() as db:
        db.add(
            Document(
                id=UUID(document_id),
                filename=filename,
                content_type=content_type,
                file_hash=file_hash,
                storage_path=storage_path,
            )
        )


def mark_document_failed(document_id: str, message: str) -> None:
    with session_scope() as db:
        db.execute(
            update(Document)
            .where(Document.id == UUID(document_id))
            .values(status="failed", error_message=message[:2000])
        )


def store_chunks(
    document_id: str,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    with session_scope() as db:
        db.add_all(
            [
                DocumentChunk(
                    document_id=UUID(document_id),
                    chunk_index=index,
                    content=chunk.content,
                    page_number=chunk.page_number,
                    section_title=chunk.section_title,
                    metadata_=chunk.metadata,
                    embedding=embedding,
                )
                for index, (chunk, embedding) in enumerate(
                    zip(chunks, embeddings, strict=True)
                )
            ]
        )
        document = db.get(Document, UUID(document_id))
        if document is None:
            raise ValueError(f"Document {document_id} was not found")
        document.status = "ready"
        document.chunk_count = len(chunks)
        document.error_message = None


def list_documents() -> list[dict[str, Any]]:
    with session_scope() as db:
        rows = db.execute(
            select(
                Document.id,
                Document.filename,
                Document.status,
                Document.error_message,
                Document.chunk_count,
                Document.created_at,
            ).order_by(Document.created_at.desc())
        )
        return [dict(row) for row in rows.mappings()]


def delete_document(document_id: str) -> str | None:
    with session_scope() as db:
        document = db.get(Document, UUID(document_id))
        if document is None:
            return None
        storage_path = document.storage_path
        db.delete(document)
        return storage_path


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    candidate_limit = max(limit * 4, 20)
    query_vector = embedding
    query_ts = func.websearch_to_tsquery("simple", query)
    distance = DocumentChunk.embedding.cosine_distance(query_vector)
    rank = func.row_number()

    semantic = (
        select(
            DocumentChunk.id.label("id"),
            rank.over(order_by=distance).label("rank"),
        )
        .order_by(distance)
        .limit(candidate_limit)
        .cte("semantic")
    )
    keyword_rank = func.ts_rank_cd(DocumentChunk.search_vector, query_ts)
    keyword = (
        select(
            DocumentChunk.id.label("id"),
            rank.over(order_by=keyword_rank.desc()).label("rank"),
        )
        .where(DocumentChunk.search_vector.op("@@")(query_ts))
        .order_by(keyword_rank.desc())
        .limit(candidate_limit)
        .cte("keyword")
    )
    fused = (
        select(
            func.coalesce(semantic.c.id, keyword.c.id).label("id"),
            (
                func.coalesce(1.0 / (60 + semantic.c.rank), 0.0)
                + func.coalesce(1.0 / (60 + keyword.c.rank), 0.0)
            ).label("score"),
        )
        .select_from(semantic.join(keyword, semantic.c.id == keyword.c.id, full=True))
        .cte("fused")
    )

    with session_scope() as db:
        rows = db.execute(
            select(
                DocumentChunk.id.label("id"),
                DocumentChunk.document_id.label("document_id"),
                DocumentChunk.content.label("content"),
                DocumentChunk.page_number.label("page_number"),
                DocumentChunk.section_title.label("section_title"),
                Document.filename.label("filename"),
                fused.c.score.label("score"),
                (1 - distance).label("semantic_similarity"),
                DocumentChunk.search_vector.op("@@")(query_ts).label("keyword_match"),
            )
            .join(fused, fused.c.id == DocumentChunk.id)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(Document.status == "ready")
            .order_by(fused.c.score.desc())
            .limit(limit)
        ).mappings()
        return [dict(row) for row in rows]
