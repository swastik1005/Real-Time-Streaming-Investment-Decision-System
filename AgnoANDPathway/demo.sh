#!/bin/bash

# ============================================================================
# Investment Research System - Production Demo (Enhanced UI)
# ============================================================================
# Two modes:
# 1. Query Mode: Run single analysis query
# 2. Interactive Mode: Chat interface with team
#
# Features:
# - Real agent output (debug mode enabled)
# - Parallel execution via Team Lead
# - Full observability of agent interactions
# - Enhanced color preservation
# ============================================================================

set -e

# Colors with bold variants
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
MAGENTA='\033[0;35m'
BOLD='\033[1m'
DIM='\033[2m'
NC='\033[0m'

# Unicode symbols for better UI
CHECK="✓"
CROSS="✗"
WARN="⚠"
ROCKET="🚀"
CHART="📊"
ROBOT="🤖"
DOC="📄"

# Log file
LOG_FILE="logs/demo_$(date +%Y%m%d_%H%M%S).log"
mkdir -p logs output/charts output/reports

# Function to print fancy header
print_header() {
    echo -e "${BOLD}${BLUE}"
    echo "╔═══════════════════════════════════════════════════════════════════════════════════╗"
    echo "║                                                                                   ║"
    echo "║          ${ROCKET} MULTI-AGENT INVESTMENT RESEARCH SYSTEM ${ROCKET}                        ║"
    echo "║                        Production Demo v2.0                                       ║"
    echo "║                                                                                   ║"
    echo "╚═══════════════════════════════════════════════════════════════════════════════════╝"
    echo -e "${NC}"
}

# Function to print section header
print_section() {
    echo -e "\n${BOLD}${CYAN}┌─────────────────────────────────────────────────────────────────────────────────┐${NC}"
    echo -e "${BOLD}${CYAN}│ $1${NC}"
    echo -e "${BOLD}${CYAN}└─────────────────────────────────────────────────────────────────────────────────┘${NC}\n"
}

# Function to print status
print_status() {
    local status=$1
    local message=$2
    case $status in
        "success")
            echo -e "${GREEN}${CHECK}${NC} ${message}"
            ;;
        "error")
            echo -e "${RED}${CROSS}${NC} ${message}"
            ;;
        "warning")
            echo -e "${YELLOW}${WARN}${NC} ${message}"
            ;;
        "info")
            echo -e "${BLUE}${ROBOT}${NC} ${message}"
            ;;
    esac
}

# Clear screen for clean start
clear

# Print fancy header
print_header

echo -e "${DIM}Features:${NC}"
echo -e "   ${GREEN}${CHECK}${NC} Parallel agent execution via Team Lead"
echo -e "   ${GREEN}${CHECK}${NC} Debug mode enabled for full observability"
echo -e "   ${GREEN}${CHECK}${NC} Real-time agent output with color preservation"
echo -e "   ${GREEN}${CHECK}${NC} PathwayMCP integration with document search"
echo ""

# Activate virtual environment
print_section "Step 1/4: Virtual Environment"
if [ -d "inter-iit/bin" ]; then
    source inter-iit/bin/activate
    print_status "success" "Virtual environment activated"
else
    print_status "error" "Virtual environment not found at inter-iit/bin/"
    exit 1
fi

# Check PathwayMCP server
print_section "Step 2/4: PathwayMCP Server"
if curl -s http://0.0.0.0:8123/mcp/ > /dev/null 2>&1; then
    print_status "success" "PathwayMCP server is running"
else
    print_status "warning" "PathwayMCP server not running, attempting to start..."
    docker-compose up -d mcp-server
    sleep 5
    if curl -s http://0.0.0.0:8123/mcp/ > /dev/null 2>&1; then
        print_status "success" "PathwayMCP server started"
    else
        print_status "error" "Failed to start PathwayMCP server"
        exit 1
    fi
fi

# Check documents
print_section "Step 3/4: Financial Documents"
doc_count=$(find financial_documents -type f 2>/dev/null | wc -l | tr -d ' ')
if [ "$doc_count" -gt 0 ]; then
    print_status "success" "Found ${BOLD}$doc_count${NC} documents in document store"
else
    print_status "error" "No documents found in financial_documents/"
    exit 1
fi

# Select mode
print_section "Step 4/4: Execution Mode"
echo -e "${BOLD}${MAGENTA}Select Mode:${NC}"
echo -e "  ${BOLD}1)${NC} ${GREEN}Query Mode${NC}       - Run single analysis query ${DIM}(recommended first)${NC}"
echo -e "  ${BOLD}2)${NC} ${CYAN}Interactive Mode${NC}  - Continuous conversation with agents"
echo ""
read -p "$(echo -e ${BOLD}Enter choice [1-2]:${NC} )" mode_choice
echo ""

if [ "$mode_choice" == "1" ]; then
    # QUERY MODE
    clear
    print_header
    print_section "${ROCKET} QUERY MODE ${ROCKET}"

    # Get query from user
    echo -e "${BOLD}${CYAN}Enter your investment research query:${NC}"
    echo -e "${DIM}Example: Analyze Apple Inc (AAPL) and provide investment recommendation${NC}"
    echo ""
    read -p "$(echo -e ${CHART} Query: )" user_query

    if [ -z "$user_query" ]; then
        user_query="Conduct a comprehensive investment research analysis for Apple Inc (AAPL) and
        the technology sector. I need:

        1. Current market sentiment and trends
        2. Fundamental analysis of AAPL's business and financials
        3. Recent earnings performance and management guidance
        4. Risk factors and macroeconomic considerations
        5. Quantitative metrics with charts
        6. Final investment recommendation

        Please search the PathwayMCP document store for all relevant information including
        SEC filings, earnings transcripts, market reports, and quantitative analysis.

        Generate a comprehensive PDF report with all findings and visualizations."
    fi

    echo ""
    print_section "Executing Analysis"
    echo -e "${YELLOW}${BOLD}Query:${NC} ${user_query}"
    echo ""
    print_status "info" "Team Lead coordinating with specialist agents..."
    print_status "info" "Debug mode: ${BOLD}ENABLED${NC} - Full agent interaction visibility"
    echo ""
    echo -e "${DIM}$(date '+%Y-%m-%d %H:%M:%S')${NC} - Analysis started"
    echo ""
    echo -e "${CYAN}─────────────────────────────────────────────────────────────────────────────────${NC}"
    echo ""

    # Run the query with Team Lead - FORCE COLOR OUTPUT
    python3 -u << EOF 2>&1 | tee -a "$LOG_FILE"
import asyncio
import sys
import os

# Force color output
os.environ['FORCE_COLOR'] = '1'
os.environ['PYTHONUNBUFFERED'] = '1'

# Try to force terminal detection
if hasattr(sys.stdout, 'isatty'):
    sys.stdout.isatty = lambda: True
if hasattr(sys.stderr, 'isatty'):
    sys.stderr.isatty = lambda: True

# Suppress warnings
import warnings
warnings.filterwarnings('ignore')

from multi_agent_orchestrator import create_investment_research_team
from tools.pathway_mcp_tools import get_shared_mcp_client, close_shared_mcp_client

async def main():
    try:
        print("\033[0;36mInitializing PathwayMCP client...\033[0m")
        client = await get_shared_mcp_client()
        print("\033[0;32m✓ PathwayMCP connected\033[0m\n")

        print("\033[0;36mCreating Team Lead and specialist agents...\033[0m")
        team = await create_investment_research_team()
        print("\033[0;32m✓ Team assembled\033[0m\n")

        print("\033[1;35m" + "=" * 80 + "\033[0m")
        print("\033[1;35m🤖 TEAM LEAD COORDINATING ANALYSIS\033[0m")
        print("\033[1;35m" + "=" * 80 + "\033[0m")
        print("")

        query = """$user_query"""

        response = await team.arun(query)

        print("")
        print("\033[1;32m" + "=" * 80 + "\033[0m")
        print("\033[1;32m📊 FINAL ANALYSIS RESULT\033[0m")
        print("\033[1;32m" + "=" * 80 + "\033[0m")
        print("")
        print(response.content)
        print("")
        print("\033[1;32m" + "=" * 80 + "\033[0m")

    except Exception as e:
        print(f"\033[0;31m❌ Error: {e}\033[0m")
        import traceback
        traceback.print_exc()
    finally:
        await close_shared_mcp_client()

if __name__ == "__main__":
    asyncio.run(main())
EOF

    echo ""
    echo -e "${CYAN}─────────────────────────────────────────────────────────────────────────────────${NC}"
    echo ""
    print_section "${GREEN}${CHECK} Analysis Complete!${NC}"
    echo -e "${DIM}Completed at: $(date '+%Y-%m-%d %H:%M:%S')${NC}"
    echo -e "${DIM}Log saved to: ${LOG_FILE}${NC}"
    echo ""

    # Check for generated outputs
    if [ -d "output/charts" ] && [ "$(ls -A output/charts 2>/dev/null)" ]; then
        echo -e "${BOLD}${GREEN}Generated Charts:${NC}"
        ls -1 output/charts/*.png 2>/dev/null | tail -5 | while read file; do
            echo -e "  ${DOC} $(basename "$file")"
        done
        echo ""
    fi

    if [ -d "output/reports" ] && [ "$(ls -A output/reports 2>/dev/null)" ]; then
        echo -e "${BOLD}${GREEN}Generated Reports:${NC}"
        ls -1 output/reports/*.pdf 2>/dev/null | tail -3 | while read file; do
            echo -e "  ${DOC} $(basename "$file")"
        done
        echo ""
    fi

elif [ "$mode_choice" == "2" ]; then
    # INTERACTIVE CHAT MODE
    clear
    print_header
    print_section "${ROBOT} INTERACTIVE CHAT MODE ${ROBOT}"

    echo -e "${CYAN}${BOLD}Chat with the investment research team${NC}"
    echo -e "${DIM}Real-time analysis from specialist agents${NC}"
    echo ""
    echo -e "${BOLD}Commands:${NC}"
    echo -e "  ${GREEN}•${NC} Type your query and press Enter"
    echo -e "  ${RED}•${NC} Type 'exit' or 'quit' to end session"
    echo -e "  ${YELLOW}•${NC} Type 'help' for example queries"
    echo ""
    echo -e "${CYAN}─────────────────────────────────────────────────────────────────────────────────${NC}"
    echo ""

    # Start interactive Python session with color preservation
    python3 -u << 'EOF'
import asyncio
import sys
import os
import warnings

# Force color output
os.environ['FORCE_COLOR'] = '1'
os.environ['PYTHONUNBUFFERED'] = '1'

# Force terminal detection
if hasattr(sys.stdout, 'isatty'):
    sys.stdout.isatty = lambda: True
if hasattr(sys.stderr, 'isatty'):
    sys.stderr.isatty = lambda: True

warnings.filterwarnings('ignore')

from agno_pathway_solution import create_team_leader
from tools.pathway_mcp_tools import get_shared_mcp_client, close_shared_mcp_client

# Color codes
CYAN = '\033[0;36m'
GREEN = '\033[0;32m'
YELLOW = '\033[1;33m'
BLUE = '\033[0;34m'
MAGENTA = '\033[0;35m'
BOLD = '\033[1m'
NC = '\033[0m'

async def chat_loop():
    print(f"{CYAN}Initializing system...{NC}")
    client = await get_shared_mcp_client()
    team = await create_team_leader()
    print(f"{GREEN}✓ Team ready{NC}\n")

    session_num = 0

    while True:
        try:
            # Get user input
            print(f"\n{BLUE}{'─' * 80}{NC}")
            user_input = input(f"\n{BOLD}{CYAN}📊 You:{NC} ").strip()

            if not user_input:
                continue

            if user_input.lower() in ['exit', 'quit', 'q']:
                print(f"\n{GREEN}Ending session. Goodbye!{NC}")
                break

            if user_input.lower() == 'help':
                print(f"\n{BOLD}{YELLOW}Example queries:{NC}")
                print(f"  {GREEN}•{NC} Analyze AAPL and provide recommendation")
                print(f"  {GREEN}•{NC} What are the risks investing in technology sector?")
                print(f"  {GREEN}•{NC} Compare fundamentals of AAPL vs MSFT")
                print(f"  {GREEN}•{NC} Show me recent earnings highlights for AAPL")
                print(f"  {GREEN}•{NC} What does the momentum strategy backtest show?")
                continue

            session_num += 1

            # Run analysis
            print(f"\n{MAGENTA}{'═' * 80}{NC}")
            print(f"{BOLD}{MAGENTA}🤖 TEAM LEAD (Session {session_num}){NC}")
            print(f"{MAGENTA}{'═' * 80}{NC}")
            print("")

            response = await team.arun(user_input)

            print("")
            print(f"{GREEN}{'─' * 80}{NC}")
            print(f"{BOLD}{GREEN}📈 RESPONSE:{NC}")
            print(f"{GREEN}{'─' * 80}{NC}")
            print("")
            print(response.content)
            print("")

        except KeyboardInterrupt:
            print(f"\n\n{YELLOW}Session interrupted. Exiting...{NC}")
            break
        except Exception as e:
            print(f"\n{RED}Error: {e}{NC}")
            print(f"{YELLOW}Continuing...{NC}")

    await close_shared_mcp_client()

if __name__ == "__main__":
    asyncio.run(chat_loop())
EOF

else
    print_status "error" "Invalid choice"
    exit 1
fi

echo ""
print_section "${CHECK} Demo Complete"
echo -e "${DIM}Thank you for using the Investment Research System${NC}"
echo ""