from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.rag.database import delete_document, hybrid_search, list_documents
from app.rag.ingestion import ingest_upload
from app.rag.text import embed_text
from app.schemas.document import (
    DocumentCreateResponse,
    DocumentDeleteResponse,
    DocumentListResponse,
    HybridSearchRequest,
    HybridSearchResponse,
    SearchResultItem,
)

router = APIRouter(prefix="/documents", tags=["Document"])


@router.post("", response_model=DocumentCreateResponse)
async def create_document(file: UploadFile = File(...)) -> DocumentCreateResponse:
    """Upload and ingest a document."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename is required")

    if file.size and file.size > 50 * 1024 * 1024:  # 50MB limit
        raise HTTPException(status_code=413, detail="File too large (max 50MB)")

    data = await file.read()
    filename = file.filename
    try:
        document_id, chunk_count = await run_in_threadpool(
            ingest_upload, filename, file.content_type, data
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return DocumentCreateResponse(
        document_id=document_id, filename=filename, chunk_count=chunk_count
    )


@router.get("", response_model=list[DocumentListResponse])
async def get_documents() -> list[DocumentListResponse]:
    """List all documents."""
    documents = await run_in_threadpool(list_documents)
    return [DocumentListResponse(**doc) for doc in documents]


@router.delete("/{document_id}", response_model=DocumentDeleteResponse)
async def remove_document(document_id: str) -> DocumentDeleteResponse:
    """Delete a document."""
    storage_path = await run_in_threadpool(delete_document, document_id)
    if not storage_path:
        raise HTTPException(status_code=404, detail="Document not found")
    return DocumentDeleteResponse(
        message="Document deleted successfully", document_id=document_id
    )


@router.post("/search/hybrid", response_model=HybridSearchResponse)
async def search_documents(request: HybridSearchRequest) -> HybridSearchResponse:
    """Perform hybrid search (semantic + keyword)."""
    # Embed the query
    embedding = await run_in_threadpool(embed_text, request.query)

    # Perform hybrid search
    results = await run_in_threadpool(
        hybrid_search, request.query, embedding, request.limit
    )

    search_results = [SearchResultItem(**result) for result in results]
    return HybridSearchResponse(
        results=search_results, query=request.query, count=len(search_results)
    )
