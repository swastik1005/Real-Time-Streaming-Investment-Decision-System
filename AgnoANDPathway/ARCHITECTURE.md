# System Architecture

## Production System Overview

```
                    ┌─────────────────────────────────┐
                    │   Your External Service         │
                    │   (Sends queries, receives      │
                    │    investment research)         │
                    └───────────────┬─────────────────┘
                                    │
                                    │ HTTP/REST
                                    │
                    ┌───────────────▼─────────────────┐
                    │   FastAPI Service               │
                    │   Port: 8000                    │
                    │   Features:                     │
                    │   - Rate Limiting (15 req/min)  │
                    │   - Health Checks               │
                    │   - Request Validation          │
                    │   - Error Handling              │
                    └───────────────┬─────────────────┘
                                    │
                    ┌───────────────▼──────────────────┐
                    │ Production Orchestrator          │
                    │ (Sequential/Parallel Modes)      │
                    │                                  │
                    │  Manages:                        │
                    │  - Rate limiter                  │
                    │  - Retry logic                   │
                    │  - Agent coordination            │
                    └────────┬─────────────────────────┘
                             │
        ┌────────────────────┼────────────────────┐
        │                    │                    │
┌───────▼────────┐  ┌────────▼────────┐  ┌───────▼────────┐
│ Market Analyst │  │ Fundamental     │  │ Earnings       │
│                │  │ Analyst         │  │ Analyst        │
└────────┬───────┘  └────────┬────────┘  └────────┬───────┘
         │                   │                     │
         └───────────────────┼─────────────────────┘
                             │
        ┌────────────────────┼────────────────────┐
        │                    │                    │
┌───────▼────────┐  ┌────────▼────────┐  ┌───────▼────────┐
│ Risk & Macro   │  │ Quant Insights  │  │ PDF Generator  │
│ Analyst        │  │ Agent           │  │ Agent          │
└────────┬───────┘  └────────┬────────┘  └────────┬───────┘
         │                   │                     │
         └───────────────────┼─────────────────────┘
                             │
                 All agents use PathwayMCP tools
                             │
                    ┌────────▼────────┐
                    │ PathwayMCP Tools│
                    │ (Shared)        │
                    │ - search        │
                    │ - list          │
                    │ - statistics    │
                    └────────┬────────┘
                             │
                    ┌────────▼─────────┐
                    │ PathwayMCP Server│
                    │ Port: 8123       │
                    │ Streaming Vector │
                    │ Store            │
                    └────────┬─────────┘
                             │
                ┌────────────┴────────────┐
                │                         │
        ┌───────▼────────┐      ┌────────▼────────┐
        │   MongoDB      │      │  File System    │
        │   (Primary)    │      │  (Fallback)     │
        │   Port: 27017  │      │  ./financial_   │
        │                │      │   documents/    │
        │   Collections: │      └─────────────────┘
        │   - news       |
        │   - earnings.  |
        │   - transcripts
        |.  - backtesting_results
        └────────────────┘
```

## Data Flow

### 1. Request Flow (Analysis Query)
```
External Service
    ↓ POST /analyze
FastAPI Service (validates, authenticates)
    ↓
Production Orchestrator (applies rate limiting)
    ↓
Sequential/Parallel Execution
    ↓
Individual Agents (Market, Fundamental, Earnings, Risk, Quant, PDF)
    ↓ (each agent)
PathwayMCP Tools (search_financial_documents, list_indexed_files)
    ↓
PathwayMCP Server (semantic search, vector retrieval)
    ↓
MongoDB / File System (retrieve documents)
    ↓
Results aggregated back through chain
    ↓
JSON Response + PDF Report
```

### 2. Document Ingestion Flow
```
External Service
    ↓
MongoDB Collection
    ↓ insert_many()
financial_documents collection
    ↓
PathwayMCP Server (monitors MongoDB)
    ↓
Streaming Vector Store (auto-indexes)
    ↓
Documents available for agent queries
```

## Component Details

### FastAPI Service (`api_service.py`)
**Responsibilities:**
- Accept HTTP requests from external services
- Validate input (query, tickers, options)
- Delegate to orchestrator
- Return structured responses
- Health monitoring

**Endpoints:**
- `POST /analyze` - Main analysis endpoint
- `GET /health` - System health
- `GET /config` - Current configuration
- `GET /docs` - Interactive API docs

### Production Orchestrator (`production_orchestrator.py`)
**Responsibilities:**
- Initialize all specialist agents
- Apply rate limiting (15 req/min default)
- Execute in sequential or parallel mode
- Handle agent failures gracefully
- Aggregate results from all agents
- Manage resource cleanup

**Execution Modes:**
1. **Sequential** (Production recommended)
   - Executes agents one-by-one
   - Avoids API rate limits
   - Higher reliability, slower speed

2. **Parallel** (Requires paid API tier)
   - Team Lead coordinates parallel execution
   - Faster results
   - May hit rate limits

### Specialist Agents
Each agent is independent and uses PathwayMCP tools:

1. **Market Analyst**: Market trends, news, sentiment
2. **Fundamental Analyst**: SEC filings, financial health
3. **Earnings Analyst**: Earnings calls, guidance
4. **Risk & Macro Analyst**: Macro factors, risks
5. **Quant Insights Agent**: Charts, metrics, visualizations
6. **PDF Generator**: Compiles final report

### PathwayMCP Server (`pathway_mongodb_server.py`)
**Responsibilities:**
- Connect to MongoDB (primary source)
- Fall back to filesystem if needed
- Stream documents to Pathway engine
- Maintain vector index
- Expose MCP protocol tools
- Handle concurrent queries

**Data Sources:**
- **Primary**: MongoDB collection
- **Fallback**: `./financial_documents/` directory

### MongoDB Schema
```javascript
{
  _id: ObjectId("..."),
  content: "Full document text content...",
  metadata: {
    ticker: "AAPL",
    document_type: "10-K",      // 10-K, 10-Q, earnings transcript, etc.
    filing_date: "2023-09-30",
    fiscal_year: 2023,
    fiscal_quarter: "Q4",
    source: "SEC EDGAR",
    url: "https://...",
    indexed_at: ISODate("...")
  }
}
```

## Configuration Management

### Environment Variables (`.env`)
```bash
# API Configuration
GEMINI_API_KEY=your_key_here
RATE_LIMIT_RPM=15

# MongoDB Configuration
MONGODB_ENABLED=true
MONGODB_CONNECTION_STRING=mongodb://localhost:27017/
MONGODB_DATABASE=investment_research
MONGODB_COLLECTION=financial_documents

# Execution Configuration
EXECUTION_MODE=sequential
MAX_CONCURRENT_AGENTS=2

# Service Configuration
SERVICE_API_PORT=8000
LOG_LEVEL=INFO
```

### Configuration Precedence
1. Environment variables (highest priority)
2. `.env` file
3. Default values in `config.py`

## Deployment

### Docker Compose (Production)
```bash
docker-compose -f docker-compose.production.yml up -d
```

**Services Started:**
- `mongodb` (port 27017)
- `pathway-mcp-server` (port 8123)
- `api-service` (port 8000)

### Local Development
```bash
# Terminal 1: PathwayMCP
docker-compose up -d mcp-server

# Terminal 2: API Service
python production/api_service.py
```

## Monitoring

### Health Checks
```bash
# Overall system health
curl http://localhost:8000/health

# PathwayMCP connection
curl http://localhost:8123/mcp/

# MongoDB connection
mongosh --eval "db.adminCommand('ping')"
```

### Logs
```bash
# Application logs
tail -f logs/investment_research.log

# Docker service logs
docker-compose logs -f api-service
docker-compose logs -f pathway-mcp-server
```

## Security Considerations

1. **API Keys**: Store in environment, never commit
2. **MongoDB Auth**: Enable authentication in production
3. **CORS**: Configure allowed origins
4. **Rate Limiting**: Protect against abuse
5. **HTTPS**: Use reverse proxy (nginx) with SSL
6. **Input Validation**: Pydantic models validate all inputs

## Scaling Strategy

### Horizontal Scaling
- Multiple API service instances behind load balancer
- MongoDB replica set for high availability
- Shared PathwayMCP server (stateless)

### Vertical Scaling
- Increase agent timeout
- More concurrent agents (if using parallel mode)
- Larger MongoDB instance

### Caching Layer
- Redis for frequently requested analyses
- TTL-based cache invalidation
- Reduces API calls and latency

## Error Handling

### Graceful Degradation
If some agents fail:
- System continues with available results
- Marks failed sections in output
- Logs errors for debugging
- Returns partial success status

### Retry Logic
- Automatic retry on transient failures
- Exponential backoff
- Configurable retry attempts

### Fallback Strategies
- MongoDB → Filesystem fallback
- Parallel mode → Sequential fallback
- Agent failure → Partial results

## Performance Metrics

### Latency (Sequential Mode)
- Single agent: 5-15 seconds
- Full analysis (6 agents): 60-120 seconds
- PDF generation: +10-20 seconds

### Throughput
- Sequential mode: ~15 analyses/hour (respects rate limits)
- Parallel mode: ~30-60 analyses/hour (paid API tier)

### Resource Usage
- Memory: ~500MB per agent
- CPU: Moderate (mostly I/O bound)
- Network: High (API calls, document retrieval)
