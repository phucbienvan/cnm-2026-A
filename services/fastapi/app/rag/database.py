from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

from sqlalchemy import Float, func, literal, select
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.models import Document, DocumentChunk
from app.rag.text import ParsedChunk

# Schema (documents, document_chunks, indexes) is created by Alembic migration
# 20261123_0001, so the original init_database() is not needed here.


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


def _to_uuid(value: str | UUID) -> UUID:
    return value if isinstance(value, UUID) else UUID(value)


def _document_to_dict(doc: Document) -> dict[str, Any]:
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


def find_document_by_hash(file_hash: str) -> dict[str, Any] | None:
    with get_session() as session:
        stmt = select(Document).where(Document.file_hash == file_hash)
        doc = session.scalars(stmt).first()
        return _document_to_dict(doc) if doc is not None else None


def create_document(
    document_id: str | UUID,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    with get_session() as session:
        doc = Document(
            id=_to_uuid(document_id),
            filename=filename,
            content_type=content_type,
            file_hash=file_hash,
            storage_path=storage_path,
        )
        session.add(doc)


def mark_document_failed(document_id: str | UUID, message: str) -> None:
    with get_session() as session:
        doc = session.get(Document, _to_uuid(document_id))
        if doc is not None:
            doc.status = "failed"
            doc.error_message = message[:2000]


def store_chunks(
    document_id: str | UUID,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    doc_uuid = _to_uuid(document_id)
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
    with get_session() as session:
        session.add_all(chunk_models)
        doc = session.get(Document, doc_uuid)
        if doc is not None:
            doc.status = "ready"
            doc.chunk_count = len(chunks)
            doc.error_message = None


def list_documents() -> list[dict[str, Any]]:
    with get_session() as session:
        stmt = select(Document).order_by(Document.created_at.desc())
        docs = session.scalars(stmt).all()
        return [
            {
                "id": doc.id,
                "filename": doc.filename,
                "status": doc.status,
                "error_message": doc.error_message,
                "chunk_count": doc.chunk_count,
                "created_at": doc.created_at,
            }
            for doc in docs
        ]


def delete_document(document_id: str | UUID) -> str | None:
    with get_session() as session:
        doc = session.get(Document, _to_uuid(document_id))
        if doc is None:
            return None
        storage_path = doc.storage_path
        session.delete(doc)
        return storage_path


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    candidate_limit = max(limit * 4, 20)
    distance = DocumentChunk.embedding.cosine_distance(embedding)
    ts_query = func.websearch_to_tsquery("simple", query)
    ts_rank = func.ts_rank_cd(DocumentChunk.search_vector, ts_query)
    keyword_match_expr = DocumentChunk.search_vector.bool_op("@@")(ts_query)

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
        .where(keyword_match_expr)
        .order_by(ts_rank.desc())
        .limit(candidate_limit)
        .cte("keyword")
    )

    rrf_score = (
        func.coalesce(literal(1.0, Float) / (60 + semantic_cte.c.rank), 0.0)
        + func.coalesce(literal(1.0, Float) / (60 + keyword_cte.c.rank), 0.0)
    ).label("score")

    fused_cte = (
        select(
            func.coalesce(semantic_cte.c.id, keyword_cte.c.id).label("id"),
            rrf_score,
        )
        .select_from(
            semantic_cte.join(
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
            (1 - distance).label("semantic_similarity"),
            keyword_match_expr.label("keyword_match"),
        )
        .select_from(fused_cte)
        .join(DocumentChunk, DocumentChunk.id == fused_cte.c.id)
        .join(DocumentChunk.document)
        .where(Document.status == "ready")
        .order_by(fused_cte.c.score.desc())
        .limit(limit)
    )

    with get_session() as session:
        rows = session.execute(stmt).mappings().all()
        return [dict(row) for row in rows]
