import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from langchain_core.documents import Document

from app.core.config import Settings
from app.services.rag_service import RAGService
from app.services.vector_stores import get_vector_store


def test_effective_pgvector_url_normalization():
    s_pg = Settings(database_url="postgres://user:pw@ep.neon.tech/db?sslmode=require")
    assert s_pg.effective_pgvector_url == "postgresql+psycopg://user:pw@ep.neon.tech/db?sslmode=require"

    s_pg2 = Settings(database_url="postgresql://user:pw@ep.neon.tech/db")
    assert s_pg2.effective_pgvector_url == "postgresql+psycopg://user:pw@ep.neon.tech/db"

    s_sqlite = Settings(database_url="sqlite:///./interview_assistant.db")
    assert s_sqlite.effective_pgvector_url is None


def test_get_vector_store_pgvector_dispatch():
    mock_pgvector_cls = MagicMock()
    fake_module = SimpleNamespace(PGVector=mock_pgvector_cls)

    with patch.dict(sys.modules, {"langchain_postgres": fake_module}), \
         patch("app.services.vector_stores.settings.vector_store_provider", "pgvector"), \
         patch("app.services.vector_stores.settings.database_url", "postgresql://u:p@host/db"), \
         patch("app.services.vector_stores.pgvector.get_embeddings", return_value=MagicMock()):
        store = get_vector_store("resumes")
        assert store.collection_name == "resumes"
        assert mock_pgvector_cls.called


def test_rag_service_pgvector_helpers():
    rag = RAGService.__new__(RAGService)
    rag.openai_configured = True

    doc = Document(page_content="Python FastAPI resume", metadata={"user_id": "42"})
    doc.id = "doc-1"

    mock_pg_store = MagicMock(spec=["similarity_search", "delete", "add_documents"])
    mock_pg_store.similarity_search.return_value = [doc]
    rag.resume_vector_store = mock_pg_store

    content = rag.get_resume_content("42")
    assert "Python FastAPI resume" in content
    mock_pg_store.similarity_search.assert_called_once_with("resume", k=50, filter={"user_id": "42"})

    rag._clear_by_metadata(mock_pg_store, {"user_id": "42"})
    mock_pg_store.delete.assert_called_once_with(ids=["doc-1"])
