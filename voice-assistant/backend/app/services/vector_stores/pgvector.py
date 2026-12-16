import asyncio
import logging
from typing import Any, Dict, List, Optional

from langchain_core.documents import Document

from app.core.exceptions import RAGException
from app.core.llm_provider import get_embeddings
from app.services.vector_stores.base import BaseVectorStore

logger = logging.getLogger(__name__)


class PgVectorStore(BaseVectorStore):
    """PostgreSQL + pgvector store implementation via langchain-postgres."""

    def __init__(self, connection_string: str, collection_name: str):
        super().__init__()
        if not connection_string:
            raise RAGException("pgvector connection string is required")

        try:
            from langchain_postgres import PGVector
        except ImportError as e:
            raise RAGException(
                "langchain-postgres is required for pgvector. Install with: pip install langchain-postgres pgvector psycopg[binary]"
            ) from e

        self.connection_string = connection_string
        self.collection_name = collection_name
        self.embeddings = get_embeddings()
        if not self.embeddings:
            raise RAGException("No embeddings provider (Gemini / OpenAI) configured")

        self.vector_store = PGVector(
            embeddings=self.embeddings,
            collection_name=collection_name,
            connection=connection_string,
            use_jsonb=True,
        )

    async def add_documents(
        self,
        documents: List[Document],
        collection_name: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        if metadata:
            for doc in documents:
                doc.metadata.update(metadata)
        try:
            return await asyncio.to_thread(self.vector_store.add_documents, documents)
        except Exception as e:
            raise RAGException(f"Failed to add documents to pgvector: {e}") from e

    async def similarity_search(
        self,
        query: str,
        k: int = 10,
        collection_name: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None,
    ) -> List[Document]:
        try:
            return await asyncio.to_thread(
                self.vector_store.similarity_search,
                query,
                k=k,
                filter=filters,
            )
        except Exception as e:
            raise RAGException(f"pgvector similarity search failed: {e}") from e

    async def delete_documents(
        self,
        document_ids: List[str],
        collection_name: Optional[str] = None,
    ) -> bool:
        try:
            await asyncio.to_thread(self.vector_store.delete, ids=document_ids)
            return True
        except Exception as e:
            raise RAGException(f"Failed to delete documents from pgvector: {e}") from e

    async def update_document(
        self,
        document_id: str,
        document: Document,
        collection_name: Optional[str] = None,
    ) -> bool:
        try:
            await self.delete_documents([document_id], collection_name=collection_name)
            await asyncio.to_thread(
                self.vector_store.add_documents,
                [document],
                ids=[document_id],
            )
            return True
        except Exception as e:
            raise RAGException(f"Failed to update document in pgvector: {e}") from e

    async def get_collection_names(self) -> List[str]:
        return [self.collection_name]
