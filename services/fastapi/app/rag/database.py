from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from app.db.base import SessionLocal
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.rag.text import ParsedChunk


def find_document_by_hash(file_hash: str) -> dict[str, Any] | None:
    with SessionLocal.begin() as session:
        statement = select(Document).where(Document.file_hash == file_hash)
        document = session.scalar(statement)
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
    document_id: str,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    with SessionLocal.begin() as session:
        session.add(
            Document(
                id=UUID(document_id),
                filename=filename,
                content_type=content_type,
                file_hash=file_hash,
                storage_path=storage_path,
            )
        )


def mark_document_failed(document_id: str, message: str) -> None:
    with SessionLocal.begin() as session:
        document = session.get(Document, UUID(document_id))
        if document is not None:
            document.status = "failed"
            document.error_message = message[:2000]


def store_chunks(
    document_id: str,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    with SessionLocal.begin() as session:
        document = session.get(Document, UUID(document_id))
        chunk_rows = [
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
        session.add_all(chunk_rows)
        session.flush()

        if document is not None:
            document.status = "ready"
            document.chunk_count = len(chunks)
            document.error_message = None


def list_documents() -> list[dict[str, Any]]:
    with SessionLocal.begin() as session:
        rows = session.execute(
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
    with SessionLocal.begin() as session:
        document = session.get(Document, UUID(document_id))
        if document is None:
            return None

        storage_path = document.storage_path
        session.delete(document)
        return storage_path


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    candidate_limit = max(limit * 4, 20)
    distance = DocumentChunk.embedding.cosine_distance(embedding)
    query_vector = func.websearch_to_tsquery("simple", query)
    keyword_match = DocumentChunk.search_vector.op("@@")(query_vector)
    keyword_rank = func.ts_rank_cd(DocumentChunk.search_vector, query_vector)

    semantic = (
        select(
            DocumentChunk.id.label("id"),
            func.row_number().over(order_by=distance).label("rank"),
        )
        .order_by(distance)
        .limit(candidate_limit)
        .cte("semantic")
    )
    keyword = (
        select(
            DocumentChunk.id.label("id"),
            func.row_number().over(order_by=keyword_rank.desc()).label("rank"),
        )
        .where(keyword_match)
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
        .select_from(
            semantic.outerjoin(keyword, semantic.c.id == keyword.c.id, full=True)
        )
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

    with SessionLocal.begin() as session:
        rows = session.execute(statement)
        return [dict(row) for row in rows.mappings()]
