from __future__ import annotations

import logging
from pathlib import Path

from app.compare.json_compare import list_record_oss_rels, load_task_records
from app.config import settings
from app.services.json_lanes import oss_url
from app.services.private_http import https_content_length

logger = logging.getLogger(__name__)


def measure_pair(online_path: Path, offline_path: Path, *, local_only=False) -> int:
    sizes = [path.stat().st_size for path in (online_path, offline_path) if path.exists()]
    peak = max(sizes) if sizes else 0
    if local_only:
        cache = online_path.parent / "oss-cache"
        return max([peak] + [path.stat().st_size for path in cache.rglob("*.json") if path.is_file()])
    if peak > int(settings.json_lane_reject_bytes) or peak > int(settings.json_lane_large_bytes):
        return peak
    for side, path in (("online", online_path), ("offline", offline_path)):
        if not path.exists():
            continue
        try:
            rels = list_record_oss_rels(load_task_records(path))
        except (OSError, ValueError):
            logger.warning("skip oss length scan: %s", path, exc_info=True)
            continue
        for rel in rels:
            try:
                length = https_content_length(oss_url(side, rel))
            except (OSError, TimeoutError, ValueError):
                logger.warning("oss content-length failed side=%s rel=%s", side, rel, exc_info=True)
                continue
            if length:
                peak = max(peak, int(length))
                if peak > int(settings.json_lane_reject_bytes):
                    return peak
    return peak
