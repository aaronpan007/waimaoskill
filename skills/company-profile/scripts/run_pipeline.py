#!/usr/bin/env python3
"""Beta2 company profile pipeline — standalone data collection script.

Implements the full beta2 flow:
  1. Domain resolver (try 4 URL variants)
  2. Page discovery (homepage links + sitemap + Serper)
  3. Page classification & scoring (13 categories)
  4. Page fetching (requests + Playwright fallback)
  5. Content cleaning (noise removal, headings, image alt)
  6. Contact extraction (emails, phones, social, address, WhatsApp)
  7. Evidence pack building (structured text for AI analysis)
  8. Completeness scoring (10 dimensions, 0-100)

No backend dependencies — only uses requests, beautifulsoup4, and optionally playwright.

Usage:
    python run_pipeline.py --url "https://example.com" --output "sources/evidence.md"
    python run_pipeline.py --url "https://example.com" --output "sources/evidence.md" --json "sources/evidence.json"
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, asdict
from pathlib import Path
from urllib.parse import urlparse, urljoin

# ---------------------------------------------------------------------------
# Dependency detection
# ---------------------------------------------------------------------------
HAS_BS4 = False
HAS_PLAYWRIGHT = False

try:
    from bs4 import BeautifulSoup, Comment, XMLParsedAsHTMLWarning
    import warnings as _warnings
    _warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    HAS_BS4 = True
except ImportError:
    pass

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    pass

if not HAS_BS4:
    print("[ERROR] beautifulsoup4 is required. Install: pip install beautifulsoup4", file=sys.stderr)
    sys.exit(1)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

_TIMEOUT = 10
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
_UA_BOT = "Mozilla/5.0 (compatible; Bot/1.0)"

# ===========================================================================
# 1. Domain resolver
# ===========================================================================

@dataclass
class ResolvedDomain:
    domain: str
    base_url: str
    url_variants: list[str] = field(default_factory=list)
    access_status: str = "unknown"


def _bare_domain(url: str) -> str:
    try:
        parsed = urlparse(url)
        domain = (parsed.hostname or parsed.netloc or "").lower()
        if domain.startswith("www."):
            domain = domain[4:]
        return domain or ""
    except Exception:
        return ""


def _generate_variants(domain: str) -> list[str]:
    return [
        f"https://{domain}",
        f"https://www.{domain}",
        f"http://{domain}",
        f"http://www.{domain}",
    ]


def _classify_error(exc: Exception) -> str:
    msg = str(exc).lower()
    if "timeout" in msg or "timed out" in msg:
        return "timeout"
    if "ssl" in msg or "certificate" in msg:
        return "ssl_error"
    if any(code in msg for code in ("502", "503", "504")):
        return "502"
    if "403" in msg or "forbidden" in msg:
        return "blocked"
    return "unknown"


def resolve_domain(url: str) -> ResolvedDomain:
    """Resolve domain: try 4 URL variants, return first accessible."""
    import requests
    bare = _bare_domain(url)
    if not bare:
        return ResolvedDomain(domain="", base_url="", access_status="unknown")

    variants = _generate_variants(bare)

    for variant in variants:
        try:
            resp = requests.get(
                variant,
                headers={"User-Agent": _UA_BOT},
                timeout=_TIMEOUT,
                allow_redirects=True,
            )
            if resp.status_code >= 500:
                return ResolvedDomain(
                    domain=bare, base_url=variant, url_variants=variants,
                    access_status="502" if resp.status_code in (502, 503, 504) else "blocked",
                )
            if resp.status_code == 403:
                return ResolvedDomain(
                    domain=bare, base_url=variant, url_variants=variants, access_status="blocked",
                )
            if resp.status_code >= 400:
                continue
            if len(resp.content or b"") < 100:
                return ResolvedDomain(
                    domain=bare, base_url=variant, url_variants=variants, access_status="no_content",
                )
            return ResolvedDomain(
                domain=bare, base_url=resp.url, url_variants=variants, access_status="ok",
            )
        except requests.Timeout:
            continue
        except Exception:
            continue

    # HEAD fallback
    for variant in variants[:2]:
        try:
            resp = requests.head(
                variant, headers={"User-Agent": _UA_BOT},
                timeout=5, allow_redirects=True,
            )
            if resp.status_code < 400:
                return ResolvedDomain(
                    domain=bare, base_url=resp.url, url_variants=variants, access_status="unstable",
                )
        except Exception:
            continue

    return ResolvedDomain(
        domain=bare, base_url=variants[0], url_variants=variants, access_status="timeout",
    )


# ===========================================================================
# 2. Page discovery
# ===========================================================================

@dataclass
class DiscoveredPage:
    url: str
    title: str = ""
    link_text: str = ""
    source: str = "unknown"


def _normalize_url(url: str) -> str:
    url = url.strip().split("#")[0].rstrip("/")
    if not urlparse(url).scheme:
        url = f"https://{url}"
    return url


def _is_same_domain(url: str, domain: str) -> bool:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    if hostname.startswith("www."):
        hostname = hostname[4:]
    d = domain.lower()
    if d.startswith("www."):
        d = d[4:]
    return hostname == d or hostname.endswith("." + d)


def _extract_homepage_links(base_url: str, html: str, domain: str) -> list[DiscoveredPage]:
    pages = []
    try:
        soup = BeautifulSoup(html, "html.parser")
        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"]
            text = (a_tag.get_text() or "").strip()[:100]
            full_url = urljoin(base_url, href)
            normalized = _normalize_url(full_url)
            if not _is_same_domain(normalized, domain):
                continue
            if normalized == _normalize_url(base_url):
                continue
            if any(ext in normalized.lower() for ext in (".jpg", ".png", ".gif", ".pdf", ".zip")):
                continue
            pages.append(DiscoveredPage(url=normalized, link_text=text, source="homepage"))
    except Exception:
        pass
    return pages


def _is_xml_sitemap(url: str) -> bool:
    """Check if URL is likely an XML sitemap (not a regular page)."""
    path = urlparse(url).path.lower()
    return path.endswith(".xml") or "sitemap" in path


def _fetch_sitemap_pages(base_url: str, domain: str) -> list[DiscoveredPage]:
    import requests
    pages = []
    sitemap_url = f"{base_url.rstrip('/')}/sitemap.xml"
    try:
        resp = requests.get(sitemap_url, headers={"User-Agent": _UA_BOT}, timeout=8, allow_redirects=True)
        if resp.status_code != 200:
            return pages
        soup = BeautifulSoup(resp.text, "html.parser")
        for loc in soup.find_all("loc"):
            text = loc.get_text(strip=True)
            normalized = _normalize_url(text)
            # Skip XML sitemap URLs (e.g., product-sitemap.xml, post-sitemap.xml)
            if _is_xml_sitemap(normalized):
                continue
            if _is_same_domain(normalized, domain):
                pages.append(DiscoveredPage(url=normalized, source="sitemap"))
    except Exception:
        pass
    return pages[:50]


def _serper_site_search(domain: str, api_key: str, queries: list[str]) -> list[DiscoveredPage]:
    """Run Serper site: queries."""
    import requests
    pages = []
    if not api_key:
        return pages
    for query in queries:
        try:
            resp = requests.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                json={"q": f"site:{domain} {query}", "num": 5},
                timeout=15,
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            for organic in data.get("organic", []):
                url = _normalize_url(organic.get("link", ""))
                title = organic.get("title", "")
                if _is_same_domain(url, domain):
                    pages.append(DiscoveredPage(url=url, title=title, source="serper"))
        except Exception:
            continue
    return pages


_BASE_SERPER_QUERIES = [
    "about OR company",
    "products OR services",
    "projects OR cases OR portfolio",
    "contact",
    "certificate OR certification OR download OR brochure",
]

_SUPPLEMENT_QUERIES = {
    "about": "about us OR company profile OR who we are",
    "products": "products catalog OR product list",
    "services": "services OR solutions",
    "projects": "projects OR case studies OR portfolio",
    "cases": "case studies OR success stories OR references",
    "certificates": "certificate OR ISO OR CE certification",
    "downloads": "download OR brochure OR catalog",
    "contact": "contact us OR inquiry OR get in touch",
    "factory": "factory OR production OR manufacturing facility",
    "quality": "quality control OR quality assurance",
}


def discover_pages(base_url: str, domain: str, html: str, serper_api_key: str = "") -> list[DiscoveredPage]:
    """Three-phase page discovery."""
    # Phase 1
    homepage_pages = _extract_homepage_links(base_url, html, domain)
    sitemap_pages = _fetch_sitemap_pages(base_url, domain)
    serper_pages = _serper_site_search(domain, serper_api_key, _BASE_SERPER_QUERIES)

    logger.info("Phase 1: %d homepage links, %d sitemap, %d Serper pages",
                len(homepage_pages), len(sitemap_pages), len(serper_pages))

    all_pages = homepage_pages + sitemap_pages + serper_pages

    # Dedup
    seen_urls: set[str] = set()
    deduped: list[DiscoveredPage] = []
    for page in all_pages:
        norm = _normalize_url(page.url)
        if norm in seen_urls:
            continue
        seen_urls.add(norm)
        deduped.append(page)

    # Check missing high-value categories
    found_categories: set[str] = set()
    for page in deduped:
        found_categories.add(classify_url(page.url, page.link_text))

    high_value = ["about", "products", "services", "projects", "cases", "certificates",
                  "downloads", "contact", "factory", "quality"]
    missing = [cat for cat in high_value if cat not in found_categories]

    # Phase 2: supplement queries
    if missing and serper_api_key:
        supplement_queries = [_SUPPLEMENT_QUERIES[cat] for cat in missing[:6] if cat in _SUPPLEMENT_QUERIES]
        if supplement_queries:
            supplement_pages = _serper_site_search(domain, serper_api_key, supplement_queries)
            logger.info("Phase 2: %d supplement pages", len(supplement_pages))
            for page in supplement_pages:
                norm = _normalize_url(page.url)
                if norm not in seen_urls:
                    seen_urls.add(norm)
                    deduped.append(page)

    return deduped


# ===========================================================================
# 3. Page classification & scoring
# ===========================================================================

_URL_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("homepage", re.compile(r"^/?(?:index\.html?)?$", re.I)),
    ("contact", re.compile(r"(?:contact|contact-us|get-in-touch|inquiry|enquiry|support)", re.I)),
    ("about", re.compile(r"(?:about|about-us|company|who-we-are|profile|corporate)", re.I)),
    ("products", re.compile(r"(?:products?|product-category|product-detail|catalogue?)", re.I)),
    ("services", re.compile(r"(?:services?|solutions?)", re.I)),
    ("projects", re.compile(r"(?:projects?|portfolio|applications|gallery)", re.I)),
    ("cases", re.compile(r"(?:cases?|case-studies|success-stories?|references?|clients?)", re.I)),
    ("certificates", re.compile(r"(?:certificate|certification|iso|ce-mark|quality-assurance)", re.I)),
    ("downloads", re.compile(r"(?:download|brochure|resource|document|media-center)", re.I)),
    ("factory", re.compile(r"(?:factory|production|manufacturing|facility|workshop|plant)", re.I)),
    ("quality", re.compile(r"(?:quality|testing|inspection|laboratory|lab-)", re.I)),
    ("team", re.compile(r"(?:team|leadership|management|about-team|our-people)", re.I)),
    ("news", re.compile(r"(?:news|press|event|announcement|media)", re.I)),
    ("blog", re.compile(r"(?:blog|article|post|insight)", re.I)),
]

_LINK_TEXT_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("about", re.compile(r"(?:about|关于我们|会社概要|회사소개|qui.+sommes)", re.I)),
    ("contact", re.compile(r"(?:contact|联系我们|お問い合わせ|문의|contac)", re.I)),
    ("products", re.compile(r"(?:products?|产品|製品|제품)", re.I)),
    ("services", re.compile(r"(?:services?|服务|서비스)", re.I)),
]

_LOW_VALUE_PATTERNS = [
    (re.compile(r"/tag[s/-]", re.I), -6),
    (re.compile(r"[\?&]page=\d", re.I), -5),
    (re.compile(r"(?:login|register|cart|checkout|privacy|terms|sitemap)", re.I), -10),
]

_CATEGORY_SCORES: dict[str, float] = {
    "products": 12, "cases": 12, "projects": 12,
    "certificates": 11, "services": 10, "downloads": 10,
    "about": 8, "factory": 8, "quality": 8,
    "contact": 6, "homepage": 5, "team": 3,
    "news": -2, "blog": -3, "other": 0,
}

_DIVERSITY_GROUPS: dict[str, list[str]] = {
    "about": ["about", "team"],
    "products_services": ["products", "services"],
    "projects_cases": ["projects", "cases"],
    "certificates_downloads": ["certificates", "downloads"],
    "contact": ["contact"],
    "factory_quality": ["factory", "quality"],
}


def classify_url(url: str, link_text: str = "") -> str:
    path = urlparse(url).path or ""
    for cat, pattern in _URL_PATTERNS:
        if pattern.search(path):
            return cat
    for cat, pattern in _LINK_TEXT_PATTERNS:
        if link_text and pattern.search(link_text):
            return cat
    return "other"


def score_page(page_url: str, page_title: str, seen_urls: set[str], seen_titles: set[str]) -> float:
    cat = classify_url(page_url)
    score = _CATEGORY_SCORES.get(cat, 0)
    for pattern, penalty in _LOW_VALUE_PATTERNS:
        if pattern.search(page_url):
            score += penalty
    normalized = page_url.split("#")[0].rstrip("/")
    if normalized in seen_urls:
        score -= 8
    if page_title and page_title.lower().strip() in seen_titles:
        score -= 8
    return score


def select_pages(pages: list[dict], max_default: int = 8, hard_max: int = 12) -> list[dict]:
    """Select high-value pages ensuring diversity."""
    if not pages:
        return []
    sorted_pages = sorted(pages, key=lambda p: p.get("score", 0), reverse=True)

    selected: list[dict] = []
    covered_groups: set[str] = set()

    # First pass: diversity
    for page in sorted_pages:
        if len(selected) >= max_default:
            break
        cat = page.get("category", "other")
        for group_name, group_cats in _DIVERSITY_GROUPS.items():
            if group_name in covered_groups:
                continue
            if cat in group_cats:
                selected.append(page)
                covered_groups.add(group_name)
                break

    # Second pass: fill by score
    for page in sorted_pages:
        if len(selected) >= max_default:
            break
        if page not in selected:
            selected.append(page)

    # Third pass: up to hard_max
    if len(selected) < hard_max:
        for page in sorted_pages:
            if len(selected) >= hard_max:
                break
            if page not in selected:
                selected.append(page)

    return selected


# ===========================================================================
# 4. Page fetching
# ===========================================================================

@dataclass
class PageContent:
    url: str
    title: str = ""
    html: str = ""
    status: int = 0
    fetch_method: str = "unknown"  # lightweight | playwright
    error: str = ""


def fetch_page_lightweight(url: str, timeout: int = 12) -> PageContent:
    """Fetch a page using requests."""
    import requests
    try:
        resp = requests.get(
            url, headers={"User-Agent": _UA},
            timeout=timeout, allow_redirects=True,
        )
        return PageContent(
            url=resp.url, html=resp.text or "", status=resp.status_code,
            fetch_method="lightweight",
        )
    except requests.Timeout:
        return PageContent(url=url, status=0, fetch_method="lightweight", error="timeout")
    except Exception as exc:
        return PageContent(url=url, status=0, fetch_method="lightweight", error=str(exc)[:200])


def should_use_playwright(content: PageContent) -> bool:
    """Check if lightweight fetch produced usable content."""
    if content.error or content.status >= 400:
        return True
    html = content.html
    if not html or len(html) < 200:
        return True
    lower = html.lower()
    js_markers = ["loading...", "please enable javascript", "javascript is required",
                   "enable js", "require javascript", "enable javascript"]
    if any(marker in lower for marker in js_markers):
        return True
    try:
        soup = BeautifulSoup(html, "html.parser")
        body = soup.find("body")
        if body:
            body_text = body.get_text(strip=True)
            if len(body_text) < 200:
                return True
            if body_text[:50].lower().startswith("loading"):
                return True
            main = soup.find("main") or soup.find("article") or soup.find(
                id=re.compile(r"content|main", re.I))
            if main:
                main_text = main.get_text(strip=True)
                if len(main_text) < 200 and len(html) > 10000:
                    return True
    except Exception:
        pass
    return False


def _fetch_playwright_single(url: str, timeout_s: int = 10) -> PageContent:
    """Fetch a page using Playwright (sync)."""
    if not HAS_PLAYWRIGHT:
        return PageContent(url=url, status=0, fetch_method="playwright", error="playwright not installed")
    try:
        launch_kwargs = {"headless": True}
        if sys.platform == "linux":
            try:
                if os.getuid() == 0:
                    launch_kwargs["args"] = ["--no-sandbox", "--disable-gpu"]
            except Exception:
                pass

        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(
                user_agent=_UA,
                viewport={"width": 1920, "height": 1080},
            )
            page = context.new_page()
            resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)

            if resp and resp.status >= 400:
                browser.close()
                return PageContent(url=url, status=resp.status, fetch_method="playwright",
                                   error=f"HTTP {resp.status}")

            html = page.evaluate("() => document.documentElement ? document.documentElement.innerHTML : ''")
            title = page.title()
            browser.close()
            return PageContent(url=url, title=title or "", html=html or "",
                               status=(resp.status if resp else 0), fetch_method="playwright")
    except Exception as exc:
        return PageContent(url=url, status=0, fetch_method="playwright", error=str(exc)[:200])


def _fetch_playwright_batch(urls: list[str], timeout_s: int = 10) -> list[PageContent]:
    """Fetch multiple URLs in a single browser instance."""
    if not HAS_PLAYWRIGHT:
        return [PageContent(url=u, status=0, fetch_method="playwright", error="playwright not installed")
                for u in urls]
    results: list[PageContent] = []
    try:
        launch_kwargs = {"headless": True}
        if sys.platform == "linux":
            try:
                if os.getuid() == 0:
                    launch_kwargs["args"] = ["--no-sandbox", "--disable-gpu"]
            except Exception:
                pass

        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(user_agent=_UA, viewport={"width": 1920, "height": 1080})
            for url in urls:
                try:
                    page = context.new_page()
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
                    status = resp.status if resp else 0
                    html = ""
                    title = ""
                    if resp and resp.status < 400:
                        page.wait_for_timeout(2000)
                        html = page.evaluate("() => document.documentElement ? document.documentElement.innerHTML : ''")
                        title = page.title()
                    page.close()
                    results.append(PageContent(url=url, title=title or "", html=html or "",
                                               status=status, fetch_method="playwright"))
                except Exception as exc:
                    results.append(PageContent(url=url, status=0, fetch_method="playwright",
                                               error=str(exc)[:200]))
                    try:
                        page.close()
                    except Exception:
                        pass
            context.close()
            browser.close()
    except Exception as exc:
        for url in urls:
            results.append(PageContent(url=url, status=0, fetch_method="playwright",
                                       error=f"Browser error: {str(exc)[:150]}"))
    return results


def fetch_page_with_fallback(url: str) -> PageContent:
    """Fetch with lightweight first, Playwright fallback."""
    content = fetch_page_lightweight(url)
    if should_use_playwright(content):
        logger.info("Lightweight insufficient for %s, trying Playwright", url[:80])
        pw_content = _fetch_playwright_single(url)
        if pw_content.html and not pw_content.error:
            return pw_content
        if not content.html:
            return pw_content
    return content


def fetch_pages(pages: list[dict], max_workers: int = 3) -> list[PageContent]:
    """Fetch multiple pages with smart strategy."""
    if not pages:
        return []

    urls = [p.get("url", "") for p in pages]

    # Probe first page to detect JS requirement
    probe_content = fetch_page_lightweight(urls[0])
    site_needs_js = should_use_playwright(probe_content)

    if site_needs_js:
        logger.info("Site requires JS rendering, using batch Playwright for %d pages", len(urls))
        results = _fetch_playwright_batch(urls)
        for i, result in enumerate(results):
            if i < len(pages):
                result.title = result.title or pages[i].get("title", "")
        return results

    # Static site — parallel requests with per-page PW fallback
    logger.info("Site is static, using parallel requests with per-page fallback")

    def _fetch_one(page_dict: dict) -> PageContent:
        url = page_dict.get("url", "")
        if not url:
            return PageContent(url="", error="empty_url")
        try:
            content = fetch_page_with_fallback(url)
            content.title = content.title or page_dict.get("title", "")
            return content
        except Exception as exc:
            return PageContent(url=url, error=str(exc)[:200])

    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_fetch_one, p): i for i, p in enumerate(pages)}
        ordered = [None] * len(pages)
        for future in as_completed(futures):
            idx = futures[future]
            try:
                ordered[idx] = future.result()
            except Exception as exc:
                ordered[idx] = PageContent(url=pages[idx].get("url", ""), error=str(exc)[:200])
        results = ordered
    return results


# ===========================================================================
# 5. Content cleaning
# ===========================================================================

REMOVE_TAGS = {"nav", "footer", "script", "style", "noscript", "iframe", "svg"}

REMOVE_CLASSES = [
    "cookie", "popup", "banner", "language", "newsletter",
    "modal", "overlay", "sidebar", "advertisement", "ads-",
    "social", "share", "chat-widget", "live-chat", "popup-",
    "gdpr", "consent", "floating", "sticky",
]

REMOVE_IDS = [
    "cookie", "popup", "modal", "newsletter", "sidebar",
    "advertisement", "social", "share", "chat", "gdpr",
]


@dataclass
class CleanedContent:
    title: str = ""
    headings: list[str] = field(default_factory=list)
    clean_text: str = ""
    meta_description: str = ""
    image_alt_texts: list[str] = field(default_factory=list)


def _has_noise_class(element) -> bool:
    if element.attrs is None:
        return False
    class_str = element.get("class", [])
    if isinstance(class_str, str):
        class_str = class_str.split()
    for cls in class_str:
        cls_lower = cls.lower()
        for noise in REMOVE_CLASSES:
            if noise in cls_lower:
                return True
    elem_id = element.get("id", "")
    if elem_id:
        id_lower = elem_id.lower()
        for noise in REMOVE_IDS:
            if noise in id_lower:
                return True
    return False


def clean_content(html: str, base_url: str = "") -> CleanedContent:
    """Clean HTML and extract structured content."""
    if not html:
        return CleanedContent()
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return CleanedContent()

    title = ""
    title_tag = soup.find("title")
    if title_tag:
        title = title_tag.get_text(strip=True)

    meta_desc = ""
    meta_tag = soup.find("meta", attrs={"name": "description"})
    if meta_tag and meta_tag.get("content"):
        meta_desc = meta_tag["content"].strip()

    for tag_name in REMOVE_TAGS:
        for tag in soup.find_all(tag_name):
            tag.decompose()

    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()

    for element in soup.find_all(True):
        if _has_noise_class(element):
            element.decompose()

    headings: list[str] = []
    for heading_tag in soup.find_all(["h1", "h2", "h3", "h4"]):
        text = heading_tag.get_text(strip=True)
        if text and len(text) < 200:
            headings.append(text)

    image_alt_texts: list[str] = []
    for img in soup.find_all("img"):
        alt = img.get("alt", "").strip()
        if alt and len(alt) > 15:
            image_alt_texts.append(alt)

    body = soup.find("body")
    if body:
        text = body.get_text(separator="\n", strip=True)
    else:
        text = soup.get_text(separator="\n", strip=True)

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    clean_text = "\n".join(lines)

    # Remove very long repeated lines
    if clean_text:
        line_counts: dict[str, int] = {}
        for line in clean_text.splitlines():
            line_counts[line] = line_counts.get(line, 0) + 1
        filtered = [line for line in clean_text.splitlines() if line_counts.get(line, 0) <= 3]
        clean_text = "\n".join(filtered)

    if image_alt_texts:
        alt_section = "\n## 项目/案例图片信息\n" + "\n".join(f"- {alt}" for alt in image_alt_texts)
        clean_text = clean_text + "\n" + alt_section

    return CleanedContent(
        title=title,
        headings=headings[:30],
        clean_text=clean_text[:15000],
        meta_description=meta_desc,
        image_alt_texts=image_alt_texts[:50],
    )


# ===========================================================================
# 6. Contact extraction
# ===========================================================================

EMAIL_PATTERN = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
PHONE_PATTERN = re.compile(
    r"(?:\+?\d{1,3}[\s\-.]?)?\(?\d{2,4}\)?[\s\-.]?\d{3,4}[\s\-.]?\d{3,4}"
)

BLOCKED_EMAILS = {
    "noreply", "no-reply", "admin@example", "test@", "example@",
    "webmaster@", "postmaster@", "abuse@", "spam@", "null@",
}
LOW_VALUE_EMAIL_PREFIXES = {
    "noreply", "no-reply", "do-not-reply", "donotreply", "example", "test",
    "privacy", "abuse", "spam", "webmaster", "postmaster", "info-request", "registrar",
}
PREFERRED_EMAIL_PREFIXES = (
    "sales", "export", "exports", "business", "bd", "commercial",
    "contact", "info", "office", "marketing",
)
SOCIAL_DOMAINS = {
    "facebook.com": "facebook", "instagram.com": "instagram",
    "youtube.com": "youtube", "youtu.be": "youtube",
    "linkedin.com": "linkedin", "x.com": "x",
    "twitter.com": "x", "tiktok.com": "tiktok", "pinterest.com": "pinterest",
}


@dataclass
class Contacts:
    emails: list[str] = field(default_factory=list)
    ranked_emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    social_links: dict[str, str] = field(default_factory=dict)
    addresses: list[str] = field(default_factory=list)
    whatsapp: str = ""
    wechat: str = ""
    skype: str = ""
    inquiry_form_url: str = ""
    pdf_links: list[str] = field(default_factory=list)
    catalog_links: list[str] = field(default_factory=list)


_ADDRESS_PATTERNS = [
    re.compile(
        r"[\w\s,.-]+(?:Street|St|Ave|Avenue|Blvd|Boulevard|Road|Rd|Drive|Dr|Suite|Ste|Floor|Fl|Lane|Ln|Way|Court|Ct|Place|Pl)\s*[\w\s,.-]{5,80}",
        re.I,
    ),
    re.compile(
        r"\d{1,5}\s+[\w\s,.-]{10,60}(?:China|USA|UK|Germany|Japan|India|Brazil|Australia|Canada|France|Italy|Spain|Korea|Vietnam|Thailand|Indonesia|Malaysia|Turkey|Mexico|Russia|South Africa|Philippines|UAE|Saudi Arabia)",
        re.I,
    ),
    re.compile(r"(?:No\.?|Building|Floor|Room|#)\s*[\d\w]+[\w\s,.\-]{5,60}", re.I),
]

_WHATSAPP_PATTERN = re.compile(
    r"(?:whatsapp|wa\.?me|wa\.?\s*/\s*)\s*:?\s*(?:\+?\s*(\d[\d\s\-.]{6,20})|([\d\s\-.]{8,20}))", re.I
)
_WECHAT_PATTERN = re.compile(r"(?:wechat|we\.?chat|微信)\s*[:：]?\s*([\w\-]+)", re.I)
_SKYPE_PATTERN = re.compile(r"(?:skype)\s*[:：]?\s*([\w.,@\-]+)", re.I)


def _normalize_email(email: str) -> str:
    return (email or "").strip().strip(".,;:()[]<>").lower()


def _is_low_value_email(email: str) -> bool:
    email_lower = _normalize_email(email)
    if "@" not in email_lower:
        return True
    prefix, domain = email_lower.split("@", 1)
    if not prefix or not domain or "." not in domain:
        return True
    if any(prefix == blocked or prefix.startswith(f"{blocked}.") for blocked in LOW_VALUE_EMAIL_PREFIXES):
        return True
    if any(token in email_lower for token in ("example.", "yourdomain", "domain.com", "email.com")):
        return True
    if any(token in domain for token in ("sentry", "wixpress.com", "wix.com", "sentry.io")):
        return True
    if re.fullmatch(r"[a-f0-9]{20,}", prefix):
        return True
    if re.search(r"\.(png|jpe?g|gif|svg|webp|css|js)$", email_lower):
        return True
    return False


def _email_score(email: str, company_domain: str) -> int:
    email_lower = _normalize_email(email)
    prefix, domain = email_lower.split("@", 1)
    score = 0
    if company_domain and (domain == company_domain or domain.endswith("." + company_domain)):
        score += 50
    if prefix in PREFERRED_EMAIL_PREFIXES:
        score += 30 + (len(PREFERRED_EMAIL_PREFIXES) - PREFERRED_EMAIL_PREFIXES.index(prefix))
    elif any(prefix.startswith(p + ".") or prefix.startswith(p + "-") for p in PREFERRED_EMAIL_PREFIXES):
        score += 20
    if prefix in ("support", "help"):
        score -= 15
    return score


def _rank_emails(emails: list[str], company_domain: str) -> list[str]:
    seen: set[str] = set()
    valid: list[str] = []
    for raw in emails:
        email = _normalize_email(raw)
        if not email or email in seen or _is_low_value_email(email):
            continue
        seen.add(email)
        valid.append(email)
    return sorted(valid, key=lambda e: _email_score(e, company_domain), reverse=True)


def _extract_addresses(text: str) -> list[str]:
    addresses: list[str] = []
    for pattern in _ADDRESS_PATTERNS:
        for match in pattern.finditer(text):
            addr = match.group(0).strip()
            if len(addr) > 15 and addr not in addresses:
                addresses.append(addr)
    return addresses[:3]


def _extract_messaging(text: str, html: str) -> tuple[str, str, str]:
    combined = f"{text}\n{html}"
    whatsapp = ""
    wechat = ""
    skype = ""
    wa_match = _WHATSAPP_PATTERN.search(combined)
    if wa_match:
        whatsapp = wa_match.group(1) or wa_match.group(2) or ""
    wc_match = _WECHAT_PATTERN.search(combined)
    if wc_match:
        wechat = wc_match.group(1).strip()
    sk_match = _SKYPE_PATTERN.search(combined)
    if sk_match:
        skype = sk_match.group(1).strip()
    return whatsapp, wechat, skype


def _looks_like_share_link(url: str) -> bool:
    lowered = url.lower()
    return any(token in lowered for token in (
        "/share", "sharer", "intent/tweet", "share?url=", "addthis",
        "pinterest.com/pin/create", "linkedin.com/share",
    ))


def _extract_social_from_html(html: str, base_url: str) -> dict[str, str]:
    socials: dict[str, str] = {}
    try:
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if _looks_like_share_link(href):
                continue
            domain_match = re.search(r"https?://([^/]+)", href)
            domain = (domain_match.group(1) or "").lower() if domain_match else ""
            for social_domain, social_name in SOCIAL_DOMAINS.items():
                if social_domain in domain:
                    if social_name not in socials:
                        if social_name == "linkedin" and "/company/" not in href.lower():
                            continue
                        socials[social_name] = href.split("?", 1)[0]
                    break
    except Exception:
        pass
    return socials


def _extract_inquiry_form(html: str, base_url: str) -> str:
    try:
        soup = BeautifulSoup(html, "html.parser")
        for form in soup.find_all("form"):
            action = form.get("action", "")
            if not action:
                continue
            action_lower = action.lower()
            if any(kw in action_lower for kw in ("inquiry", "contact", "enquiry", "quote", "request")):
                return urljoin(base_url, action)
            for inp in form.find_all(["input", "textarea"]):
                name = (inp.get("name") or "").lower()
                if any(kw in name for kw in ("inquiry", "message", "question", "ask")):
                    return urljoin(base_url, action)
    except Exception:
        pass
    return ""


def _extract_pdf_and_catalog_links(html: str, base_url: str) -> tuple[list[str], list[str]]:
    pdf_links: list[str] = []
    catalog_links: list[str] = []
    try:
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            text = a.get_text(strip=True).lower()
            full_url = urljoin(base_url, href)
            if href.lower().endswith(".pdf"):
                pdf_links.append(full_url)
            elif any(kw in text for kw in ("catalog", "brochure", "download", "leaflet", "flyer")):
                catalog_links.append(full_url)
    except Exception:
        pass
    return pdf_links[:20], catalog_links[:20]


def extract_contacts(
    pages_data: list[dict],  # dicts with url, title, clean_text, html keys
    company_domain: str,
) -> Contacts:
    """Extract all contact information from fetched pages."""
    all_emails: list[str] = []
    all_phones: list[str] = []
    all_text = ""
    all_html = ""
    all_socials: dict[str, str] = {}
    all_addresses: list[str] = []
    all_pdf_links: list[str] = []
    all_catalog_links: list[str] = []
    inquiry_form_url = ""

    for page in pages_data:
        text = page.get("clean_text", "") or ""
        html = page.get("html", "") or ""
        url = page.get("url", "") or ""
        base_url = url

        all_text += text + "\n"
        all_html += (html or "")[:5000] + "\n"

        emails = list(set(EMAIL_PATTERN.findall(text + " " + html)))
        for e in emails:
            e_lower = e.lower()
            if any(b in e_lower for b in BLOCKED_EMAILS):
                continue
            if e_lower.endswith((".png", ".jpg")):
                continue
            all_emails.append(e)

        phones = PHONE_PATTERN.findall(text)
        seen_digits: set[str] = set()
        for phone in phones:
            digits = re.sub(r"\D", "", phone)
            if len(digits) < 7 or digits in seen_digits:
                continue
            # Filter out long digit-only strings that look like IDs (e.g., image timestamps)
            if len(digits) > 15:
                continue
            seen_digits.add(digits)
            all_phones.append(phone.strip())

        addrs = _extract_addresses(text)
        all_addresses.extend(addrs)

        page_socials = _extract_social_from_html(html, base_url)
        all_socials.update(page_socials)

        pdfs, catalogs = _extract_pdf_and_catalog_links(html, base_url)
        all_pdf_links.extend(pdfs)
        all_catalog_links.extend(catalogs)

        if not inquiry_form_url:
            inquiry_form_url = _extract_inquiry_form(html, base_url)

    whatsapp, wechat, skype = _extract_messaging(all_text, all_html)
    ranked = _rank_emails(all_emails, company_domain)

    seen_phones: set[str] = set()
    unique_phones: list[str] = []
    for phone in all_phones[:10]:
        if phone not in seen_phones:
            seen_phones.add(phone)
            unique_phones.append(phone)

    unique_pdfs = list(dict.fromkeys(all_pdf_links))[:20]
    unique_catalogs = list(dict.fromkeys(all_catalog_links))[:20]

    return Contacts(
        emails=list(dict.fromkeys(all_emails))[:20],
        ranked_emails=ranked[:10],
        phones=unique_phones,
        social_links=all_socials,
        addresses=all_addresses[:5],
        whatsapp=whatsapp,
        wechat=wechat,
        skype=skype,
        inquiry_form_url=inquiry_form_url,
        pdf_links=unique_pdfs,
        catalog_links=unique_catalogs,
    )


# ===========================================================================
# 7. Evidence pack builder
# ===========================================================================

@dataclass
class PageEvidence:
    url: str
    title: str = ""
    page_type: str = "other"
    fetch_method: str = "unknown"
    status: int = 0
    score: float = 0
    headings: list[str] = field(default_factory=list)
    clean_text: str = ""
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    social_links: dict[str, str] = field(default_factory=dict)
    pdf_links: list[str] = field(default_factory=list)
    source_quality: str = "good"


@dataclass
class EvidencePack:
    input_url: str = ""
    resolved_domain: str = ""
    crawl_status: str = "success"
    website_access_status: str = ""
    source_quality: str = "good"
    pages: list[PageEvidence] = field(default_factory=list)
    contacts: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_ai_prompt(self) -> str:
        sections: list[str] = []
        sections.append(
            f"## 网站信息\n"
            f"- 官网: {self.input_url}\n"
            f"- 解析域名: {self.resolved_domain}\n"
            f"- 访问状态: {self.website_access_status}\n"
            f"- 采集状态: {self.crawl_status}"
        )

        if self.contacts.get("ranked_emails"):
            sections.append(f"\n## 联系方式\n- 邮箱: {', '.join(self.contacts['ranked_emails'][:5])}")
        if self.contacts.get("phones"):
            sections.append(f"- 电话: {', '.join(self.contacts['phones'][:5])}")
        if self.contacts.get("addresses"):
            sections.append(f"- 地址: {', '.join(self.contacts['addresses'][:3])}")
        if self.contacts.get("social_links"):
            socials = [f"{k}: {v}" for k, v in self.contacts["social_links"].items()]
            sections.append(f"- 社交媒体: {'; '.join(socials)}")
        if self.contacts.get("whatsapp"):
            sections.append(f"- WhatsApp: {self.contacts['whatsapp']}")
        if self.contacts.get("wechat"):
            sections.append(f"- WeChat: {self.contacts['wechat']}")
        if self.contacts.get("inquiry_form_url"):
            sections.append(f"- 询盘表单: {self.contacts['inquiry_form_url']}")
        if self.contacts.get("pdf_links"):
            sections.append(f"- PDF文件: {', '.join(self.contacts['pdf_links'][:5])}")
        if self.contacts.get("catalog_links"):
            sections.append(f"- 产品目录: {', '.join(self.contacts['catalog_links'][:5])}")

        if self.pages:
            sections.append("\n## 网页内容")
            gallery_items: list[str] = []
            for i, page in enumerate(self.pages, 1):
                sections.append(f"\n### Page {i}: {page.title or page.url}")
                sections.append(f"- URL: {page.url}")
                sections.append(f"- 类型: {page.page_type}")
                sections.append(f"- 抓取方式: {page.fetch_method}")
                if page.headings:
                    sections.append(f"- 标题层级: {'; '.join(page.headings[:5])}")
                if page.emails:
                    sections.append(f"- 页面邮箱: {', '.join(page.emails)}")
                if page.phones:
                    sections.append(f"- 页面电话: {', '.join(page.phones)}")
                if page.clean_text:
                    alt_marker = "\n## 项目/案例图片信息\n"
                    alt_idx = page.clean_text.find(alt_marker)
                    if alt_idx >= 0:
                        main_text = page.clean_text[:alt_idx]
                        sections.append(f"\n内容:\n{main_text[:5000]}")
                        alt_section = page.clean_text[alt_idx + len(alt_marker):]
                        for line in alt_section.split("\n"):
                            line = line.strip().lstrip("- ")
                            if line and not line.startswith("项目/案例"):
                                gallery_items.append(f"[{page.page_type}] {line}")
                    else:
                        sections.append(f"\n内容:\n{page.clean_text[:5000]}")

            if gallery_items:
                sections.append("\n## 项目画廊 / 案例图片汇总")
                sections.append("以下是从网站项目/案例页面图片的 alt 文本中提取的项目信息，")
                sections.append("请尽量从中提取 case_studies，每条图片可能对应一个案例：")
                for item in gallery_items:
                    sections.append(f"- {item}")

        if self.warnings:
            sections.append(f"\n## 采集警告\n" + "\n".join(f"- {w}" for w in self.warnings))

        return "\n".join(sections)


def build_evidence_pack(
    input_url: str,
    resolved_domain: str,
    website_access_status: str,
    pages_data: list[dict],
    contacts: Contacts,
    warnings: list[str],
) -> EvidencePack:
    """Build an evidence pack from pipeline results."""
    evidence_pages: list[PageEvidence] = []

    for page in pages_data:
        clean_text = page.get("clean_text", "") or ""

        if not clean_text or len(clean_text) < 100:
            quality = "empty"
        elif len(clean_text) < 500:
            quality = "partial"
        else:
            quality = "good"

        page_emails: list[str] = []
        page_phones: list[str] = []
        if clean_text:
            page_emails = list(set(EMAIL_PATTERN.findall(clean_text)))
            page_phones = PHONE_PATTERN.findall(clean_text)[:5]

        evidence_pages.append(PageEvidence(
            url=page.get("url", ""),
            title=page.get("title", ""),
            page_type=page.get("category", "other"),
            fetch_method=page.get("fetch_method", "unknown"),
            status=page.get("status", 0),
            score=page.get("score", 0),
            headings=page.get("headings", []),
            clean_text=clean_text,
            emails=page_emails,
            phones=page_phones,
            source_quality=quality,
        ))

    # Crawl status
    if not evidence_pages:
        crawl_status = "failed"
    elif all(p.source_quality == "empty" for p in evidence_pages):
        crawl_status = "failed"
    elif any(p.source_quality in ("good", "partial") for p in evidence_pages):
        good_count = sum(1 for p in evidence_pages if p.source_quality == "good")
        crawl_status = "success" if good_count >= 3 else "partial_success"
    else:
        crawl_status = "partial_success"

    # Source quality
    good_ratio = sum(1 for p in evidence_pages if p.source_quality == "good") / max(len(evidence_pages), 1)
    source_quality = "good" if good_ratio >= 0.5 else ("partial" if good_ratio > 0 else "poor")

    # Contacts to dict
    contacts_dict = {
        "emails": contacts.emails[:10],
        "ranked_emails": contacts.ranked_emails[:10],
        "phones": contacts.phones[:5],
        "social_links": contacts.social_links,
        "addresses": contacts.addresses[:3],
        "whatsapp": contacts.whatsapp,
        "wechat": contacts.wechat,
        "skype": contacts.skype,
        "inquiry_form_url": contacts.inquiry_form_url,
        "pdf_links": contacts.pdf_links[:10],
        "catalog_links": contacts.catalog_links[:10],
    }

    return EvidencePack(
        input_url=input_url,
        resolved_domain=resolved_domain,
        crawl_status=crawl_status,
        website_access_status=website_access_status,
        source_quality=source_quality,
        pages=evidence_pages,
        contacts=contacts_dict,
        warnings=warnings,
    )


# ===========================================================================
# 8. Completeness scoring
# ===========================================================================

RULES: dict[str, int] = {
    "company_name": 10, "industry": 10, "main_products": 15,
    "main_services": 10, "target_customers": 10, "core_advantages": 15,
    "case_studies": 10, "certifications": 10, "contacts": 5, "downloads": 5,
}


def calculate_completeness_from_evidence(evidence: EvidencePack) -> dict:
    """Rule-based completeness estimation from evidence pack data.

    Since we don't have the final profile yet, we estimate based on what
    the evidence pack contains (contacts found, page quality, etc.).
    Returns a dict with score, breakdown, missing_items.
    """
    breakdown: dict[str, int] = {}
    missing_items: list[str] = []

    # company_name: check if title found
    has_title = bool(evidence.pages and evidence.pages[0].title)
    breakdown["company_name"] = RULES["company_name"] if has_title else 0
    if not has_title:
        missing_items.append("company_name")

    # industry: rough check from page content
    industry_keywords = ["manufacturing", "trading", "supplier", "factory", "technology",
                         "engineering", "construction", "textile", "electronics", "machinery"]
    has_industry = any(
        kw in (p.clean_text[:500].lower() if p.clean_text else "")
        for kw in industry_keywords
        for p in evidence.pages[:3]
    )
    breakdown["industry"] = RULES["industry"] if has_industry else 0
    if not has_industry:
        missing_items.append("industry")

    # main_products: check products/services pages
    product_pages = [p for p in evidence.pages if p.page_type in ("products", "services")]
    has_products = any(p.source_quality in ("good", "partial") for p in product_pages)
    breakdown["main_products"] = RULES["main_products"] if has_products else 0
    if not has_products:
        missing_items.append("main_products")

    # main_services
    breakdown["main_services"] = RULES["main_services"] if has_products else 0
    if not has_products:
        missing_items.append("main_services")

    # target_customers: hard to detect from evidence, default 0
    breakdown["target_customers"] = 0
    missing_items.append("target_customers")

    # core_advantages: check about/certificates pages
    advantage_pages = [p for p in evidence.pages if p.page_type in ("about", "factory", "quality")]
    has_advantages = any(p.source_quality in ("good", "partial") for p in advantage_pages)
    breakdown["core_advantages"] = RULES["core_advantages"] if has_advantages else 0
    if not has_advantages:
        missing_items.append("core_advantages")

    # case_studies: check projects/cases pages
    case_pages = [p for p in evidence.pages if p.page_type in ("projects", "cases")]
    has_cases = any(p.source_quality in ("good", "partial") for p in case_pages)
    if has_cases:
        good_cases = len([p for p in case_pages if p.source_quality == "good"])
        score = min(RULES["case_studies"], max(3, int(RULES["case_studies"] * good_cases / 3)))
        breakdown["case_studies"] = score
    else:
        breakdown["case_studies"] = 0
        missing_items.append("case_studies")

    # certifications
    cert_pages = [p for p in evidence.pages if p.page_type == "certificates"]
    has_certs = any(p.source_quality in ("good", "partial") for p in cert_pages)
    breakdown["certifications"] = RULES["certifications"] if has_certs else 0
    if not has_certs:
        missing_items.append("certifications")

    # contacts
    has_contacts = bool(evidence.contacts.get("ranked_emails") or evidence.contacts.get("phones"))
    breakdown["contacts"] = RULES["contacts"] if has_contacts else 0
    if not has_contacts:
        missing_items.append("contacts")

    # downloads
    has_downloads = bool(evidence.contacts.get("pdf_links") or evidence.contacts.get("catalog_links"))
    breakdown["downloads"] = RULES["downloads"] if has_downloads else 0
    if not has_downloads:
        missing_items.append("downloads")

    total = sum(breakdown.values())
    return {
        "score": min(total, 100),
        "breakdown": breakdown,
        "missing_items": missing_items,
    }


# ===========================================================================
# Main pipeline
# ===========================================================================

def run_pipeline(url: str, output_path: str, json_path: str = "", serper_api_key: str = "") -> dict:
    """Run the full beta2 pipeline. Returns result dict for JSON output."""
    warnings: list[str] = []

    # 1. Domain resolution
    logger.info("Step 1: Resolving domain for %s", url)
    resolved = resolve_domain(url)
    logger.info("Domain: %s, Base URL: %s, Status: %s", resolved.domain, resolved.base_url, resolved.access_status)
    if resolved.access_status != "ok":
        warnings.append(f"Website access status: {resolved.access_status}")
        if resolved.access_status in ("timeout", "ssl_error"):
            logger.warning("Cannot access website: %s", resolved.access_status)

    # 2. Fetch homepage HTML
    logger.info("Step 2: Fetching homepage for page discovery")
    import requests
    homepage_html = ""
    try:
        resp = requests.get(
            resolved.base_url, headers={"User-Agent": _UA},
            timeout=15, allow_redirects=True,
        )
        if resp.status_code < 400:
            homepage_html = resp.text
    except Exception as exc:
        warnings.append(f"Homepage fetch failed: {str(exc)[:100]}")

    if not homepage_html:
        warnings.append("Could not fetch homepage, page discovery will be limited")

    # 3. Page discovery
    logger.info("Step 3: Discovering pages")
    discovered = discover_pages(resolved.base_url, resolved.domain, homepage_html, serper_api_key)
    logger.info("Total discovered pages: %d", len(discovered))

    if not discovered:
        warnings.append("No pages discovered, trying homepage only")
        discovered = [DiscoveredPage(url=resolved.base_url, title="", source="fallback")]

    # 4. Score and classify pages
    logger.info("Step 4: Scoring and selecting pages")
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()

    scored_pages: list[dict] = []
    for page in discovered:
        cat = classify_url(page.url, page.link_text)
        sc = score_page(page.url, page.title, seen_urls, seen_titles)
        scored_pages.append({
            "url": page.url,
            "title": page.title or page.link_text,
            "link_text": page.link_text,
            "source": page.source,
            "category": cat,
            "score": sc,
        })
        seen_urls.add(page.url.split("#")[0].rstrip("/"))
        if page.title:
            seen_titles.add(page.title.lower().strip())

    selected = select_pages(scored_pages)
    logger.info("Selected %d pages for fetching", len(selected))

    # 5. Fetch pages
    logger.info("Step 5: Fetching %d pages", len(selected))
    page_contents = fetch_pages(selected)

    success_count = sum(1 for p in page_contents if p.html and not p.error and p.status < 400)
    logger.info("Fetched %d/%d pages successfully", success_count, len(page_contents))

    # 6. Clean content
    logger.info("Step 6: Cleaning content")
    pages_data: list[dict] = []
    for i, content in enumerate(page_contents):
        cleaned = clean_content(content.html, content.url)
        page_info = selected[i] if i < len(selected) else {}
        pages_data.append({
            "url": content.url,
            "title": cleaned.title or content.title or page_info.get("title", ""),
            "html": content.html,
            "clean_text": cleaned.clean_text,
            "meta_description": cleaned.meta_description,
            "headings": cleaned.headings,
            "image_alt_texts": cleaned.image_alt_texts,
            "category": page_info.get("category", "other"),
            "score": page_info.get("score", 0),
            "fetch_method": content.fetch_method,
            "status": content.status,
        })

        if content.error:
            warnings.append(f"Page error {content.url}: {content.error}")
        elif not cleaned.clean_text or len(cleaned.clean_text) < 100:
            warnings.append(f"Page empty: {content.url}")

    # 7. Extract contacts
    logger.info("Step 7: Extracting contacts")
    contacts = extract_contacts(pages_data, resolved.domain)
    contact_count = len(contacts.ranked_emails) + len(contacts.phones) + len(contacts.social_links)
    logger.info("Contacts: %d emails, %d phones, %d socials",
                len(contacts.ranked_emails), len(contacts.phones), len(contacts.social_links))

    # 8. Build evidence pack
    logger.info("Step 8: Building evidence pack")
    evidence = build_evidence_pack(
        input_url=url,
        resolved_domain=resolved.domain,
        website_access_status=resolved.access_status,
        pages_data=pages_data,
        contacts=contacts,
        warnings=warnings,
    )

    # 9. Completeness estimate
    completeness = calculate_completeness_from_evidence(evidence)

    # Write evidence.md
    if output_path:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(evidence.to_ai_prompt())
        logger.info("Evidence written to %s", output_path)

    # Write evidence.json
    if json_path:
        Path(json_path).parent.mkdir(parents=True, exist_ok=True)
        json_data = {
            "input_url": url,
            "resolved_domain": resolved.domain,
            "base_url": resolved.base_url,
            "website_access_status": resolved.access_status,
            "crawl_status": evidence.crawl_status,
            "source_quality": evidence.source_quality,
            "completeness": completeness,
            "discovered_pages_count": len(discovered),
            "selected_pages_count": len(selected),
            "fetched_pages_count": len(page_contents),
            "success_pages_count": success_count,
            "contacts": {
                "ranked_emails": contacts.ranked_emails,
                "phones": contacts.phones,
                "social_links": contacts.social_links,
                "addresses": contacts.addresses,
                "whatsapp": contacts.whatsapp,
                "wechat": contacts.wechat,
                "skype": contacts.skype,
                "inquiry_form_url": contacts.inquiry_form_url,
                "pdf_links": contacts.pdf_links,
                "catalog_links": contacts.catalog_links,
            },
            "pages": [
                {
                    "url": p["url"],
                    "title": p["title"],
                    "category": p["category"],
                    "score": p["score"],
                    "fetch_method": p["fetch_method"],
                    "status": p["status"],
                    "text_length": len(p.get("clean_text", "")),
                    "headings": p.get("headings", [])[:10],
                    "image_alt_count": len(p.get("image_alt_texts", [])),
                }
                for p in pages_data
            ],
            "warnings": warnings,
        }
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(json_data, f, ensure_ascii=False, indent=2)
        logger.info("JSON written to %s", json_path)

    # Print summary
    print("\n" + "=" * 60)
    print("PIPELINE SUMMARY")
    print("=" * 60)
    print(f"  Input URL:          {url}")
    print(f"  Resolved domain:    {resolved.domain}")
    print(f"  Access status:      {resolved.access_status}")
    print(f"  Crawl status:       {evidence.crawl_status}")
    print(f"  Source quality:     {evidence.source_quality}")
    print(f"  Discovered pages:   {len(discovered)}")
    print(f"  Selected pages:     {len(selected)}")
    print(f"  Fetched (success):  {success_count}/{len(page_contents)}")
    print(f"  Contacts:")
    print(f"    Emails:           {len(contacts.ranked_emails)}")
    print(f"    Phones:           {len(contacts.phones)}")
    print(f"    Social links:     {len(contacts.social_links)}")
    print(f"    WhatsApp:         {contacts.whatsapp or '-'}")
    print(f"    WeChat:           {contacts.wechat or '-'}")
    if contacts.pdf_links:
        print(f"    PDF files:        {len(contacts.pdf_links)}")
    if contacts.catalog_links:
        print(f"    Catalog links:    {len(contacts.catalog_links)}")
    print(f"  Completeness:       {completeness['score']}/100")
    if completeness["missing_items"]:
        print(f"  Missing items:      {', '.join(completeness['missing_items'])}")
    if warnings:
        print(f"  Warnings ({len(warnings)}):")
        for w in warnings[:5]:
            print(f"    - {w}")
    print("=" * 60)

    return {
        "crawl_status": evidence.crawl_status,
        "completeness": completeness,
        "contacts_count": contact_count,
        "pages_fetched": success_count,
    }


# ===========================================================================
# CLI
# ===========================================================================

def main():
    parser = argparse.ArgumentParser(description="Beta2 company profile pipeline — data collection")
    parser.add_argument("--url", required=True, help="Company website URL")
    parser.add_argument("--output", required=True, help="Output path for evidence.md")
    parser.add_argument("--json", default="", help="Output path for evidence.json")
    parser.add_argument("--serper-key", default="", help="Serper API key (optional, for enhanced page discovery)")
    args = parser.parse_args()

    serper_key = args.serper_key or os.environ.get("SERPER_API_KEY", "")

    print(f"[INFO] Beta2 Pipeline starting for: {args.url}")
    print(f"[INFO] BeautifulSoup: {'OK' if HAS_BS4 else 'MISSING'}")
    print(f"[INFO] Playwright:    {'OK' if HAS_PLAYWRIGHT else 'not installed (will use requests only)'}")
    print(f"[INFO] Serper API:    {'configured' if serper_key else 'not configured'}")
    print()

    run_pipeline(args.url, args.output, json_path=args.json, serper_api_key=serper_key)


if __name__ == "__main__":
    main()
