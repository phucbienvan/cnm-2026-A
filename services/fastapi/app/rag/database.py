from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, insert, literal, select, update

from app.db.base import SessionLocal
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.rag.text import ParsedChunk


def find_document_by_hash(file_hash: str) -> dict[str, Any] | None:
    statement = select(Document.id, Document.status, Document.chunk_count).where(
        Document.file_hash == file_hash
    )
    with SessionLocal() as session:
        row = session.execute(statement).mappings().one_or_none()
        return dict(row) if row is not None else None


def create_document(
    document_id: UUID,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    with SessionLocal.begin() as session:
        session.add(
            Document(
                id=document_id,
                filename=filename,
                content_type=content_type,
                file_hash=file_hash,
                storage_path=storage_path,
            )
        )


def mark_document_failed(document_id: UUID, message: str) -> None:
    statement = (
        update(Document)
        .where(Document.id == document_id)
        .values(status="failed", error_message=message[:2000])
    )
    with SessionLocal.begin() as session:
        session.execute(statement)


def store_chunks(
    document_id: UUID,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    rows = [
        {
            "document_id": document_id,
            "chunk_index": index,
            "content": chunk.content,
            "page_number": chunk.page_number,
            "section_title": chunk.section_title,
            "metadata_": chunk.metadata,
            "embedding": embedding,
        }
        for index, (chunk, embedding) in enumerate(zip(chunks, embeddings, strict=True))
    ]
    update_document = (
        update(Document)
        .where(Document.id == document_id)
        .values(status="ready", chunk_count=len(rows), error_message=None)
    )

    with SessionLocal.begin() as session:
        if rows:
            session.execute(insert(DocumentChunk), rows)
        session.execute(update_document)


def list_documents() -> list[dict[str, Any]]:
    statement = (
        select(
            Document.id,
            Document.filename,
            Document.status,
            Document.error_message,
            Document.chunk_count,
            Document.created_at,
        )
        .order_by(Document.created_at.desc())
    )
    with SessionLocal() as session:
        return [dict(row) for row in session.execute(statement).mappings()]


def delete_document(document_id: UUID) -> str | None:
    statement = (
        delete(Document)
        .where(Document.id == document_id)
        .returning(Document.storage_path)
    )
    with SessionLocal.begin() as session:
        return session.scalar(statement)


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    candidate_limit = max(limit * 4, 20)
    distance = DocumentChunk.embedding.cosine_distance(embedding)
    keyword_query = func.websearch_to_tsquery("simple", query)
    keyword_match = DocumentChunk.search_vector.bool_op("@@")(keyword_query)

    semantic = (
        select(
            DocumentChunk.id,
            func.row_number().over(order_by=distance).label("rank"),
        )
        .order_by(distance)
        .limit(candidate_limit)
        .cte("semantic")
    )
    keyword_rank = func.ts_rank_cd(DocumentChunk.search_vector, keyword_query)
    keyword = (
        select(
            DocumentChunk.id,
            func.row_number().over(order_by=keyword_rank.desc()).label("rank"),
        )
        .where(keyword_match)
        .order_by(keyword_rank.desc())
        .limit(candidate_limit)
        .cte("keyword")
    )

    numerator = literal(Decimal("1.0"))
    semantic_score = func.coalesce(numerator / (60 + semantic.c.rank), Decimal("0.0"))
    keyword_score = func.coalesce(numerator / (60 + keyword.c.rank), Decimal("0.0"))
    fused = (
        select(
            func.coalesce(semantic.c.id, keyword.c.id).label("id"),
            (semantic_score + keyword_score).label("score"),
        )
        .select_from(semantic)
        .join(keyword, semantic.c.id == keyword.c.id, full=True)
        .cte("fused")
    )
    statement = (
        select(
            DocumentChunk.id,
            DocumentChunk.document_id,
            DocumentChunk.content,
            DocumentChunk.page_number,
            DocumentChunk.section_title,
            Document.filename,
            fused.c.score,
            (1 - distance).label("semantic_similarity"),
            keyword_match.label("keyword_match"),
        )
        .select_from(fused)
        .join(DocumentChunk, DocumentChunk.id == fused.c.id)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(Document.status == "ready")
        .order_by(fused.c.score.desc())
        .limit(limit)
    )
    with SessionLocal() as session:
        return [dict(row) for row in session.execute(statement).mappings()]
