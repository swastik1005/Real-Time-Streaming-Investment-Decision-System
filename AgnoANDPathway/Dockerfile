# Use the official Pathway image (this includes Python and Pathway libraries)
FROM pathwaycom/pathway:latest

# Set working directory
WORKDIR /app

# Install system dependencies for PDF generation and visualization
RUN apt-get update && apt-get install -y --no-install-recommends \
    libfreetype6-dev \
    libpng-dev \
    libjpeg-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first for better caching
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY agents/ ./agents/
COPY tools/ ./tools/
COPY main.py .
COPY multi_agent_orchestrator.py .

# Create necessary directories
RUN mkdir -p /app/financial_documents /app/output/charts /app/output/reports /app/logs

# Expose ports
EXPOSE 8123

# Set environment variables for production
ENV PYTHONUNBUFFERED=1
ENV FINANCIAL_DATA_DIR=/app/financial_documents
ENV MCP_HOST=0.0.0.0
ENV MCP_PORT=8123

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python -c "import socket; socket.create_connection(('localhost', 8123), timeout=5)"

# Default command - run MCP server
CMD ["python", "main.py"]
