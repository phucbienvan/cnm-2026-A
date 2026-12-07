from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ParsedChunk:
    content: str
    page_number: int | None
    section_title: str | None
    metadata: dict[str, Any]


def extract_chunk_metadata(chunk: Any) -> tuple[int | None, str | None, dict[str, Any]]:
    meta = getattr(chunk, "meta", None)
    if meta is None:
        return None, None, {}

    try:
        metadata = meta.model_dump(mode="json")
    except (AttributeError, TypeError):
        metadata = {}

    headings = getattr(meta, "headings", None) or []
    section_title = str(headings[-1]) if headings else None
    page_number: int | None = None

    for item in getattr(meta, "doc_items", None) or []:
        for provenance in getattr(item, "prov", None) or []:
            candidate = getattr(provenance, "page_no", None)
            if isinstance(candidate, int):
                page_number = candidate
                break
        if page_number is not None:
            break

    return page_number, section_title, metadata


def vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{value:.9g}" for value in vector) + "]"


def build_context(results: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for index, result in enumerate(results, start=1):
        location = result["filename"]
        if result.get("page_number") is not None:
            location += f", trang {result['page_number']}"
        if result.get("section_title"):
            location += f", mục {result['section_title']}"
        blocks.append(f"[Nguồn {index}: {location}]\n{result['content']}")
    return "\n\n".join(blocks)


def build_single_source_context(results: list[dict[str, Any]]) -> str:
    """Combine multiple chunks from one document under a single citation."""
    if not results:
        return ""

    excerpts: list[str] = []
    for index, result in enumerate(results, start=1):
        location_parts: list[str] = []
        if result.get("page_number") is not None:
            location_parts.append(f"trang {result['page_number']}")
        if result.get("section_title"):
            location_parts.append(f"mục {result['section_title']}")
        location = f" ({', '.join(location_parts)})" if location_parts else ""
        excerpts.append(f"Trích đoạn {index}{location}:\n{result['content']}")

    return f"[Nguồn 1: {results[0]['filename']}]\n" + "\n\n".join(excerpts)


def is_relevant_result(result: dict[str, Any], min_similarity: float) -> bool:
    """Accept an exact keyword match or a sufficiently similar semantic result."""
    if result.get("keyword_match") is True:
        return True
    similarity = result.get("semantic_similarity")
    return similarity is not None and float(similarity) >= min_similarity
