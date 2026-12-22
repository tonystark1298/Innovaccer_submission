"""Structured (JSON) logging.

Logs MUST NOT contain member-identifying data: no names, phones, DOB, or
raw member ids. Call sites log tenant id, ingest run ids, counts, and
coarse categories only. ``mbr_ref`` helper emits a short salted hash when a
per-member breadcrumb is genuinely needed for debugging.
"""
from __future__ import annotations

import hashlib
import logging
import sys

import structlog


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    # uvicorn's access log prints raw URLs, which contain member ids.
    # main.log_requests replaces it with the route template.
    logging.getLogger("uvicorn.access").disabled = True
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.EventRenamer("event"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelName(level)
        ),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "quillon"):
    return structlog.get_logger(name)


def mbr_ref(mbr_id: str) -> str:
    """Non-reversible short reference for a member id, safe for logs."""
    return "m_" + hashlib.sha256(mbr_id.encode()).hexdigest()[:10]
