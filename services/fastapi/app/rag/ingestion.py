# Hash nội dung từ file
import hashlib
from pathlib import Path
from uuid import uuid4
# Công cụ chia tài liệu thành các chunk
from docling.chunking import HybridChunker
from docling.document_converter import DocumentConverter

from app.core.config import get_settings
from app.rag.database import (
    create_document,
    find_document_by_hash,
    mark_document_failed,
    store_chunks,
)
from app.rag.openai_service import embed_texts
from app.rag.text import ParsedChunk, extract_chunk_metadata


def ingest_upload(filename: str, content_type: str | None, data: bytes) -> tuple[str, int]:
    settings = get_settings()
    # Kiểm tra xem  file có vượt quá giới hạn khum
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise ValueError(f"Tệp vượt quá giới hạn {settings.max_upload_mb} MB")
    # tạo mã hash từ nội dung file , nếu đã gửi 1 file này trước đâ THÌ SẼ TRÙNG MÃ HASH
    file_hash = hashlib.sha256(data).hexdigest()
    existing = find_document_by_hash(file_hash)
    if existing and existing["status"] == "ready":
        return str(existing["id"]), int(existing["chunk_count"])
    if existing:
        raise ValueError(f"Tệp đã tồn tại với trạng thái {existing['status']}")

    document_id = str(uuid4())
    # lưu tên file dưới dạng chữ thường
    suffix = Path(filename).suffix.lower()
    # Tạo đường dẫn lưu file
    storage_path = settings.upload_dir / f"{document_id}{suffix}"
    # ghi file vào ổ cứng
    storage_path.write_bytes(data)
    # gọi hàm để tạo document
    create_document(document_id, filename, content_type, file_hash, str(storage_path))

    try:
        # Đọc file = Docling Chuyển đổi file thành document object
        document = DocumentConverter().convert(storage_path).document
        # Khởi tạo công cụ chia tài liệu thành các chunk
        chunker = HybridChunker()
        # Tạo danh sách rỗng chứa các chunk đã xử lí
        chunks: list[ParsedChunk] = []
        for chunk in chunker.chunk(dl_doc=document):
            # Lấy nội dung chunk kèm thông tin ngữ cảnh 
            content = chunker.contextualize(chunk=chunk).strip()
            if not content:
                # Nếu ko có thì lấy chunk tiếp
                continue
            page_number, section_title, metadata = extract_chunk_metadata(chunk)
            # Thêm chunk vào danh sách chunks
            chunks.append(
                ParsedChunk(
                    content=content,
                    page_number=page_number,
                    section_title=section_title,
                    metadata=metadata,
                )
            )

        if not chunks:
            raise ValueError("Docling không trích xuất được nội dung từ tệp")
        # Chuyển nội dung từng chunk thàng embedding
        embeddings = embed_texts(chunk.content for chunk in chunks)
        # Lưu các chunk vào database : document_chunk
        store_chunks(document_id, chunks, embeddings)
        # Trả về cho người dùng id và số lượng chunk được tạo 
        return document_id, len(chunks)
    except Exception as exc:
        mark_document_failed(document_id, str(exc))
        raise
