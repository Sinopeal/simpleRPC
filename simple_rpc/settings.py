from __future__ import annotations

import os
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import unquote, urlparse, urlsplit

from patchright.async_api import ProxySettings
from pydantic import Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


def hostname_of(url: str) -> str:
    return urlparse(url).hostname or ""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Target:
    url: str
    tab_count: int = 1
    concurrency: int = 1
    use_proxy: bool = False
    encoding: str = "utf-8"

    def __post_init__(self) -> None:
        parsed = urlparse(self.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"target url must be http(s): {self.url!r}")
        if self.tab_count < 1:
            raise ValueError("tab_count must be at least 1")
        if self.concurrency < 1:
            raise ValueError("concurrency must be at least 1")


class Settings(BaseSettings):
    """Configuration, read from the TOML file and the environment."""

    model_config = SettingsConfigDict(
        env_prefix="RPC_",
        env_file=".env",
        env_file_encoding="utf-8",
        toml_file=os.getenv("RPC_CONFIG", "simple-rpc.toml"),
        extra="ignore",
    )

    bind_host: str = "127.0.0.1"
    port: int = 8765
    auth_token: str = ""
    max_size: int = Field(default=1024 * 1024, ge=1)
    connect_timeout: float = 30.0
    fetch_timeout: float = 30.0
    headless: bool = False
    browser_log: bool = False
    log_level: str = "INFO"

    proxy: str = ""
    proxy_bypass: str = "localhost,127.0.0.1,::1"

    targets: list[Target] = []

    @model_validator(mode="after")
    def _check_auth_for_public_bind(self) -> Settings:
        if not self.auth_token.strip() and not _is_loopback(self.bind_host):
            raise ValueError(
                "RPC_AUTH_TOKEN is required when RPC_BIND_HOST is not loopback; "
                "set RPC_AUTH_TOKEN or bind to 127.0.0.1"
            )
        return self

    @model_validator(mode="after")
    def _check_unique_target_hosts(self) -> Settings:
        hostnames = [hostname_of(target.url) for target in self.targets]
        if len(hostnames) != len(set(hostnames)):
            raise ValueError("target hostnames must be unique")
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Slots the config file in below the environment, above the defaults."""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            TomlConfigSettingsSource(settings_cls),
            file_secret_settings,
        )

    @property
    def proxy_settings(self) -> ProxySettings:
        """The proxy a `use_proxy` target dials."""
        parts = urlsplit(self.proxy)
        if not parts.hostname:
            raise ValueError(
                "a target sets use_proxy, but RPC_PROXY is not a proxy URL: "
                f"{self.proxy!r} — expected http://user:pass@host:port"
            )
        return ProxySettings(
            server=f"{parts.scheme}://{parts.hostname}:{parts.port}",
            bypass=self.proxy_bypass,
            username=unquote(parts.username or ""),
            password=unquote(parts.password or ""),
        )


settings = Settings()
