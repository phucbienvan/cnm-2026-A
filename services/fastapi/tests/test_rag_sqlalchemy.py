import importlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB, UUID as PostgreSQLUUID
from pgvector.sqlalchemy import Vector

with patch.dict(os.environ, {"DATABASE_URL": "postgresql+psycopg://test:test@127.0.0.1/test"}):
    from app.models.document import Document
    from app.models.document_chunk import DocumentChunk
    from app.rag import database
    from app.rag.text import ParsedChunk

    docling = types.ModuleType("docling")
    docling_chunking = types.ModuleType("docling.chunking")
    docling_converter = types.ModuleType("docling.document_converter")
    openai = types.ModuleType("openai")
    docling_chunking.HybridChunker = MagicMock
    docling_converter.DocumentConverter = MagicMock
    openai.OpenAI = MagicMock
    with patch.dict(
        sys.modules,
        {
            "docling": docling,
            "docling.chunking": docling_chunking,
            "docling.document_converter": docling_converter,
            "openai": openai,
        },
    ):
        ingestion = importlib.import_module("app.rag.ingestion")


def session_context(session: MagicMock) -> MagicMock:
    context = MagicMock()
    context.__enter__.return_value = session
    context.__exit__.return_value = False
    return context


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document_id = uuid4()
        self.session = MagicMock()

    def test_find_document_by_hash_returns_plain_projection(self) -> None:
        expected = {
            "id": self.document_id,
            "status": "ready",
            "chunk_count": 3,
        }
        self.session.execute.return_value.mappings.return_value.one_or_none.return_value = expected

        with patch("app.rag.database.SessionLocal", return_value=session_context(self.session)):
            result = database.find_document_by_hash("sha256-value")

        self.assertEqual(result, expected)
        self.assertIs(type(result), dict)
        statement = self.session.execute.call_args.args[0]
        compiled = statement.compile(dialect=postgresql.dialect())
        self.assertIn("WHERE documents.file_hash", str(compiled))
        self.assertEqual(compiled.params["file_hash_1"], "sha256-value")
        self.assertEqual(statement.selected_columns.keys(), ["id", "status", "chunk_count"])

    def test_document_mutations_receive_uuid_values(self) -> None:
        transaction = session_context(self.session)
        with patch("app.rag.database.SessionLocal.begin", return_value=transaction):
            database.create_document(
                self.document_id, "file.pdf", "application/pdf", "hash", "/uploads/file.pdf"
            )

        document = self.session.add.call_args.args[0]
        self.assertIsInstance(document, Document)
        self.assertEqual(document.id, self.document_id)
        transaction.__exit__.assert_called_once_with(None, None, None)

        self.session.reset_mock()
        transaction = session_context(self.session)
        with patch("app.rag.database.SessionLocal.begin", return_value=transaction):
            database.mark_document_failed(self.document_id, "failure")

        statement = self.session.execute.call_args.args[0]
        self.assertEqual(statement.compile(dialect=postgresql.dialect()).params["id_1"], self.document_id)
        self.assertEqual(statement.compile(dialect=postgresql.dialect()).params["status"], "failed")

    def test_chunk_insert_uses_jsonb_vector_mapping_in_one_transaction(self) -> None:
        transaction = session_context(self.session)
        chunk = ParsedChunk("body", 2, "heading", {"origin": "test"})

        with patch("app.rag.database.SessionLocal.begin", return_value=transaction):
            database.store_chunks(self.document_id, [chunk], [[0.1, 0.2]])

        self.assertEqual(self.session.execute.call_count, 2)
        insert_statement, rows = self.session.execute.call_args_list[0].args
        self.assertEqual(rows[0]["document_id"], self.document_id)
        self.assertEqual(rows[0]["metadata_"], {"origin": "test"})
        self.assertEqual(rows[0]["embedding"], [0.1, 0.2])
        compiled_insert = insert_statement.values(rows[0]).compile(dialect=postgresql.dialect())
        self.assertIn("metadata)s::JSONB", str(compiled_insert))
        self.assertIn("embedding", str(compiled_insert))

        update_statement = self.session.execute.call_args_list[1].args[0]
        update_params = update_statement.compile(dialect=postgresql.dialect()).params
        self.assertEqual(update_params["status"], "ready")
        self.assertEqual(update_params["chunk_count"], 1)
        transaction.__exit__.assert_called_once_with(None, None, None)

    def test_chunk_insert_exception_propagates_to_transaction_context(self) -> None:
        transaction = session_context(self.session)
        error = RuntimeError("insert failed")
        self.session.execute.side_effect = error

        with patch("app.rag.database.SessionLocal.begin", return_value=transaction):
            with self.assertRaisesRegex(RuntimeError, "insert failed"):
                database.store_chunks(
                    self.document_id,
                    [ParsedChunk("body", None, None, {})],
                    [[0.1]],
                )

        self.assertIs(transaction.__exit__.call_args.args[0], RuntimeError)
        self.assertIs(transaction.__exit__.call_args.args[1], error)

    def test_list_and_delete_preserve_their_return_shapes(self) -> None:
        document_row = {
            "id": self.document_id,
            "filename": "file.pdf",
            "status": "ready",
            "error_message": None,
            "chunk_count": 2,
            "created_at": None,
        }
        self.session.execute.return_value.mappings.return_value = [document_row]
        with patch("app.rag.database.SessionLocal", return_value=session_context(self.session)):
            listed = database.list_documents()
        self.assertEqual(listed, [document_row])

        self.session.scalar.return_value = "/uploads/file.pdf"
        transaction = session_context(self.session)
        with patch("app.rag.database.SessionLocal.begin", return_value=transaction):
            path = database.delete_document(self.document_id)
        self.assertEqual(path, "/uploads/file.pdf")
        delete_statement = self.session.scalar.call_args.args[0]
        compiled = delete_statement.compile(dialect=postgresql.dialect())
        self.assertIn("DELETE FROM documents", str(compiled))
        self.assertIn("RETURNING documents.storage_path", str(compiled))
        self.assertEqual(compiled.params["id_1"], self.document_id)

    def test_hybrid_search_compiles_rrf_query_and_keeps_result_fields(self) -> None:
        result_row = {
            "id": 1,
            "document_id": self.document_id,
            "content": "body",
            "page_number": 1,
            "section_title": "heading",
            "filename": "file.pdf",
            "score": 0.03,
            "semantic_similarity": 0.9,
            "keyword_match": True,
        }
        self.session.execute.return_value.mappings.return_value = [result_row]
        with patch("app.rag.database.SessionLocal", return_value=session_context(self.session)):
            results = database.hybrid_search("query", [0.1, 0.2], 5)

        self.assertEqual(results, [result_row])
        statement = self.session.execute.call_args.args[0]
        compiled = statement.compile(dialect=postgresql.dialect())
        sql = str(compiled)
        self.assertIn("WITH semantic AS", sql)
        self.assertIn("keyword AS", sql)
        self.assertIn("fused AS", sql)
        self.assertIn("FULL OUTER JOIN", sql)
        self.assertIn("websearch_to_tsquery", sql)
        self.assertIn("ts_rank_cd", sql)
        self.assertIn("<=>", sql)
        self.assertEqual(sum(value == 60 for value in compiled.params.values()), 2)
        self.assertEqual(compiled.params["status_1"], "ready")
        self.assertLess(sql.index("fused AS"), sql.index("WHERE documents.status"))
        self.assertEqual(
            statement.selected_columns.keys(),
            [
                "id",
                "document_id",
                "content",
                "page_number",
                "section_title",
                "filename",
                "score",
                "semantic_similarity",
                "keyword_match",
            ],
        )

    def test_model_columns_use_expected_postgresql_types(self) -> None:
        self.assertIsInstance(Document.id.property.columns[0].type, PostgreSQLUUID)
        self.assertIsInstance(DocumentChunk.document_id.property.columns[0].type, PostgreSQLUUID)
        self.assertIsInstance(DocumentChunk.metadata_.property.columns[0].type, JSONB)
        self.assertIsInstance(DocumentChunk.embedding.property.columns[0].type, Vector)
        self.assertEqual(DocumentChunk.embedding.property.columns[0].type.dim, 1536)
        foreign_key = next(iter(DocumentChunk.document_id.property.columns[0].foreign_keys))
        self.assertEqual(foreign_key.ondelete, "CASCADE")


class IngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.upload_dir = Path(temporary_directory.name)
        self.settings = SimpleNamespace(max_upload_mb=1, upload_dir=self.upload_dir)
        self.document_id = uuid4()

    def test_ready_duplicate_returns_existing_document(self) -> None:
        existing = {"id": self.document_id, "status": "ready", "chunk_count": 4}
        with (
            patch("app.rag.ingestion.get_settings", return_value=self.settings),
            patch("app.rag.ingestion.find_document_by_hash", return_value=existing),
            patch("app.rag.ingestion.create_document") as create,
        ):
            result = ingestion.ingest_upload("file.pdf", "application/pdf", b"content")

        self.assertEqual(result, (str(self.document_id), 4))
        create.assert_not_called()

    def test_processing_and_failed_duplicates_are_rejected(self) -> None:
        for status in ("processing", "failed"):
            with self.subTest(status=status):
                existing = {"id": self.document_id, "status": status, "chunk_count": 0}
                with (
                    patch("app.rag.ingestion.get_settings", return_value=self.settings),
                    patch("app.rag.ingestion.find_document_by_hash", return_value=existing),
                ):
                    with self.assertRaisesRegex(ValueError, status):
                        ingestion.ingest_upload("file.pdf", None, b"content")

    def test_ingestion_passes_one_uuid_through_internal_writes(self) -> None:
        chunker = MagicMock()
        chunker.chunk.return_value = [object()]
        chunker.contextualize.return_value = "parsed text"
        converter = MagicMock()
        converter.convert.return_value.document = object()

        with (
            patch("app.rag.ingestion.get_settings", return_value=self.settings),
            patch("app.rag.ingestion.find_document_by_hash", return_value=None),
            patch("app.rag.ingestion.uuid4", return_value=self.document_id),
            patch("app.rag.ingestion.DocumentConverter", return_value=converter),
            patch("app.rag.ingestion.HybridChunker", return_value=chunker),
            patch("app.rag.ingestion.extract_chunk_metadata", return_value=(1, "heading", {})),
            patch("app.rag.ingestion.embed_texts", return_value=[[0.1, 0.2]]),
            patch("app.rag.ingestion.create_document") as create,
            patch("app.rag.ingestion.store_chunks") as store,
            patch("app.rag.ingestion.mark_document_failed") as mark_failed,
        ):
            result = ingestion.ingest_upload("file.pdf", "application/pdf", b"content")

        self.assertEqual(result, (str(self.document_id), 1))
        self.assertIsInstance(create.call_args.args[0], UUID)
        self.assertIs(create.call_args.args[0], self.document_id)
        self.assertIs(store.call_args.args[0], self.document_id)
        mark_failed.assert_not_called()

    def test_ingestion_marks_failed_and_reraises_processing_errors(self) -> None:
        chunker = MagicMock()
        chunker.chunk.return_value = [object()]
        chunker.contextualize.return_value = "parsed text"
        converter = MagicMock()
        converter.convert.return_value.document = object()
        error = RuntimeError("chunk persistence failed")

        with (
            patch("app.rag.ingestion.get_settings", return_value=self.settings),
            patch("app.rag.ingestion.find_document_by_hash", return_value=None),
            patch("app.rag.ingestion.uuid4", return_value=self.document_id),
            patch("app.rag.ingestion.DocumentConverter", return_value=converter),
            patch("app.rag.ingestion.HybridChunker", return_value=chunker),
            patch("app.rag.ingestion.extract_chunk_metadata", return_value=(1, "heading", {})),
            patch("app.rag.ingestion.embed_texts", return_value=[[0.1, 0.2]]),
            patch("app.rag.ingestion.create_document"),
            patch("app.rag.ingestion.store_chunks", side_effect=error),
            patch("app.rag.ingestion.mark_document_failed") as mark_failed,
        ):
            with self.assertRaisesRegex(RuntimeError, "chunk persistence failed"):
                ingestion.ingest_upload("file.pdf", "application/pdf", b"content")

        self.assertEqual(mark_failed.call_args.args[0], self.document_id)
        self.assertEqual(mark_failed.call_args.args[1], "chunk persistence failed")


if __name__ == "__main__":
    unittest.main()
