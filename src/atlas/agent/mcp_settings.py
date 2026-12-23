"""Environment-backed configuration for the Atlas MCP client."""

import os
from dataclasses import dataclass, field
from pathlib import Path

_DEFAULT_PINS_PATH = Path(__file__).resolve().parents[3] / "pins.json"


@dataclass(frozen=True, slots=True)
class MCPClientSettings:
    url: str | None = None
    reader_token: str | None = field(default=None, repr=False)
    connection_timeout_seconds: float = 5.0
    request_timeout_seconds: float = 20.0
    max_response_chars: int = 12_000
    pins_path: Path = _DEFAULT_PINS_PATH

    def __post_init__(self) -> None:
        if self.url is not None and not self.url.strip():
            raise ValueError("MCP URL must not be blank.")
        if self.url is not None and not self.reader_token:
            raise ValueError("ATLAS_MCP_READER_TOKEN is required when MCP is enabled.")
        if self.reader_token and self.url is None:
            raise ValueError(
                "ATLAS_MCP_URL is required when an MCP reader token is set."
            )
        if self.connection_timeout_seconds <= 0:
            raise ValueError("MCP connection timeout must be positive.")
        if self.request_timeout_seconds <= 0:
            raise ValueError("MCP request timeout must be positive.")
        if self.max_response_chars < 1:
            raise ValueError("MCP response size limit must be positive.")
        if not isinstance(self.pins_path, Path):
            raise ValueError("MCP pins path must be a Path.")

    @property
    def enabled(self) -> bool:
        return self.url is not None

    @classmethod
    def from_env(cls) -> "MCPClientSettings":
        url = os.getenv("ATLAS_MCP_URL", "").strip() or None
        token = os.getenv("ATLAS_MCP_READER_TOKEN") or None
        return cls(
            url=url,
            reader_token=token,
            connection_timeout_seconds=float(
                os.getenv("ATLAS_MCP_CONNECTION_TIMEOUT_SECONDS", "5")
            ),
            request_timeout_seconds=float(
                os.getenv("ATLAS_MCP_REQUEST_TIMEOUT_SECONDS", "20")
            ),
            max_response_chars=int(os.getenv("ATLAS_MCP_MAX_RESPONSE_CHARS", "12000")),
            pins_path=Path(os.getenv("ATLAS_MCP_PINS_PATH", str(_DEFAULT_PINS_PATH))),
        )
