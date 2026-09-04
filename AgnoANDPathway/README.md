# Agno × Pathway Investment Research

<p align="center">
  A document-grounded, multi-agent investment research system that combines Agno agents, a Pathway MCP document store, and Google Gemini to produce structured analysis, charts, and PDF reports.
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white">
  <img alt="Agno" src="https://img.shields.io/badge/Agno-Multi--Agent-7C3AED">
  <img alt="Pathway MCP" src="https://img.shields.io/badge/Pathway-MCP-FF4F64">
  <img alt="Google Gemini" src="https://img.shields.io/badge/Google-Gemini-4285F4?logo=google&logoColor=white">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white">
</p>

This repository contains the document-retrieval and agentic research layer developed for **Inter IIT Tech Meet 14.0 - Pathway**. It watches a directory of financial documents, indexes their contents for semantic retrieval, and gives a coordinated team of specialist agents shared access to that knowledge through the Model Context Protocol (MCP).

> [!IMPORTANT]
> This is a research and demonstration project, not financial advice. The current visualization helpers generate sample data and should be connected to verified market data before the system is used for real analysis.

## Highlights

- **Streaming document index** - Pathway monitors the document directory and incrementally makes new or updated files searchable.
- **Document-grounded research** - Agents retrieve relevant filings, transcripts, reports, and notes through a shared MCP client.
- **Specialist agent team** - Market, fundamental, earnings, risk, quantitative, and report-generation agents are coordinated by an Agno team lead.
- **Interactive refinement** - Ask follow-up questions or critique a result; critiques trigger another research pass and a revised report.
- **Research deliverables** - Generate structured findings, visualizations, and timestamped PDF reports.
- **Reproducible deployment** - Run the MCP server and orchestrator with Docker Compose or use a local Python environment.

## Architecture

```mermaid
flowchart TD
    U["User research request"] --> T["Agno team lead"]
    T --> M["Market analyst"]
    T --> F["Fundamental analyst"]
    T --> E["Earnings analyst"]
    T --> R["Risk and macro analyst"]
    T --> Q["Quant insights agent"]
    T --> P["PDF report generator"]

    M --> C["Shared MCP tools"]
    F --> C
    E --> C
    R --> C
    Q --> C
    P --> O["PDF reports and charts"]

    C --> S["Pathway MCP document store"]
    S --> D["Financial documents"]
    S --> G["Gemini embeddings"]

    U -. "question or critique" .-> T
```

### Agent responsibilities

| Agent | Focus |
| --- | --- |
| Market Analyst | Market trends, sector context, news, and sentiment |
| Fundamental Analyst | SEC filings, financial statements, business quality, and valuation context |
| Earnings & Transcripts Analyst | Quarterly performance, guidance, management tone, and analyst Q&A |
| Risk & Macro Analyst | Company-specific risks, macro conditions, regulation, and scenarios |
| Quant Insights Agent | Quantitative interpretation and chart generation |
| PDF Report Generator | Synthesis of research sections and visual assets into a report |

All research agents can use the same three document-store operations: semantic retrieval, indexed-file discovery, and index statistics.

## Technology stack

| Layer | Technology |
| --- | --- |
| Agent orchestration | Agno |
| Reasoning model | Google Gemini (`gemini-2.5-flash`) |
| Embeddings | Google Gemini (`text-embedding-004`) |
| Retrieval and streaming | Pathway DocumentStore |
| Agent-tool protocol | MCP over streamable HTTP |
| MCP client | FastMCP |
| Charts | Matplotlib and Seaborn |
| Reports | ReportLab |
| Deployment | Docker and Docker Compose |

## Quick start with Docker

### Prerequisites

- Docker with Docker Compose
- A [Google AI Studio API key](https://aistudio.google.com/app/apikey)
- A Pathway license key (optional; the code falls back to Pathway's telemetry-enabled demo key)

### 1. Clone the repository

```bash
git clone https://github.com/swastik1005/Real-Time-Streaming-Investment-Decision-System.git
cd Real-Time-Streaming-Investment-Decision-System/AgnoANDPathway
```

### 2. Configure environment variables

Create a `.env` file in the repository root:

```env
GEMINI_API_KEY=your_google_ai_studio_key
PATHWAY_LICENSE_KEY=your_pathway_license_key
```

`GEMINI_API_KEY` is required. Keep `.env` local and never commit it to version control.

### 3. Add source documents

Place financial material in `financial_documents/`. The repository includes example text files, and Pathway's unstructured parser can process supported document formats.

Typical inputs include:

- SEC filings and annual reports
- Earnings-call transcripts
- Sector and market research
- News summaries
- Backtesting notes and quantitative reports

### 4. Start the document store

```bash
docker compose up -d mcp-server
```

The MCP endpoint becomes available at `http://localhost:8123/mcp/`. Watch startup and indexing progress with:

```bash
docker compose logs -f mcp-server
```

### 5. Run the research team

```bash
docker compose --profile orchestrator run --rm agno-orchestrator
```

The default workflow analyzes Apple and the technology sector. During the interactive session, you can:

- Enter a question to explore the current findings.
- Enter a critique or correction to trigger a targeted re-analysis and revised PDF.
- Enter `exit` to end the session.

Generated artifacts are written to `output/charts/` and `output/reports/`.

### 6. Stop the services

```bash
docker compose down
```

## Local development

Docker is the recommended path because Pathway and the report-generation dependencies are preconfigured in the project image. To run locally:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Load the environment file and start the MCP server:

```bash
set -a
source .env
set +a
python main.py
```

In another terminal, activate the same environment, load `.env`, and run the orchestrator:

```bash
source .venv/bin/activate
set -a
source .env
set +a
export PATHWAY_MCP_URL=http://localhost:8123/mcp/
python multi_agent_orchestrator.py
```

## Configuration

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `GEMINI_API_KEY` | Yes | - | Authenticates Gemini reasoning and embedding requests |
| `PATHWAY_LICENSE_KEY` | No | Telemetry-enabled demo key | Configures the Pathway runtime license |
| `FINANCIAL_DATA_DIR` | No | `./financial_documents` | Directory watched by the document store |
| `MCP_HOST` | No | `0.0.0.0` | MCP server bind address |
| `MCP_PORT` | No | `8123` | MCP server port |
| `PATHWAY_MCP_URL` | No | `http://0.0.0.0:8123/mcp/` | MCP endpoint used by the agents; use `localhost` for local development |

## Customize the research request

The demonstration query is defined in `multi_agent_orchestrator.py`. Replace the `query` value in `main()` with the company, sector, questions, and expected output you want:

```python
query = """
Analyze NVIDIA (NVDA) and the semiconductor sector.

Cover market sentiment, company fundamentals, recent earnings,
material risks, quantitative observations, and a final recommendation.
Use the indexed documents as evidence and generate a PDF report.
"""
```

Restart the orchestrator after saving the change. The MCP server can remain running.

## Project structure

```text
AgnoANDPathway/
├── agents/                       # Specialist Agno agent definitions
├── tools/
│   ├── pathway_mcp_tools.py      # Shared MCP client and retrieval tools
│   ├── visualization_tools.py    # Chart-generation tools
│   └── pdf_tools.py              # PDF report builder
├── financial_documents/          # Documents watched and indexed by Pathway
├── output/
│   ├── charts/                   # Generated PNG charts
│   └── reports/                  # Generated PDF reports
├── tests/                        # Tool and integration tests
├── main.py                       # Pathway MCP server entry point
├── multi_agent_orchestrator.py   # Team creation and interactive workflow
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```

## Testing

With the development dependencies installed, run the tests that cover the implemented tools and integration path:

```bash
pytest tests/test_tools.py tests/test_integration.py -v
```

Some integration tests are skipped automatically when Docker, the MCP server, or external services are unavailable. The tests in `tests/test_config.py` target an optional production package that is not included in this repository snapshot.

## Current scope and limitations

- The orchestrator's initial query is currently defined in code; there is no CLI or web interface in this repository.
- The chart helpers currently use generated demonstration data for price, correlation, and risk visuals. Connect them to trusted market data before interpreting the output.
- Research quality depends on the completeness and freshness of documents in `financial_documents/`.
- Model outputs can be incomplete or incorrect. Review every source citation, number, and recommendation.
- This repository implements the multi-agent research layer, not every streaming-ML, frontend, authentication, or observability component described in the broader project report.

## Security

- Never commit `.env`, credentials, generated reports containing sensitive data, or private financial documents.
- Rotate any key that has previously been committed or shared.
- Keep the financial-document volume read-only in deployments where agents do not need to modify source material.
- Review third-party model and telemetry policies before indexing confidential documents.

## Contributing

Contributions are welcome. Please open an issue describing the change, create a focused branch, add or update tests, and submit a pull request with a concise explanation of the behavior affected.

## License

This component is distributed under the repository's [Apache License 2.0](LICENSE).

## Acknowledgments

- [Agno](https://www.agno.com/) for agent and team orchestration
- [Pathway](https://pathway.com/) for streaming document indexing and MCP integration
- [Google Gemini](https://ai.google.dev/) for reasoning and embeddings
- Inter IIT Tech Meet 14.0 for the project challenge
