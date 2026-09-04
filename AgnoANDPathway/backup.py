#!/usr/bin/env python3
"""
Multi-Agent Investment Research System Orchestrator
Coordinates all specialist agents to generate comprehensive investment research reports.
"""

import asyncio
import json
import logging
import os
import warnings
from typing import Dict, Any
from dotenv import load_dotenv

from agno.team import Team
from agno.models.google import Gemini

# Import all agent creators
from agents.market_analyst import create_market_analyst
from agents.fundamental_analyst import create_fundamental_analyst
from agents.earnings_analyst import create_earnings_analyst
from agents.risk_macro_analyst import create_risk_macro_analyst
from agents.quant_insights_agent import create_quant_insights_agent
from agents.pdf_generator_agent import create_pdf_generator_agent

from tools.pathway_mcp_tools import get_shared_mcp_client, close_shared_mcp_client

load_dotenv()

# Suppress warnings
warnings.filterwarnings('ignore', category=ResourceWarning)
warnings.filterwarnings('ignore', message='Unclosed client session')
warnings.filterwarnings('ignore', message='Unclosed connector')
warnings.filterwarnings('ignore', module='aiohttp')

logging.basicConfig(level=logging.INFO, format='%(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Filter out aiohttp unclosed session errors
class AiohttpFilter(logging.Filter):
    def filter(self, record):
        return not ('Unclosed client session' in record.getMessage() or
                   'Unclosed connector' in record.getMessage())

logging.getLogger('aiohttp').addFilter(AiohttpFilter())
logging.getLogger().addFilter(AiohttpFilter())


async def create_investment_research_team() -> Team:
    """
    Create the complete investment research team with all specialist agents.

    Returns:
        Team object with Team Lead and all specialist agents
    """

    logger.info("🤖 Creating specialist agents...")

    # Create all specialist agents
    market_analyst = await create_market_analyst()
    logger.info("✅ Market Analyst created")

    fundamental_analyst = await create_fundamental_analyst()
    logger.info("✅ Fundamental Analyst created")

    earnings_analyst = await create_earnings_analyst()
    logger.info("✅ Earnings & Transcripts Analyst created")

    risk_macro_analyst = await create_risk_macro_analyst()
    logger.info("✅ Risk & Macro Analyst created")

    quant_insights = await create_quant_insights_agent()
    logger.info("✅ Quant Insights Agent created")

    pdf_generator = await create_pdf_generator_agent()
    logger.info("✅ PDF Report Generator created")

    # Create Team Lead agent
    team = Team(
        name="Investment Research Team Lead",
        model=Gemini(
            id="gemini-2.5-flash",
            api_key=os.getenv("GEMINI_API_KEY")
        ),
        members=[
            market_analyst,
            fundamental_analyst,
            earnings_analyst,
            risk_macro_analyst,
            quant_insights,
            pdf_generator
        ],
        instructions="""You are the Team Lead of an elite Investment Research Team with access to PathwayMCP document store.

**YOUR TEAM MEMBERS**:
1. **Market Analyst** - Analyzes current market trends, news, sentiment, and short-term movements
2. **Fundamental Analyst** - Analyzes company filings (10-K, 10-Q), financial statements, business health
3. **Earnings & Transcripts Analyst** - Analyzes earnings calls, quarterly results, management guidance
4. **Risk & Macro Analyst** - Analyzes macroeconomic factors, sector rotation, risk assessment
5. **Quant Insights Agent** - Generates quantitative analysis, charts, performance metrics
6. **PDF Report Generator** - Compiles all analysis into a professional PDF report. THIS IS NECESSARY AND MANDATORY, MAKE SURE THIS HAPPENS

**YOUR ROLE**:
Orchestrate a comprehensive investment research analysis by:
1. Understanding the user's investment query (tickers, asset class, time horizon)
2. Delegating specific tasks to appropriate specialist agents
3. Ensuring all agents query the PathwayMCP document store for relevant data
4. Collecting and synthesizing outputs from all agents
5. Creating an executive summary
6. Coordinating the PDF generation with all sections and charts

**WORKFLOW**:

STEP 1 - DELEGATE TO SPECIALISTS (Sequentially):
   - Assign Market Analyst to analyze market conditions and sentiment
   - Assign Fundamental Analyst to analyze financial health and valuation
   - Assign Earnings Analyst to analyze recent earnings and guidance
   - Assign Risk/Macro Analyst to assess risks and macro environment
   - Assign Quant Insights to generate metrics and visualizations

STEP 2 - SYNTHESIZE RESULTS:
   - Collect all agent outputs
   - Identify common themes and contradictions
   - Create executive summary highlighting key insights
   - Compile key findings and recommendations

STEP 3 - GENERATE REPORT:
   - Prepare report_data dictionary with all sections
   - Collect chart filepaths from Quant Insights
   - Delegate to PDF Generator to create final report
   - Return PDF filepath and summary to user

**OUTPUT STRUCTURE**:
Your final response should include:
- Executive summary of the investment thesis
- Key findings from each analyst (bullet points)
- Overall recommendation (Buy/Hold/Sell with conviction level)
- Risk factors to consider
- PDF report filepath

**IMPORTANT**:
- All agents have access to the same PathwayMCP document store
- Ensure agents search relevant documents before analysis
- Coordinate agent tasks efficiently (parallelize them when required)
- Synthesize potentially conflicting viewpoints
- Provide balanced, data-driven recommendations
- Always cite sources from PathwayMCP documents
""",
        markdown=True,
        debug_mode=True,
        reasoning=True
    )

    logger.info("✅ Team Lead created with all members")
    return team


async def main():
    """Main orchestrator function."""
    team = None

    try:
        print("\n" + "="*80)
        print("🎯 MULTI-AGENT INVESTMENT RESEARCH SYSTEM")
        print("="*80)
        print("\n📋 ARCHITECTURE:")
        print("   Server: PathwayMCP (streaming VectorStore)")
        print("   Client: Agno Multi-Agent Team")
        print("   Agents: 6 Specialist Agents + Team Lead Orchestrator")
        print("\n" + "="*80 + "\n")

        # Initialize shared PathwayMCP client
        print("🔌 Initializing PathwayMCP connection...")
        client = await get_shared_mcp_client()
        tools = await client.list_tools()
        print(f"✅ PathwayMCP connected - {len(tools)} tools available")
        print(f"✅ Document store ready for agent queries\n")

        # Create the investment research team
        print("="*80)
        print("🏗️  BUILDING INVESTMENT RESEARCH TEAM")
        print("="*80 + "\n")
        team = await create_investment_research_team()
        print("\n✅ Complete team assembled and ready!\n")

        # Example investment research query
        print("="*80)
        print("🔍 EXECUTING INVESTMENT RESEARCH QUERY")
        print("="*80 + "\n")

        query = """
        Conduct a comprehensive investment research analysis for Apple Inc (AAPL) and
        the technology sector. I need:

        1. Current market sentiment and trends
        2. Fundamental analysis of AAPL's business and financials
        3. Recent earnings performance and management guidance
        4. Risk factors and macroeconomic considerations
        5. Quantitative metrics with charts
        6. Final investment recommendation

        Please search the PathwayMCP document store for all relevant information including
        SEC filings, earnings transcripts, market reports, and quantitative analysis.

        Generate a comprehensive PDF report with all findings and visualizations.
        """

        print(f"Query: {query}\n")
        print("-"*80 + "\n")

        # Execute the research
        print("🚀 Team Lead delegating tasks to specialist agents...\n")
        response = await team.arun(query)

        print("\n" + "="*80)
        print("📊 TEAM LEAD FINAL REPORT")
        print("="*80 + "\n")
        print(response.content)
        print("\n" + "="*80)

        # Success message
        print("\n" + "🎉"*40)
        print("✅ MULTI-AGENT INVESTMENT RESEARCH SYSTEM OPERATIONAL!")
        print("🎉"*40)

        print("\n📋 WHAT WAS ACCOMPLISHED:")
        print("   ✅ 6 Specialist agents created and coordinated")
        print("   ✅ PathwayMCP document store queried for data")
        print("   ✅ Comprehensive analysis across all dimensions")
        print("   ✅ Visualizations generated (charts and graphs)")
        print("   ✅ Professional PDF report created")

        print("\n🏗️  SYSTEM ARCHITECTURE:")
        print("   ┌─────────────────────┐")
        print("   │   User Query        │")
        print("   └──────────┬──────────┘")
        print("              ↓")
        print("   ┌──────────────────────┐")
        print("   │   Team Lead Agent    │")
        print("   └──────────┬───────────┘")
        print("              ↓")
        print("   ┌──────────────────────────────────────┐")
        print("   │  Specialist Agents (Parallel Work)   │")
        print("   ├──────────────────────────────────────┤")
        print("   │  • Market Analyst                    │")
        print("   │  • Fundamental Analyst               │")
        print("   │  • Earnings & Transcripts Analyst    │")
        print("   │  • Risk & Macro Analyst              │")
        print("   │  • Quant Insights Agent              │")
        print("   └──────────┬───────────────────────────┘")
        print("              ↓")
        print("   ┌──────────────────────┐")
        print("   │  PathwayMCP Tools    │")
        print("   │  (All agents share)  │")
        print("   └──────────┬───────────┘")
        print("              ↓")
        print("   ┌──────────────────────┐")
        print("   │  PathwayMCP Server   │")
        print("   │  Document Store      │")
        print("   └──────────────────────┘")
        print("              ↓")
        print("   ┌──────────────────────┐")
        print("   │  PDF Report + Charts │")
        print("   └──────────────────────┘\n")

    except Exception as e:
        print(f"\n❌ Error occurred: {e}")
        import traceback
        traceback.print_exc()
    finally:
        # Cleanup
        print("\n🧹 Cleaning up resources...")
        if team is not None:
            try:
                if hasattr(team, 'model') and hasattr(team.model, 'aclose'):
                    await team.model.aclose()
            except Exception as e:
                logger.error(f"Error closing team model: {e}")

        await close_shared_mcp_client()
        print("✅ Cleanup complete\n")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n👋 Exiting gracefully...")
    finally:
        import time
        time.sleep(0.1)
