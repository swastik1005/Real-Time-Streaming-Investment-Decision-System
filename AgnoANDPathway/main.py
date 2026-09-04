"""
Pathway MCP Server for Financial Document Store
Exposes a DocumentStore with financial information via MCP for Agno agents.
Uses Google Gemini for embeddings (FREE tier available).

SOLUTION: Use DocumentStore directly - it already implements McpServable!
"""

import os
import logging
from pathlib import Path

import pathway as pw
from pathway.xpacks.llm.embedders import GeminiEmbedder
from pathway.xpacks.llm.splitters import TokenCountSplitter
from pathway.xpacks.llm.mcp_server import PathwayMcp
from pathway.xpacks.llm.document_store import DocumentStore
from pathway.xpacks.llm.parsers import ParseUnstructured
from pathway.stdlib.indexing import BruteForceKnnFactory

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


def create_financial_mcp_server(
    data_dir: str = "./financial_documents",
    host: str = "localhost",
    port: int = 8123,
    license_key: str | None = None
) -> PathwayMcp:
    """
    Create and configure the Pathway MCP server for financial documents.

    Uses DocumentStore which already implements McpServable - no custom class needed!

    Args:
        data_dir: Directory containing financial documents
        host: Host to bind the MCP server
        port: Port to bind the MCP server
        license_key: Pathway license key (defaults to demo key)

    Returns:
        Configured PathwayMcp server instance
    """
    # Set license key
    if license_key:
        pw.set_license_key(license_key)
    else:
        # Use demo license for testing
        pw.set_license_key("demo-license-key-with-telemetry")
        logger.warning("Using demo license key - obtain a free key at pathway.com")

    # Validate Gemini API key
    gemini_api_key = os.getenv("GEMINI_API_KEY")
    if not gemini_api_key:
        raise ValueError(
            "GEMINI_API_KEY environment variable is required. "
            "Get your free API key at: https://aistudio.google.com/app/apikey\n"
            "Set it with: export GEMINI_API_KEY='your-key-here'"
        )

    # Create data directory if it doesn't exist
    data_path = Path(data_dir)
    data_path.mkdir(parents=True, exist_ok=True)
    logger.info(f"Using data directory: {data_path.absolute()}")

    # Create data source - monitors directory for changes
    data_source = pw.io.fs.read(
        str(data_path),
        format="binary",
        mode="streaming",
        with_metadata=True,
    )

    # Initialize Gemini embedder (FREE tier available)
    embedder = GeminiEmbedder(
        model="models/text-embedding-004",
        api_key=gemini_api_key
    )
    logger.info("Using Google Gemini text-embedding-004 (FREE tier)")

    # Configure text splitter
    text_splitter = TokenCountSplitter(
        max_tokens=512,
        encoding_name="cl100k_base"
    )

    # Create KNN index factory for vector search
    retriever_factory = BruteForceKnnFactory(
        reserved_space=1000,
        embedder=embedder,
        metric=pw.engine.BruteForceKnnMetricKind.COS,
    )

    # Create DocumentStore - this already implements McpServable!
    # No custom class needed - it handles all the MCP tool registration automatically
    document_store = DocumentStore(
        docs=data_source,
        retriever_factory=retriever_factory,
        parser=ParseUnstructured(),
        splitter=text_splitter,
    )

    logger.info("DocumentStore initialized successfully")
    logger.info("DocumentStore automatically provides MCP tools:")
    logger.info("  - retrieve (semantic search)")
    logger.info("  - inputs (list indexed files)")
    logger.info("  - statistics (get indexing stats)")

    # Create Pathway MCP server
    # Simply pass the DocumentStore - it's already McpServable!
    mcp_server = PathwayMcp(
        name="Financial Document Store MCP Server",
        transport="streamable-http",
        host=host,
        port=port,
        serve=[document_store],  # DocumentStore handles everything!
    )

    logger.info(f"Pathway MCP Server created at http://{host}:{port}")
    logger.info("Using Google Gemini for embeddings - FREE tier available!")
    logger.info("Server supports CONCURRENT requests via native Pathway table operations!")
    return mcp_server


def main():
    """Main entry point for the Pathway MCP server."""

    data_dir = os.getenv("FINANCIAL_DATA_DIR", "./financial_documents")
    host = os.getenv("MCP_HOST", "0.0.0.0")
    port = int(os.getenv("MCP_PORT", "8123"))
    license_key = os.getenv("PATHWAY_LICENSE_KEY")

    logger.info("="*60)
    logger.info("Starting Financial Document Store MCP Server")
    logger.info("="*60)
    logger.info(f"Data Directory: {data_dir}")
    logger.info(f"MCP Server Address: http://{host}:{port}")
    logger.info("Embeddings: Google Gemini text-embedding-004 (FREE)")
    logger.info("="*60)

    # Create and start server
    mcp_server = create_financial_mcp_server(
        data_dir=data_dir,
        host=host,
        port=port,
        license_key=license_key
    )

    # Run the Pathway computation
    logger.info("Starting MCP Server... Press Ctrl+C to stop.")
    pw.run()

if __name__ == "__main__":
    main()
