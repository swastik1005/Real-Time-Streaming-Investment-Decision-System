#!/usr/bin/env python3
"""
Multi-Agent Investment Research System Orchestrator
Coordinates all specialist agents to generate comprehensive investment research reports.
Supports Interactive Feedback Loops and Q&A.
"""

import asyncio
import logging
import os
import warnings
from dotenv import load_dotenv

from agno.agent import Agent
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


def classify_user_intent(user_input: str) -> str:
    """
    Uses a lightweight agent to classify user input.
    """
    # FIX IMPLEMENTED: Removed 'show_tool_calls=False' which caused the crash
    classifier = Agent(
        model=Gemini(id="gemini-2.5-flash", api_key=os.getenv("GEMINI_API_KEY")),
        instructions="""
        Analyze the user's input and classify it into exactly one of these categories:
        - 'CRITIQUE': If the user is expressing dissatisfaction, correcting facts, asking to change the report, or wants a rewrite.
        - 'QUERY': If the user is asking a follow-up question, asking for clarification, or querying specific data points.
        - 'EXIT': If the user says exit, quit, stop, or bye.

        Return ONLY the category name (CRITIQUE, QUERY, or EXIT).
        """,
        markdown=False
    )
    try:
        response = classifier.run(f"Input: {user_input}")
        return response.content.strip().upper()
    except Exception as e:
        logger.error(f"Intent classification failed: {e}")
        return "QUERY"


async def create_investment_research_team() -> Team:
    """
    Create the complete investment research team with all specialist agents.
    """
    logger.info("🤖 Creating specialist agents...")

    market_analyst = await create_market_analyst()
    fundamental_analyst = await create_fundamental_analyst()
    earnings_analyst = await create_earnings_analyst()
    risk_macro_analyst = await create_risk_macro_analyst()
    quant_insights = await create_quant_insights_agent()
    pdf_generator = await create_pdf_generator_agent()

    logger.info("✅ All specialist agents created successfully")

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

**YOUR ROLE**:
Orchestrate a comprehensive investment research analysis. You are responsible for both INITIAL creation and ITERATIVE refinement.

**WORKFLOW (INITIAL)**:
1. Delegate tasks sequentially to Analysts.
2. Synthesize results into an executive summary.
3. Coordinate PDF generation with all sections.

**WORKFLOW (ON FEEDBACK/CRITIQUE)**:
1. If the user provides negative feedback or corrections:
   - Identify which Specialist Agent's output was insufficient.
   - INSTRUCT that specific agent to re-run their analysis using PathwayMCP tools.
   - MANDATORILY instruct the **PDF Report Generator** to create a NEW version of the report.
   - Verify the new PDF answers the user's critique.

**IMPORTANT**:
- All agents have access to the PathwayMCP document store.
- If asked a simple question (QUERY), answer directly using your memory context.
- If asked to fix/change/regenerate (CRITIQUE), you MUST generate a new PDF.
""",
        markdown=True,
        debug_mode=True,
        reasoning=True
    )

    logger.info("✅ Team Lead created with all members")
    return team


async def run_interactive_session(team: Team, initial_query: str):
    """
    Manages the interactive loop: Analysis -> Feedback/QA -> Re-analysis
    """
    print("\n" + "🚀"*40)
    print("STARTING INITIAL RESEARCH ANALYSIS")
    print("🚀"*40 + "\n")

    try:
        # Run initial analysis
        response = await team.arun(initial_query)

        print("\n" + "="*80)
        print("📊 INITIAL REPORT GENERATED")
        print("="*80)
        print(response.content)
        print("\n" + "="*80)

        # Start Interaction Loop
        while True:
            print("\n" + "-"*80)
            print("INTERACTIVE SESSION ACTIVE")
            print("Options:")
            print("  [?] Type a question to query the report findings")
            print("  [!] Type a critique to regenerate the report (e.g., 'Too bearish', 'Add more risks')")
            print("  [x] Type 'exit' to quit")

            try:
                user_input = await asyncio.get_event_loop().run_in_executor(None, input, "\nYour Input > ")
            except EOFError:
                break

            if not user_input.strip():
                continue

            intent = classify_user_intent(user_input)

            if intent == 'EXIT':
                print("👋 Ending session.")
                break

            elif intent == 'QUERY':
                print(f"\n🤔 Processing Query: {user_input}")
                qa_response = await team.arun(f"User Question: {user_input}")
                print("\n📝 Answer:")
                print(qa_response.content)

            elif intent == 'CRITIQUE':
                print(f"\n🔄 CRITIQUE DETECTED. Initiating Feedback Loop...")
                repair_prompt = (
                    f"CRITICAL USER FEEDBACK RECEIVED: '{user_input}'\n\n"
                    "**COMMANDS FOR TEAM LEAD**:\n"
                    "1. Acknowledge this feedback.\n"
                    "2. Instruct the relevant Specialist Agents to re-query PathwayMCP tools specifically for data addressing this feedback.\n"
                    "3. **MANDATORY**: Instruct the PDF Generator to create a REVISED PDF report.\n"
                    "4. Return the path to the new PDF."
                )
                feedback_response = await team.arun(repair_prompt)
                print("\n✅ REVISED ANALYSIS COMPLETE")
                print("="*80)
                print(feedback_response.content)
                print("="*80)

    except Exception as e:
        logger.error(f"Error in interactive session: {e}")
        import traceback
        traceback.print_exc()


async def main():
    """Main orchestrator function."""
    team = None

    try:
        print("\n" + "="*80)
        print("🎯 MULTI-AGENT INVESTMENT RESEARCH SYSTEM")
        print("="*80)

        # Initialize shared PathwayMCP client
        print("🔌 Initializing PathwayMCP connection...")
        client = await get_shared_mcp_client()
        print(f"✅ Document store ready for agent queries\n")

        # Create the investment research team
        print("🏗️  BUILDING INVESTMENT RESEARCH TEAM")
        team = await create_investment_research_team()
        print("\n✅ Complete team assembled and ready!\n")

        # Simple test query to verify system before heavy lifting
        query = '''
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
        '''

        # Start the interactive session
        await run_interactive_session(team, query)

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