"""Runtime configuration: environment variables with the ``FLEET_`` prefix.

The only credential is the vault identity (an age X25519 private key). It is read from a file that
systemd hands to this process alone (``LoadCredential=``), never from the environment or git.
"""

from __future__ import annotations

import ipaddress
import os
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FLEET_", extra="ignore")

    env: Literal["dev", "prod"] = "dev"
    log_level: str = "INFO"

    host: str = "127.0.0.1"
    port: int = 8000
    # Where the owner opens the console. Used in setup links and Telegram messages.
    public_url: str = "http://localhost:8080"
    # Requests for any other Host are refused (stops DNS rebinding against the loopback port).
    allowed_hosts: str = "localhost,127.0.0.1"
    trusted_proxies: str = "127.0.0.1/32,::1/128"
    # True once the console is served over HTTPS; browsers then get a __Host- cookie.
    cookie_secure: bool = False

    database_url: str = "postgresql+asyncpg://fleet_app@/kesiv_fleet?host=/var/run/postgresql"
    vault_identity_file: Path | None = None
    static_dir: Path | None = None

    # The listener for node agents: a process of its own with its own database role, no vault key.
    agent_database_url: str = (
        "postgresql+asyncpg://fleet_agent@/kesiv_fleet?host=/var/run/postgresql"
    )
    agent_host: str = "127.0.0.1"
    agent_port: int = 8443
    agent_state_dir: Path = Path("/var/lib/kesiv-fleet-agents")
    # "address:port" that nodes dial. Empty: that port is not open, and no node can be added.
    agent_address: str = ""
    agent_binary: Path | None = None  # shown with its checksum in the install command

    session_ttl_s: int = 7 * 86400
    session_idle_s: int = 12 * 3600
    stepup_ttl_s: int = 600
    setup_ttl_s: int = 1800

    @cached_property
    def hosts(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]

    @cached_property
    def trusted_networks(self) -> tuple[Network, ...]:
        return tuple(
            ipaddress.ip_network(n.strip()) for n in self.trusted_proxies.split(",") if n.strip()
        )

    def identity_path(self) -> Path:
        if self.vault_identity_file:
            return self.vault_identity_file
        creds = os.environ.get("CREDENTIALS_DIRECTORY")
        if creds:
            return Path(creds) / "vault_identity"
        raise RuntimeError("no vault identity: set FLEET_VAULT_IDENTITY_FILE or run under systemd")


@lru_cache
def get_settings() -> Settings:
    return Settings()
