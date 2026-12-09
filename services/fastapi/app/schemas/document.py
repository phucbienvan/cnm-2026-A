from uuid import UUID

from pydantic import BaseModel, Field


class DocumentCreateRequest(BaseModel):
    """Input validation for document upload."""
    filename: str = Field(..., min_length=1, max_length=255, description="File name")
    content_type: str | None = Field(None, max_length=100, description="MIME type")


class DocumentCreateResponse(BaseModel):
    """Response for document creation."""
    document_id: UUID
    filename: str
    chunk_count: int

    class Config:
        from_attributes = True


class DocumentListResponse(BaseModel):
    """Response for document listing."""
    id: UUID
    filename: str
    status: str
    error_message: str | None = None
    chunk_count: int
    created_at: str

    class Config:
        from_attributes = True


class DocumentDeleteResponse(BaseModel):
    """Response for document deletion."""
    message: str
    document_id: UUID

    class Config:
        from_attributes = True


class HybridSearchRequest(BaseModel):
    """Input validation for hybrid search."""
    query: str = Field(..., min_length=1, max_length=1000, description="Search query")
    limit: int = Field(10, ge=1, le=100, description="Number of results")


class SearchResultItem(BaseModel):
    """Individual search result."""
    id: int
    document_id: UUID
    content: str
    page_number: int | None = None
    section_title: str | None = None
    filename: str
    score: float
    semantic_similarity: float
    keyword_match: bool

    class Config:
        from_attributes = True


class HybridSearchResponse(BaseModel):
    """Response for hybrid search."""
    results: list[SearchResultItem]
    query: str
    count: int

    class Config:
        from_attributes = True
