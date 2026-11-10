import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from database.repository import DocumentRepository


class PruneDuplicatePrivateDocumentsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "legacy-index.db"
        self.repository = object.__new__(DocumentRepository)
        self.repository.database_path = self.database_path
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(
                """
                CREATE TABLE documents (
                    document_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    user_id TEXT
                );
                CREATE TABLE chunks (
                    chunk_id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    content TEXT NOT NULL
                );
                """
            )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def add_document(
        self,
        document_id: str,
        filename: str,
        source_path: str,
        user_id: str | None,
    ) -> None:
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute(
                "INSERT INTO documents VALUES (?, ?, ?, 'private', ?)",
                (document_id, filename, source_path, user_id),
            )
            connection.execute(
                "INSERT INTO chunks VALUES (?, ?, ?)",
                (f"chunk-{document_id}", document_id, f"content-{document_id}"),
            )
            connection.commit()

    def document_ids(self) -> set[str]:
        with closing(sqlite3.connect(self.database_path)) as connection:
            return {row[0] for row in connection.execute("SELECT document_id FROM documents")}

    def chunk_document_ids(self) -> set[str]:
        with closing(sqlite3.connect(self.database_path)) as connection:
            return {row[0] for row in connection.execute("SELECT document_id FROM chunks")}

    def test_same_filename_at_different_paths_is_preserved(self) -> None:
        self.add_document("doc-a", "notes.txt", "projects/a/notes.txt", "alice")
        self.add_document("doc-b", "notes.txt", "projects/b/notes.txt", "alice")

        removed = self.repository.prune_duplicate_private_documents("alice")

        self.assertEqual(removed, 0)
        self.assertEqual(self.document_ids(), {"doc-a", "doc-b"})
        self.assertEqual(self.chunk_document_ids(), {"doc-a", "doc-b"})

    def test_exact_path_duplicates_remove_only_extra_document_and_chunks(self) -> None:
        self.add_document("doc-a", "notes.txt", "projects/a/notes.txt", "alice")
        self.add_document("doc-b", "notes.txt", "projects/a/notes.txt", "alice")

        removed = self.repository.prune_duplicate_private_documents("alice")

        self.assertEqual(removed, 1)
        self.assertEqual(self.document_ids(), {"doc-a"})
        self.assertEqual(self.chunk_document_ids(), {"doc-a"})

    def test_pruning_one_user_does_not_remove_another_users_documents(self) -> None:
        self.add_document("alice-a", "notes.txt", "projects/a/notes.txt", "alice")
        self.add_document("alice-b", "notes.txt", "projects/a/notes.txt", "alice")
        self.add_document("bob-a", "notes.txt", "projects/a/notes.txt", "bob")
        self.add_document("bob-b", "notes.txt", "projects/a/notes.txt", "bob")

        removed = self.repository.prune_duplicate_private_documents("alice")

        self.assertEqual(removed, 1)
        self.assertEqual(self.document_ids(), {"alice-a", "bob-a", "bob-b"})
        self.assertEqual(self.chunk_document_ids(), {"alice-a", "bob-a", "bob-b"})

    def test_none_prunes_only_unowned_duplicates_without_binding_error(self) -> None:
        self.add_document("unowned-a", "notes.txt", "projects/a/notes.txt", None)
        self.add_document("unowned-b", "notes.txt", "projects/a/notes.txt", None)
        self.add_document("alice-a", "notes.txt", "projects/a/notes.txt", "alice")
        self.add_document("alice-b", "notes.txt", "projects/a/notes.txt", "alice")

        removed = self.repository.prune_duplicate_private_documents()

        self.assertEqual(removed, 1)
        self.assertEqual(self.document_ids(), {"unowned-a", "alice-a", "alice-b"})
        self.assertEqual(self.chunk_document_ids(), {"unowned-a", "alice-a", "alice-b"})


if __name__ == "__main__":
    unittest.main()
