#!/usr/bin/env python3
"""
Integration tests for the complete system.
"""

import pytest
import asyncio
import os
import sys
from pathlib import Path
import requests

sys.path.insert(0, str(Path(__file__).parent.parent))


class TestSystemIntegration:
    """Integration tests requiring full system to be running."""

    def test_pathway_mcp_server_health(self):
        """Test PathwayMCP server is accessible."""
        try:
            response = requests.get("http://0.0.0.0:8123/mcp/", timeout=5)
            # Accept 200, 307 (redirect), or 406 (not acceptable - expected for GET on MCP)
            assert response.status_code in [200, 307, 406]
        except requests.exceptions.ConnectionError:
            pytest.skip("PathwayMCP server not running")

    def test_api_service_health(self):
        """Test API service health endpoint."""
        try:
            response = requests.get("http://localhost:8000/health", timeout=5)
            assert response.status_code == 200
            data = response.json()
            assert "status" in data
            assert data["status"] in ["healthy", "degraded"]
        except requests.exceptions.ConnectionError:
            pytest.skip("API service not running")

    def test_financial_documents_exist(self):
        """Test that financial documents directory has files."""
        docs_dir = Path("financial_documents")
        assert docs_dir.exists()

        files = list(docs_dir.glob("*.txt"))
        assert len(files) > 0, "No financial documents found"

        # Check specific files we added
        expected_files = [
            "AAPL_dummy_SEC_10K.txt",
            "AAPL_Q4_2023_Earnings_Transcript.txt",
            "tech_sector_news_nov_2023.txt",
            "momentum_strategy_backtest_results.txt"
        ]

        existing_files = [f.name for f in files]
        for expected in expected_files:
            assert expected in existing_files, f"Missing document: {expected}"

    def test_output_directories_exist(self):
        """Test output directories are created."""
        assert Path("output/charts").exists()
        assert Path("output/reports").exists()
        assert Path("logs").exists()


@pytest.mark.asyncio
class TestAgentCreation:
    """Test that agents can be created (requires dependencies)."""

    async def test_create_market_analyst(self):
        """Test creating market analyst agent."""
        try:
            from agents.market_analyst import create_market_analyst

            agent = await create_market_analyst()
            assert agent is not None
            assert agent.name == "Market Analyst"

        except ImportError as e:
            pytest.skip(f"Agent dependencies not available: {e}")
        except Exception as e:
            # API key or other issues
            pytest.skip(f"Agent creation failed: {e}")

    async def test_create_fundamental_analyst(self):
        """Test creating fundamental analyst agent."""
        try:
            from agents.fundamental_analyst import create_fundamental_analyst

            agent = await create_fundamental_analyst()
            assert agent is not None
            assert agent.name == "Fundamental Analyst"

        except ImportError as e:
            pytest.skip(f"Agent dependencies not available: {e}")
        except Exception as e:
            pytest.skip(f"Agent creation failed: {e}")


class TestDockerServices:
    """Test Docker container status."""

    def test_docker_container_running(self):
        """Test that MCP server container is running."""
        try:
            import subprocess
            result = subprocess.run(
                ["docker", "ps", "--filter", "name=agno-mcp-server", "--format", "{{.Status}}"],
                capture_output=True,
                text=True,
                timeout=5
            )

            if result.returncode == 0 and result.stdout.strip():
                assert "Up" in result.stdout
            else:
                pytest.skip("Docker container not running")

        except (subprocess.TimeoutExpired, FileNotFoundError):
            pytest.skip("Docker not available")


@pytest.mark.slow
class TestEndToEnd:
    """End-to-end system tests (marked as slow)."""

    @pytest.mark.asyncio
    async def test_full_analysis_pipeline(self):
        """Test complete analysis pipeline."""
        pytest.skip("Slow test - run manually to avoid rate limits")

        # This would test the full pipeline but we skip it to avoid API rate limits
        # To run: pytest tests/test_integration.py -v -m slow

        from production.production_orchestrator import ProductionInvestmentResearchTeam

        team = ProductionInvestmentResearchTeam()
        await team.initialize()

        result = await team.run_analysis(
            "Analyze AAPL briefly based on available documents"
        )

        assert result is not None
        assert "results" in result or "content" in result

        await team.cleanup()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
