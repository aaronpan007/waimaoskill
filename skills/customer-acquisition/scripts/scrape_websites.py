"""Phase 2: Scrape company websites for contact information using Playwright.

Supports V1 (3-page nav pattern matching) and V2 (5-priority page matching,
enhanced email extraction with deobfuscation, email ranking, contact name extraction,
and social page fallback for low-quality emails).
"""

import argparse
import asyncio
import json
import os
import random
import re
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).parent))
from utils import load_env, read_json, write_json, print_progress, print_error, extract_domain

try:
    from playwright.async_api import async_playwright
except ImportError:
    print_error("playwright not installed. Run: pip install playwright")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

EMAIL_PATTERN = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
PHONE_PATTERN = re.compile(
    r"(?:\+?\d{1,3}[\s\-.]?)?\(?\d{2,4}\)?[\s\-.]?\d{3,4}[\s\-.]?\d{3,4}"
)
LINKEDIN_PATTERN = re.compile(r"linkedin\.com/company/[\w\-]+")

# Social media patterns for footer extraction (V1)
SOCIAL_PATTERNS = {
    "facebook": re.compile(r"(?:facebook\.com|fb\.com)/[\w.\-]+", re.I),
    "instagram": re.compile(r"instagram\.com/[\w.\-]+", re.I),
    "twitter": re.compile(r"(?:twitter\.com|x\.com)/[\w.\-]+", re.I),
    "youtube": re.compile(r"youtube\.com/(?:channel/|c/|@)?[\w.\-]+", re.I),
}

# Blocked emails
BLOCKED_EMAILS = {
    "noreply", "no-reply", "admin@example", "test@", "example@",
    "webmaster@", "postmaster@", "abuse@", "spam@", "null@",
}

LOW_VALUE_EMAIL_PREFIXES = {
    "noreply", "no-reply", "do-not-reply", "donotreply", "example", "test",
    "privacy", "abuse", "spam", "webmaster", "postmaster",
    "info-request", "registrar",
}

PREFERRED_EMAIL_PREFIXES = (
    "sales", "export", "exports", "business", "bd", "commercial",
    "contact", "info", "office", "marketing",
)

# V1 Navigation link patterns (multilingual)
NAV_PATTERNS = [
    re.compile(r"(?:about|关于我们|会社概要|회사소개)", re.I),
    re.compile(r"(?:contact|联系我们|お問い合わせ|문의)", re.I),
    re.compile(r"(?:products?|services?|产品|サービス|제품)", re.I),
]

# V2 page priority patterns (5 levels: home/contact/about/products/team)
V2_PAGE_PRIORITIES = (
    ("home", re.compile(r"^/?(?:index\.html?)?$", re.I)),
    ("contact", re.compile(r"(contact|contact-us|get-in-touch|inquiry|enquiry|support)", re.I)),
    ("about", re.compile(r"(about|about-us|company|who-we-are|profile)", re.I)),
    ("products", re.compile(r"(products?|services?|solutions?|capabilities)", re.I)),
    ("team", re.compile(r"(team|leadership|management|staff|people)", re.I)),
)

# V2 social domain detection
SOCIAL_DOMAINS = {
    "facebook.com": "facebook",
    "instagram.com": "instagram",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "linkedin.com": "linkedin",
    "x.com": "x",
    "twitter.com": "x",
    "tiktok.com": "tiktok",
    "pinterest.com": "pinterest",
}


# ---------------------------------------------------------------------------
# V2 Chromium detection (cross-platform)
# ---------------------------------------------------------------------------

def _find_chromium():
    """Find Chromium executable across platforms."""
    # Try Playwright-managed Chromium first
    if sys.platform == "win32":
        playwright_paths = [
            Path.home() / "AppData" / "Local" / "ms-playwright" / "chromium-1208"
            / "chrome-win64" / "chrome.exe",
        ]
    else:
        playwright_paths = [
            Path.home() / ".cache" / "ms-playwright" / "chromium-1208"
            / "chrome-linux" / "chrome",
        ]
    for p in playwright_paths:
        if p.exists():
            return str(p)

    # Linux system Chromium paths
    system_paths = [
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
        "/snap/bin/chromium",
    ]
    for path in system_paths:
        if os.path.isfile(path):
            return path

    # shutil.which as last resort
    found = shutil.which("chromium-browser") or shutil.which("chromium")
    if found:
        return found
    return None


def find_chromium():
    """Backward-compatible entry point for V1 flow."""
    return _find_chromium()


# ---------------------------------------------------------------------------
# V1 helper functions (unchanged)
# ---------------------------------------------------------------------------

def clean_text(text):
    """Extract and clean visible text from HTML content."""
    text = re.sub(r"<script[^>]*>[\s\S]*?</script>", "", text, flags=re.I)
    text = re.sub(r"<style[^>]*>[\s\S]*?</style>", "", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_emails(text):
    """Extract valid emails from text, filtering out generic ones (V1)."""
    emails = set(EMAIL_PATTERN.findall(text))
    valid = []
    for email in emails:
        email_lower = email.lower()
        if any(blocked in email_lower for blocked in BLOCKED_EMAILS):
            continue
        if email_lower.endswith(".png") or email_lower.endswith(".jpg"):
            continue
        valid.append(email)
    return list(valid)


def extract_phones(text):
    """Extract phone numbers from text."""
    phones = PHONE_PATTERN.findall(text)
    seen = set()
    valid = []
    for phone in phones:
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 7:
            continue
        if digits in seen:
            continue
        seen.add(digits)
        valid.append(phone.strip())
    return valid[:5]


def extract_linkedin(text, url):
    """Extract LinkedIn company URL from text or page URL."""
    matches = LINKEDIN_PATTERN.findall(text)
    if matches:
        return f"https://www.{matches[0]}"
    url_matches = LINKEDIN_PATTERN.findall(url)
    if url_matches:
        return f"https://www.{url_matches[0]}"
    return ""


def extract_social_links(html_text, page_url):
    """Extract social media links from page HTML source (V1)."""
    links = {}
    for platform, pattern in SOCIAL_PATTERNS.items():
        matches = pattern.findall(html_text)
        if matches:
            seen = set()
            clean = []
            for m in matches:
                m_lower = m.lower()
                if m_lower not in seen and len(m) > 5:
                    seen.add(m_lower)
                    if not m_lower.startswith("http"):
                        m = f"https://{m}"
                    clean.append(m)
            if clean:
                links[platform] = clean[0]
    return links


# ---------------------------------------------------------------------------
# V2 helper functions
# ---------------------------------------------------------------------------

def _clean_text_v2(text):
    """Clean HTML text (same as V1 but as module-level for V2)."""
    text = re.sub(r"<script[^>]*>[\s\S]*?</script>", "", text, flags=re.I)
    text = re.sub(r"<style[^>]*>[\s\S]*?</style>", "", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


async def _collect_page_snapshot(page):
    """Collect a unified snapshot from a page: title, body text, raw HTML, footer, links."""
    title = await page.title()
    body_text = await page.evaluate("() => document.body ? document.body.innerText : ''")
    html = await page.evaluate("() => document.documentElement ? document.documentElement.innerHTML : ''")
    footer_text = await page.evaluate("() => { const f = document.querySelector('footer'); return f ? f.innerText : ''; }")
    links = await page.evaluate(
        """() => Array.from(document.querySelectorAll('a[href]')).map(a => ({
            href: a.href,
            text: (a.textContent || '').trim()
        }))"""
    )
    hrefs = [link.get("href", "") for link in links if link.get("href")]
    return {
        "title": title or "",
        "text": body_text or "",
        "clean_text": _clean_text_v2(body_text or ""),
        "html": html or "",
        "footer_text": footer_text or "",
        "links": links,
        "hrefs": hrefs,
    }


def _pick_v2_pages(home_url, links, company_domain):
    """Pick up to 5 pages using V2 5-level priority matching.

    Returns list of (page_type, url) tuples.
    """
    picked = [("home", home_url)]
    seen = {home_url.rstrip("/")}
    candidates = []

    for link in links:
        href = link.get("href", "")
        text = link.get("text", "")
        if not href:
            continue
        # Check same-site
        link_domain = extract_domain(href)
        if not link_domain or not (link_domain == company_domain or link_domain.endswith("." + company_domain)):
            continue
        clean_href = href.split("#", 1)[0].rstrip("/")
        if clean_href in seen:
            continue
        parsed = urlparse(clean_href)
        haystack = f"{parsed.path} {text}".lower()
        for idx, (page_type, pattern) in enumerate(V2_PAGE_PRIORITIES[1:], start=1):
            if pattern.search(haystack):
                candidates.append((idx, page_type, clean_href))
                break

    for _, page_type, href in sorted(candidates, key=lambda item: item[0]):
        if href in seen:
            continue
        picked.append((page_type, href))
        seen.add(href)
        if len(picked) >= 5:
            break
    return picked


def _deobfuscate_email_text(text):
    """Handle [at]/(at)/[dot] etc. email obfuscation."""
    normalized = text
    replacements = [
        (r"\s*\[\s*at\s*\]\s*", "@"),
        (r"\s*\(\s*at\s*\)\s*", "@"),
        (r"\s+at\s+", "@"),
        (r"\s*\[\s*dot\s*\]\s*", "."),
        (r"\s*\(\s*dot\s*\)\s*", "."),
        (r"\s+dot\s+", "."),
    ]
    for pattern, repl in replacements:
        normalized = re.sub(pattern, repl, normalized, flags=re.I)
    return normalized


def _extract_emails_v2(text="", html="", hrefs=None):
    """Comprehensive email extraction: text/HTML/mailto/deobfuscation."""
    source = " ".join([text or "", html or "", _deobfuscate_email_text(text or "")])
    emails = EMAIL_PATTERN.findall(source)
    for href in hrefs or []:
        if href.lower().startswith("mailto:"):
            emails.append(href.split(":", 1)[1].split("?", 1)[0])
    return emails


def _normalize_email(email):
    """Normalize email: lowercase, strip punctuation."""
    return (email or "").strip().strip(".,;:()[]<>").lower()


def _is_low_value_email(email):
    """Filter privacy/registrar/Sentry/Wix etc. low-value emails."""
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


def _email_score(email, company_domain):
    """Score an email for ranking quality."""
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


def _rank_emails(emails, company_domain):
    """Deduplicate, filter, and rank emails by quality score."""
    seen = set()
    valid = []
    for raw in emails:
        email = _normalize_email(raw)
        if not email or email in seen or _is_low_value_email(email):
            continue
        seen.add(email)
        valid.append(email)
    return sorted(valid, key=lambda e: _email_score(e, company_domain), reverse=True)


def _extract_contact_name(text):
    """Extract contact person name from page text using regex patterns."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    title_words = r"(sales|export|business development|manager|director|president|founder|owner|ceo|coo|vp|leader)"
    generic = {
        "sales team", "contact us", "customer service", "support team",
        "export department", "info", "admin", "office",
    }
    nav_words = {
        "contact", "about", "products", "services", "solutions", "share",
        "facebook", "linkedin", "instagram", "youtube", "twitter", "tiktok",
    }

    for line in lines:
        low = line.lower()
        if len(line) > 180:
            continue
        if re.search(title_words, low, re.I):
            matches = re.findall(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}\b", line)
            for name in matches:
                name = re.sub(
                    r"^(Sales|Export|Business Development|Manager|Director|President|Founder|Owner|CEO|COO|VP|Leader)\s+",
                    "",
                    name,
                    flags=re.I,
                ).strip()
                lowered_name = name.lower()
                if lowered_name in generic or any(word in lowered_name for word in nav_words):
                    continue
                if len(name) <= 60:
                    return name
    return ""


def _is_same_site_url(url, company_domain):
    """Check if a URL belongs to the same site."""
    domain = extract_domain(url)
    return bool(domain and company_domain and (domain == company_domain or domain.endswith("." + company_domain)))


def _social_type(url):
    """Detect social platform from URL."""
    domain = extract_domain(url)
    for social_domain, social_name in SOCIAL_DOMAINS.items():
        if social_domain in domain:
            return social_name
    return ""


def _looks_like_share_link(url):
    """Check if a URL looks like a social share link (not a profile page)."""
    lowered = url.lower()
    return any(
        token in lowered
        for token in (
            "/share", "sharer", "intent/tweet", "share?url=", "addthis",
            "pinterest.com/pin/create", "linkedin.com/share",
        )
    )


def _extract_social_links_v2(links):
    """Extract social profile links from page links (V2, skip share links)."""
    socials = {}
    for link in links:
        href = link.get("href", "")
        if not href or _looks_like_share_link(href):
            continue
        social = _social_type(href)
        if not social or social in socials:
            continue
        if social == "linkedin" and "/company/" not in href.lower():
            continue
        socials[social] = href.split("?", 1)[0]
    return socials


async def _scrape_social_public_pages(page, social_links, timeout_ms):
    """Try Facebook/Instagram/YouTube public pages when emails are low quality."""
    texts = []
    emails = []
    phones = []
    for social in ("facebook", "instagram", "youtube"):
        url = social_links.get(social)
        if not url:
            continue
        try:
            print_progress("SCRAPE", f"    Social fallback: {social} -> {url[:60]}...")
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            if resp and resp.status >= 400:
                continue
            snapshot = await _collect_page_snapshot(page)
            text = snapshot["text"]
            texts.append(text[:1500])
            emails.extend(_extract_emails_v2(text, snapshot["html"], snapshot["hrefs"]))
            phones.extend(extract_phones(text))
            await asyncio.sleep(random.uniform(1, 2))
        except Exception as e:
            print_progress("SCRAPE", f"    Social {social} error: {str(e)[:80]}")
            continue
    return {
        "text": "\n".join(texts),
        "emails": emails,
        "phones": phones,
    }


# ---------------------------------------------------------------------------
# V1 scrape_company (unchanged)
# ---------------------------------------------------------------------------

async def scrape_facebook_page(page, fb_url, timeout_ms):
    """Visit a Facebook page and extract contact info (email, phone) — V1."""
    emails = []
    phones = []
    try:
        print_progress("SCRAPE", f"    Visiting Facebook: {fb_url[:60]}...")
        response = await page.goto(fb_url, wait_until="domcontentloaded", timeout=timeout_ms)
        if response and response.status < 400:
            body_text = await page.evaluate("() => document.body ? document.body.innerText : ''")
            text = clean_text(body_text)
            emails = extract_emails(text + " " + fb_url)
            phones = extract_phones(text)
            await asyncio.sleep(random.uniform(1, 2))
    except Exception as e:
        print_progress("SCRAPE", f"    Facebook scrape error: {str(e)[:80]}")
    return emails, phones


async def scrape_company(page, company, timeout_ms):
    """Scrape a single company website (V1). Merges findings into the existing record."""
    url = company.get("website", company.get("url", ""))
    rank = company.get("rank", 0) or company.get("_rank", 0)
    domain = company.get("_domain", extract_domain(url))

    scrape_state = {
        "scrape_status": "failed",
        "homepage_text": "",
        "about_text": "",
        "products_services": "",
        "location": "",
        "description": company.get("_snippet", ""),
        "emails": [],
        "phones": [],
        "linkedin": "",
        "pages_visited": [],
        "scrape_errors": [],
    }

    try:
        print_progress("SCRAPE", f"  [{rank}] Loading {url}")
        response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)

        if response and response.status >= 400:
            scrape_state["scrape_errors"].append(f"HTTP {response.status}")
            scrape_state["scrape_status"] = "failed"
            return company, scrape_state

        title = await page.title()
        if title:
            company["company_name"] = title

        body_text = await page.evaluate("() => document.body ? document.body.innerText : ''")
        scrape_state["homepage_text"] = clean_text(body_text)[:3000]

        all_text = body_text + " " + url
        scrape_state["emails"] = extract_emails(all_text)
        scrape_state["phones"] = extract_phones(body_text)
        scrape_state["linkedin"] = extract_linkedin(body_text, url)

        raw_html = await page.evaluate("() => document.documentElement.outerHTML")
        social_links = extract_social_links(raw_html, url)
        scrape_state["social_links"] = social_links

        meta_desc = await page.evaluate(
            """() => {
                const meta = document.querySelector('meta[name="description"]');
                return meta ? meta.content : '';
            }"""
        )
        if meta_desc:
            scrape_state["description"] = meta_desc

        location = await page.evaluate(
            """() => {
                const schema = document.querySelector('[itemtype*="Organization"] [itemprop="address"]');
                if (schema) return schema.textContent;
                const footer = document.querySelector('footer');
                if (footer) {
                    const match = footer.innerText.match(/[\\w\\s,]+(?:Street|St|Ave|Avenue|Blvd|Boulevard|Road|Rd|Drive|Dr|Suite|Ste|Floor|Fl)\\s*[\\w\\s,]+[\\d]{5}/i);
                    if (match) return match[0].trim();
                }
                return '';
            }"""
        )
        if location:
            scrape_state["location"] = location.strip()

        nav_links = await page.evaluate(
            """() => {
                const links = Array.from(document.querySelectorAll('a[href]'));
                return links.map(a => ({
                    href: a.href,
                    text: a.textContent.trim().toLowerCase()
                })).filter(l => l.text.length > 0 && l.text.length < 50);
            }"""
        )

        pages_scraped = 0
        max_pages = 3

        for nav_re in NAV_PATTERNS:
            if pages_scraped >= max_pages:
                break

            matched_links = [l for l in nav_links if nav_re.search(l["text"])]
            if not matched_links:
                continue

            link = matched_links[0]
            page_name = link["text"][:30]

            try:
                print_progress("SCRAPE", f"  [{rank}] Navigating to '{page_name}'")
                resp = await page.goto(link["href"], wait_until="domcontentloaded", timeout=timeout_ms)

                if resp and resp.status < 400:
                    page_text = await page.evaluate("() => document.body ? document.body.innerText : ''")
                    page_text = clean_text(page_text)[:3000]
                    scrape_state["pages_visited"].append(page_name)

                    if nav_re == NAV_PATTERNS[0]:  # About
                        scrape_state["about_text"] = page_text
                    elif nav_re == NAV_PATTERNS[1]:  # Contact
                        new_emails = extract_emails(page_text)
                        new_phones = extract_phones(page_text)
                        scrape_state["emails"] = list(set(scrape_state["emails"] + new_emails))
                        scrape_state["phones"] = list(set(scrape_state["phones"] + new_phones))
                        linkedin = extract_linkedin(page_text, link["href"])
                        if linkedin:
                            scrape_state["linkedin"] = linkedin
                        scrape_state["about_text"] = scrape_state["about_text"] or page_text
                    elif nav_re == NAV_PATTERNS[2]:  # Products
                        scrape_state["products_services"] = page_text[:2000]

                    pages_scraped += 1
                    await asyncio.sleep(random.uniform(2, 5))

            except Exception as e:
                scrape_state["scrape_errors"].append(f"Nav to '{page_name}': {str(e)[:100]}")
                continue

        if pages_scraped >= 2:
            scrape_state["scrape_status"] = "full"
        elif pages_scraped >= 1:
            scrape_state["scrape_status"] = "partial"
        else:
            scrape_state["scrape_status"] = "partial"

        # V1 Facebook fallback
        if not scrape_state["emails"] and social_links.get("facebook"):
            try:
                fb_emails, fb_phones = await scrape_facebook_page(page, social_links["facebook"], timeout_ms)
                if fb_emails:
                    scrape_state["emails"] = list(set(scrape_state["emails"] + fb_emails))
                    print_progress("SCRAPE", f"  [{rank}] Found {len(fb_emails)} email(s) from Facebook")
                if fb_phones:
                    scrape_state["phones"] = list(set(scrape_state["phones"] + fb_phones))
            except Exception:
                pass

    except Exception as e:
        error_msg = str(e)[:200]
        scrape_state["scrape_errors"].append(error_msg)
        print_error(f"  [{rank}] Failed to scrape {url}: {error_msg}")

    return company, scrape_state


# ---------------------------------------------------------------------------
# V2 scrape_company_v2
# ---------------------------------------------------------------------------

async def scrape_company_v2(page, company, timeout_ms):
    """Scrape a single company website (V2): 5-priority page matching, enhanced email extraction, contact name, social fallback."""
    url = company.get("website", "")
    rank = company.get("rank", 0) or company.get("_rank", 0)
    domain = company.get("_domain", extract_domain(url))

    all_text_parts = []
    about_text = ""
    products_text = ""
    location = ""
    description = company.get("_snippet", "")
    emails = []
    phones = []
    social_links = {}
    pages_scraped = 0
    errors = []

    try:
        print_progress("SCRAPE", f"  [{rank}] [V2] Loading {url}")
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)

        if resp and resp.status >= 400:
            company["_scrape_status"] = "failed"
            company["_scrape_errors"] = [f"HTTP {resp.status}"]
            return company

        # Load homepage snapshot
        home = await _collect_page_snapshot(page)
        if home["title"]:
            company["company_name"] = home["title"]

        # Determine sub-pages to visit
        page_targets = _pick_v2_pages(url, home["links"], domain)
        social_links.update(_extract_social_links_v2(home["links"]))

        print_progress("SCRAPE", f"  [{rank}] [V2] Pages to visit: {[pt for pt, _ in page_targets]}")

        for page_type, page_url in page_targets:
            try:
                if page_type != "home":
                    resp = await page.goto(page_url, wait_until="domcontentloaded", timeout=timeout_ms)
                    if resp and resp.status >= 400:
                        continue
                    snapshot = await _collect_page_snapshot(page)
                else:
                    snapshot = home

                pages_scraped += 1
                text = snapshot["text"]
                clean_t = snapshot["clean_text"]
                all_text_parts.append(clean_t[:3000])

                # V2 enhanced email extraction
                emails.extend(_extract_emails_v2(text, snapshot["html"], snapshot["hrefs"]))
                emails.extend(_extract_emails_v2(snapshot["footer_text"]))
                phones.extend(extract_phones(text))
                social_links.update(_extract_social_links_v2(snapshot["links"]))

                if page_type in ("about", "contact", "team") and not about_text:
                    about_text = clean_t[:3000]
                if page_type == "products" and not products_text:
                    products_text = clean_t[:2500]
                if not description:
                    description = clean_t[:300]
                if not location:
                    location_match = re.search(
                        r"[\w\s,.-]+(?:Street|St|Ave|Avenue|Blvd|Boulevard|Road|Rd|Drive|Dr|Suite|Ste|Floor|Fl)\s*[\w\s,.-]{5,80}",
                        text, re.I,
                    )
                    if location_match:
                        location = location_match.group(0).strip()

                if page_type != "home":
                    await asyncio.sleep(random.uniform(1, 2))

            except Exception as e:
                errors.append(f"{page_type}: {str(e)[:120]}")
                continue

        # Rank emails
        ranked_emails = _rank_emails(emails, domain)

        # Social fallback if no good emails
        if not ranked_emails or (ranked_emails and _email_score(ranked_emails[0], domain) < 20):
            print_progress("SCRAPE", f"  [{rank}] [V2] Low-quality emails, trying social pages...")
            social_data = await _scrape_social_public_pages(page, social_links, timeout_ms)
            emails.extend(social_data["emails"])
            phones.extend(social_data["phones"])
            all_text_parts.append(social_data["text"])
            ranked_emails = _rank_emails(emails, domain)

        # Extract contact name from combined text
        combined_text = "\n".join(all_text_parts)
        contact_name = _extract_contact_name(combined_text)

        # Deduplicate phones
        ranked_phones = []
        seen_phone_digits = set()
        for phone in phones:
            digits = re.sub(r"\D", "", phone)
            if len(digits) < 7 or digits in seen_phone_digits:
                continue
            seen_phone_digits.add(digits)
            ranked_phones.append(phone)

        # Merge into company record
        company["email"] = ", ".join(ranked_emails[:3])[:200]
        company["phone"] = ", ".join(ranked_phones[:5])[:200]
        company["contact_name"] = contact_name or company.get("contact_name", "")
        company["_scrape_status"] = "full" if pages_scraped >= 3 else "partial"
        company["_description"] = description
        company["_about_text"] = about_text or (combined_text[:3000] if combined_text else "")
        company["_products_services"] = products_text
        company["_location"] = location
        company["_linkedin"] = social_links.get("linkedin", "")
        company["_social_links"] = social_links
        company["_homepage_text"] = all_text_parts[0][:3000] if all_text_parts else ""
        company["_v2_pages_scraped"] = pages_scraped
        company["_scrape_errors"] = errors

    except Exception as e:
        error_msg = str(e)[:200]
        errors.append(error_msg)
        print_error(f"  [{rank}] [V2] Failed to scrape {url}: {error_msg}")
        company["_scrape_status"] = "failed"
        company["_scrape_errors"] = errors

    return company


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main_async():
    parser = argparse.ArgumentParser(description="Phase 2: Scrape company websites")
    parser.add_argument("--input", required=True, help="Input JSON from Phase 1")
    parser.add_argument("--output", default="scraped_results.json", help="Output JSON file")
    parser.add_argument("--timeout", type=int, default=30, help="Page load timeout in seconds")
    parser.add_argument("--max-concurrent", type=int, default=3, help="Max concurrent browsers (unused, always 1)")
    parser.add_argument("--version", choices=["v1", "v2"], default="v2", help="Pipeline version")
    args = parser.parse_args()

    load_env()

    search_data = read_json(args.input)
    companies = search_data.get("companies", [])
    is_v2 = args.version == "v2"
    print_progress("SCRAPE", f"Version: {args.version}")
    print_progress("SCRAPE", f"Loaded {len(companies)} companies from {args.input}")

    timeout_ms = args.timeout * 1000
    status_counts = {"full": 0, "partial": 0, "failed": 0}
    start_time = time.time()

    async with async_playwright() as p:
        launch_kwargs = {"headless": True}
        chromium = _find_chromium()
        if chromium:
            launch_kwargs["executable_path"] = chromium
        else:
            print_progress("SCRAPE", "Using default Playwright chromium (may need headless shell)")

        # Linux root/container needs --no-sandbox
        if sys.platform == "linux" and os.getuid() == 0:
            launch_kwargs["args"] = ["--no-sandbox", "--disable-gpu"]

        browser = await p.chromium.launch(**launch_kwargs)

        for i, company in enumerate(companies):
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                viewport={"width": 1920, "height": 1080},
            )
            page = await context.new_page()

            if is_v2:
                company["rank"] = i
                updated_company = await scrape_company_v2(page, company, timeout_ms)
                companies[i] = updated_company
                status = updated_company.get("_scrape_status", "unknown")
            else:
                updated_company, scrape_state = await scrape_company(page, company, timeout_ms)
                # Merge scraped fields into the unified record
                updated_company["email"] = ", ".join(scrape_state["emails"])[:200]
                updated_company["phone"] = ", ".join(scrape_state["phones"])[:200]
                updated_company["_scrape_status"] = scrape_state["scrape_status"]
                updated_company["_description"] = scrape_state["description"]
                updated_company["_about_text"] = scrape_state["about_text"]
                updated_company["_products_services"] = scrape_state["products_services"]
                updated_company["_location"] = scrape_state["location"]
                updated_company["_linkedin"] = scrape_state["linkedin"]
                updated_company["_homepage_text"] = scrape_state["homepage_text"]
                updated_company["_scrape_errors"] = scrape_state["scrape_errors"]
                updated_company["_social_links"] = scrape_state.get("social_links", {})
                companies[i] = updated_company
                status = scrape_status = scrape_state["scrape_status"]

            emails_count = len(company.get("email", "").split(",")) if company.get("email") else 0
            phones_count = len(company.get("phone", "").split(",")) if company.get("phone") else 0
            domain = companies[i].get("_domain", "")
            elapsed = time.time() - start_time
            eta = elapsed / (i + 1) * (len(companies) - i - 1) if i + 1 < len(companies) else 0
            print_progress("SCRAPE", f"  [{i+1}/{len(companies)}] {domain} -> {status} (emails:{emails_count}, phones:{phones_count}) | elapsed {elapsed:.0f}s, ETA {eta:.0f}s")
            status_counts[status] = status_counts.get(status, 0) + 1

            await context.close()

            if i < len(companies) - 1:
                await asyncio.sleep(random.uniform(2, 5))

        await browser.close()

    output = {
        "metadata": {
            "total_input": len(companies),
            "version": args.version,
            "successfully_scraped": status_counts["full"],
            "partially_scraped": status_counts["partial"],
            "failed": status_counts["failed"],
        },
        "companies": companies,
    }

    write_json(args.output, output)

    print_progress("SCRAPE", f"Done. Full:{status_counts['full']}, Partial:{status_counts['partial']}, Failed:{status_counts['failed']}")
    print_progress("SCRAPE", f"Results saved to {args.output}")


def main():
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
