#!/usr/bin/env python3
"""
Unit tests for configuration management.
"""

import pytest
import os
import sys
from pathlib import Path

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from production.config import (
    APIConfig,
    MongoDBConfig,
    PathwayMCPConfig,
    OrchestratorConfig,
    ProductionConfig,
    load_production_config,
    get_config
)


class TestAPIConfig:
    """Test API configuration."""

    def test_api_config_creation(self):
        """Test creating API config with valid values."""
        config = APIConfig(
            gemini_api_key="test_key",
            gemini_model="gemini-2.0-flash-exp",
            rate_limit_requests_per_minute=15,
            retry_attempts=3,
            retry_delay=2.0,
            timeout=120
        )

        assert config.gemini_api_key == "test_key"
        assert config.gemini_model == "gemini-2.0-flash-exp"
        assert config.rate_limit_requests_per_minute == 15
        assert config.retry_attempts == 3
        assert config.retry_delay == 2.0
        assert config.timeout == 120

    def test_api_config_defaults(self):
        """Test API config default values."""
        config = APIConfig(gemini_api_key="test_key")

        assert config.gemini_model == "gemini-2.0-flash-exp"
        assert config.rate_limit_requests_per_minute == 15
        assert config.retry_attempts == 3
        assert config.retry_delay == 2.0
        assert config.timeout == 120


class TestMongoDBConfig:
    """Test MongoDB configuration."""

    def test_mongodb_config_creation(self):
        """Test creating MongoDB config."""
        config = MongoDBConfig(
            enabled=True,
            connection_string="mongodb://localhost:27017/",
            database_name="test_db",
            collection_name="test_collection",
            batch_size=100
        )

        assert config.enabled is True
        assert config.connection_string == "mongodb://localhost:27017/"
        assert config.database_name == "test_db"
        assert config.collection_name == "test_collection"
        assert config.batch_size == 100

    def test_mongodb_config_defaults(self):
        """Test MongoDB config defaults."""
        config = MongoDBConfig(connection_string="mongodb://localhost:27017/")

        assert config.enabled is True
        assert config.database_name == "investment_research"
        assert config.collection_name == "financial_documents"
        assert config.batch_size == 100


class TestPathwayMCPConfig:
    """Test PathwayMCP configuration."""

    def test_pathway_mcp_url_generation(self):
        """Test MCP URL generation from host and port."""
        config = PathwayMCPConfig(host="localhost", port=8123)

        assert config.mcp_url == "http://localhost:8123/mcp/"

    def test_pathway_mcp_url_override(self):
        """Test MCP URL override."""
        config = PathwayMCPConfig(
            host="localhost",
            port=8123,
            url="http://custom-server:9000/mcp/"
        )

        assert config.mcp_url == "http://custom-server:9000/mcp/"

    def test_pathway_mcp_defaults(self):
        """Test PathwayMCP defaults."""
        config = PathwayMCPConfig()

        assert config.host == "0.0.0.0"
        assert config.port == 8123
        assert config.mcp_url == "http://0.0.0.0:8123/mcp/"


class TestOrchestratorConfig:
    """Test orchestrator configuration."""

    def test_orchestrator_config_sequential(self):
        """Test sequential execution mode."""
        config = OrchestratorConfig(execution_mode="sequential")

        assert config.execution_mode == "sequential"

    def test_orchestrator_config_parallel(self):
        """Test parallel execution mode."""
        config = OrchestratorConfig(execution_mode="parallel")

        assert config.execution_mode == "parallel"

    def test_orchestrator_config_defaults(self):
        """Test orchestrator defaults."""
        config = OrchestratorConfig()

        assert config.execution_mode == "sequential"
        assert config.max_concurrent_agents == 2
        assert config.agent_timeout == 300
        assert config.enable_pdf_generation is True
        assert config.output_directory == "./output"


class TestProductionConfig:
    """Test complete production configuration."""

    def test_production_config_creation(self):
        """Test creating complete production config."""
        api_config = APIConfig(gemini_api_key="test_key")
        mongodb_config = MongoDBConfig(connection_string="mongodb://localhost:27017/")
        pathway_config = PathwayMCPConfig()
        orchestrator_config = OrchestratorConfig()

        config = ProductionConfig(
            environment="production",
            api=api_config,
            mongodb=mongodb_config,
            pathway_mcp=pathway_config,
            orchestrator=orchestrator_config
        )

        assert config.environment == "production"
        assert config.api.gemini_api_key == "test_key"
        assert config.mongodb.enabled is True
        assert config.orchestrator.execution_mode == "sequential"

    def test_production_config_defaults(self):
        """Test production config defaults."""
        api_config = APIConfig(gemini_api_key="test_key")
        mongodb_config = MongoDBConfig(connection_string="mongodb://localhost:27017/")
        pathway_config = PathwayMCPConfig()
        orchestrator_config = OrchestratorConfig()

        config = ProductionConfig(
            api=api_config,
            mongodb=mongodb_config,
            pathway_mcp=pathway_config,
            orchestrator=orchestrator_config
        )

        assert config.environment == "production"
        assert config.log_level == "INFO"
        assert config.service_api_enabled is True
        assert config.service_api_host == "0.0.0.0"
        assert config.service_api_port == 8000


class TestConfigLoading:
    """Test configuration loading from environment."""

    def test_load_config_with_env_vars(self, monkeypatch):
        """Test loading config from environment variables."""
        monkeypatch.setenv("GEMINI_API_KEY", "env_test_key")
        monkeypatch.setenv("EXECUTION_MODE", "parallel")
        monkeypatch.setenv("RATE_LIMIT_RPM", "20")
        monkeypatch.setenv("MONGODB_ENABLED", "false")

        config = load_production_config()

        assert config.api.gemini_api_key == "env_test_key"
        assert config.orchestrator.execution_mode == "parallel"
        assert config.api.rate_limit_requests_per_minute == 20
        assert config.mongodb.enabled is False

    def test_config_singleton(self):
        """Test that get_config returns same instance."""
        config1 = get_config()
        config2 = get_config()

        assert config1 is config2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
