from contextlib import contextmanager
from typing import Any, Iterator

from pgvector.sqlalchemy import Vector
from sqlalchemy import cast, delete, func, literal, literal_column, select, update
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.rag.text import ParsedChunk, vector_literal


@contextmanager
def connection() -> Iterator[Session]:
    with SessionLocal.begin() as session:
        yield session


def find_document_by_hash(file_hash: str) -> dict[str, Any] | None:
    with connection() as session:
        document = session.scalars(
            select(Document).where(Document.file_hash == file_hash)
        ).first()
        if document is None:
            return None
        return {
            column.key: getattr(document, column.key)
            for column in Document.__mapper__.column_attrs
        }


def create_document(
    document_id: str,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    with connection() as session:
        session.add(
            Document(
                id=document_id,
                filename=filename,
                content_type=content_type,
                file_hash=file_hash,
                storage_path=storage_path,
            )
        )


def mark_document_failed(document_id: str, message: str) -> None:
    with connection() as session:
        session.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(status="failed", error_message=message[:2000])
        )


def store_chunks(
    document_id: str,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    rows = [
        DocumentChunk(
            document_id=document_id,
            chunk_index=index,
            content=chunk.content,
            page_number=chunk.page_number,
            section_title=chunk.section_title,
            metadata_=chunk.metadata,
            embedding=cast(literal(vector_literal(embedding)), Vector),
        )
        for index, (chunk, embedding) in enumerate(zip(chunks, embeddings, strict=True))
    ]
    with connection() as session:
        session.add_all(rows)
        session.flush()
        session.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(status="ready", chunk_count=len(chunks), error_message=None)
        )


def list_documents() -> list[dict[str, Any]]:
    with connection() as session:
        rows = session.execute(
            select(
                Document.id,
                Document.filename,
                Document.status,
                Document.error_message,
                Document.chunk_count,
                Document.created_at,
            ).order_by(Document.created_at.desc())
        ).mappings()
        return [dict(row) for row in rows]


def delete_document(document_id: str) -> str | None:
    with connection() as session:
        return session.execute(
            delete(Document)
            .where(Document.id == document_id)
            .returning(Document.storage_path)
        ).scalar_one_or_none()


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    candidate_limit = max(limit * 4, 20)
    embedding_value = cast(literal(vector_literal(embedding)), Vector)
    distance = DocumentChunk.embedding.cosine_distance(embedding_value)
    tsquery = func.websearch_to_tsquery(literal_column("'simple'"), query)
    keyword_match = DocumentChunk.search_vector.bool_op("@@")(tsquery)
    keyword_score = func.ts_rank_cd(DocumentChunk.search_vector, tsquery).desc()

    semantic = (
        select(DocumentChunk.id, func.row_number().over(order_by=distance).label("rank"))
        .order_by(distance)
        .limit(candidate_limit)
        .cte("semantic")
    )
    keyword = (
        select(DocumentChunk.id, func.row_number().over(order_by=keyword_score).label("rank"))
        .where(keyword_match)
        .order_by(keyword_score)
        .limit(candidate_limit)
        .cte("keyword")
    )
    fused = (
        select(
            func.coalesce(semantic.c.id, keyword.c.id).label("id"),
            (
                func.coalesce(literal_column("1.0") / (60 + semantic.c.rank), literal_column("0.0"))
                + func.coalesce(literal_column("1.0") / (60 + keyword.c.rank), literal_column("0.0"))
            ).label("score"),
        )
        .select_from(semantic.join(keyword, semantic.c.id == keyword.c.id, full=True))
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
    with connection() as session:
        return [dict(row) for row in session.execute(statement).mappings()]
