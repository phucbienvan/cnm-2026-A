from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.rag.ingestion import ingest_upload
from app.schemas.document import DocumentCreateResponse

router = APIRouter(prefix="/documents", tags=["Document"])


@router.post("", response_model=DocumentCreateResponse)
async def create_document(file: UploadFile = File(...)) -> DocumentCreateResponse:
    data = await file.read()
    filename = file.filename or "document"
    try:
        document_id, chunk_count = await run_in_threadpool(
            ingest_upload, filename, file.content_type, data
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return DocumentCreateResponse(
        document_id=document_id, filename=filename, chunk_count=chunk_count
    )
