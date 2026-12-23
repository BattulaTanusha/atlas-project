"""Review and explicitly update MCP tool-description pins."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from atlas.agent.mcp_client import MCP_SERVER_TOOL_ALLOWLIST, pinned
from atlas.agent.mcp_settings import MCPClientSettings


async def _discover(settings: MCPClientSettings) -> tuple[object, ...]:
    if not settings.enabled:
        raise RuntimeError("Configure ATLAS_MCP_URL and ATLAS_MCP_READER_TOKEN first.")
    async with httpx.AsyncClient(
        headers={
            "Authorization": f"Bearer {settings.reader_token}",
            "Accept": "application/json, text/event-stream",
        },
        timeout=httpx.Timeout(
            settings.request_timeout_seconds,
            connect=settings.connection_timeout_seconds,
        ),
    ) as http:
        async with Client(
            streamable_http_client(settings.url, http_client=http),
            read_timeout_seconds=settings.request_timeout_seconds,
        ) as client:
            listing = await client.list_tools()
            return tuple(listing.tools)


def _document(definitions: tuple[object, ...]) -> dict[str, object]:
    names = [getattr(tool, "name", None) for tool in definitions]
    if len(names) != len(set(names)) or set(names) != MCP_SERVER_TOOL_ALLOWLIST:
        raise RuntimeError(
            "Discovered tools do not match the reviewed server allow-list."
        )
    return {
        "version": 1,
        "tools": {
            name: pinned(tool)
            for name, tool in sorted(
                ((getattr(tool, "name"), tool) for tool in definitions),
                key=lambda item: item[0],
            )
        },
    }


async def _run(apply_reviewed: bool, path: Path | None) -> None:
    settings = MCPClientSettings.from_env()
    target_path = path or settings.pins_path
    document = _document(await _discover(settings))
    rendered = json.dumps(document, sort_keys=True, indent=2) + "\n"
    if not apply_reviewed:
        print(rendered, end="")
        print("Review this output, then rerun with --apply-reviewed to update pins.")
        return
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(rendered, encoding="utf-8")
    print(f"Updated reviewed MCP tool pins at {target_path}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply-reviewed",
        action="store_true",
        help="write pins after you have reviewed the candidate output",
    )
    parser.add_argument(
        "--path",
        type=Path,
        default=None,
        help="pin file to write (default: ATLAS_MCP_PINS_PATH or repository pins.json)",
    )
    args = parser.parse_args()
    asyncio.run(_run(args.apply_reviewed, args.path))


if __name__ == "__main__":
    main()
