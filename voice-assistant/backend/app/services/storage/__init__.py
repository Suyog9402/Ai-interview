import os

from app.core.config import settings
from app.core.exceptions import StorageException
from app.services.interfaces.storage import StorageInterface
from app.services.storage.base import BaseStorage
from app.services.storage.local import LocalStorage


def get_storage() -> StorageInterface:
    """Factory function to get the configured storage provider."""
    provider = settings.storage_provider.strip().lower()

    if provider == "local":
        return LocalStorage(base_path=settings.storage_local_path)
    if provider in ("s3", "aws", "r2"):
        from app.services.storage.aws_s3 import S3Storage

        return S3Storage(
            access_key=(
                settings.storage_aws_access_key
                or os.getenv("AWS_ACCESS_KEY_ID")
                or os.getenv("S3_ACCESS_KEY_ID", "")
            ),
            secret_key=(
                settings.storage_aws_secret_key
                or os.getenv("AWS_SECRET_ACCESS_KEY")
                or os.getenv("S3_SECRET_ACCESS_KEY", "")
            ),
            bucket=(
                settings.storage_aws_bucket
                or os.getenv("STORAGE_S3_BUCKET")
                or os.getenv("S3_BUCKET_NAME", "")
            ),
            region=(
                settings.storage_aws_region
                or os.getenv("AWS_REGION")
                or os.getenv("S3_REGION", "auto")
            ),
            endpoint_url=settings.storage_s3_endpoint_url or os.getenv("S3_ENDPOINT_URL"),
            public_url=settings.storage_s3_public_url or os.getenv("S3_PUBLIC_URL"),
        )
    if provider == "azure":
        raise StorageException("Azure Blob Storage not yet implemented")
    if provider == "gcp":
        raise StorageException("GCP Cloud Storage not yet implemented")

    raise StorageException(f"Unknown storage provider: {provider}")


__all__ = ["get_storage", "BaseStorage", "LocalStorage"]
