from collections.abc import Mapping
from typing import Any, Protocol, cast
from uuid import UUID

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

MAX_SOURCE_BYTES = 10 * 1024 * 1024


class StorageError(Exception):
    pass


class SourceStorage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class StorageSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KE_S3_", hide_input_in_errors=True)

    endpoint: str | None = None
    bucket: str = "knowledge-engine"
    region: str = "us-east-1"
    access_key: SecretStr = Field(min_length=1)
    secret_key: SecretStr = Field(min_length=1)


def source_key(workspace: UUID, knowledge_base: UUID, document: UUID) -> str:
    return f"sources/{workspace}/{knowledge_base}/{document}"


class S3Storage:
    def __init__(self, settings: StorageSettings) -> None:
        import boto3  # type: ignore[import-untyped]
        from botocore.config import Config  # type: ignore[import-untyped]

        self.bucket = settings.bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.endpoint,
            region_name=settings.region,
            aws_access_key_id=settings.access_key.get_secret_value(),
            aws_secret_access_key=settings.secret_key.get_secret_value(),
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=3,
                read_timeout=10,
                retries={"total_max_attempts": 2},
            ),
        )

    def _request(self, method: str, **kwargs: object) -> Mapping[str, Any]:
        from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-untyped]

        try:
            return cast(
                Mapping[str, Any],
                getattr(self.client, method)(Bucket=self.bucket, **kwargs),
            )
        except (BotoCoreError, ClientError):
            raise StorageError("Object storage request failed") from None

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self._request("put_object", Key=key, Body=data, ContentType=content_type)

    def get(self, key: str) -> bytes:
        from botocore.exceptions import BotoCoreError

        result = self._request("get_object", Key=key)
        try:
            with result["Body"] as body:
                data = cast(bytes, body.read(MAX_SOURCE_BYTES + 1))
        except BotoCoreError:
            raise StorageError("Object storage request failed") from None
        if len(data) > MAX_SOURCE_BYTES:
            raise StorageError("Source exceeds storage read limit")
        return data

    def delete(self, key: str) -> None:
        self._request("delete_object", Key=key)
