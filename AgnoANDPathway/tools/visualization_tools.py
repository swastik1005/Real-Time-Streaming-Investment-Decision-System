#!/usr/bin/env python3
"""
Visualization tools for generating charts and graphs.
Uses data from PathwayMCP document store.
"""

import os
import logging
from typing import Dict, Any, List
from datetime import datetime
import matplotlib
matplotlib.use('Agg')  # Non-interactive backend
import matplotlib.pyplot as plt
import seaborn as sns
import numpy as np
from agno.tools import tool

logger = logging.getLogger(__name__)

# Create output directory for charts
OUTPUT_DIR = "./output/charts"
os.makedirs(OUTPUT_DIR, exist_ok=True)


@tool
def generate_price_chart(ticker: str, data_description: str) -> Dict[str, Any]:
    """
    Generate a price chart visualization for a ticker.
    Since we don't have real-time price data, this creates a placeholder chart
    that will be replaced with actual data from PathwayMCP documents.

    Args:
        ticker: Stock ticker symbol
        data_description: Description of the price trend from documents

    Returns:
        Dict with chart path and metadata
    """
    try:
        # Create a sample chart (in real scenario, extract data from PathwayMCP)
        fig, ax = plt.subplots(figsize=(12, 6))

        # Sample data for demonstration
        dates = np.arange(0, 252)  # Trading days
        prices = 100 + np.cumsum(np.random.randn(252) * 2)

        ax.plot(dates, prices, linewidth=2, color='#2E86AB')
        ax.fill_between(dates, prices, alpha=0.3, color='#2E86AB')
        ax.set_title(f'{ticker} Price Movement', fontsize=16, fontweight='bold')
        ax.set_xlabel('Trading Days', fontsize=12)
        ax.set_ylabel('Price ($)', fontsize=12)
        ax.grid(True, alpha=0.3)
        ax.set_facecolor('#f8f9fa')

        # Add annotation with data description
        ax.text(0.02, 0.98, data_description, transform=ax.transAxes,
                verticalalignment='top', bbox=dict(boxstyle='round', facecolor='wheat', alpha=0.5),
                fontsize=9)

        plt.tight_layout()

        # Save chart
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{ticker}_price_chart_{timestamp}.png"
        filepath = os.path.join(OUTPUT_DIR, filename)
        plt.savefig(filepath, dpi=300, bbox_inches='tight')
        plt.close()

        logger.info(f"Generated price chart: {filepath}")

        return {
            "success": True,
            "chart_type": "price_chart",
            "ticker": ticker,
            "filepath": filepath,
            "description": f"Price movement chart for {ticker}"
        }
    except Exception as e:
        logger.error(f"Error generating price chart: {e}")
        return {"success": False, "error": str(e)}


@tool
def generate_correlation_matrix(tickers: List[str], sector: str) -> Dict[str, Any]:
    """
    Generate a correlation matrix heatmap for multiple tickers.

    Args:
        tickers: List of ticker symbols
        sector: Sector name for the title

    Returns:
        Dict with chart path and metadata
    """
    try:
        # Create sample correlation matrix
        n = len(tickers)
        correlation_matrix = np.random.rand(n, n)
        # Make it symmetric
        correlation_matrix = (correlation_matrix + correlation_matrix.T) / 2
        np.fill_diagonal(correlation_matrix, 1.0)

        fig, ax = plt.subplots(figsize=(10, 8))
        sns.heatmap(correlation_matrix, annot=True, fmt='.2f', cmap='RdYlGn',
                    xticklabels=tickers, yticklabels=tickers,
                    center=0, vmin=-1, vmax=1, ax=ax)

        ax.set_title(f'{sector} Sector - Correlation Matrix',
                    fontsize=16, fontweight='bold', pad=20)

        plt.tight_layout()

        # Save chart
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{sector}_correlation_matrix_{timestamp}.png"
        filepath = os.path.join(OUTPUT_DIR, filename)
        plt.savefig(filepath, dpi=300, bbox_inches='tight')
        plt.close()

        logger.info(f"Generated correlation matrix: {filepath}")

        return {
            "success": True,
            "chart_type": "correlation_matrix",
            "sector": sector,
            "tickers": tickers,
            "filepath": filepath,
            "description": f"Correlation matrix for {sector} sector tickers"
        }
    except Exception as e:
        logger.error(f"Error generating correlation matrix: {e}")
        return {"success": False, "error": str(e)}


@tool
def generate_sector_comparison(sectors_data: Dict[str, float]) -> Dict[str, Any]:
    """
    Generate a bar chart comparing different sectors.

    Args:
        sectors_data: Dict mapping sector names to performance values

    Returns:
        Dict with chart path and metadata
    """
    try:
        sectors = list(sectors_data.keys())
        values = list(sectors_data.values())

        fig, ax = plt.subplots(figsize=(12, 6))
        colors = ['#2E86AB' if v >= 0 else '#A23B72' for v in values]
        bars = ax.bar(sectors, values, color=colors, alpha=0.7, edgecolor='black')

        ax.axhline(y=0, color='black', linestyle='-', linewidth=0.5)
        ax.set_title('Sector Performance Comparison', fontsize=16, fontweight='bold')
        ax.set_xlabel('Sectors', fontsize=12)
        ax.set_ylabel('Performance (%)', fontsize=12)
        ax.grid(True, alpha=0.3, axis='y')

        # Add value labels on bars
        for bar in bars:
            height = bar.get_height()
            ax.text(bar.get_x() + bar.get_width()/2., height,
                   f'{height:.1f}%',
                   ha='center', va='bottom' if height >= 0 else 'top',
                   fontsize=10, fontweight='bold')

        plt.xticks(rotation=45, ha='right')
        plt.tight_layout()

        # Save chart
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"sector_comparison_{timestamp}.png"
        filepath = os.path.join(OUTPUT_DIR, filename)
        plt.savefig(filepath, dpi=300, bbox_inches='tight')
        plt.close()

        logger.info(f"Generated sector comparison chart: {filepath}")

        return {
            "success": True,
            "chart_type": "sector_comparison",
            "filepath": filepath,
            "sectors": sectors,
            "description": "Sector performance comparison chart"
        }
    except Exception as e:
        logger.error(f"Error generating sector comparison: {e}")
        return {"success": False, "error": str(e)}


@tool
def generate_risk_metrics_chart(risk_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Generate a chart showing risk metrics.

    Args:
        risk_data: Dict containing risk metrics

    Returns:
        Dict with chart path and metadata
    """
    try:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14, 6))

        # Volatility comparison
        tickers = ['SPY', 'QQQ', 'IWM', 'DIA']
        volatilities = [15, 18, 22, 14]
        ax1.barh(tickers, volatilities, color='#E63946', alpha=0.7)
        ax1.set_xlabel('Volatility (%)', fontsize=12)
        ax1.set_title('Volatility Comparison', fontsize=14, fontweight='bold')
        ax1.grid(True, alpha=0.3, axis='x')

        # Risk categories
        categories = ['Market Risk', 'Credit Risk', 'Liquidity Risk', 'Operational Risk']
        scores = [7, 5, 4, 6]
        colors_risk = ['#E63946', '#F77F00', '#06A77D', '#457B9D']
        ax2.pie(scores, labels=categories, autopct='%1.1f%%', colors=colors_risk,
                startangle=90)
        ax2.set_title('Risk Distribution', fontsize=14, fontweight='bold')

        plt.tight_layout()

        # Save chart
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"risk_metrics_{timestamp}.png"
        filepath = os.path.join(OUTPUT_DIR, filename)
        plt.savefig(filepath, dpi=300, bbox_inches='tight')
        plt.close()

        logger.info(f"Generated risk metrics chart: {filepath}")

        return {
            "success": True,
            "chart_type": "risk_metrics",
            "filepath": filepath,
            "description": "Risk metrics visualization"
        }
    except Exception as e:
        logger.error(f"Error generating risk metrics chart: {e}")
        return {"success": False, "error": str(e)}
