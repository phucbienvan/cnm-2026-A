from fastapi import APIRouter
# Chạy hàm đồng bộ trong hàm thread pool
from fastapi.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.rag.database import hybrid_search
from app.rag.openai_service import answer_question, embed_texts
from app.rag.text import build_context, is_relevant_result
from app.schemas.chat import ChatRequest, ChatResponse, ChatSource

router = APIRouter(prefix="/chat", tags=["Chat"])

NOT_FOUND_MESSAGE = "Không tìm thấy thông tin liên quan trong tài liệu."

# Đoạn này ko gọi async vì các hàm trong này đa số là đồng bộ
def _chat(payload: ChatRequest) -> ChatResponse:
    settings = get_settings()
    # Chuyển câu hỏi thành vector embedding
    # Biến câu hỏi thành vector 1536 chiều
    embedding = embed_texts([payload.question])[0]
    # Tìm kiếm thông tin trong tài liệu
    # Tìm kiếm theo Hybrid Search(Keyword Search + Vector Search)
    # Keyword Search: Tìm kiếm theo từ khóa
    # Vector Search: Tìm kiếm theo vector embedding
    results = hybrid_search(payload.question, embedding, settings.search_limit)
    # Chỉ dữ liệu những dữ liệu liên quan : theo ngưỡng min_similarity 
    # số liệu min_similarity lấy từ file core.config.py
    results = [r for r in results if is_relevant_result(r, settings.min_similarity)]
    # Nếu ko có kết quả thì trả về Not_found_message
    if not results:
        return ChatResponse(answer=NOT_FOUND_MESSAGE, sources=[])
    # Gọi AI tạo câu trả lời vừa tìm kiếm được
    # build_context để gộp các câu trả lời lại
    # [m.model_dump() for m in payload.history] để chuyển lịch sử chat sang dictionary( để AI hiểu ngữ cảnh nhũng câu hỏi trước đó)
    answer = answer_question(
        payload.question,
        # gom tài liệu tìm được từ Retrieval thành 1 đoạn văn duy nhất
        build_context(results),
        [m.model_dump() for m in payload.history],
    )
    # Tạo danh sách từ các nguồn tài liệu tham khảo của từng kết quả tìm được
    sources = [
        ChatSource(
            document_id=r["document_id"],
            filename=r["filename"],
            page_number=r["page_number"],
            section_title=r["section_title"],
            content=r["content"],
        )
        # Lọc theo từng kết quả
        for r in results
    ]
    # Trả về câu trả lời và tài liệu tham khảo đi kèm
    return ChatResponse(answer=answer, sources=sources)


@router.post("", response_model=ChatResponse)
async def chat(payload: ChatRequest) -> ChatResponse:
    # Gọi thread pool để chạy bất đồng bộ hàm _chat
    return await run_in_threadpool(_chat, payload)
