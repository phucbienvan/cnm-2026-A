from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, order_by, select, text
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.rag.text import ParsedChunk

# Schema (documents, document_chunks, indexes) is created by Alembic migration
# 20261123_0001, so the original init_database() is not needed here.


def find_document_by_hash(file_hash: str) -> Document | None:
    """Find a document by its file hash."""
    with SessionLocal() as session:
        return session.query(Document).filter(Document.file_hash == file_hash).first()


def create_document(
    document_id: str,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    """Create a new document."""
    with SessionLocal() as session:
        document = Document(
            id=UUID(document_id),
            filename=filename,
            content_type=content_type,
            file_hash=file_hash,
            storage_path=storage_path,
        )
        session.add(document)
        session.commit()


def mark_document_failed(document_id: str, message: str) -> None:
    """Mark a document as failed with an error message."""
    with SessionLocal() as session:
        document = session.query(Document).filter(Document.id == UUID(document_id)).first()
        if document:
            document.status = "failed"
            document.error_message = message[:2000]
            session.commit()


def store_chunks(
    document_id: str,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    """Store document chunks and their embeddings."""
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    with SessionLocal() as session:
        # Create and add all chunks
        document_chunks = [
            DocumentChunk(
                document_id=UUID(document_id),
                chunk_index=index,
                content=chunk.content,
                page_number=chunk.page_number,
                section_title=chunk.section_title,
                metadata_=chunk.metadata,
                embedding=embedding,
            )
            for index, (chunk, embedding) in enumerate(zip(chunks, embeddings, strict=True))
        ]
        session.add_all(document_chunks)

        # Update document status
        document = session.query(Document).filter(Document.id == UUID(document_id)).first()
        if document:
            document.status = "ready"
            document.chunk_count = len(chunks)
            document.error_message = None

        session.commit()


def list_documents() -> list[dict[str, Any]]:
    """List all documents ordered by creation date (newest first)."""
    with SessionLocal() as session:
        documents = session.query(
            Document.id,
            Document.filename,
            Document.status,
            Document.error_message,
            Document.chunk_count,
            Document.created_at,
        ).order_by(Document.created_at.desc()).all()

        return [
            {
                "id": str(doc.id),
                "filename": doc.filename,
                "status": doc.status,
                "error_message": doc.error_message,
                "chunk_count": doc.chunk_count,
                "created_at": doc.created_at,
            }
            for doc in documents
        ]


def delete_document(document_id: str) -> str | None:
    """Delete a document and return its storage path."""
    with SessionLocal() as session:
        document = session.query(Document).filter(Document.id == UUID(document_id)).first()
        if document:
            storage_path = document.storage_path
            session.delete(document)
            session.commit()
            return storage_path
        return None


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    """Perform hybrid search combining semantic and keyword matching."""
    candidate_limit = max(limit * 4, 20)

    with SessionLocal() as session:
        semantic_subquery = (
            select(
                DocumentChunk.id,
                func.row_number().over(
                    order_by(DocumentChunk.embedding.op("<=>")("::vector", embedding))
                ).label("rank")
            )
            .order_by(DocumentChunk.embedding.op("<=>")("::vector", embedding))
            .limit(candidate_limit)
            .subquery("semantic")
        )

        keyword_subquery = (
            select(
                DocumentChunk.id,
                func.row_number().over(
                    order_by(
                        func.ts_rank_cd(
                            DocumentChunk.search_vector,
                            func.websearch_to_tsquery("simple", query)
                        ).desc()
                    )
                ).label("rank")
            )
            .where(
                DocumentChunk.search_vector.op("@@")(
                    func.websearch_to_tsquery("simple", query)
                )
            )
            .order_by(
                func.ts_rank_cd(
                    DocumentChunk.search_vector,
                    func.websearch_to_tsquery("simple", query)
                ).desc()
            )
            .limit(candidate_limit)
            .subquery("keyword")
        )

        fused_subquery = (
            select(
                func.coalesce(semantic_subquery.c.id, keyword_subquery.c.id).label("id"),
                (
                    func.coalesce(1.0 / (60 + semantic_subquery.c.rank), 0.0)
                    + func.coalesce(1.0 / (60 + keyword_subquery.c.rank), 0.0)
                ).label("score")
            )
            .select_from(
                semantic_subquery.outerjoin(
                    keyword_subquery,
                    semantic_subquery.c.id == keyword_subquery.c.id
                )
            )
            .subquery("fused")
        )

        query_stmt = (
            select(
                DocumentChunk.id,
                DocumentChunk.document_id,
                DocumentChunk.content,
                DocumentChunk.page_number,
                DocumentChunk.section_title,
                Document.filename,
                fused_subquery.c.score,
                (1 - DocumentChunk.embedding.op("<=>")("::vector", embedding)).label("semantic_similarity"),
                DocumentChunk.search_vector.op("@@")(
                    func.websearch_to_tsquery("simple", query)
                ).label("keyword_match")
            )
            .select_from(fused_subquery)
            .join(DocumentChunk, DocumentChunk.id == fused_subquery.c.id)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(Document.status == "ready")
            .order_by(fused_subquery.c.score.desc())
            .limit(limit)
        )

        rows = session.execute(query_stmt).fetchall()

        return [
            {
                "id": row.id,
                "document_id": str(row.document_id),
                "content": row.content,
                "page_number": row.page_number,
                "section_title": row.section_title,
                "filename": row.filename,
                "score": float(row.score),
                "semantic_similarity": float(row.semantic_similarity),
                "keyword_match": bool(row.keyword_match),
            }
            for row in rows
        ]
