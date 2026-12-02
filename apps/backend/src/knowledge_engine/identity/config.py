from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AuthSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KE_AUTH_", env_ignore_empty=True, hide_input_in_errors=True
    )

    issuer: str | None = Field(default=None, max_length=1024)
    audience: str | None = Field(default=None, min_length=1, max_length=255)
    jwks_url: str | None = Field(default=None, max_length=2048)
    jwks_ca_file: Path | None = None
    allow_jit: bool = False

    @field_validator("issuer", "jwks_url")
    @classmethod
    def validate_https_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(character.isspace() or ord(character) < 32 for character in value):
            raise ValueError("Expected an HTTPS URL without credentials or fragment")
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or "#" in value
            or "?" in value
            or "\\" in value
        ):
            raise ValueError("Expected an HTTPS URL without credentials or fragment")
        try:
            if url.port == 0:
                raise ValueError
        except ValueError:
            raise ValueError("Expected a valid HTTPS port") from None
        return value

    @model_validator(mode="after")
    def validate_oauth_configuration(self) -> Self:
        if not all((self.issuer, self.audience, self.jwks_url)) and any(
            (
                self.issuer,
                self.audience,
                self.jwks_url,
                self.allow_jit,
                self.jwks_ca_file,
            )
        ):
            raise ValueError("Configure issuer, audience, and JWKS URL together")
        return self
