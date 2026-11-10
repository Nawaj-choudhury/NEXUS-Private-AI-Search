import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from ai_engine.models import ResearchRequest
from ai_engine.providers.mock import MockProvider
from ai_engine.researcher import Researcher
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.services.indexing import private_vault_for_user
from backend.app.services.research import research_private_documents
from database.repository import DocumentRepository
from knowledge_graph.models import Graph, Node
from knowledge_graph.store import GraphStore
from retrieval.models import HybridResult, RetrievalMetadata, SemanticResult
from retrieval.vector_store import VectorStore


class FixedEmbeddings:
    def embed_query(self, query: str) -> list[float]:
        return [1.0, 0.0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]


class FixedResearchProvider:
    def generate(self, prompt: str) -> str:
        return "Machine learning finds useful patterns in data [S1]."


class ScenarioSemanticSearch:
    def __init__(self, scores: dict[str, float]) -> None:
        self.scores = scores

    def search(self, query: str, source_type: str | None = None, user_id: str | None = None) -> list[SemanticResult]:
        return [
            SemanticResult(
                result.document_id,
                result.chunk_id,
                result.filename,
                result.source_path,
                result.content,
                self.scores[result.chunk_id],
                result.source_type,
            )
            for result in RESEARCH_CASE_RESULTS
        ]


class ScenarioHybridSearch:
    def __init__(self, scores: dict[str, float]) -> None:
        self.semantic_search = ScenarioSemanticSearch(scores)

    def search(self, query: str, mode: str, rerank: bool, source_type: str | None, user_id: str | None) -> list[HybridResult]:
        return RESEARCH_CASE_RESULTS


ML_DEFINITION = (
    "Machine learning finds useful patterns in data and applies those patterns to "
    "prediction, classification, and decision support."
)
ML_EVIDENCE = (
    f"{ML_DEFINITION} Good machine learning practice includes representative data, "
    "measurable evaluation, and clear monitoring."
)
AI_EVIDENCE = (
    "Artificial intelligence systems use reasoning, perception, and learning to solve "
    "tasks that traditionally require human judgment. Responsible AI development values "
    "transparent evaluation and careful handling of data."
)
SEARCH_EVIDENCE = (
    "Search engines help people find information by indexing documents, matching query "
    "terms, and ranking relevant results."
)
SECURITY_EVIDENCE = (
    "Cybersecurity protects local systems and information through access control, secure "
    "design, threat detection, monitoring, and incident response. Private search tools "
    "should also protect the files they index."
)
RESEARCH_CASE_RESULTS = [
    HybridResult("ml-doc", "ml-chunk", "sample_ml.md", "sample_ml.md", ML_EVIDENCE, 1.0, RetrievalMetadata("hybrid")),
    HybridResult("ai-doc", "ai-chunk", "sample_ai.txt", "sample_ai.txt", AI_EVIDENCE, 0.9, RetrievalMetadata("hybrid")),
    HybridResult("security-doc", "security-chunk", "sample_security.txt", "sample_security.txt", SECURITY_EVIDENCE, 0.8, RetrievalMetadata("hybrid")),
    HybridResult("search-doc", "search-chunk", "sample_search.txt", "sample_search.txt", SEARCH_EVIDENCE, 0.7, RetrievalMetadata("hybrid")),
]


class SearchResearchFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = Path(tempfile.mkdtemp(prefix="nexus_search_flow_"))
        self.original_values = {
            "database_path": settings.database_path,
            "private_vault_path": settings.private_vault_path,
            "vector_store_path": settings.vector_store_path,
            "graph_store_path": settings.graph_store_path,
            "reranker_enabled": settings.reranker_enabled,
            "semantic_top_k": settings.semantic_top_k,
            "hybrid_top_k": settings.hybrid_top_k,
            "candidate_top_k": settings.candidate_top_k,
            "final_top_k": settings.final_top_k,
            "local_ai_enabled": settings.local_ai_enabled,
        }
        settings.database_path = self.temp_dir / "nexus.db"
        settings.private_vault_path = self.temp_dir / "private_vault"
        settings.vector_store_path = self.temp_dir / "vectors.db"
        settings.graph_store_path = self.temp_dir / "graph.db"
        settings.reranker_enabled = False
        settings.semantic_top_k = 10
        settings.hybrid_top_k = 10
        settings.candidate_top_k = 10
        settings.final_top_k = 5
        settings.local_ai_enabled = True
        self.client = TestClient(app)
        self.repository = DocumentRepository(settings.database_path)
        self.embeddings = FixedEmbeddings()

    def tearDown(self) -> None:
        for name, value in self.original_values.items():
            setattr(settings, name, value)
        self.client.close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _register(self, email: str) -> str:
        response = self.client.post(
            "/api/auth/register",
            json={"email": email, "password": "StrongPass123!"},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["user"]["user_id"]

    def _login(self, email: str) -> None:
        response = self.client.post(
            "/api/auth/login",
            json={"email": email, "password": "StrongPass123!"},
        )
        self.assertEqual(response.status_code, 200)

    def test_indexed_private_search_is_scoped_and_source_selection_is_independent(self) -> None:
        alpha_id = self._register("alpha-flow@example.com")
        beta_id = self._register("beta-flow@example.com")
        for user_id, filename, content in (
            (alpha_id, "alpha.txt", "Machine learning finds useful patterns in data."),
            (beta_id, "beta.txt", "Machine learning finds useful patterns in data."),
        ):
            documents = private_vault_for_user(user_id) / "documents"
            documents.mkdir(parents=True, exist_ok=True)
            (documents / filename).write_text(content, encoding="utf-8")

        web_content = "Machine learning is a public web topic."
        self.repository.upsert_document(
            document_type="public_web",
            filename="public-learning-page",
            source_path="https://example.test/machine-learning",
            content=web_content,
            document_id="public-learning-doc",
            chunks=[("public-learning-chunk", "public-learning-doc", "public-learning-page", web_content, 0)],
        )
        VectorStore(settings.vector_store_path).upsert(
            [
                (
                    "public-learning-chunk",
                    "public-learning-doc",
                    "public-learning-page",
                    "https://example.test/machine-learning",
                    web_content,
                    [1.0, 0.0],
                    "public_web",
                    "https://example.test/machine-learning",
                    "example.test",
                )
            ]
        )
        GraphStore(settings.graph_store_path).replace_all_graph(
            Graph(
                (
                    Node(
                        "concept:private-machine-learning",
                        "concept",
                        "machine learning private concept",
                        source_type="private",
                        user_id=alpha_id,
                    ),
                ),
                (),
            )
        )

        with (
            patch("backend.app.services.indexing.get_embedding_model", return_value=self.embeddings),
            patch("backend.app.api.search.get_embedding_model", return_value=self.embeddings),
        ):
            for email in ("alpha-flow@example.com", "beta-flow@example.com"):
                self._login(email)
                indexed = self.client.post("/api/index/rebuild")
                self.assertEqual(indexed.status_code, 200)
                self.assertEqual(indexed.json()["files_indexed"], 1)

            self._login("alpha-flow@example.com")
            for source, expected, hidden in (("private", "alpha.txt", "beta.txt"),):
                response = self.client.get(
                    "/api/search",
                    params={
                        "q": "machine learning",
                        "mode": "semantic",
                        "source": source,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["retrieval"]["mode"], "semantic")
                self.assertIn(expected, str(response.json()["results"]))
                self.assertNotIn(hidden, str(response.json()["results"]))
                self.assertNotIn("public-learning-page", str(response.json()["results"]))

            all_sources = self.client.get(
                "/api/search",
                params={"q": "machine learning", "mode": "hybrid", "source": "all"},
            )
            self.assertEqual(all_sources.status_code, 200)
            self.assertIn("alpha.txt", str(all_sources.json()["results"]))
            self.assertIn("public-learning-page", str(all_sources.json()["results"]))
            self.assertNotIn("beta.txt", str(all_sources.json()["results"]))

            self.client.post("/api/auth/logout", json={})
            unauthenticated_web = self.client.get(
                "/api/search",
                params={"q": "machine learning", "mode": "hybrid", "source": "web"},
            )
            self.assertEqual(unauthenticated_web.status_code, 200)
            self.assertIn("public-learning-page", str(unauthenticated_web.json()["results"]))
            self.assertEqual(unauthenticated_web.json()["discovery"]["concepts"], [])
            unauthenticated_private = self.client.get(
                "/api/search",
                params={"q": "machine learning", "mode": "hybrid", "source": "private"},
            )
            self.assertEqual(unauthenticated_private.status_code, 401)

    def test_research_uses_selected_private_sources_and_preserves_citations(self) -> None:
        user_id = self._register("research-flow@example.com")
        content = "Machine learning finds useful patterns in data."
        self.repository.upsert_document(
            document_type="private",
            user_id=user_id,
            filename="research-notes.txt",
            source_path=f"users/{user_id}/documents/research-notes.txt",
            content=content,
            document_id="research-doc",
            chunks=[("research-chunk", "research-doc", "research-notes.txt", content, 0)],
        )
        VectorStore(settings.vector_store_path).upsert(
            [
                (
                    "research-chunk",
                    "research-doc",
                    "research-notes.txt",
                    f"users/{user_id}/documents/research-notes.txt",
                    content,
                    [1.0, 0.0],
                )
            ],
            user_id=user_id,
        )
        self._login("research-flow@example.com")

        with (
            patch("backend.app.api.search.get_embedding_model", return_value=self.embeddings),
            patch("backend.app.services.research.OllamaProvider", return_value=FixedResearchProvider()),
        ):
            response = self.client.post(
                "/api/research",
                json={
                    "query": "What does machine learning find?",
                    "mode": "hybrid",
                    "source": "private",
                    "rerank": False,
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["evidence_sufficient"])
        self.assertTrue(payload["citation_validation_passed"])
        self.assertEqual(payload["citations"][0]["chunk_id"], "research-chunk")
        self.assertEqual(payload["evidence"][0]["source_type"], "private")
        self.assertIn("[S1]", payload["answer"])

    def test_research_continues_after_evidence_exceeds_context_limit(self) -> None:
        results = [
            HybridResult(
                "oversized-doc",
                "oversized-chunk",
                "oversized.txt",
                "oversized.txt",
                "x" * 100,
                1.0,
                RetrievalMetadata("hybrid"),
            ),
            HybridResult(
                "relevant-doc",
                "relevant-chunk",
                "relevant.txt",
                "relevant.txt",
                "Machine learning finds useful patterns in data.",
                0.9,
                RetrievalMetadata("hybrid"),
            ),
        ]
        researcher = Researcher(
            lambda query, mode, top_k: results,
            MockProvider("Machine learning finds useful patterns in data [S2]."),
            max_context_chars=60,
        )

        response = researcher.research(ResearchRequest("What does machine learning find?"))

        self.assertTrue(response.evidence_sufficient)
        self.assertTrue(response.answer.citation_validation_passed)
        self.assertEqual(response.citations[0].chunk_id, "relevant-chunk")

    def test_grounding_and_citation_validation_are_reported_separately(self) -> None:
        result = HybridResult(
            "doc",
            "chunk",
            "notes.txt",
            "notes.txt",
            "Machine learning finds useful patterns in data for prediction and classification.",
            1.0,
            RetrievalMetadata("hybrid"),
        )
        researcher = Researcher(
            lambda query, mode, top_k: [result],
            MockProvider("Machine learning uses supervised learning and feature engineering [S1]."),
        )

        response = researcher.research(ResearchRequest("What is machine learning?"))

        self.assertEqual(response.answer.grounding.status, "grounded")
        self.assertTrue(response.answer.citation_validation_passed)
        self.assertEqual(response.answer.citation_ids, ("S1",))
        self.assertIn("Machine learning finds useful patterns in data", response.answer.text)
        self.assertNotIn("supervised learning", response.answer.text)

    def test_research_filters_unrelated_context_and_keeps_relevant_citations(self) -> None:
        cases = (
            (
                "what is machine learning",
                {"ml-chunk": 0.71, "ai-chunk": 0.389, "security-chunk": 0.162, "search-chunk": 0.183},
                f"{ML_DEFINITION[:-1]} [S1].",
                "sample_ml.md",
            ),
            (
                "what is ai",
                {"ml-chunk": 0.36, "ai-chunk": 0.587, "security-chunk": 0.162, "search-chunk": 0.12},
                "Artificial intelligence systems use reasoning, perception, and learning to solve tasks that traditionally require human judgment [S1].",
                "sample_ai.txt",
            ),
            (
                "cybersecurity attacks",
                {"ml-chunk": 0.161, "ai-chunk": 0.139, "security-chunk": 0.526, "search-chunk": 0.11},
                "Cybersecurity protects local systems and information through access control, secure design, threat detection, monitoring, and incident response [S1]. The retrieved evidence discusses cybersecurity but does not describe specific types of attacks.",
                "sample_security.txt",
            ),
        )
        generated_answers = {
            "what is machine learning": f"{ML_DEFINITION} [S1]",
            "what is ai": "AI refers to a broad set of capabilities including emotion and consciousness [S2].",
            "cybersecurity attacks": "Good machine learning practice includes representative data [S2].",
        }
        responses = {}

        for query, scores, expected_answer, expected_source in cases:
            with self.subTest(query=query):
                provider = MockProvider(generated_answers[query])
                with (
                    patch("backend.app.services.research.get_hybrid_search", return_value=ScenarioHybridSearch(scores)),
                    patch("backend.app.services.research.OllamaProvider", return_value=provider),
                ):
                    response = research_private_documents(
                        ResearchRequest(query, "hybrid", 5, True),
                        user_id="research-user",
                        source_scope="private",
                    )

                responses[query] = response
                self.assertEqual(response.answer.text, expected_answer)
                self.assertTrue(response.answer.citation_validation_passed)
                self.assertEqual(response.answer.citation_ids, ("S1",))
                self.assertEqual(response.citations[0].citation_id, "S1")
                self.assertEqual(response.citations[0].title, expected_source)
                self.assertEqual([source.title for source in response.sources], [expected_source])
                for unrelated in {"sample_ml.md", "sample_ai.txt", "sample_security.txt", "sample_search.txt"} - {expected_source}:
                    self.assertNotIn(unrelated, provider.prompts[0])

        cyber_response = responses["cybersecurity attacks"]
        self.assertIn("does not describe specific types of attacks", cyber_response.answer.text)
        self.assertEqual(cyber_response.answer.grounding.status, "partially_grounded")
        self.assertEqual(cyber_response.answer.grounding.claims_supported, 1)
        self.assertEqual(cyber_response.answer.grounding.claims_unsupported, 1)
        self.assertNotIn("machine learning", cyber_response.answer.text.lower())

    def test_unsupported_software_development_query_does_not_reach_ollama(self) -> None:
        provider = MockProvider("Software development is designing and building applications [S1].")
        scores = {"ml-chunk": 0.164, "ai-chunk": 0.251, "security-chunk": 0.073, "search-chunk": 0.106}

        with (
            patch("backend.app.services.research.get_hybrid_search", return_value=ScenarioHybridSearch(scores)),
            patch("backend.app.services.research.OllamaProvider", return_value=provider),
        ):
            response = research_private_documents(
                ResearchRequest("what is software development", "hybrid", 5, True),
                user_id="research-user",
                source_scope="private",
            )

        self.assertFalse(response.evidence_sufficient)
        self.assertEqual(provider.prompts, [])
        self.assertIn("couldn't find enough", response.answer.text)

    def test_cybersecurity_answer_replaces_cited_but_off_topic_claim_with_relevant_evidence(self) -> None:
        provider = MockProvider(
            "The evidence supports that private search tools should protect the files they index [S1]."
        )
        researcher = Researcher(
            lambda query, mode, top_k: [
                HybridResult(
                    "security-doc",
                    "security-chunk",
                    "sample_security.txt",
                    "sample_security.txt",
                    SECURITY_EVIDENCE,
                    1.0,
                    RetrievalMetadata("hybrid"),
                )
            ],
            provider,
        )

        response = researcher.research(ResearchRequest("cybersecurity attacks"))

        self.assertIn("access control", response.answer.text)
        self.assertIn("secure design", response.answer.text)
        self.assertIn("threat detection", response.answer.text)
        self.assertIn("monitoring", response.answer.text)
        self.assertIn("incident response", response.answer.text)
        self.assertIn("does not describe specific types of attacks", response.answer.text)
        self.assertNotIn("private search tools should protect", response.answer.text.lower())
        self.assertNotIn("machine learning", response.answer.text.lower())
        self.assertTrue(response.answer.citation_validation_passed)
        self.assertEqual(response.answer.citation_ids, ("S1",))
        self.assertEqual(response.citations[0].title, "sample_security.txt")
        self.assertEqual(response.citations[0].chunk_id, "security-chunk")


if __name__ == "__main__":
    unittest.main()
