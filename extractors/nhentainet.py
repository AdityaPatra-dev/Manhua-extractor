import re
from typing import Dict, List, Optional, Any
import requests
from bs4 import BeautifulSoup
from .base import BaseExtractor

API_HEADERS = {
    "User-Agent": "ManhuaExtractor/1.0",
    "Accept": "application/json",
}


class NHentaiNetExtractor(BaseExtractor):
    """Dedicated extractor for nhentai.net using the official v2 REST API."""

    engine_id: str = "nhentainet"
    name: str = "nHentai.net"

    def can_handle(self, soup: BeautifulSoup, url: str, html: str) -> bool:
        return "nhentai.net" in url.lower()

    def _extract_gallery_id(self, url: str) -> Optional[str]:
        m = re.search(r"/(?:g|galleries)/(\d+)", url)
        return m.group(1) if m else None

    def extract_series_info(self, soup: BeautifulSoup, url: str, html: str) -> Dict[str, Any]:
        info = super().extract_series_info(soup, url, html)
        gid = self._extract_gallery_id(url)
        if not gid:
            return info
        info["slug"] = f"nhentainet-{gid}"
        try:
            r = requests.get(f"https://nhentai.net/api/v2/galleries/{gid}", headers=API_HEADERS, timeout=12)
            if r.status_code == 200:
                d = r.json()
                t = d.get("title") or {}
                info["title"] = t.get("english") or t.get("pretty") or t.get("japanese") or info.get("title")
                cov = d.get("cover") or {}
                if cov.get("path"):
                    info["cover_url"] = f"https://t.nhentai.net/{cov['path'].lstrip('/')}"
        except Exception:
            pass
        return info

    def extract_chapter_list(self, soup: BeautifulSoup, url: str, html: str) -> List[Dict[str, Any]]:
        return []

    def extract_pages(self, soup: BeautifulSoup, url: str, html: str) -> List[str]:
        gid = self._extract_gallery_id(url)
        if not gid:
            return []
        try:
            r = requests.get(f"https://nhentai.net/api/v2/galleries/{gid}", headers=API_HEADERS, timeout=15)
            if r.status_code != 200:
                return []
            d = r.json()
            pages = d.get("pages") or []
            return [
                f"https://i.nhentai.net/{p['path'].lstrip('/')}"
                for p in pages
                if isinstance(p, dict) and p.get("path")
            ]
        except Exception:
            return []

    def extract_next_chapter(self, soup: BeautifulSoup, current_url: str) -> Optional[str]:
        return None
