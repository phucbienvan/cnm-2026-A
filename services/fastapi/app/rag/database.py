from contextlib import contextmanager
from typing import Any, Iterator

from psycopg import Connection, connect
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.core.config import get_settings
from app.rag.text import ParsedChunk, vector_literal

# Schema (documents, document_chunks, indexes) is created by Alembic migration
# 20261123_0001, so the original init_database() is not needed here.


@contextmanager
def connection() -> Iterator[Connection[Any]]:
    conn = connect(get_settings().database_url, row_factory=dict_row)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def find_document_by_hash(file_hash: str) -> dict[str, Any] | None:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM documents WHERE file_hash = %s", (file_hash,)
        ).fetchone()


def create_document(
    document_id: str,
    filename: str,
    content_type: str | None,
    file_hash: str,
    storage_path: str,
) -> None:
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO documents (id, filename, content_type, file_hash, storage_path)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (document_id, filename, content_type, file_hash, storage_path),
        )


def mark_document_failed(document_id: str, message: str) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE documents SET status = 'failed', error_message = %s WHERE id = %s",
            (message[:2000], document_id),
        )


def store_chunks(
    document_id: str,
    chunks: list[ParsedChunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunk and embedding counts do not match")

    rows = [
        (
            document_id,
            index,
            chunk.content,
            chunk.page_number,
            chunk.section_title,
            Jsonb(chunk.metadata),
            vector_literal(embedding),
        )
        for index, (chunk, embedding) in enumerate(zip(chunks, embeddings, strict=True))
    ]
    with connection() as conn:
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO document_chunks (
                    document_id, chunk_index, content, page_number,
                    section_title, metadata, embedding
                ) VALUES (%s, %s, %s, %s, %s, %s, %s::vector)
                """,
                rows,
            )
        conn.execute(
            """
            UPDATE documents
            SET status = 'ready', chunk_count = %s, error_message = NULL
            WHERE id = %s
            """,
            (len(chunks), document_id),
        )


def list_documents() -> list[dict[str, Any]]:
    with connection() as conn:
        return list(
            conn.execute(
                """
                SELECT id, filename, status, error_message, chunk_count, created_at
                FROM documents ORDER BY created_at DESC
                """
            ).fetchall()
        )


def delete_document(document_id: str) -> str | None:
    with connection() as conn:
        row = conn.execute(
            "DELETE FROM documents WHERE id = %s RETURNING storage_path", (document_id,)
        ).fetchone()
        return row["storage_path"] if row else None


def hybrid_search(query: str, embedding: list[float], limit: int) -> list[dict[str, Any]]:
    candidate_limit = max(limit * 4, 20)
    embedding_value = vector_literal(embedding)
    with connection() as conn:
        rows = conn.execute(
            """
            WITH semantic AS (
                SELECT id, row_number() OVER (ORDER BY embedding <=> %s::vector) AS rank
                FROM document_chunks
                ORDER BY embedding <=> %s::vector
                LIMIT %s
            ),
            keyword AS (
                SELECT id,
                       row_number() OVER (
                           ORDER BY ts_rank_cd(search_vector, websearch_to_tsquery('simple', %s)) DESC
                       ) AS rank
                FROM document_chunks
                WHERE search_vector @@ websearch_to_tsquery('simple', %s)
                ORDER BY ts_rank_cd(search_vector, websearch_to_tsquery('simple', %s)) DESC
                LIMIT %s
            ),
            fused AS (
                SELECT coalesce(semantic.id, keyword.id) AS id,
                       coalesce(1.0 / (60 + semantic.rank), 0.0)
                       + coalesce(1.0 / (60 + keyword.rank), 0.0) AS score
                FROM semantic FULL OUTER JOIN keyword ON semantic.id = keyword.id
            )
            SELECT c.id, c.document_id, c.content, c.page_number, c.section_title,
                   d.filename, fused.score,
                   1 - (c.embedding <=> %s::vector) AS semantic_similarity,
                   c.search_vector @@ websearch_to_tsquery('simple', %s) AS keyword_match
            FROM fused
            JOIN document_chunks c ON c.id = fused.id
            JOIN documents d ON d.id = c.document_id
            WHERE d.status = 'ready'
            ORDER BY fused.score DESC
            LIMIT %s
            """,
            (
                embedding_value,
                embedding_value,
                candidate_limit,
                query,
                query,
                query,
                candidate_limit,
                embedding_value,
                query,
                limit,
            ),
        ).fetchall()
        return list(rows)
