from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

from sqlalchemy import func, literal, select
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.rag.text import ParsedChunk

# Schema (documents, document_chunks, indexes) is created by Alembic migration
# 20261123_0001, so the original init_database() is not needed here.


def _as_uuid(document_id: str | UUID) -> UUID:
    return document_id if isinstance(document_id, UUID) else UUID(document_id)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provide a transactional SQLAlchemy ORM session scope."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def find_document_by_hash(file_hash: str) -> dict[str, Any] | None:
    with session_scope() as session:
        document = session.scalar(
            select(Document).where(Document.file_hash == file_hash)
        )
        if document is None:
            return None
        return {
            "id": document.id,
            "filename": document.filename,
            "content_type": document.content_type,
            "file_hash": document.file_hash,
            "storage_path": document.storage_path,
            "status": document.status,
            "error_message": document.error_message,
            "chunk_count": document.chunk_count,
            "created_at": document.created_at,
        }


def create_document(
    document_id: str | UUID,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    with session_scope() as session:
        session.add(
            Document(
                id=_as_uuid(document_id),
                filename=filename,
                content_type=content_type,
                file_hash=file_hash,
                storage_path=storage_path,
            )
        )


def mark_document_failed(document_id: str | UUID, message: str) -> None:
    with session_scope() as session:
        document = session.get(Document, _as_uuid(document_id))
        if document is not None:
            document.status = "failed"
            document.error_message = message[:2000]


def store_chunks(
    document_id: str | UUID,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    doc_uuid = _as_uuid(document_id)
    chunk_models = [
        DocumentChunk(
            document_id=doc_uuid,
            chunk_index=index,
            content=chunk.content,
            page_number=chunk.page_number,
            section_title=chunk.section_title,
            metadata_=chunk.metadata,
            embedding=embedding,
        )
        for index, (chunk, embedding) in enumerate(zip(chunks, embeddings, strict=True))
    ]
    with session_scope() as session:
        session.add_all(chunk_models)
        document = session.get(Document, doc_uuid)
        if document is not None:
            document.status = "ready"
            document.chunk_count = len(chunks)
            document.error_message = None


def list_documents() -> list[dict[str, Any]]:
    with session_scope() as session:
        documents = session.scalars(
            select(Document).order_by(Document.created_at.desc())
        ).all()
        return [
            {
                "id": document.id,
                "filename": document.filename,
                "status": document.status,
                "error_message": document.error_message,
                "chunk_count": document.chunk_count,
                "created_at": document.created_at,
            }
            for document in documents
        ]


def delete_document(document_id: str | UUID) -> str | None:
    with session_scope() as session:
        document = session.get(Document, _as_uuid(document_id))
        if document is None:
            return None
        storage_path = document.storage_path
        session.delete(document)
        return storage_path


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    candidate_limit = max(limit * 4, 20)
    semantic_distance = DocumentChunk.embedding.cosine_distance(embedding)
    ts_query = func.websearch_to_tsquery("simple", query)
    ts_rank = func.ts_rank_cd(DocumentChunk.search_vector, ts_query)
    keyword_match_expr = DocumentChunk.search_vector.bool_op("@@")(ts_query)

    semantic_cte = (
        select(
            DocumentChunk.id.label("id"),
            func.row_number().over(order_by=semantic_distance).label("rank"),
        )
        .order_by(semantic_distance)
        .limit(candidate_limit)
        .cte("semantic")
    )

    keyword_cte = (
        select(
            DocumentChunk.id.label("id"),
            func.row_number().over(order_by=ts_rank.desc()).label("rank"),
        )
        .where(keyword_match_expr)
        .order_by(ts_rank.desc())
        .limit(candidate_limit)
        .cte("keyword")
    )

    fused_cte = (
        select(
            func.coalesce(semantic_cte.c.id, keyword_cte.c.id).label("id"),
            (
                func.coalesce(literal(1.0) / (60 + semantic_cte.c.rank), 0.0)
                + func.coalesce(literal(1.0) / (60 + keyword_cte.c.rank), 0.0)
            ).label("score"),
        )
        .select_from(
            semantic_cte.outerjoin(
                keyword_cte,
                semantic_cte.c.id == keyword_cte.c.id,
                full=True,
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
            (1 - semantic_distance).label("semantic_similarity"),
            keyword_match_expr.label("keyword_match"),
        )
        .select_from(fused_cte)
        .join(DocumentChunk, DocumentChunk.id == fused_cte.c.id)
        .join(DocumentChunk.document)
        .where(Document.status == "ready")
        .order_by(fused_cte.c.score.desc())
        .limit(limit)
    )

    with session_scope() as session:
        rows = session.execute(stmt).mappings().all()
        return [dict(row) for row in rows]
