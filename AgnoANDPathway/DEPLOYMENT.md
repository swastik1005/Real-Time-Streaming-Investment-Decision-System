# Deployment Checklist

## Pre-Deployment Verification

### ✅ Environment Configuration
- [ ] `.env` file created with valid `GEMINI_API_KEY`
- [ ] Optional: `PATHWAY_LICENSE_KEY` added (or using demo key)
- [ ] No hardcoded API keys in any files
- [ ] All paths are relative (no absolute paths)

### ✅ Docker Setup
- [ ] Docker installed and running
- [ ] Docker Compose installed (v3.8+)
- [ ] Sufficient disk space (>2GB for images)
- [ ] Port 8123 is available

### ✅ Project Files
- [ ] All agent files use `os.getenv("GEMINI_API_KEY")`
- [ ] `requirements.txt` has all dependencies
- [ ] `Dockerfile` is production-ready
- [ ] `docker-compose.yml` configured correctly
- [ ] `.dockerignore` excludes unnecessary files

### ✅ Data Preparation
- [ ] `financial_documents/` directory exists
- [ ] Sample documents added to `financial_documents/`
- [ ] `output/` directory will be created automatically
- [ ] `logs/` directory will be created automatically

## Deployment Steps

### Step 1: Clone and Setup
```bash
# Clone repository
git clone <repository-url>
cd AgnoANDPathway

# Create environment file
cp .env.example .env
# Edit .env and add your GEMINI_API_KEY
```

### Step 2: Verify Configuration
```bash
# Check Docker is running
docker --version
docker-compose --version

# Verify .env file
cat .env | grep GEMINI_API_KEY
```

### Step 3: Build Docker Images
```bash
# Build the Docker image
docker-compose build

# Verify image was built
docker images | grep agno
```

### Step 4: Start MCP Server
```bash
# Start in detached mode
docker-compose up -d mcp-server

# Check logs
docker-compose logs -f mcp-server

# Wait for "MCP Server created" message
# Server should be running on http://localhost:8123
```

### Step 5: Verify MCP Server
```bash
# Check container is running
docker ps | grep mcp-server

# Test health endpoint (if available)
curl http://localhost:8123/health || echo "Health endpoint not available"

# Check logs for errors
docker-compose logs mcp-server | grep -i error
```

### Step 6: Run Orchestrator
```bash
# Run the multi-agent orchestrator
docker-compose --profile orchestrator up agno-orchestrator

# This will execute the investment research analysis
# Watch the logs for progress
```

### Step 7: Verify Output
```bash
# Check generated reports
ls -lh output/reports/

# Check generated charts
ls -lh output/charts/

# View logs
ls -lh logs/
```

## Post-Deployment

### Monitoring
```bash
# View real-time logs
docker-compose logs -f mcp-server

# Check resource usage
docker stats

# View container details
docker inspect agno-pathway-mcp-server
```

### Stopping Services
```bash
# Stop all services
docker-compose down

# Stop and remove volumes
docker-compose down -v

# Remove images
docker-compose down --rmi all
```

## Troubleshooting

### Issue: MCP Server won't start
**Solution:**
```bash
# Check logs
docker-compose logs mcp-server

# Verify environment variables
docker-compose config

# Check port availability
lsof -i :8123 || netstat -an | grep 8123
```

### Issue: Missing GEMINI_API_KEY
**Solution:**
```bash
# Verify .env file exists
ls -la .env

# Check content (without exposing key)
grep -c GEMINI_API_KEY .env

# Restart with new env
docker-compose down
docker-compose up -d mcp-server
```

### Issue: Permission denied on volumes
**Solution:**
```bash
# Fix permissions
chmod -R 755 financial_documents output logs

# Verify ownership
ls -la financial_documents output logs
```

### Issue: Out of disk space
**Solution:**
```bash
# Clean up Docker
docker system prune -a

# Remove old images
docker image prune -a

# Check disk space
df -h
```

## Security Checklist

- [ ] `.env` file is in `.gitignore`
- [ ] No API keys committed to repository
- [ ] All secrets passed via environment variables
- [ ] Financial documents mounted as read-only
- [ ] Container runs as non-root user (if configured)
- [ ] Network isolation via Docker network
- [ ] Logs don't contain sensitive information

## Performance Optimization

- [ ] Use specific version tags instead of `latest`
- [ ] Enable Docker BuildKit for faster builds
- [ ] Use multi-stage builds if needed
- [ ] Configure resource limits in docker-compose.yml
- [ ] Use volume mounts for large datasets
- [ ] Enable Docker layer caching

## Production Considerations

### For Production Deployment:
1. Use orchestration platform (Kubernetes, ECS, etc.)
2. Set up proper logging and monitoring
3. Configure auto-scaling based on load
4. Use secrets management (Vault, AWS Secrets Manager)
5. Set up CI/CD pipeline
6. Configure backup and disaster recovery
7. Implement rate limiting and authentication
8. Use HTTPS/TLS for external access
9. Set up health checks and alerts
10. Document runbooks for common issues

### Environment-Specific Configurations:

**Development:**
```yaml
environment:
  - DEBUG=true
  - LOG_LEVEL=DEBUG
```

**Staging:**
```yaml
environment:
  - DEBUG=false
  - LOG_LEVEL=INFO
```

**Production:**
```yaml
environment:
  - DEBUG=false
  - LOG_LEVEL=WARNING
  - ENABLE_METRICS=true
```

## Validation Tests

### Test 1: MCP Server Health
```bash
# Should return success or connection
python -c "import socket; socket.create_connection(('localhost', 8123), timeout=5)"
```

### Test 2: Document Indexing
```bash
# Add a test document
echo "Test document" > financial_documents/test.txt

# Check logs for indexing
docker-compose logs mcp-server | grep -i "test.txt"
```

### Test 3: Agent Execution
```bash
# Run orchestrator and check for errors
docker-compose --profile orchestrator up agno-orchestrator 2>&1 | grep -i error
```

## Rollback Procedure

If deployment fails:

```bash
# Stop all services
docker-compose down

# Restore previous version
git checkout <previous-commit>

# Rebuild and restart
docker-compose build
docker-compose up -d mcp-server
```

## Success Criteria

✅ Deployment is successful when:
- MCP server starts without errors
- Health check passes
- Documents are indexed
- Orchestrator completes analysis
- PDF report is generated
- No errors in logs
- All tests pass

---

**Last Updated:** 2024-11-12
**Version:** 1.0.0
