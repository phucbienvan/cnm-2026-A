from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.rag.ingestion import ingest_upload
from app.schemas.document import DocumentCreateResponse

router = APIRouter(prefix="/documents", tags=["Document"])

# Endpoint Post để upload file
@router.post("", response_model=DocumentCreateResponse)
async def create_document(file: UploadFile = File(...)) -> DocumentCreateResponse:
    # Data sẽ chứa dữ liệu file dưới dạng bytes (dạng nhị phân)
    data = await file.read()
    filename = file.filename or "document"
    try:
        # Gọi hàm bất đồng bộ
        # ingest_upload được định nghĩa ở app/rag/ingestion.py xử lý việc tải file lên và tách thành các chunk
        document_id, chunk_count = await run_in_threadpool(
            ingest_upload, filename, file.content_type, data
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Trả về 3 dữ liệu chính về cho frontend
    return DocumentCreateResponse(
        document_id=document_id, filename=filename, chunk_count=chunk_count
    )
