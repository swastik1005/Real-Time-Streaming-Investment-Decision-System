"""ASGI entry point: ``uvicorn services.api.asgi:app``."""

from __future__ import annotations

import logging

from services.api.app import create_app
from services.config import get_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
)

app = create_app(get_settings())
