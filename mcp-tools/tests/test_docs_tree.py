"""DocsTree against real FastMCP sub-servers.

Pins the FastMCP 4 listing API (``list_tools()`` returns a list, v2's
``get_tools()`` returned a dict) and the rule that one domain whose tool
listing fails (a proxy with its backend down) degrades to an empty domain
instead of breaking ``tools_help('')`` for every agent.
"""

import asyncio

from fastmcp import FastMCP

from tools.docs_tree import HELP_TOOL, DocsTree


def _domain(name: str) -> FastMCP:
    mcp = FastMCP(name, instructions=f"The {name} domain.")

    @mcp.tool
    def ping(text: str) -> str:
        """Echo the text back."""
        return text

    @mcp.tool
    def tools_help(path: str = "") -> str:
        """Progressive tool docs (excluded from the inventory)."""
        return path

    assert tools_help.__name__ == HELP_TOOL
    return mcp


class _Broken(FastMCP):
    async def list_tools(self, *args, **kwargs):
        raise ConnectionError("backend down")


def _tree(**domains) -> DocsTree:
    return DocsTree(domains, skipped={}, base_url="http://mcp.example")


def test_inventory_maps_tool_names_and_hides_help():
    inv = asyncio.run(_tree(alpha=_domain("alpha"))._tools())
    assert list(inv) == ["alpha"]
    assert set(inv["alpha"]) == {"ping"}
    assert inv["alpha"]["ping"].description == "Echo the text back."


def test_failing_domain_degrades_to_empty_and_is_not_cached():
    tree = _tree(alpha=_domain("alpha"), proxy=_Broken("proxy"))
    inv = asyncio.run(tree._tools())
    assert inv["proxy"] == {}
    assert set(inv["alpha"]) == {"ping"}
    assert tree._inventory is None  # retried next time, so it self-heals


def test_root_and_domain_render():
    tree = _tree(alpha=_domain("alpha"))
    root = asyncio.run(tree.render(""))
    assert "`alpha`" in root
    node = asyncio.run(tree.render("alpha"))
    assert "**ping**" in node and "tools_help('alpha/ping')" in node
