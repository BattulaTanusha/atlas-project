"""Content-minimizing deterministic cassettes for synthetic integration fixtures."""

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Literal


class CassetteMiss(LookupError):
    """No recorded response matches the requested operation and input hash."""


class Cassette:
    """Record or replay synthetic exchanges without persisting request content."""

    def __init__(self, path: str | Path, mode: Literal["record", "replay"]) -> None:
        if mode not in {"record", "replay"}:
            raise ValueError("Cassette mode must be 'record' or 'replay'.")
        self.path = Path(path)
        self.mode = mode
        self._entries = self._load()

    @staticmethod
    def request_hash(operation: str, request: object) -> str:
        if not operation.strip():
            raise ValueError("Cassette operation must not be blank.")
        canonical = json.dumps(
            {"schema_version": 1, "operation": operation, "request": request},
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def record(
        self,
        operation: str,
        request: object,
        response: object,
        *,
        synthetic: bool,
    ) -> None:
        if self.mode != "record":
            raise RuntimeError("Cannot record while a cassette is in replay mode.")
        if not synthetic:
            raise ValueError("Cassettes may only record explicitly synthetic data.")
        request_hash = self.request_hash(operation, request)
        try:
            safe_response = json.loads(
                json.dumps(
                    response,
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            )
        except (TypeError, ValueError) as error:
            raise ValueError("Cassette response must be JSON serializable.") from error
        existing = self._entries.get(request_hash)
        if existing is not None and existing != safe_response:
            raise ValueError("Conflicting cassette response for an existing request.")
        self._entries[request_hash] = safe_response
        self._write()

    def replay(self, operation: str, request: object) -> Any:
        if self.mode != "replay":
            raise RuntimeError("Cannot replay while a cassette is in record mode.")
        request_hash = self.request_hash(operation, request)
        if request_hash not in self._entries:
            raise CassetteMiss(f"No cassette response for request {request_hash}.")
        return json.loads(json.dumps(self._entries[request_hash]))

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        entries: dict[str, Any] = {}
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                request_hash = item["request_hash"]
                response = item["response"]
                if (
                    not isinstance(request_hash, str)
                    or len(request_hash) != 64
                    or any(char not in "0123456789abcdef" for char in request_hash)
                    or request_hash in entries
                    or item.get("synthetic") is not True
                ):
                    raise ValueError
                entries[request_hash] = response
        except (
            OSError,
            KeyError,
            TypeError,
            json.JSONDecodeError,
            ValueError,
        ) as error:
            raise ValueError("Cassette file is invalid.") from error
        return entries

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = "".join(
            json.dumps(
                {
                    "request_hash": request_hash,
                    "response": response,
                    "synthetic": True,
                },
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
            for request_hash, response in sorted(self._entries.items())
        )
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(data, encoding="utf-8")
        os.replace(temporary, self.path)


__all__ = ["Cassette", "CassetteMiss"]
