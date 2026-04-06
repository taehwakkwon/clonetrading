"""Scraper registry — maps source type to scraper class."""

from __future__ import annotations

from pathlib import Path

from ct.ingest.base import BaseScraper

_REGISTRY: dict[str, type[BaseScraper]] = {}


def register(source_type: str):
    """Decorator to register a scraper class for a source type."""

    def wrapper(cls: type[BaseScraper]):
        _REGISTRY[source_type] = cls
        return cls

    return wrapper


def get_scraper(source_config: dict, wiki_dir: Path) -> BaseScraper:
    """Create a scraper instance for the given source config."""
    stype = source_config["type"]

    # Lazy import to register scrapers
    _ensure_loaded()

    if stype not in _REGISTRY:
        raise ValueError(f"Unknown source type: {stype}. Available: {list(_REGISTRY.keys())}")

    return _REGISTRY[stype](source_config, wiki_dir)


_loaded = False


def _ensure_loaded() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True

    # Import all scraper modules to trigger @register decorators
    import ct.ingest.youtube  # noqa: F401
    import ct.ingest.naver_blog  # noqa: F401
    import ct.ingest.notion  # noqa: F401
    import ct.ingest.tradingview  # noqa: F401
    import ct.ingest.local_md  # noqa: F401
    import ct.ingest.sqlite_db  # noqa: F401
