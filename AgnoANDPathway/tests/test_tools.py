#!/usr/bin/env python3
"""
Unit tests for PathwayMCP tools and visualization tools.
"""

import pytest
import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch, AsyncMock

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.pathway_mcp_tools import extract_mcp_result
from tools.visualization_tools import (
    generate_price_chart,
    generate_correlation_matrix,
    generate_sector_comparison,
    generate_risk_metrics_chart
)


class TestMCPToolHelpers:
    """Test MCP tool helper functions."""

    def test_extract_mcp_result_success(self):
        """Test extracting result from MCP response."""
        mock_result = Mock()
        mock_content = Mock()
        mock_content.text = '{"success": true, "data": "test"}'
        mock_result.content = [mock_content]

        result = extract_mcp_result(mock_result)

        assert result == {"success": True, "data": "test"}

    def test_extract_mcp_result_error(self):
        """Test error handling in result extraction."""
        mock_result = Mock()
        mock_result.content = None

        result = extract_mcp_result(mock_result)

        assert isinstance(result, dict)


class TestVisualizationTools:
    """Test visualization tool functions."""

    def test_generate_price_chart(self, tmp_path):
        """Test price chart generation."""
        # Temporarily change output directory
        test_dir = str(tmp_path / "charts")
        os.makedirs(test_dir, exist_ok=True)

        with patch('tools.visualization_tools.OUTPUT_DIR', test_dir):
            # Call the actual function (not the tool wrapper)
            result = generate_price_chart.__wrapped__(
                ticker="AAPL",
                data_description="Test price trend"
            )

        assert result["success"] is True
        assert result["chart_type"] == "price_chart"
        assert result["ticker"] == "AAPL"
        assert "filepath" in result
        assert os.path.exists(result["filepath"])

    def test_generate_correlation_matrix(self, tmp_path):
        """Test correlation matrix generation."""
        test_dir = str(tmp_path / "charts")
        os.makedirs(test_dir, exist_ok=True)

        with patch('tools.visualization_tools.OUTPUT_DIR', test_dir):
            result = generate_correlation_matrix.__wrapped__(
                tickers=["AAPL", "MSFT", "GOOGL"],
                sector="Technology"
            )

        assert result["success"] is True
        assert result["chart_type"] == "correlation_matrix"
        assert result["sector"] == "Technology"
        assert len(result["tickers"]) == 3
        assert os.path.exists(result["filepath"])

    def test_generate_sector_comparison(self, tmp_path):
        """Test sector comparison chart generation."""
        test_dir = str(tmp_path / "charts")
        os.makedirs(test_dir, exist_ok=True)

        sectors_data = {
            "Technology": 15.5,
            "Healthcare": 8.2,
            "Finance": -3.1
        }

        with patch('tools.visualization_tools.OUTPUT_DIR', test_dir):
            result = generate_sector_comparison.__wrapped__(sectors_data=sectors_data)

        assert result["success"] is True
        assert result["chart_type"] == "sector_comparison"
        assert len(result["sectors"]) == 3
        assert os.path.exists(result["filepath"])

    def test_generate_risk_metrics_chart(self, tmp_path):
        """Test risk metrics chart generation."""
        test_dir = str(tmp_path / "charts")
        os.makedirs(test_dir, exist_ok=True)

        risk_data = {"volatility": 15, "var": 10}

        with patch('tools.visualization_tools.OUTPUT_DIR', test_dir):
            result = generate_risk_metrics_chart.__wrapped__(risk_data=risk_data)

        assert result["success"] is True
        assert result["chart_type"] == "risk_metrics"
        assert os.path.exists(result["filepath"])


class TestPDFTools:
    """Test PDF generation tools."""

    def test_pdf_report_creation(self, tmp_path):
        """Test PDF report creation."""
        from tools.pdf_tools import create_investment_report_pdf

        test_output = str(tmp_path / "reports")
        os.makedirs(test_output, exist_ok=True)

        report_data = {
            "executive_summary": "Test summary",
            "market_overview": "Market analysis",
            "fundamental_analysis": "Fundamental insights",
            "key_findings": ["Finding 1", "Finding 2"],
            "recommendations": ["Rec 1", "Rec 2"]
        }

        with patch('tools.pdf_tools.OUTPUT_DIR', test_output):
            result = create_investment_report_pdf.__wrapped__(report_data=report_data)

        assert result["success"] is True
        assert "filepath" in result
        assert os.path.exists(result["filepath"])
        assert result["filepath"].endswith(".pdf")


@pytest.mark.asyncio
class TestPathwayMCPIntegration:
    """Integration tests for PathwayMCP connection."""

    async def test_mcp_client_initialization(self):
        """Test MCP client can be initialized."""
        try:
            from tools.pathway_mcp_tools import get_shared_mcp_client

            # This will fail if PathwayMCP is not running, which is expected
            # In CI/CD, this would require PathwayMCP to be up
            client = await asyncio.wait_for(
                get_shared_mcp_client(),
                timeout=5.0
            )

            assert client is not None

        except (asyncio.TimeoutError, Exception) as e:
            # Expected if PathwayMCP server is not running
            pytest.skip(f"PathwayMCP server not available: {e}")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
