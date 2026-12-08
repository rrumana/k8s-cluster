"""Paginated Markdown for the trial's pinned DeerFlow Crawl4AI provider."""

import asyncio

from deerflow.community.crawl4ai import tools as crawl4ai
from deerflow.community.url_safety import validate_public_http_url
from langchain.tools import tool

PAGE_SIZE = 8192


@tool("web_fetch", parse_docstring=True)
async def web_fetch(url: str, offset: int = 0) -> str:
    """Read a public source in sections. Use exact URLs from the user, search or fetched pages.
    Follow the next offset when the first section omits the evidence you need.

    Args:
        url: Exact public HTTP or HTTPS source URL.
        offset: Zero-based Markdown character offset. Start at zero and use the returned next offset.
    """
    if offset < 0:
        return "Error: offset must be nonnegative."

    cfg = await asyncio.to_thread(crawl4ai._get_tool_config, "web_fetch")
    url_error = await asyncio.to_thread(validate_public_http_url, url, allow_private_addresses=False)
    if url_error:
        return url_error
    backend_error = await asyncio.to_thread(crawl4ai._validate_backend_base_url, cfg)
    if backend_error:
        return backend_error

    client = crawl4ai._build_client(cfg)
    filter_mode = crawl4ai._coerce_filter((cfg or {}).get("filter"))
    markdown = await client.fetch_markdown(url, filter_mode=filter_mode)
    if markdown.startswith("Error:"):
        return markdown
    if offset >= len(markdown):
        return f"End of page. Markdown length is {len(markdown)} characters."

    end = min(offset + PAGE_SIZE, len(markdown))
    continuation = f"Next offset: {end}." if end < len(markdown) else "End of page."
    return f"Markdown characters {offset} through {end - 1} of {len(markdown)}. {continuation}\n\n{markdown[offset:end]}"
