"""S3-compatible object storage implementation (Cloudflare R2, AWS S3, MinIO)."""
import asyncio
from typing import Any, BinaryIO, Dict, Optional

from app.core.exceptions import StorageException
from app.services.storage.base import BaseStorage


class S3Storage(BaseStorage):
    """S3-compatible storage backend supporting custom endpoint_url (e.g., Cloudflare R2)."""

    def __init__(
        self,
        access_key: str,
        secret_key: str,
        bucket: str,
        region: str = "auto",
        endpoint_url: Optional[str] = None,
        public_url: Optional[str] = None,
    ):
        super().__init__()
        if not access_key or not secret_key or not bucket:
            raise StorageException("S3 storage requires access_key, secret_key, and bucket.")
        self.bucket = bucket
        self.region = region or "auto"
        self.endpoint_url = endpoint_url.rstrip("/") if endpoint_url else None
        self.public_url = public_url.rstrip("/") if public_url else None

        try:
            import boto3
            from botocore.config import Config as BotoConfig
        except ImportError as e:
            raise StorageException(
                "boto3 is required for S3/R2 storage. Install with: pip install boto3"
            ) from e

        self.client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=self.region,
            config=BotoConfig(signature_version="s3v4"),
        )

    @staticmethod
    def _normalize_key(file_path: str) -> str:
        return file_path.lstrip("/").replace("\\", "/")

    async def upload_file(
        self,
        file_content: BinaryIO,
        file_path: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        key = self._normalize_key(file_path)
        extra_args: Dict[str, Any] = {}
        if metadata:
            if metadata.get("content_type"):
                extra_args["ContentType"] = str(metadata["content_type"])
            str_meta = {
                str(k): str(v)
                for k, v in metadata.items()
                if k != "content_type" and v is not None
            }
            if str_meta:
                extra_args["Metadata"] = str_meta

        def _put():
            data = file_content.read()
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data, **extra_args)

        try:
            await asyncio.to_thread(_put)
            return key
        except Exception as e:
            raise StorageException(f"Failed to upload file to S3: {e}") from e

    async def download_file(self, file_path: str) -> bytes:
        key = self._normalize_key(file_path)

        def _get() -> bytes:
            resp = self.client.get_object(Bucket=self.bucket, Key=key)
            return resp["Body"].read()

        try:
            return await asyncio.to_thread(_get)
        except Exception as e:
            raise StorageException(f"Failed to download file from S3 ({key}): {e}") from e

    async def delete_file(self, file_path: str) -> bool:
        key = self._normalize_key(file_path)

        def _delete() -> bool:
            self.client.delete_object(Bucket=self.bucket, Key=key)
            return True

        try:
            return await asyncio.to_thread(_delete)
        except Exception as e:
            raise StorageException(f"Failed to delete file from S3 ({key}): {e}") from e

    async def file_exists(self, file_path: str) -> bool:
        key = self._normalize_key(file_path)

        def _head() -> bool:
            from botocore.exceptions import ClientError

            try:
                self.client.head_object(Bucket=self.bucket, Key=key)
                return True
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                if code in ("404", "NoSuchKey", "NotFound"):
                    return False
                raise

        try:
            return await asyncio.to_thread(_head)
        except Exception as e:
            raise StorageException(f"Failed to check S3 file existence ({key}): {e}") from e

    async def get_file_url(self, file_path: str, expires_in: Optional[int] = None) -> str:
        key = self._normalize_key(file_path)
        if self.public_url:
            return f"{self.public_url}/{key}"

        ttl = expires_in or 3600

        def _presign() -> str:
            return self.client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=ttl,
            )

        try:
            return await asyncio.to_thread(_presign)
        except Exception as e:
            raise StorageException(f"Failed to generate presigned URL ({key}): {e}") from e

    async def list_files(self, prefix: Optional[str] = None) -> list[str]:
        norm_prefix = self._normalize_key(prefix) if prefix else ""

        def _list() -> list[str]:
            keys: list[str] = []
            paginator = self.client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=norm_prefix):
                for obj in page.get("Contents", []):
                    keys.append(obj["Key"])
            return keys

        try:
            return await asyncio.to_thread(_list)
        except Exception as e:
            raise StorageException(f"Failed to list S3 files: {e}") from e


AWSS3Storage = S3Storage
