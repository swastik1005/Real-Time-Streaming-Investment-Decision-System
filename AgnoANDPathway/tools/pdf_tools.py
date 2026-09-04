#!/usr/bin/env python3
"""
PDF generation tools for creating the final investment research report.
"""

import os
import logging
from typing import Dict, Any, List
from datetime import datetime
from reportlab.lib.pagesizes import letter, A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, PageBreak, Table, TableStyle
from reportlab.lib import colors
from agno.tools import tool

logger = logging.getLogger(__name__)

# Create output directory
OUTPUT_DIR = "./output/reports"
os.makedirs(OUTPUT_DIR, exist_ok=True)


class PDFReportBuilder:
    """Helper class to build PDF reports section by section."""

    def __init__(self, filename: str, title: str):
        self.filepath = os.path.join(OUTPUT_DIR, filename)
        self.doc = SimpleDocTemplate(self.filepath, pagesize=letter,
                                    rightMargin=72, leftMargin=72,
                                    topMargin=72, bottomMargin=18)
        self.story = []
        self.styles = getSampleStyleSheet()
        self.title = title

        # Custom styles
        self.styles.add(ParagraphStyle(
            name='CustomTitle',
            parent=self.styles['Heading1'],
            fontSize=24,
            textColor=colors.HexColor('#1a1a1a'),
            spaceAfter=30,
            alignment=TA_CENTER,
            fontName='Helvetica-Bold'
        ))

        self.styles.add(ParagraphStyle(
            name='SectionHeader',
            parent=self.styles['Heading2'],
            fontSize=16,
            textColor=colors.HexColor('#2E86AB'),
            spaceAfter=12,
            spaceBefore=12,
            fontName='Helvetica-Bold'
        ))

        self.styles.add(ParagraphStyle(
            name='BodyText',
            parent=self.styles['Normal'],
            fontSize=11,
            alignment=TA_JUSTIFY,
            spaceAfter=12
        ))

    def add_title_page(self):
        """Add title page to the report."""
        self.story.append(Spacer(1, 2*inch))
        title = Paragraph(self.title, self.styles['CustomTitle'])
        self.story.append(title)
        self.story.append(Spacer(1, 0.5*inch))

        subtitle = Paragraph(f"Generated on {datetime.now().strftime('%B %d, %Y')}",
                           self.styles['Normal'])
        subtitle.alignment = TA_CENTER
        self.story.append(subtitle)
        self.story.append(PageBreak())

    def add_section(self, title: str, content: str):
        """Add a section with title and content."""
        section_title = Paragraph(title, self.styles['SectionHeader'])
        self.story.append(section_title)
        self.story.append(Spacer(1, 0.2*inch))

        # Split content into paragraphs
        paragraphs = content.split('\n\n')
        for para in paragraphs:
            if para.strip():
                p = Paragraph(para.strip(), self.styles['BodyText'])
                self.story.append(p)

        self.story.append(Spacer(1, 0.3*inch))

    def add_bullet_points(self, title: str, points: List[str]):
        """Add a section with bullet points."""
        section_title = Paragraph(title, self.styles['SectionHeader'])
        self.story.append(section_title)
        self.story.append(Spacer(1, 0.2*inch))

        for point in points:
            bullet = Paragraph(f"• {point}", self.styles['BodyText'])
            self.story.append(bullet)

        self.story.append(Spacer(1, 0.3*inch))

    def add_image(self, image_path: str, caption: str = None, width: float = 6*inch):
        """Add an image to the report."""
        if os.path.exists(image_path):
            try:
                img = Image(image_path, width=width)
                self.story.append(img)

                if caption:
                    cap = Paragraph(f"<i>{caption}</i>", self.styles['Normal'])
                    cap.alignment = TA_CENTER
                    self.story.append(cap)

                self.story.append(Spacer(1, 0.3*inch))
            except Exception as e:
                logger.error(f"Error adding image {image_path}: {e}")

    def add_table(self, title: str, data: List[List[str]]):
        """Add a table to the report."""
        section_title = Paragraph(title, self.styles['SectionHeader'])
        self.story.append(section_title)
        self.story.append(Spacer(1, 0.2*inch))

        table = Table(data)
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2E86AB')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 12),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
            ('BACKGROUND', (0, 1), (-1, -1), colors.beige),
            ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ]))

        self.story.append(table)
        self.story.append(Spacer(1, 0.3*inch))

    def build(self):
        """Build the PDF document."""
        try:
            self.doc.build(self.story)
            logger.info(f"PDF report generated: {self.filepath}")
            return self.filepath
        except Exception as e:
            logger.error(f"Error building PDF: {e}")
            raise


@tool
def create_investment_report_pdf(
    report_data: Dict[str, Any],
    charts: List[Dict[str, str]] = None
) -> Dict[str, Any]:
    """
    Create a comprehensive investment research PDF report.

    Args:
        report_data: Dictionary containing all sections of the report
        charts: List of chart dictionaries with 'filepath' and 'caption'

    Returns:
        Dict with PDF filepath and metadata
    """
    try:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"Investment_Research_Report_{timestamp}.pdf"

        # Initialize PDF builder
        builder = PDFReportBuilder(
            filename=filename,
            title="Investment Research Report"
        )

        # Add title page
        builder.add_title_page()

        # Executive Summary
        if 'executive_summary' in report_data:
            builder.add_section("Executive Summary", report_data['executive_summary'])

        # Market Overview
        if 'market_overview' in report_data:
            builder.add_section("Market Overview", report_data['market_overview'])

        # Fundamental Analysis
        if 'fundamental_analysis' in report_data:
            builder.add_section("Fundamental Analysis", report_data['fundamental_analysis'])

        # Add charts if provided
        if charts:
            builder.story.append(PageBreak())
            builder.add_section("Visual Analysis", "")
            for chart in charts:
                if 'filepath' in chart and os.path.exists(chart['filepath']):
                    caption = chart.get('caption', chart.get('description', ''))
                    builder.add_image(chart['filepath'], caption)

        # Earnings Analysis
        if 'earnings_analysis' in report_data:
            builder.add_section("Earnings & Management Insights", report_data['earnings_analysis'])

        # Risk Analysis
        if 'risk_analysis' in report_data:
            builder.add_section("Risk & Macro Environment", report_data['risk_analysis'])

        # Key Findings
        if 'key_findings' in report_data and isinstance(report_data['key_findings'], list):
            builder.add_bullet_points("Key Findings", report_data['key_findings'])

        # Recommendations
        if 'recommendations' in report_data and isinstance(report_data['recommendations'], list):
            builder.add_bullet_points("Investment Recommendations", report_data['recommendations'])

        # Build PDF
        pdf_path = builder.build()

        return {
            "success": True,
            "filepath": pdf_path,
            "filename": filename,
            "generated_at": datetime.now().isoformat(),
            "sections_included": list(report_data.keys())
        }

    except Exception as e:
        logger.error(f"Error creating PDF report: {e}")
        return {"success": False, "error": str(e)}


@tool
def add_section_to_report(
    section_name: str,
    content: str,
    section_type: str = "text"
) -> Dict[str, Any]:
    """
    Helper tool to format a section for the PDF report.

    Args:
        section_name: Name of the section
        content: Content for the section
        section_type: Type of section (text, bullet_points, table)

    Returns:
        Formatted section dictionary
    """
    return {
        "section_name": section_name,
        "content": content,
        "type": section_type,
        "timestamp": datetime.now().isoformat()
    }
