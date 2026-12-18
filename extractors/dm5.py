import re
from typing import Dict, List, Optional, Any
from urllib.parse import urlparse, urljoin
import requests
from bs4 import BeautifulSoup
from .base import BaseExtractor


def _unpack_dean_edwards(packed: str) -> str:
    """Unpack Dean Edwards eval(function(p,a,c,k,e,d)...) obfuscated JS."""
    m = re.search(
        r"eval\(function\(p,a,c,k,e,d\)\{.*?\}\('(.*?)',(\d+),(\d+),'(.*?)'\.split\('\|'\),0,\{\}\)\)",
        packed,
        re.S,
    )
    if not m:
        return ""
    p, a, c, k = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4).split("|")
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"

    def encode(num: int) -> str:
        prefix = "" if num < a else encode(num // a)
        rem = num % a
        suffix = chr(rem + 29) if rem > 35 else alphabet[rem]
        return prefix + suffix

    lookup = {encode(i): (k[i] if i < len(k) and k[i] else encode(i)) for i in range(c - 1, -1, -1)}
    return re.sub(r"\b\w+\b", lambda match: lookup.get(match.group(0), match.group(0)), p)


class DM5Extractor(BaseExtractor):
    """Dedicated extractor for DM5-powered readers (FanFox / MangaFox & MangaHere)."""

    engine_id: str = "dm5"
    name: str = "DM5 (MangaFox / MangaHere)"

    def can_handle(self, soup: BeautifulSoup, url: str, html: str) -> bool:
        lower_url = url.lower()
        return any(host in lower_url for host in ("fanfox.net", "mangafox.", "mangahere.cc", "mangahere.org"))

    def extract_series_info(self, soup: BeautifulSoup, url: str, html: str) -> Dict[str, Any]:
        info = super().extract_series_info(soup, url, html)
        title_el = soup.select_one(".detail-info-right-title-font, .reader-header-title-1 a")
        if title_el and title_el.get_text(strip=True):
            info["title"] = title_el.get_text(strip=True)
        cover_el = soup.select_one("img.detail-info-cover-img")
        if cover_el and (cover_el.get("src") or cover_el.get("data-src")):
            info["cover_url"] = cover_el.get("src") or cover_el.get("data-src")
        return info

    def extract_pages(self, soup: BeautifulSoup, url: str, html: str) -> List[str]:
        cid_match = re.search(r"chapterid\s*=\s*(\d+)", html)
        cnt_match = re.search(r"imagecount\s*=\s*(\d+)", html)
        if not cid_match or not cnt_match:
            return super().extract_pages(soup, url, html)

        cid = cid_match.group(1)
        image_count = int(cnt_match.group(1))
        if image_count <= 0:
            return []

        unpacked = _unpack_dean_edwards(html)
        key = ""
        m_g = re.search(r"guidkey=([^;]+);", unpacked)
        if m_g:
            cleaned = m_g.group(1).replace("\\'", "'")
            key = "".join(re.findall(r"'([^']*)'", cleaned))

        parsed = urlparse(url)
        base_dir = url.rsplit("/", 1)[0]
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Referer": url,
            "X-Requested-With": "XMLHttpRequest",
        }

        pages: List[str] = []
        seen = set()
        page = 1
        while page <= image_count and len(pages) < image_count:
            api_url = f"{base_dir}/chapterfun.ashx?cid={cid}&page={page}&key={key}"
            try:
                r = requests.get(api_url, headers=headers, timeout=12)
                if r.status_code != 200 or not r.text:
                    break
                u = _unpack_dean_edwards(r.text)
                if not u:
                    break
                pix_m = re.search(r'var\s+pix\s*=\s*"([^"]+)"', u)
                pval_m = re.search(r'var\s+pvalue\s*=\s*\[([^\]]+)\]', u)
                if not pix_m or not pval_m:
                    break
                pix = pix_m.group(1).rstrip("/")
                pvals = re.findall(r'"([^"]+)"', pval_m.group(1))
                if not pvals:
                    break
                for pv in pvals:
                    if pv.startswith("//"):
                        full = f"{parsed.scheme}:{pv}"
                    elif pv.startswith("http"):
                        full = pv
                    else:
                        rel = pv if pv.startswith("/") else f"/{pv}"
                        full = f"{pix}{rel}"
                        if full.startswith("//"):
                            full = f"{parsed.scheme}:{full}"
                    if full not in seen and "images/war.jpg" not in full:
                        seen.add(full)
                        pages.append(full)
                page += max(1, len(pvals))
            except Exception:
                break

        return pages

    def extract_next_chapter(self, soup: BeautifulSoup, current_url: str) -> Optional[str]:
        cand = soup.select_one("a.chapter-next, a[title*='Next Chapter']")
        if cand and cand.get("href"):
            return urljoin(current_url, cand["href"].strip())
        return None
