"""Shared utilities for Customer Acquisition Skill scripts."""

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    print_error("python-dotenv not installed. Run: pip install python-dotenv")
    sys.exit(1)

# Project root (auto-detected from script location)
PROJECT_ROOT = Path(__file__).resolve().parents[4]
ENV_FILE = PROJECT_ROOT / ".env"


def load_env():
    """Load environment variables from .env file."""
    if ENV_FILE.exists():
        load_dotenv(ENV_FILE)
    else:
        print_error(f".env file not found at {ENV_FILE}")
        print_error("Copy .env.example to .env and fill in your API keys.")
        sys.exit(1)


def read_json(filepath):
    """Read and return JSON data from a file."""
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(filepath, data):
    """Write JSON data to a file with pretty formatting."""
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def print_progress(phase, message):
    """Print structured progress message."""
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{timestamp}] [{phase}] {message}", flush=True)


def print_error(message):
    """Print error message to stderr."""
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{timestamp}] [ERROR] {message}", file=sys.stderr, flush=True)


def extract_domain(url):
    """Extract root domain from a URL for deduplication."""
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        # Remove www. prefix
        if domain.startswith("www."):
            domain = domain[4:]
        return domain
    except Exception:
        return url


# ---------------------------------------------------------------------------
# V2 Customer types
# ---------------------------------------------------------------------------

VALID_CUSTOMER_TYPES = {
    "manufacturer",
    "supplier",
    "distributor",
    "contractor",
    "installer",
    "brand",
    "competitor",
    "buyer",
    "company",
}

DEFAULT_CUSTOMER_TYPES = ["manufacturer", "supplier", "company"]

CUSTOMER_TYPE_TERMS = {
    "manufacturer": ["manufacturer", "factory", "producer", "maker"],
    "supplier": ["supplier", "vendor", "provider"],
    "distributor": ["distributor", "dealer", "reseller", "wholesaler"],
    "contractor": ["contractor", "fit out company", "construction company"],
    "installer": ["installer", "installation company"],
    "brand": ["brand", "systems", "architectural products", "commercial systems"],
    "competitor": ["brand", "manufacturer", "systems", "architectural products"],
    "buyer": ["buyer", "importer", "procurement", "purchasing"],
    "company": ["company"],
}

# ---------------------------------------------------------------------------
# V2 URL filtering
# ---------------------------------------------------------------------------

# Patterns for non-company URLs to filter out
BLOCKED_DOMAINS = {
    # Social media
    "facebook.com", "twitter.com", "x.com", "instagram.com",
    "linkedin.com", "youtube.com", "tiktok.com", "reddit.com",
    # Encyclopedias / reviews / travel
    "wikipedia.org", "yelp.com", "tripadvisor.com",
    # Marketplaces
    "amazon.com", "alibaba.com", "aliexpress.com", "made-in-china.com",
    "globalsources.com", "dhgate.com", "ebay.com", "etsy.com", "walmart.com",
    # Business directories / data providers
    "crunchbase.com", "zoominfo.com", "bloomberg.com",
    "yellowpages.com", "hotfrog.com", "foursquare.com",
    "thomasnet.com", "kompass.com", "tradekorea.com",
    # Other non-company sites
    "pinterest.com", "quora.com", "medium.com",
    # Ranking / listicle sites
    "g2.com", "capterra.com", "softwareadvice.com", "trustpilot.com",
    # Job boards
    "indeed.com", "glassdoor.com", "monster.com", "ziprecruiter.com",
    # Q&A / wiki clones
    "stackexchange.com", "answers.com", "about.com",
    # Navigation
    "mapquest.com", "waze.com",
}

BLOCKED_DOMAIN_SUFFIXES = (
    # Universities / academic
    ".edu.", ".ac.",  # matches .edu.xx, .ac.uk, etc.
    ".edu/", ".ac/",
    # Government
    ".gov.", ".govt.",
    ".gov/", ".govt/",
    # Military
    ".mil.",
)

# Words commonly found in ranking/directory/listicle site domains
BLOCKED_DOMAIN_KEYWORDS = (
    "top10", "top100", "bestof", "ranking", "ranked",
    "directory", "catalog", "catalogue",
    "businessdirectory", "companylist", "tradeforum",
)

BLOCKED_PATH_PATTERNS = [
    r"/news/", r"/blog/", r"/article/", r"/press-release/",
    r"/wiki/", r"/forum/", r"/review/", r"/coupon/",
    r"/jobs/", r"/career/", r"/wikipedia",
    r"/how-to/", r"/guide/", r"/tips/",
    r"/top-\d+", r"/best-",
]


def is_company_url(url):
    """Check if a URL is likely a company website (not a directory/B2B platform/social/news)."""
    url_lower = url.lower()

    try:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        if domain.startswith("www."):
            domain = domain[4:]
    except Exception:
        return False

    # Check blocked domains
    for blocked in BLOCKED_DOMAINS:
        if blocked in domain:
            return False

    # Check blocked domain suffixes (.edu, .gov, etc.)
    for suffix in BLOCKED_DOMAIN_SUFFIXES:
        if suffix in domain:
            return False

    # Check blocked domain keywords (ranking/directory)
    for kw in BLOCKED_DOMAIN_KEYWORDS:
        if kw in domain:
            return False

    # Block root-only .edu / .gov / .govt / .mil / .ac TLDs
    tld_parts = domain.rsplit(".", 1)
    if len(tld_parts) == 2:
        tld = tld_parts[1]
        if tld in ("edu", "gov", "govt", "mil", "ac"):
            return False

    # Check blocked path patterns
    for pattern in BLOCKED_PATH_PATTERNS:
        if re.search(pattern, url_lower):
            return False

    # Must have a real domain (not a file extension)
    if re.search(r"\.(pdf|jpg|jpeg|png|gif|svg|css|js|zip)(\?|$)", url_lower):
        return False

    return True


def _serper_locale(country):
    """Map country name to Google gl/hl parameters for Serper API.

    Returns (gl, hl) tuple. Falls back to ("us", "en") for unknown countries.
    """
    mapping = {
        "usa": ("us", "en"), "united states": ("us", "en"), "america": ("us", "en"),
        "uk": ("uk", "en"), "united kingdom": ("uk", "en"), "britain": ("uk", "en"),
        "germany": ("de", "de"), "deutschland": ("de", "de"),
        "france": ("fr", "fr"),
        "japan": ("jp", "ja"),
        "south korea": ("kr", "ko"), "korea": ("kr", "ko"),
        "china": ("cn", "zh-cn"),
        "india": ("in", "en"),
        "brazil": ("br", "pt"), "brasil": ("br", "pt"),
        "canada": ("ca", "en"),
        "australia": ("au", "en"),
        "italy": ("it", "it"),
        "spain": ("es", "es"),
        "netherlands": ("nl", "nl"), "holland": ("nl", "nl"),
        "mexico": ("mx", "es"),
        "uae": ("ae", "en"), "united arab emirates": ("ae", "en"),
        "saudi arabia": ("sa", "en"),
        "singapore": ("sg", "en"),
        "thailand": ("th", "th"),
        "vietnam": ("vn", "vi"),
        "indonesia": ("id", "id"),
        "malaysia": ("my", "en"),
        "philippines": ("ph", "en"),
        "turkey": ("tr", "tr"),
        "poland": ("pl", "pl"),
        "russia": ("ru", "ru"),
        "south africa": ("za", "en"),
        "nigeria": ("ng", "en"),
        "egypt": ("eg", "en"),
        "israel": ("il", "en"),
        "argentina": ("ar", "es"),
        "colombia": ("co", "es"),
        "chile": ("cl", "es"),
        "peru": ("pe", "es"),
        "sweden": ("se", "sv"),
        "norway": ("no", "no"),
        "denmark": ("dk", "da"),
        "finland": ("fi", "fi"),
        "switzerland": ("ch", "de"),
        "austria": ("at", "de"),
        "belgium": ("be", "en"),
        "ireland": ("ie", "en"),
        "new zealand": ("nz", "en"),
        "portugal": ("pt", "pt"),
        "czech republic": ("cz", "cs"),
        "greece": ("gr", "el"),
        "romania": ("ro", "ro"),
        "hungary": ("hu", "hu"),
        "ukraine": ("ua", "uk"),
    }
    key = country.strip().lower()
    return mapping.get(key, ("us", "en"))


def _tokens_from_text(text):
    """Extract meaningful tokens from text (for matching)."""
    return [
        token.lower()
        for token in re.split(r"[\s,;/|()（）\-]+", text or "")
        if len(token.strip()) >= 3 or re.search(r"[\u4e00-\u9fff]", token)
    ]


# ---------------------------------------------------------------------------
# Unified record schema — shared across all 4 phases
# Each phase fills its own fields; the rest stay as empty defaults.
# ---------------------------------------------------------------------------

RECORD_SCHEMA = {
    "company_name": "",          # Phase 1 (from title) -> Phase 3 (AI confirmed)
    "website": "",               # Phase 1 (url)
    "country": "",               # Phase 3 (AI judgement)
    "industry": "",              # Phase 3 (AI keywords)
    "company_role": "",          # Phase 3 (AI judgement)
    "contact_name": "",          # Phase 2 (V2 regex) / Phase 3 (AI guess)
    "email": "",                 # Phase 2 (regex extract)
    "phone": "",                 # Phase 2 (regex extract)
    "ai_summary": "",            # Phase 3 (AI 7-section summary)
    "business_match_points": "", # Phase 3 (AI match analysis)
    "outreach_content": "",      # Phase 3 (AI outreach suggestion)
    "email_sent": False,         # Phase 4 (tracking)
    "sent_time": "",             # Phase 4 (tracking)
    "replied": False,            # Phase 4 (tracking)
    "reply_summary": "",         # Phase 4 (tracking)
    "notes": "",                 # Free-form notes
}


def create_empty_records(count):
    """Create *count* empty records based on RECORD_SCHEMA."""
    return [dict(RECORD_SCHEMA) for _ in range(count)]
