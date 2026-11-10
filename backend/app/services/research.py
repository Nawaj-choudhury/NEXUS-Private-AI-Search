from backend.app.api.search import get_hybrid_search
from backend.app.core.config import settings
from ai_engine.models import ResearchRequest, ResearchResponse
from ai_engine.providers.ollama import OllamaProvider
from ai_engine.researcher import Researcher
from retrieval.models import HybridResult, SemanticResult

RESEARCH_RELEVANCE_FLOOR = 0.3
RESEARCH_RELEVANCE_RATIO = 0.7


def _filter_research_results(
    results: list[HybridResult],
    semantic_results: list[SemanticResult],
) -> list[HybridResult]:
    scores: dict[str, float] = {}
    for result in semantic_results:
        scores[result.chunk_id] = max(scores.get(result.chunk_id, float("-inf")), result.score)
    if not scores:
        return []

    best_score = max(scores.values())
    if best_score < RESEARCH_RELEVANCE_FLOOR:
        return []
    minimum_score = max(RESEARCH_RELEVANCE_FLOOR, best_score * RESEARCH_RELEVANCE_RATIO)
    relevant_ids = {
        chunk_id for chunk_id, score in scores.items()
        if score >= minimum_score
    }
    return [result for result in results if result.chunk_id in relevant_ids]


def research_private_documents(
    request: ResearchRequest,
    user_id: str | None = None,
    source_scope: str | None = None,
) -> ResearchResponse:
    if not settings.local_ai_enabled:
        raise RuntimeError("Local AI research is disabled by configuration")
    selected_source = source_scope or request.mode
    source_type = {"private": "private", "web": "public_web"}.get(selected_source)
    retrieval_mode = "hybrid" if request.mode in {"private", "web", "all"} else request.mode
    retriever = get_hybrid_search(source_type, user_id=user_id)
    provider = OllamaProvider(settings.ollama_base_url, settings.ollama_model, settings.research_temperature)

    def retrieve(query: str, mode: str, top_k: int) -> list[HybridResult]:
        results = retriever.search(
            query,
            retrieval_mode,
            rerank=request.rerank,
            source_type=source_type,
            user_id=user_id,
        )
        semantic_results = retriever.semantic_search.search(
            query,
            source_type=source_type,
            user_id=user_id,
        )
        return _filter_research_results(results, semantic_results)[:top_k]

    researcher = Researcher(
        retriever=retrieve,
        provider=provider,
        max_context_chars=settings.max_context_chars,
    )
    return researcher.research(request)