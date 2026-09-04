#!/bin/bash

# Quick Start Script for AgnoANDPathway Multi-Agent Investment Research System
# This script helps you get started quickly with the deployment

set -e  # Exit on error

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Function to print colored output
print_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

print_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

print_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Function to check if command exists
command_exists() {
    command -v "$1" >/dev/null 2>&1
}

# Banner
echo ""
echo "╔════════════════════════════════════════════════════════════════╗"
echo "║   Multi-Agent Investment Research System - Quick Start         ║"
echo "║   Powered by Agno + Pathway MCP                                ║"
echo "╚════════════════════════════════════════════════════════════════╝"
echo ""

# Check prerequisites
print_info "Checking prerequisites..."

if ! command_exists docker; then
    print_error "Docker is not installed. Please install Docker first."
    exit 1
fi
print_success "Docker is installed"

if ! command_exists docker-compose; then
    print_error "Docker Compose is not installed. Please install Docker Compose first."
    exit 1
fi
print_success "Docker Compose is installed"

# Check if Docker daemon is running
if ! docker info >/dev/null 2>&1; then
    print_error "Docker daemon is not running. Please start Docker."
    exit 1
fi
print_success "Docker daemon is running"

# Check for .env file
if [ ! -f .env ]; then
    print_warning ".env file not found. Creating from .env.example..."
    if [ -f .env.example ]; then
        cp .env.example .env
        print_info "Please edit .env file and add your GEMINI_API_KEY"
        print_info "Get your free API key from: https://makersuite.google.com/app/apikey"

        # Prompt for API key
        read -p "Do you want to enter your GEMINI_API_KEY now? (y/n): " -n 1 -r
        echo
        if [[ $REPLY =~ ^[Yy]$ ]]; then
            read -p "Enter your GEMINI_API_KEY: " api_key
            if [ ! -z "$api_key" ]; then
                # Update .env file
                sed -i.bak "s/your_gemini_api_key_here/$api_key/" .env
                rm .env.bak 2>/dev/null || true
                print_success "GEMINI_API_KEY added to .env"
            fi
        else
            print_warning "Please edit .env file manually before continuing"
            exit 0
        fi
    else
        print_error ".env.example not found. Cannot create .env file."
        exit 1
    fi
else
    print_success ".env file exists"
fi

# Check if GEMINI_API_KEY is set
if ! grep -q "GEMINI_API_KEY=.*[^your_gemini_api_key_here]" .env; then
    print_error "GEMINI_API_KEY not set in .env file"
    print_info "Please edit .env and add your API key"
    exit 1
fi
print_success "GEMINI_API_KEY is configured"

# Create necessary directories
print_info "Creating necessary directories..."
mkdir -p financial_documents output/charts output/reports logs
print_success "Directories created"

# Check if financial_documents has any files
if [ -z "$(ls -A financial_documents 2>/dev/null)" ]; then
    print_warning "financial_documents/ directory is empty"
    print_info "Please add your financial documents (PDFs, text files) to financial_documents/"
    read -p "Do you want to continue anyway? (y/n): " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        exit 0
    fi
else
    file_count=$(ls -1 financial_documents | wc -l)
    print_success "Found $file_count file(s) in financial_documents/"
fi

# Check if port 8123 is available
if lsof -Pi :8123 -sTCP:LISTEN -t >/dev/null 2>&1; then
    print_error "Port 8123 is already in use"
    print_info "Please stop the service using port 8123 or change MCP_PORT in docker-compose.yml"
    exit 1
fi
print_success "Port 8123 is available"

# Build Docker images
print_info "Building Docker images (this may take a few minutes)..."
if docker-compose build; then
    print_success "Docker images built successfully"
else
    print_error "Failed to build Docker images"
    exit 1
fi

# Start MCP Server
print_info "Starting Pathway MCP Server..."
if docker-compose up -d mcp-server; then
    print_success "MCP Server started"
else
    print_error "Failed to start MCP Server"
    exit 1
fi

# Wait for server to be ready
print_info "Waiting for MCP Server to be ready..."
max_attempts=30
attempt=0
while [ $attempt -lt $max_attempts ]; do
    if docker-compose logs mcp-server 2>&1 | grep -q "MCP Server created"; then
        print_success "MCP Server is ready!"
        break
    fi
    attempt=$((attempt + 1))
    echo -n "."
    sleep 2
done
echo ""

if [ $attempt -eq $max_attempts ]; then
    print_error "MCP Server failed to start within timeout"
    print_info "Check logs with: docker-compose logs mcp-server"
    exit 1
fi

# Display server info
echo ""
print_success "═══════════════════════════════════════════════════════════"
print_success "  MCP Server is running!"
print_success "═══════════════════════════════════════════════════════════"
echo ""
print_info "Server URL: http://localhost:8123"
print_info "Container: agno-pathway-mcp-server"
echo ""

# Ask if user wants to run orchestrator
read -p "Do you want to run the Multi-Agent Orchestrator now? (y/n): " -n 1 -r
echo
if [[ $REPLY =~ ^[Yy]$ ]]; then
    print_info "Starting Multi-Agent Orchestrator..."
    echo ""
    print_warning "This will execute the investment research analysis"
    print_warning "It may take several minutes to complete"
    echo ""

    if docker-compose --profile orchestrator up agno-orchestrator; then
        print_success "Orchestrator completed successfully!"
        echo ""
        print_info "Check the generated reports in: output/reports/"
        print_info "Check the generated charts in: output/charts/"
    else
        print_error "Orchestrator failed"
        print_info "Check logs with: docker-compose logs agno-orchestrator"
    fi
fi

# Display helpful commands
echo ""
print_info "═══════════════════════════════════════════════════════════"
print_info "  Useful Commands"
print_info "═══════════════════════════════════════════════════════════"
echo ""
echo "  View MCP Server logs:"
echo "    docker-compose logs -f mcp-server"
echo ""
echo "  Run orchestrator again:"
echo "    docker-compose --profile orchestrator up agno-orchestrator"
echo ""
echo "  Stop all services:"
echo "    docker-compose down"
echo ""
echo "  View generated reports:"
echo "    ls -lh output/reports/"
echo ""
echo "  View generated charts:"
echo "    ls -lh output/charts/"
echo ""
print_info "═══════════════════════════════════════════════════════════"
echo ""

print_success "Setup complete! Happy researching! 🚀"
echo ""
