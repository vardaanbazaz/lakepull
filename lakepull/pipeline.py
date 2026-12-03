import logging

from lakepull import http, sources
from lakepull.config import Config
from lakepull.load import Loaded, upsert
from lakepull.transform import transform

logger = logging.getLogger(__name__)


def run(source_name: str, cfg: Config, pages: int | None = None) -> Loaded:
    src = sources.get(source_name)
    pages = pages if pages is not None else cfg.default_pages
    session = http.make_session(cfg.max_retries)
    raw = src.fetch(session, pages, cfg.timeout)
    result = transform(raw, src.COLUMNS)
    logger.info("fetched %d, kept %d", len(raw), len(result.rows))
    if not result.rows:
        logger.warning("no usable rows fetched; nothing written")
        return Loaded(0, 0, None)
    return upsert(cfg.db_path, cfg.lake_dir, src.NAME, src.TABLE, src.COLUMNS, result.rows)
