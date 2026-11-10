import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class DeploymentConfigTests(unittest.TestCase):
    def test_compose_publishes_only_loopback_ports_for_host_proxy(self) -> None:
        compose = (ROOT / "deployment" / "docker-compose.yml").read_text(encoding="utf-8")
        backend = compose.split("  backend:\n", 1)[1].split("\n  frontend:\n", 1)[0]
        frontend = compose.split("  frontend:\n", 1)[1].split("\nvolumes:\n", 1)[0]

        self.assertIn('"127.0.0.1:8000:8000"', backend)
        self.assertIn('"127.0.0.1:8080:80"', frontend)
        self.assertNotIn('"8000:8000"', backend)
        self.assertNotIn('"8080:80"', frontend)

    def test_deployment_guide_documents_proxy_targets_and_internal_network(self) -> None:
        guide = (ROOT / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")

        self.assertIn("127.0.0.1:8080", guide)
        self.assertIn("127.0.0.1:8000", guide)
        self.assertIn("frontend:80", guide)
        self.assertIn("backend:8000", guide)


if __name__ == "__main__":
    unittest.main()
