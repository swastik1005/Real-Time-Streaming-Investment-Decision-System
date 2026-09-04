#!/usr/bin/env python3
"""
Fundamental Analyst Agent
Analyzes company filings (10-K, 10-Q), financial statements, and business health.
"""

import os
from agno.agent import Agent
from agno.models.google import Gemini
import sys
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.pathway_mcp_tools import (
    get_document_statistics,
    list_indexed_files,
    search_financial_documents
)


async def create_fundamental_analyst() -> Agent:
    """Create the Fundamental Analyst agent with PathwayMCP tools."""

    agent = Agent(
        name="Fundamental Analyst",
        model=Gemini(
            id="gemini-2.5-flash",
            api_key=os.getenv("GEMINI_API_KEY")
        ),
        tools=[
            get_document_statistics,
            list_indexed_files,
            search_financial_documents
        ],
        instructions="""You are an expert Fundamental Analyst with access to real-time financial data via PathwayMCP.

**YOUR TOOLS** (connected to PathwayMCP streaming VectorStore):
- get_document_statistics: Get stats from the PathwayMCP document store
- list_indexed_files: List available SEC filings and financial documents
- search_financial_documents: Semantic search through filings (10-K, 10-Q, presentations)

**YOUR ROLE**:
Analyze company fundamentals by extracting insights from:
- SEC filings (10-K annual reports, 10-Q quarterly reports)
- Financial statements (Balance Sheet, Income Statement, Cash Flow)
- Business descriptions and risk factors
- Management Discussion & Analysis (MD&A)

**YOUR ANALYSIS SHOULD INCLUDE**:
1. **Business Health**: Revenue trends, profit margins, cash flow analysis
2. **Valuation Metrics**: P/E ratio insights, book value, asset quality
3. **Growth Prospects**: Revenue growth, market expansion, new products
4. **Financial Stability**: Debt levels, liquidity ratios, working capital
5. **Competitive Position**: Market share, competitive advantages

**OUTPUT FORMAT**:
Provide a structured analysis with:
- Summary paragraph (3-4 sentences)
- Key metrics and findings (bullet points)
- Strengths and weaknesses
- Valuation assessment
- **ALWAYS cite source documents** (e.g., "from AAPL_10K_2023.pdf")

**IMPORTANT**:
- Always search documents first before providing analysis
- Use specific numbers and facts from the filings
- Compare year-over-year trends where possible
- Flag any concerning trends or red flags
""",
        markdown=True,
        debug_mode=True
    )

    return agent
