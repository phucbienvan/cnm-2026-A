from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.rag.database import hybrid_search
from app.rag.openai_service import answer_question, embed_texts
from app.rag.text import build_context, is_relevant_result
from app.schemas.chat import ChatRequest, ChatResponse, ChatSource

router = APIRouter(prefix="/chat", tags=["Chat"])

NOT_FOUND_MESSAGE = "Không tìm thấy thông tin liên quan trong tài liệu."


def _chat(payload: ChatRequest) -> ChatResponse:
    settings = get_settings()
    embedding = embed_texts([payload.question])[0]
    results = hybrid_search(payload.question, embedding, settings.search_limit)
    results = [r for r in results if is_relevant_result(r, settings.min_similarity)]
    if not results:
        return ChatResponse(answer=NOT_FOUND_MESSAGE, sources=[])

    answer = answer_question(
        payload.question,
        build_context(results),
        [m.model_dump() for m in payload.history],
    )
    sources = [
        ChatSource(
            document_id=r["document_id"],
            filename=r["filename"],
            page_number=r["page_number"],
            section_title=r["section_title"],
            content=r["content"],
        )
        for r in results
    ]
    return ChatResponse(answer=answer, sources=sources)


@router.post("", response_model=ChatResponse)
async def chat(payload: ChatRequest) -> ChatResponse:
    return await run_in_threadpool(_chat, payload)
