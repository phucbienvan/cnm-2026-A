import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.rag.text import ParsedChunk


@contextmanager
def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _as_uuid(document_id: str | uuid.UUID) -> uuid.UUID:
    return document_id if isinstance(document_id, uuid.UUID) else uuid.UUID(document_id)


def find_document_by_hash(file_hash: str) -> dict[str, Any] | None:
    with get_session() as session:
        doc = session.scalar(select(Document).where(Document.file_hash == file_hash))
        if doc is None:
            return None
        return {
            "id": doc.id,
            "filename": doc.filename,
            "content_type": doc.content_type,
            "file_hash": doc.file_hash,
            "storage_path": doc.storage_path,
            "status": doc.status,
            "error_message": doc.error_message,
            "chunk_count": doc.chunk_count,
            "created_at": doc.created_at,
        }


def create_document(
    document_id: str,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    with get_session() as session:
        session.add(
            Document(
                id=_as_uuid(document_id),
                filename=filename,
                content_type=content_type,
                file_hash=file_hash,
                storage_path=storage_path,
            )
        )


def mark_document_failed(document_id: str, message: str) -> None:
    with get_session() as session:
        session.execute(
            update(Document)
            .where(Document.id == _as_uuid(document_id))
            .values(status="failed", error_message=message[:2000])
        )


def store_chunks(
    document_id: str,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    doc_uuid = _as_uuid(document_id)
    chunk_records = [
        DocumentChunk(
            document_id=doc_uuid,
            chunk_index=index,
            content=chunk.content,
            page_number=chunk.page_number,
            section_title=chunk.section_title,
            metadata_=chunk.metadata,
            embedding=embedding,
        )
        for index, (chunk, embedding) in enumerate(zip(chunks, embeddings))
    ]

    with get_session() as session:
        session.add_all(chunk_records)
        session.execute(
            update(Document)
            .where(Document.id == doc_uuid)
            .values(status="ready", chunk_count=len(chunks), error_message=None)
        )


def list_documents() -> list[dict[str, Any]]:
    stmt = select(
        Document.id,
        Document.filename,
        Document.status,
        Document.error_message,
        Document.chunk_count,
        Document.created_at,
    ).order_by(Document.created_at.desc())

    with get_session() as session:
        rows = session.execute(stmt).mappings().all()
        return [dict(row) for row in rows]


def delete_document(document_id: str) -> str | None:
    with get_session() as session:
        return session.scalar(
            delete(Document)
            .where(Document.id == _as_uuid(document_id))
            .returning(Document.storage_path)
        )


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    candidate_limit = max(limit * 4, 20)
    distance = DocumentChunk.embedding.cosine_distance(embedding)
    ts_query = func.websearch_to_tsquery("simple", query)
    ts_rank = func.ts_rank_cd(DocumentChunk.search_vector, ts_query)
    keyword_match = DocumentChunk.search_vector.bool_op("@@")(ts_query)

    semantic_cte = (
        select(
            DocumentChunk.id.label("id"),
            func.row_number().over(order_by=distance).label("rank"),
        )
        .order_by(distance)
        .limit(candidate_limit)
        .cte("semantic")
    )

    keyword_cte = (
        select(
            DocumentChunk.id.label("id"),
            func.row_number().over(order_by=ts_rank.desc()).label("rank"),
        )
        .where(keyword_match)
        .order_by(ts_rank.desc())
        .limit(candidate_limit)
        .cte("keyword")
    )

    rrf_score = (
        func.coalesce(1.0 / (60 + semantic_cte.c.rank), 0.0)
        + func.coalesce(1.0 / (60 + keyword_cte.c.rank), 0.0)
    ).label("score")

    fused_cte = (
        select(
            func.coalesce(semantic_cte.c.id, keyword_cte.c.id).label("id"),
            rrf_score,
        )
        .select_from(
            semantic_cte.outerjoin(
                keyword_cte, semantic_cte.c.id == keyword_cte.c.id, full=True
            )
        )
        .cte("fused")
    )

    stmt = (
        select(
            DocumentChunk.id,
            DocumentChunk.document_id,
            DocumentChunk.content,
            DocumentChunk.page_number,
            DocumentChunk.section_title,
            Document.filename,
            fused_cte.c.score,
            (1 - distance).label("semantic_similarity"),
            keyword_match.label("keyword_match"),
        )
        .select_from(fused_cte)
        .join(DocumentChunk, DocumentChunk.id == fused_cte.c.id)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(Document.status == "ready")
        .order_by(fused_cte.c.score.desc())
        .limit(limit)
    )

    with get_session() as session:
        rows = session.execute(stmt).mappings().all()
        return [dict(row) for row in rows]
