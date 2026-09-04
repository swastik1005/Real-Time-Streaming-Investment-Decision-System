#!/usr/bin/env python3
"""
Shared PathwayMCP tools for all agents.
All agents will use these tools to connect to the PathwayMCP document store.
"""

import asyncio
import json
import logging
import os
from typing import Dict, Any, Optional

from agno.tools import tool
from fastmcp import Client as FastMCPClient

logger = logging.getLogger(__name__)

# Use environment variable for MCP URL, with fallback for local development
PATHWAY_MCP_URL = os.getenv("PATHWAY_MCP_URL", "http://0.0.0.0:8123/mcp/")

# Global shared MCP client and semaphore for connection management
_MCP_CLIENT: Optional[FastMCPClient] = None
_MCP_CLIENT_LOCK = asyncio.Lock()
_MCP_SEMAPHORE = asyncio.Semaphore(10)
_CLIENT_INITIALIZED = False


async def get_shared_mcp_client() -> FastMCPClient:
    """Get or create the shared MCP client with proper initialization."""
    global _MCP_CLIENT, _CLIENT_INITIALIZED

    async with _MCP_CLIENT_LOCK:
        if _MCP_CLIENT is None:
            logger.info("Initializing shared MCP client...")
            _MCP_CLIENT = FastMCPClient(PATHWAY_MCP_URL, timeout=120.0)
            await _MCP_CLIENT.__aenter__()
            _CLIENT_INITIALIZED = True
            logger.info("Shared MCP client initialized successfully")

    return _MCP_CLIENT


async def close_shared_mcp_client():
    """Close the shared MCP client and cleanup resources."""
    global _MCP_CLIENT, _CLIENT_INITIALIZED

    async with _MCP_CLIENT_LOCK:
        if _MCP_CLIENT is not None and _CLIENT_INITIALIZED:
            try:
                logger.info("Closing shared MCP client...")
                await _MCP_CLIENT.__aexit__(None, None, None)
                _CLIENT_INITIALIZED = False
                logger.info("Shared MCP client closed successfully")
            except Exception as e:
                logger.error(f"Error closing MCP client: {e}")
            finally:
                _MCP_CLIENT = None


def extract_mcp_result(result) -> Any:
    """Extract data from MCP CallToolResult."""
    try:
        if hasattr(result, 'content') and result.content:
            text_content = result.content[0].text if result.content else "{}"
            return json.loads(text_content)
        return result
    except Exception as e:
        logger.error(f"Error extracting result: {e}")
        return {"error": str(e)}


@tool
async def get_document_statistics() -> Dict[str, Any]:
    """Get statistics from PathwayMcp server about indexed financial documents."""
    async with _MCP_SEMAPHORE:
        try:
            client = await get_shared_mcp_client()
            result = await asyncio.wait_for(
                client.call_tool(name="statistics_query", arguments={}),
                timeout=90.0
            )
            data = extract_mcp_result(result)
            return {
                "success": True,
                "data": data,
                "source": "PathwayMcp DocumentStore"
            }
        except asyncio.TimeoutError:
            logger.error("Timeout getting document statistics")
            return {"success": False, "error": "Request timed out"}
        except Exception as e:
            logger.error(f"Error in get_document_statistics: {e}")
            return {"success": False, "error": str(e)}


@tool
async def list_indexed_files(metadata_filter: str = None, filepath_globpattern: str = None) -> Dict[str, Any]:
    """List all files indexed in PathwayMcp's DocumentStore."""
    async with _MCP_SEMAPHORE:
        try:
            client = await get_shared_mcp_client()
            arguments = {}
            if metadata_filter:
                arguments["metadata_filter"] = metadata_filter
            if filepath_globpattern:
                arguments["filepath_globpattern"] = filepath_globpattern

            result = await asyncio.wait_for(
                client.call_tool(name="inputs_query", arguments=arguments),
                timeout=90.0
            )
            data = extract_mcp_result(result)
            return {
                "success": True,
                "data": data,
                "source": "PathwayMcp DocumentStore"
            }
        except asyncio.TimeoutError:
            logger.error("Timeout listing indexed files")
            return {"success": False, "error": "Request timed out"}
        except Exception as e:
            logger.error(f"Error in list_indexed_files: {e}")
            return {"success": False, "error": str(e)}


@tool
async def search_financial_documents(query: str, k: int = 5) -> Dict[str, Any]:
    """Search financial documents using PathwayMcp's semantic search via DocumentStore."""
    async with _MCP_SEMAPHORE:
        try:
            client = await get_shared_mcp_client()
            result = await asyncio.wait_for(
                client.call_tool(
                    name="retrieve_query",
                    arguments={"query": query, "k": k}
                ),
                timeout=90.0
            )
            data = extract_mcp_result(result)
            return {
                "success": True,
                "data": data,
                "query": query,
                "source": "PathwayMcp DocumentStore"
            }
        except asyncio.TimeoutError:
            logger.error(f"Timeout searching for: {query}")
            return {"success": False, "error": "Search request timed out"}
        except Exception as e:
            logger.error(f"Error in search_financial_documents: {e}")
            return {"success": False, "error": str(e)}
