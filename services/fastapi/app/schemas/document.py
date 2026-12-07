from uuid import UUID

from pydantic import BaseModel


class DocumentCreateResponse(BaseModel):
    document_id: UUID
    filename: str
    chunk_count: int
