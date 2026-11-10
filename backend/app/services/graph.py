from backend.app.core.config import settings
from database.repository import DocumentRepository
from knowledge_graph.service import GraphService


def get_graph_service() -> GraphService:
    return GraphService(
        settings.graph_store_path,
        settings.graph_max_concepts_per_document,
        settings.graph_min_concept_frequency,
    )


def rebuild_graph(user_id: str) -> dict[str, int]:
    if not user_id:
        raise ValueError("user_id is required to rebuild a user graph")
    chunks = DocumentRepository(settings.database_path).all_chunks(user_id=user_id)
    return get_graph_service().rebuild(chunks, user_id=user_id)