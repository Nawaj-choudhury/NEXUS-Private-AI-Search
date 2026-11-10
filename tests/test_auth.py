import shutil
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.core.config import settings
from backend.app.main import app
from backend.app.auth.rate_limit import LoginRateLimiter, login_rate_limiter
from backend.app.services.indexing import private_vault_for_user, rebuild_private_index
from database.connection import connect
from database.repository import DocumentRepository
from knowledge_graph.builder import GraphBuilder
from knowledge_graph.models import Edge, Graph, Node
from knowledge_graph.store import GraphStore
from retrieval.vector_store import VectorStore


class FixedEmbeddings:
    def embed_query(self, query: str) -> list[float]:
        return [1.0, 0.0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]


class AuthIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = Path(tempfile.mkdtemp(prefix="nexus_auth_"))
        self.original_db = settings.database_path
        self.original_vault = settings.private_vault_path
        self.original_vector = settings.vector_store_path
        self.original_graph = settings.graph_store_path
        self.original_auth_rate_limit = settings.auth_rate_limit
        self.original_auth_rate_limit_window = settings.auth_rate_limit_window_seconds
        self.original_max_login_attempts = settings.max_login_attempts
        self.original_login_attempt_window = settings.login_attempt_window_seconds
        settings.database_path = self.temp_dir / "nexus.db"
        settings.private_vault_path = self.temp_dir / "private_vault"
        settings.vector_store_path = self.temp_dir / "vectors.db"
        settings.graph_store_path = self.temp_dir / "graph.db"
        settings.auth_rate_limit = 10
        settings.auth_rate_limit_window_seconds = 60
        settings.max_login_attempts = 5
        settings.login_attempt_window_seconds = 900
        login_rate_limiter.clear()
        self.client = TestClient(app)
        self.repo = DocumentRepository(settings.database_path)

    def tearDown(self) -> None:
        settings.database_path = self.original_db
        settings.private_vault_path = self.original_vault
        settings.vector_store_path = self.original_vector
        settings.graph_store_path = self.original_graph
        settings.auth_rate_limit = self.original_auth_rate_limit
        settings.auth_rate_limit_window_seconds = self.original_auth_rate_limit_window
        settings.max_login_attempts = self.original_max_login_attempts
        settings.login_attempt_window_seconds = self.original_login_attempt_window
        login_rate_limiter.clear()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_register_login_and_me(self) -> None:
        response = self.client.post("/api/auth/register", json={"email": "user@example.com", "password": "StrongPass123!"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["user"]["email"], "user@example.com")

        login = self.client.post("/api/auth/login", json={"email": "user@example.com", "password": "StrongPass123!"})
        self.assertEqual(login.status_code, 200)
        self.assertTrue(login.json()["authenticated"])

        me = self.client.get("/api/auth/me")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["email"], "user@example.com")

    def test_repeated_failed_logins_are_throttled_without_account_disclosure(self) -> None:
        self.client.post("/api/auth/register", json={"email": "locked@example.com", "password": "StrongPass123!"})
        for _ in range(settings.max_login_attempts):
            existing = self.client.post("/api/auth/login", json={"email": "locked@example.com", "password": "WrongPass123!"})
            missing = self.client.post("/api/auth/login", json={"email": "missing@example.com", "password": "WrongPass123!"})
            self.assertEqual(existing.status_code, 401)
            self.assertEqual(existing.json(), missing.json())

        locked = self.client.post("/api/auth/login", json={"email": "locked@example.com", "password": "StrongPass123!"})
        self.assertEqual(locked.status_code, 401)
        self.assertEqual(locked.json()["detail"]["code"], "INVALID_CREDENTIALS")

    def test_successful_login_resets_failed_attempts(self) -> None:
        self.client.post("/api/auth/register", json={"email": "reset@example.com", "password": "StrongPass123!"})
        payload = {"email": "reset@example.com", "password": "WrongPass123!"}
        for _ in range(settings.max_login_attempts - 1):
            self.assertEqual(self.client.post("/api/auth/login", json=payload).status_code, 401)

        success = self.client.post(
            "/api/auth/login",
            json={"email": "reset@example.com", "password": "StrongPass123!"},
        )
        self.assertEqual(success.status_code, 200)

        for _ in range(settings.max_login_attempts - 1):
            self.assertEqual(self.client.post("/api/auth/login", json=payload).status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/auth/login",
                json={"email": "reset@example.com", "password": "StrongPass123!"},
            ).status_code,
            200,
        )

    def test_request_rate_limit_returns_generic_response_and_expires(self) -> None:
        settings.auth_rate_limit = 2
        self.client.post("/api/auth/register", json={"email": "limited@example.com", "password": "StrongPass123!"})
        for _ in range(settings.auth_rate_limit):
            self.assertEqual(
                self.client.post(
                    "/api/auth/login",
                    json={"email": "limited@example.com", "password": "WrongPass123!"},
                ).status_code,
                401,
            )
        limited = self.client.post(
            "/api/auth/login",
            json={"email": "limited@example.com", "password": "StrongPass123!"},
        )
        for _ in range(settings.auth_rate_limit):
            self.client.post(
                "/api/auth/login",
                json={"email": "other@example.com", "password": "WrongPass123!"},
            )
        unknown = self.client.post(
            "/api/auth/login",
            json={"email": "other@example.com", "password": "WrongPass123!"},
        )
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.json(), unknown.json())

        login_rate_limiter.clear()
        self.assertEqual(
            self.client.post(
                "/api/auth/login",
                json={"email": "limited@example.com", "password": "StrongPass123!"},
            ).status_code,
            200,
        )

    def test_login_rate_limit_windows_expire(self) -> None:
        now = [0.0]
        limiter = LoginRateLimiter(clock=lambda: now[0])
        self.assertTrue(limiter.allow_request("client", "user@example.com", 1, 60))
        self.assertFalse(limiter.allow_request("client", "user@example.com", 1, 60))
        limiter.record_failure("client", "user@example.com", 900)
        self.assertTrue(limiter.is_locked("client", "user@example.com", 1, 900))

        now[0] = 901.0
        self.assertTrue(limiter.allow_request("client", "user@example.com", 1, 60))
        self.assertFalse(limiter.is_locked("client", "user@example.com", 1, 900))

    def test_failed_login_lockout_is_scoped_to_client_ip_and_email(self) -> None:
        limiter = LoginRateLimiter(clock=lambda: 0.0)
        email = "shared@example.com"
        limiter.record_failure("192.0.2.10", email, 900)

        self.assertTrue(limiter.is_locked("192.0.2.10", email, 1, 900))
        self.assertFalse(limiter.is_locked("192.0.2.11", email, 1, 900))

        limiter.record_failure("192.0.2.11", email, 900)
        self.assertTrue(limiter.is_locked("192.0.2.11", email, 1, 900))
        self.assertTrue(limiter.is_locked("192.0.2.10", email, 1, 900))

    def test_successful_login_resets_only_matching_client_and_email_lockout(self) -> None:
        limiter = LoginRateLimiter(clock=lambda: 0.0)
        email = "shared@example.com"
        limiter.record_failure("192.0.2.10", email, 900)
        limiter.record_failure("192.0.2.11", email, 900)

        limiter.record_success("192.0.2.10", email)

        self.assertFalse(limiter.is_locked("192.0.2.10", email, 1, 900))
        self.assertTrue(limiter.is_locked("192.0.2.11", email, 1, 900))

    def test_duplicate_email_rejected(self) -> None:
        self.client.post("/api/auth/register", json={"email": "dupe@example.com", "password": "StrongPass123!"})
        response = self.client.post("/api/auth/register", json={"email": "dupe@example.com", "password": "StrongPass123!"})
        self.assertEqual(response.status_code, 409)

    def test_user_ids_do_not_collide_for_shared_email_local_part(self) -> None:
        first = self.client.post("/api/auth/register", json={"email": "same@example.com", "password": "StrongPass123!"})
        second = self.client.post("/api/auth/register", json={"email": "same@another.example", "password": "StrongPass123!"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(first.json()["user"]["user_id"], second.json()["user"]["user_id"])

    def test_non_web_search_and_research_require_authentication(self) -> None:
        for mode in ("semantic", "hybrid"):
            response = self.client.get("/api/search", params={"q": "private evidence", "mode": mode})
            self.assertEqual(response.status_code, 401)
        research = self.client.post("/api/research", json={"query": "private evidence", "mode": "hybrid"})
        self.assertEqual(research.status_code, 401)

    def test_graph_and_index_rebuild_require_authentication(self) -> None:
        graph_rebuild = self.client.post("/api/graph/rebuild")
        index_rebuild = self.client.post("/api/index/rebuild")

        self.assertEqual(graph_rebuild.status_code, 401)
        self.assertEqual(index_rebuild.status_code, 401)

    def test_graph_node_and_source_lookups_are_user_scoped(self) -> None:
        alpha = self.client.post("/api/auth/register", json={"email": "graph-alpha@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        beta = self.client.post("/api/auth/register", json={"email": "graph-beta@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        graph = Graph(
            (
                Node("doc:alpha", "document", "alpha-private.txt", "private", "doc-alpha", user_id=alpha),
                Node("doc:beta", "document", "beta-private.txt", "private", "doc-beta", user_id=beta),
                Node("concept:alpha", "concept", "alpha machine learning", source_type="private", user_id=alpha),
                Node("concept:alpha-related", "concept", "alpha vector search", source_type="private", user_id=alpha),
                Node("concept:beta", "concept", "beta cybersecurity", source_type="private", user_id=beta),
                Node("concept:beta-related", "concept", "beta incident response", source_type="private", user_id=beta),
            ),
            (
                Edge("doc:alpha", "concept:alpha", "MENTIONS", 1.0, 1, "test"),
                Edge("doc:beta", "concept:beta", "MENTIONS", 1.0, 1, "test"),
                Edge("concept:alpha", "concept:alpha-related", "RELATED_TO", 1.0, 1, "test"),
                Edge("concept:beta", "concept:beta-related", "RELATED_TO", 1.0, 1, "test"),
            ),
        )
        GraphStore(settings.graph_store_path).replace_all_graph(graph)
        self.client.post("/api/auth/login", json={"email": "graph-alpha@example.com", "password": "StrongPass123!"})
        foreign_graph = self.client.get("/api/graph/concept/concept%3Abeta")
        foreign_sources = self.client.get("/api/graph/sources/concept%3Abeta")
        foreign_related = self.client.get("/api/graph/related/concept%3Abeta")
        foreign_search = self.client.get("/api/graph/search", params={"q": "beta cybersecurity"})
        own_sources = self.client.get("/api/graph/sources/concept%3Aalpha")

        self.assertEqual(foreign_graph.status_code, 200)
        self.assertEqual(foreign_graph.json()["nodes"], [])
        self.assertIsNone(foreign_graph.json()["center_id"])
        self.assertEqual(foreign_sources.json(), [])
        self.assertEqual(foreign_related.json(), [])
        self.assertEqual(foreign_search.json()["nodes"], [])
        self.assertEqual([source["document_id"] for source in own_sources.json()], ["doc-alpha"])
        self.assertNotIn("beta", str(own_sources.json()).lower())

    def test_research_evidence_and_citations_are_scoped_to_current_user(self) -> None:
        alpha = self.client.post("/api/auth/register", json={"email": "research-alpha@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        beta = self.client.post("/api/auth/register", json={"email": "research-beta@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        documents = (
            (alpha, "alpha-research.txt", "Alpha confidential finding: machine learning identifies useful patterns in data.", "alpha-research-doc", "alpha-research-chunk"),
            (beta, "beta-research.txt", "Beta private finding: machine learning identifies useful patterns in data.", "beta-research-doc", "beta-research-chunk"),
        )
        vectors = VectorStore(settings.vector_store_path)
        for user_id, filename, content, document_id, chunk_id in documents:
            self.repo.upsert_document(
                document_type="private",
                user_id=user_id,
                filename=filename,
                source_path=f"users/{user_id}/documents/{filename}",
                content=content,
                document_id=document_id,
                chunks=[(chunk_id, document_id, filename, content, 0)],
            )
            vectors.upsert(
                [(
                    chunk_id,
                    document_id,
                    filename,
                    f"users/{user_id}/documents/{filename}",
                    content,
                    [1.0, 0.0],
                )],
                user_id=user_id,
            )

        self.client.post("/api/auth/login", json={"email": "research-alpha@example.com", "password": "StrongPass123!"})

        class FixedResearchProvider:
            def generate(self, prompt: str) -> str:
                return "Machine learning identifies useful patterns in data [S1]."

        with (
            patch("backend.app.api.search.get_embedding_model", return_value=FixedEmbeddings()),
            patch("backend.app.services.research.OllamaProvider", return_value=FixedResearchProvider()),
        ):
            response = self.client.post(
                "/api/research",
                json={
                    "query": "What does machine learning identify?",
                    "mode": "hybrid",
                    "source": "private",
                    "rerank": False,
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual([item["document_id"] for item in payload["citations"]], ["alpha-research-doc"])
        self.assertEqual([item["document_id"] for item in payload["evidence"]], ["alpha-research-doc"])
        self.assertEqual([item["document_id"] for item in payload["sources"]], ["alpha-research-doc"])
        self.assertNotIn("beta-research", str(payload))

    def test_user_graph_rebuild_reports_and_replaces_only_safe_scope(self) -> None:
        alpha = self.client.post("/api/auth/register", json={"email": "rebuild-alpha@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        beta = self.client.post("/api/auth/register", json={"email": "rebuild-beta@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        for user_id, filename, content, document_id, chunk_id in (
            (alpha, "alpha-graph.txt", "Machine learning improves vector search.", "alpha-graph-doc", "alpha-graph-chunk"),
            (beta, "beta-graph.txt", "Cybersecurity supports incident response.", "beta-graph-doc", "beta-graph-chunk"),
        ):
            self.repo.upsert_document(
                document_type="private",
                user_id=user_id,
                filename=filename,
                source_path=f"users/{user_id}/documents/{filename}",
                content=content,
                document_id=document_id,
                chunks=[(chunk_id, document_id, filename, content, 0)],
            )
        self.repo.upsert_document(
            document_type="public_web",
            filename="public-graph.html",
            source_path="https://example.test/public-graph",
            content="Public machine learning and vector search knowledge.",
            document_id="public-graph-doc",
            chunks=[("public-graph-chunk", "public-graph-doc", "public-graph.html", "Public machine learning and vector search knowledge.", 0)],
        )

        all_chunks = self.repo.all_chunks()
        GraphStore(settings.graph_store_path).replace_all_graph(GraphBuilder().build(all_chunks))
        alpha_chunks = self.repo.all_chunks(user_id=alpha)
        expected_alpha_graph = GraphBuilder().build(alpha_chunks)
        self.client.post("/api/auth/login", json={"email": "rebuild-alpha@example.com", "password": "StrongPass123!"})

        response = self.client.post("/api/graph/rebuild")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "documents_processed": len({chunk.document_id for chunk in alpha_chunks}),
                "concepts_created": sum(node.node_type == "concept" for node in expected_alpha_graph.nodes),
                "edges_created": len(expected_alpha_graph.edges),
                "orphan_nodes_removed": 0,
            },
        )
        self.assertEqual(response.json()["documents_processed"], 2)

        public_graph = self.client.get("/api/graph/concept/web%3Apublic-graph-doc")
        self.assertEqual(public_graph.status_code, 200)
        self.assertIn("public-graph.html", str(public_graph.json()))
        self.client.post("/api/auth/login", json={"email": "rebuild-beta@example.com", "password": "StrongPass123!"})
        beta_graph = self.client.get("/api/graph/search", params={"q": "cybersecurity"})
        self.assertEqual(beta_graph.status_code, 200)
        self.assertIn("beta-graph.txt", str(beta_graph.json()))
        self.assertNotIn("alpha-graph.txt", str(beta_graph.json()))

    def test_graph_search_returns_user_scoped_concepts_after_rebuild(self) -> None:
        user_id = self.client.post(
            "/api/auth/register",
            json={"email": "graph-search@example.com", "password": "StrongPass123!"},
        ).json()["user"]["user_id"]
        self.repo.upsert_document(
            document_type="private",
            user_id=user_id,
            filename="machine-learning.txt",
            source_path=f"users/{user_id}/documents/machine-learning.txt",
            content="Machine learning finds useful patterns in data and supports vector search.",
            document_id="machine-learning-doc",
            chunks=[(
                "machine-learning-chunk",
                "machine-learning-doc",
                "machine-learning.txt",
                "Machine learning finds useful patterns in data and supports vector search.",
                0,
            )],
        )
        self.client.post("/api/auth/login", json={"email": "graph-search@example.com", "password": "StrongPass123!"})

        before_rebuild = self.client.get("/api/graph/search", params={"q": "machine learning"})
        self.assertEqual(before_rebuild.status_code, 200)
        self.assertEqual(before_rebuild.json()["nodes"], [])

        rebuild = self.client.post("/api/graph/rebuild")
        self.assertEqual(rebuild.status_code, 200)
        self.assertEqual(rebuild.json()["documents_processed"], 1)

        legacy_unscoped_concept = self.client.get("/api/graph/concept/concept%3Amachine-learning")
        searched_graph = self.client.get("/api/graph/search", params={"q": "machine learning"})
        self.assertEqual(legacy_unscoped_concept.status_code, 200)
        self.assertEqual(legacy_unscoped_concept.json()["nodes"], [])
        self.assertEqual(searched_graph.status_code, 200)
        payload = searched_graph.json()
        self.assertGreater(len(payload["nodes"]), 0)
        self.assertGreater(len(payload["edges"]), 0)
        self.assertTrue(any(node["node_id"] == f"user:{user_id}:concept:machine-learning" for node in payload["nodes"]))
        self.assertIn("machine-learning.txt", str(payload))

    def test_user_graph_rebuild_preserves_other_users_edges_to_shared_public_nodes(self) -> None:
        alpha = self.client.post("/api/auth/register", json={"email": "shared-alpha@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        beta = self.client.post("/api/auth/register", json={"email": "shared-beta@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        self.repo.upsert_document(
            document_type="private",
            user_id=alpha,
            filename="alpha-shared.txt",
            source_path=f"users/{alpha}/documents/alpha-shared.txt",
            content="Alpha private machine learning notes.",
            document_id="alpha-shared-doc",
            chunks=[("alpha-shared-chunk", "alpha-shared-doc", "alpha-shared.txt", "Alpha private machine learning notes.", 0)],
        )
        self.repo.upsert_document(
            document_type="private",
            user_id=beta,
            filename="beta-shared.txt",
            source_path=f"users/{beta}/documents/beta-shared.txt",
            content="Beta private cybersecurity notes.",
            document_id="beta-shared-doc",
            chunks=[("beta-shared-chunk", "beta-shared-doc", "beta-shared.txt", "Beta private cybersecurity notes.", 0)],
        )
        self.repo.upsert_document(
            document_type="public_web",
            filename="shared-public.html",
            source_path="https://example.test/shared-public",
            content="Shared public vector search reference.",
            document_id="shared-public-doc",
            chunks=[("shared-public-chunk", "shared-public-doc", "shared-public.html", "Shared public vector search reference.", 0)],
        )
        graph = Graph(
            (
                Node("document:alpha:alpha-shared-doc", "document", "alpha-shared.txt", "private", "alpha-shared-doc", user_id=alpha),
                Node("concept:alpha:private", "concept", "alpha private concept", "private", user_id=alpha),
                Node("document:beta:beta-shared-doc", "document", "beta-shared.txt", "private", "beta-shared-doc", user_id=beta),
                Node("concept:beta:private", "concept", "beta private concept", "private", user_id=beta),
                Node("web:shared-public-doc", "web_source", "shared-public.html", "public_web", "shared-public-doc"),
                Node("concept:public:shared", "concept", "shared public concept", "public_web"),
            ),
            (
                Edge("document:alpha:alpha-shared-doc", "concept:alpha:private", "MENTIONS", 1.0, 1, "test"),
                Edge("concept:alpha:private", "concept:public:shared", "RELATED_TO", 1.0, 1, "test"),
                Edge("document:beta:beta-shared-doc", "concept:beta:private", "MENTIONS", 1.0, 1, "test"),
                Edge("concept:beta:private", "concept:public:shared", "RELATED_TO", 1.0, 1, "test"),
                Edge("web:shared-public-doc", "concept:public:shared", "MENTIONS", 1.0, 1, "test"),
            ),
        )
        store = GraphStore(settings.graph_store_path)
        store.replace_all_graph(graph)
        before = store.global_graph()
        beta_node_ids = {node.node_id for node in before.nodes if node.user_id == beta}
        beta_nodes = tuple(node for node in before.nodes if node.node_id in beta_node_ids)
        beta_edges = tuple(edge for edge in before.edges if edge.source_id in beta_node_ids or edge.target_id in beta_node_ids)
        public_nodes = tuple(node for node in before.nodes if node.source_type == "public_web")
        public_node_ids = {node.node_id for node in public_nodes}
        public_edges = tuple(edge for edge in before.edges if edge.source_id in public_node_ids and edge.target_id in public_node_ids)

        self.client.post("/api/auth/login", json={"email": "shared-alpha@example.com", "password": "StrongPass123!"})
        response = self.client.post("/api/graph/rebuild")

        self.assertEqual(response.status_code, 200)
        after = store.global_graph()
        self.assertEqual(tuple(node for node in after.nodes if node.node_id in beta_node_ids), beta_nodes)
        self.assertEqual(
            tuple(edge for edge in after.edges if edge.source_id in beta_node_ids or edge.target_id in beta_node_ids),
            beta_edges,
        )
        after_node_map = {node.node_id: node for node in after.nodes}
        self.assertTrue(all(after_node_map.get(node.node_id) == node for node in public_nodes))
        self.assertTrue(all(edge in after.edges for edge in public_edges))

    def test_private_search_is_isolated_between_users(self) -> None:
        alpha_registration = self.client.post("/api/auth/register", json={"email": "alpha@example.com", "password": "StrongPass123!"})
        beta_registration = self.client.post("/api/auth/register", json={"email": "beta@example.com", "password": "StrongPass123!"})
        alpha_user_id = alpha_registration.json()["user"]["user_id"]
        beta_user_id = beta_registration.json()["user"]["user_id"]

        alpha_cookie = self.client.cookies
        alpha_response = self.client.post("/api/auth/login", json={"email": "alpha@example.com", "password": "StrongPass123!"})
        self.assertEqual(alpha_response.status_code, 200)
        alpha_cookie = self.client.cookies

        self.repo.upsert_document(
            document_type="private",
            user_id=alpha_user_id,
            filename="alpha-private.txt",
            source_path="alpha-private.txt",
            content="alpha secret",
            document_id="doc-alpha",
            chunks=[("chunk-a-1", "doc-alpha", "alpha-private.txt", "alpha secret", 0)],
        )

        beta_login = self.client.post("/api/auth/logout", json={})
        self.assertEqual(beta_login.status_code, 200)

        beta_response = self.client.post("/api/auth/login", json={"email": "beta@example.com", "password": "StrongPass123!"})
        self.assertEqual(beta_response.status_code, 200)

        self.repo.upsert_document(
            document_type="private",
            user_id=beta_user_id,
            filename="beta-private.txt",
            source_path="beta-private.txt",
            content="beta secret",
            document_id="doc-beta",
            chunks=[("chunk-b-1", "doc-beta", "beta-private.txt", "beta secret", 0)],
        )

        alpha_after = self.client.post("/api/auth/login", json={"email": "alpha@example.com", "password": "StrongPass123!"})
        self.assertEqual(alpha_after.status_code, 200)
        with patch("backend.app.api.search.get_embedding_model", return_value=FixedEmbeddings()):
            private_results = self.client.get("/api/search", params={"q": "secret", "mode": "private"})
        self.assertEqual(private_results.status_code, 200)
        self.assertIn("alpha-private.txt", private_results.text)
        self.assertNotIn("beta-private.txt", private_results.text)

    def test_user_vault_rebuilds_preserve_document_and_vector_ownership(self) -> None:
        alpha = self.client.post("/api/auth/register", json={"email": "index-alpha@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        beta = self.client.post("/api/auth/register", json={"email": "index-beta@example.com", "password": "StrongPass123!"}).json()["user"]["user_id"]
        for user_id, filename, content in (
            (alpha, "alpha-private.txt", "alpha secret machine learning document"),
            (beta, "beta-private.txt", "beta secret cybersecurity document"),
        ):
            vault = private_vault_for_user(user_id)
            vault.mkdir(parents=True, exist_ok=True)
            (vault / filename).write_text(content, encoding="utf-8")
            with patch("backend.app.services.indexing.get_embedding_model", return_value=FixedEmbeddings()):
                result = rebuild_private_index(user_id)
            self.assertEqual(result["files_indexed"], 1)

        for user_id, expected_filename, hidden_filename in (
            (alpha, "alpha-private.txt", "beta-private.txt"),
            (beta, "beta-private.txt", "alpha-private.txt"),
        ):
            chunks = self.repo.all_chunks(user_id=user_id, source_type="private")
            self.assertEqual([chunk.filename for chunk in chunks], [expected_filename])
            self.assertTrue(all(chunk.user_id == user_id for chunk in chunks))
            self.assertNotIn(hidden_filename, str(chunks))

        with connect(settings.vector_store_path) as connection:
            owners = {row["user_id"] for row in connection.execute("SELECT DISTINCT user_id FROM embeddings").fetchall()}
        self.assertEqual(owners, {alpha, beta})

    def test_rebuild_migrates_document_ids_and_preserves_legacy_root_files_and_other_users(self) -> None:
        alpha = "migration-alpha"
        beta = "migration-beta"
        vault = private_vault_for_user(alpha)
        canonical_file = vault / "documents" / "note.txt"
        canonical_file.parent.mkdir(parents=True, exist_ok=True)
        canonical_file.write_text("current document content", encoding="utf-8")
        legacy_root_file = vault / "root-note.txt"
        legacy_root_file.write_text("legacy root document content", encoding="utf-8")

        old_source_path = f"users/{alpha}/note.txt"
        old_document_id = sha256(old_source_path.encode("utf-8")).hexdigest()[:24]
        self.repo.upsert_document(
            document_type="private",
            user_id=alpha,
            filename="note.txt",
            source_path=old_source_path,
            content="old indexed content",
            document_id=old_document_id,
            chunks=[("old-alpha-chunk", old_document_id, "note.txt", "old indexed content", 0)],
        )
        self.repo.upsert_document(
            document_type="private",
            user_id=beta,
            filename="beta.txt",
            source_path=f"users/{beta}/documents/beta.txt",
            content="beta document content",
            document_id="beta-document",
            chunks=[("beta-chunk", "beta-document", "beta.txt", "beta document content", 0)],
        )
        vectors = VectorStore(settings.vector_store_path)
        vectors.upsert(
            [("old-alpha-chunk", old_document_id, "note.txt", old_source_path, "old indexed content", [0.0, 1.0])],
            user_id=alpha,
        )
        vectors.upsert(
            [("beta-chunk", "beta-document", "beta.txt", f"users/{beta}/documents/beta.txt", "beta document content", [0.0, 1.0])],
            user_id=beta,
        )

        class StubEmbeddingModel:
            def embed_documents(self, texts: list[str]) -> list[list[float]]:
                return [[1.0, 0.0] for _ in texts]

        with patch("backend.app.services.indexing.get_embedding_model", return_value=StubEmbeddingModel()):
            result = rebuild_private_index(alpha)

        self.assertEqual(result["files_discovered"], 2)
        self.assertEqual(result["files_indexed"], 2)
        alpha_chunks = self.repo.all_chunks(user_id=alpha, source_type="private")
        alpha_sources = {chunk.source_path for chunk in alpha_chunks}
        self.assertIn(f"users/{alpha}/documents/note.txt", alpha_sources)
        self.assertIn(f"users/{alpha}/root-note.txt", alpha_sources)
        self.assertNotIn(old_document_id, {chunk.document_id for chunk in alpha_chunks})

        with connect(settings.database_path) as connection:
            document_ids = {
                row["document_id"]: row["user_id"]
                for row in connection.execute("SELECT document_id, user_id FROM documents WHERE source_type = 'private'")
            }
        with connect(settings.vector_store_path) as connection:
            vector_rows = {
                row["document_id"]: row["user_id"]
                for row in connection.execute("SELECT document_id, user_id FROM embeddings WHERE source_type = 'private'")
            }

        self.assertNotIn(old_document_id, document_ids)
        self.assertNotIn(old_document_id, vector_rows)
        self.assertEqual(document_ids.get("beta-document"), beta)
        self.assertEqual(vector_rows.get("beta-document"), beta)
        self.assertEqual(
            {owner for owner in vector_rows.values()},
            {alpha, beta},
        )


if __name__ == "__main__":
    unittest.main()
