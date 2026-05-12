"""Phase 1: Search companies via Serper Google Search API.

Supports V1 (deterministic queries) and V2 (AI query expansion + multi-dimensional scoring + diversity selection).
"""

import argparse
import json
import os
import sys
import time
import random
import re
from pathlib import Path
from urllib.parse import urlparse

# Add scripts dir to path for utils import
sys.path.insert(0, str(Path(__file__).parent))
from utils import (
    load_env, write_json, print_progress, print_error,
    is_company_url, extract_domain, create_empty_records,
    VALID_CUSTOMER_TYPES, DEFAULT_CUSTOMER_TYPES, CUSTOMER_TYPE_TERMS,
    _serper_locale, _tokens_from_text,
)

try:
    import requests
except ImportError:
    print_error("requests not installed. Run: pip install requests")
    sys.exit(1)

try:
    import replicate
except ImportError:
    replicate = None

SERPER_URL = "https://google.serper.dev/search"
RESULTS_PER_PAGE = 10


# ---------------------------------------------------------------------------
# V1 query generation (unchanged)
# ---------------------------------------------------------------------------

def generate_queries(industry, country, keywords_list):
    """Generate multiple search query combinations (V1 deterministic)."""
    queries = []
    roles = keywords_list if keywords_list else ["company", "supplier"]

    for role in roles:
        queries.append(f'{industry} {role} in {country}')
        queries.append(f'top {industry} {role} {country}')
        queries.append(f'best {industry} {role} {country}')
        for suffix in ["manufacturer", "distributor", "wholesaler", "supplier"]:
            if suffix not in role.lower():
                queries.append(f'{industry} {suffix} {country}')

    # Deduplicate while preserving order
    seen = set()
    unique = []
    for q in queries:
        q_lower = q.lower().strip()
        if q_lower not in seen:
            seen.add(q_lower)
            unique.append(q.strip())
    return unique


# ---------------------------------------------------------------------------
# V2 customer type helpers
# ---------------------------------------------------------------------------

def _normalize_customer_types(raw):
    """Parse/validate customer types parameter into a list."""
    if raw is None:
        return list(DEFAULT_CUSTOMER_TYPES)
    if isinstance(raw, str):
        values = re.split(r"[\s,;/|]+", raw)
    elif isinstance(raw, list):
        values = [str(item) for item in raw]
    else:
        values = []
    normalized = []
    for value in values:
        key = value.strip().lower().replace("-", "_")
        if key in VALID_CUSTOMER_TYPES and key not in normalized:
            normalized.append(key)
    return normalized or list(DEFAULT_CUSTOMER_TYPES)


def _customer_type_terms(types):
    """Expand customer types into a flat list of search terms."""
    terms = []
    for t in types:
        for term in CUSTOMER_TYPE_TERMS.get(t, []):
            if term not in terms:
                terms.append(term)
    return terms


def _infer_role_type(title, snippet, url, customer_types):
    """Infer the customer role type from search result text."""
    text = f"{title or ''} {snippet or ''} {url or ''}".lower()
    for customer_type in customer_types:
        for term in CUSTOMER_TYPE_TERMS.get(customer_type, []):
            if term in text:
                return customer_type, term
    # Fallback: check all types
    for customer_type, terms in CUSTOMER_TYPE_TERMS.items():
        for term in terms:
            if term in text:
                return customer_type, term
    return "company", ""


# ---------------------------------------------------------------------------
# V2 AI query expansion
# ---------------------------------------------------------------------------

def _parse_ai_response(response_text):
    """Parse AI response, handling markdown code blocks and raw JSON."""
    text = response_text.strip()

    # Try to extract JSON from markdown code block
    code_block_match = re.search(r"```(?:json)?\s*\n?([\s\S]*?)\n?```", text)
    if code_block_match:
        text = code_block_match.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Try to find JSON object or array in the text
    for start_char, end_char in [("{", "}"), ("[", "]")]:
        start = text.find(start_char)
        end = text.rfind(end_char)
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass

    return None


def _fallback_queries_v2(industry, country, keywords, customer_types):
    """Deterministic fallback queries when AI expansion fails."""
    base_terms = [industry.strip()] if industry and industry.strip() else []
    refinements = [str(k).strip() for k in keywords if str(k).strip()]
    if refinements:
        base_terms.extend(refinements[:2])
    role_terms = _customer_type_terms(customer_types)[:6]
    queries = []
    for role in role_terms:
        for base in base_terms[:2] or [industry]:
            if base and country:
                queries.append(f"{base} {role} {country}")
    if industry and country:
        queries.extend([
            f"{industry} systems solutions {country}",
            f"{industry} architectural systems {country}",
            f"{industry} company contact {country}",
        ])
    seen = set()
    unique = []
    for query in queries:
        q = re.sub(r"\s+", " ", query).strip()
        key = q.lower()
        if q and key not in seen:
            seen.add(key)
            unique.append(q)
    return unique[:8] or generate_queries(industry, country, keywords)


def _generate_queries_v2(industry, country, keywords, customer_types):
    """Use AI to expand precise V2 search queries. Falls back to deterministic."""
    fallback = generate_queries(industry, country, keywords)

    if not replicate or not os.environ.get("REPLICATE_API_TOKEN"):
        print_progress("SEARCH", "V2: REPLICATE_API_TOKEN not set, using deterministic queries")
        return fallback

    role_terms = _customer_type_terms(customer_types)
    prompt = f"""Expand this B2B customer acquisition search into 5-8 precise Google queries.
Return only a JSON array of strings.

Industry: {industry}
Country/region: {country}
Extra keywords: {keywords}
Customer types: {customer_types}
Allowed role terms: {role_terms}

Rules:
- Every query must include the country/region.
- Prefer precise commercial/company website intents.
- Cover manufacturer/factory/producer, supplier/vendor/provider, systems/solutions, distributor/dealer/contractor/installer, and contact/email/inquiry where relevant to the requested customer types.
- Do not generate generic one-word searches.
- Do not generate more than 8 queries.
"""
    try:
        output = replicate.run(
            "openai/gpt-5.2",
            input={
                "messages": [
                    {"role": "system", "content": "You generate precise B2B Google search queries and return strict JSON only."},
                    {"role": "user", "content": prompt},
                ],
            },
        )
        response_text = "".join(output) if isinstance(output, list) else str(output)
        parsed = _parse_ai_response(response_text)

        if isinstance(parsed, list):
            raw_queries = parsed
        elif isinstance(parsed, dict):
            raw_queries = parsed.get("queries", [])
        else:
            raw_queries = []

        queries = []
        for item in raw_queries:
            query = re.sub(r"\s+", " ", str(item)).strip()
            if not query:
                continue
            if country and country.lower() not in query.lower():
                query = f"{query} {country}"
            if len(query.split()) < 3:
                continue
            if query.lower() not in {q.lower() for q in queries}:
                queries.append(query)

        result = queries[:8] or fallback
        print_progress("SEARCH", f"V2: AI generated {len(queries)} queries")
        return result
    except Exception as e:
        print_progress("SEARCH", f"V2: AI query expansion failed, using fallback: {str(e)[:100]}")
        return fallback


# ---------------------------------------------------------------------------
# V2 multi-dimensional scoring
# ---------------------------------------------------------------------------

def _score_search_result_v2(result, industry="", country="", customer_types=None):
    """Score a Serper result with 5 sub-dimensions (weighted sum)."""
    url = result.get("link", "") or ""
    title = result.get("title", "") or ""
    snippet = result.get("snippet", "") or ""
    text = f"{title} {snippet} {url}".lower()
    parsed = urlparse(url)
    domain = parsed.netloc.lower()
    if domain.startswith("www."):
        domain = domain[4:]
    path = parsed.path.lower()

    customer_types = customer_types or list(DEFAULT_CUSTOMER_TYPES)
    industry_tokens = _tokens_from_text(industry)
    country_tokens = _tokens_from_text(country)
    role_type, role_evidence = _infer_role_type(title, snippet, url, customer_types)

    official_score = 30
    industry_score = 0
    country_score = 0
    role_score = 0
    contact_likelihood_score = 0
    should_crawl = True
    reject_reason = ""
    select_reasons = []

    # Category-based rejection
    blocked_social = (
        "facebook.com", "instagram.com", "linkedin.com", "youtube.com",
        "x.com", "twitter.com", "tiktok.com", "pinterest.com", "reddit.com",
    )
    marketplace_or_directory = (
        "alibaba.com", "made-in-china.com", "globalsources.com", "amazon.com",
        "yellowpages.com", "thomasnet.com", "kompass.com", "zoominfo.com",
        "crunchbase.com", "yelp.com", "hotfrog.com", "foursquare.com",
    )
    content_sites = (
        "wikipedia.org", "medium.com", "blogspot.", "wordpress.com",
        "news", "press-release", "article", "directory", "catalog",
    )

    if not url or not parsed.scheme or not domain:
        reject_reason = "invalid_url"
        official_score = 0
        should_crawl = False
    elif any(site in domain for site in blocked_social):
        reject_reason = "social_result"
        official_score = 0
        should_crawl = False
    elif any(site in domain for site in marketplace_or_directory):
        reject_reason = "platform_or_directory"
        official_score = 0
        should_crawl = False
    elif re.search(r"\.(pdf|jpg|jpeg|png|gif|svg|css|js|zip)(\?|$)", url.lower()):
        reject_reason = "file_result"
        official_score = 0
        should_crawl = False
    elif any(token in domain or token in path for token in content_sites):
        reject_reason = "content_or_directory"
        official_score = 0
        should_crawl = False
    elif not is_company_url(url):
        reject_reason = "v1_company_url_filter"
        official_score = 0
        should_crawl = False
    else:
        # Official-looking signals
        if path in ("", "/"):
            official_score += 20
            select_reasons.append("short official-looking URL")
        if any(w in text for w in ("official", "manufacturer", "supplier", "company", "about us", "contact us")):
            official_score += 12
            select_reasons.append("title/snippet looks like a company website")

        # Industry relevance
        if any(w in text for w in ("products", "services", "solutions", "factory", "wholesale")):
            industry_score += 10
            select_reasons.append("contains product/service/system terms")
        if industry_tokens and any(token in text for token in industry_tokens):
            industry_score += 25
            select_reasons.append("matches industry keywords")

        # Country relevance
        if country_tokens and any(token in text for token in country_tokens):
            country_score += 25
            select_reasons.append("mentions target country/region")
        tld_hint = f".{country.strip().lower()[:2]}" if country and len(country.strip()) >= 2 else ""
        if country.lower() == "canada" and domain.endswith(".ca"):
            country_score += 15
            select_reasons.append("domain TLD matches Canada")
        elif country.lower() in ("usa", "united states") and domain.endswith(".us"):
            country_score += 15
            select_reasons.append("domain TLD matches United States")
        elif tld_hint and domain.endswith(tld_hint):
            country_score += 8

        # Role match
        if role_evidence:
            role_score += 25 if role_type in customer_types else 12
            select_reasons.append(f"matches role term: {role_evidence}")

        # Contact likelihood
        if any(w in text for w in ("contact", "email", "phone", "address", "inquiry", "enquiry")):
            contact_likelihood_score += 18
            select_reasons.append("has contact-likelihood terms")
        if any(w in path for w in ("/contact", "/about", "/products", "/services", "/solutions")):
            contact_likelihood_score += 8

        # Penalties
        if any(w in path for w in ("/blog/", "/news/", "/article/", "/post/")):
            official_score -= 35
        if any(w in text for w in ("top 10", "best ", "directory", "list of", "reviews")):
            official_score -= 25

        # Weighted composite score
        score = (
            official_score * 0.35
            + industry_score * 0.25
            + country_score * 0.20
            + role_score * 0.15
            + contact_likelihood_score * 0.05
        )
        if score < 30:
            should_crawl = False
            reject_reason = "low_score"

    if reject_reason:
        select_reason = ""
    else:
        score = locals().get("score", 0)
        select_reason = "; ".join(select_reasons[:4]) or "company website candidate selected by V2 scoring"

    enriched = dict(result)
    enriched.update({
        "_official_score": max(0, min(int(official_score), 100)),
        "_industry_score": max(0, min(int(industry_score), 100)),
        "_country_score": max(0, min(int(country_score), 100)),
        "_role_score": max(0, min(int(role_score), 100)),
        "_contact_likelihood_score": max(0, min(int(contact_likelihood_score), 100)),
        "_website_score": max(0, min(round(float(locals().get("score", 0)), 1), 100)),
        "_should_crawl": should_crawl,
        "_select_reason": select_reason,
        "_reject_reason": reject_reason,
        "_role_evidence": role_evidence,
        "_inferred_role_type": role_type,
    })
    return enriched


# ---------------------------------------------------------------------------
# V2 diversity selection
# ---------------------------------------------------------------------------

def _select_diverse_candidates_v2(candidates, num):
    """Select diverse candidates covering multiple customer types."""
    ranked = sorted(
        candidates,
        key=lambda item: float(item.get("_website_score", 0) or 0),
        reverse=True,
    )
    selected = []
    selected_domains = set()
    min_quality_score = 30

    # First pass: pick one per preferred customer type (in order of type list)
    for candidate in ranked:
        if len(selected) >= num:
            break
        domain = candidate.get("_domain", "")
        if domain in selected_domains:
            continue
        if float(candidate.get("_website_score", 0) or 0) < min_quality_score:
            continue
        selected.append(candidate)
        selected_domains.add(domain)

    return selected[:num]


# ---------------------------------------------------------------------------
# Serper search
# ---------------------------------------------------------------------------

def serper_search(query, api_key, num_results=10, country=""):
    """Call Serper API and return organic results."""
    headers = {
        "X-API-KEY": api_key,
        "Content-Type": "application/json",
    }
    payload = {
        "q": query,
        "num": num_results,
    }
    # Use locale-aware gl/hl if country is provided
    if country:
        gl, hl = _serper_locale(country)
        payload["gl"] = gl
        payload["hl"] = hl
    else:
        payload["gl"] = "us"
        payload["hl"] = "en"

    try:
        resp = requests.post(SERPER_URL, headers=headers, json=payload, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        return data.get("organic", [])
    except requests.exceptions.HTTPError as e:
        if e.response.status_code in (401, 403):
            print_error(f"Serper API authentication failed: {e}")
            print_error("Check your SERPER_API_KEY in .env file.")
            sys.exit(1)
        print_error(f"Serper API error for query '{query}': {e}")
        return []
    except requests.exceptions.RequestException as e:
        print_error(f"Network error for query '{query}': {e}")
        return []


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Phase 1: Search companies via Serper API")
    parser.add_argument("--industry", required=True, help="Target industry (e.g. 'LED', 'solar panel')")
    parser.add_argument("--country", required=True, help="Target country (e.g. 'USA', 'Germany')")
    parser.add_argument("--keywords", default="", help="Comma-separated role keywords (e.g. 'wholesale,distributor')")
    parser.add_argument("--num", type=int, default=30, help="Target number of companies")
    parser.add_argument("--customer-types", default="", help="Comma-separated customer types (V2, e.g. 'manufacturer,supplier')")
    parser.add_argument("--version", choices=["v1", "v2"], default="v2", help="Pipeline version (default: v2)")
    parser.add_argument("--output", default="search_results.json", help="Output JSON file path")
    args = parser.parse_args()

    load_env()

    api_key = os.environ.get("SERPER_API_KEY")
    if not api_key:
        print_error("SERPER_API_KEY not set in .env file.")
        sys.exit(1)

    keywords_list = [k.strip() for k in args.keywords.split(",") if k.strip()] if args.keywords else []
    customer_types = _normalize_customer_types(args.customer_types) if args.customer_types else list(DEFAULT_CUSTOMER_TYPES)

    print_progress("SEARCH", f"Version: {args.version}")
    print_progress("SEARCH", f"Searching for {args.num} companies in {args.industry} ({args.country})")
    if args.version == "v2":
        print_progress("SEARCH", f"Customer types: {customer_types}")

    start_time = time.time()
    is_v2 = args.version == "v2"

    # Generate queries
    if is_v2:
        queries = _generate_queries_v2(args.industry, args.country, keywords_list, customer_types)
    else:
        queries = generate_queries(args.industry, args.country, keywords_list)

    print_progress("SEARCH", f"Generated {len(queries)} search queries")

    companies = []
    seen_domains = set()
    queries_used = []

    if is_v2:
        # V2: AI query expansion -> Serper search -> multi-dimensional scoring -> diversity selection
        candidate_pool_size = args.num * 4
        scored_candidates = []

        for i, query in enumerate(queries):
            if len(scored_candidates) >= candidate_pool_size:
                break

            print_progress("SEARCH", f"Query {i + 1}/{len(queries)}: {query}")
            results = serper_search(query, api_key, RESULTS_PER_PAGE, args.country)
            queries_used.append({"query": query, "results_found": len(results)})

            for result in results:
                if len(scored_candidates) >= candidate_pool_size:
                    break

                # Score each result
                scored = _score_search_result_v2(result, args.industry, args.country, customer_types)

                if not scored.get("_should_crawl"):
                    continue

                url = scored.get("link", "")
                domain = extract_domain(url)
                if domain in seen_domains:
                    continue

                seen_domains.add(domain)
                record = create_empty_records(1)[0]
                record["company_name"] = scored.get("title", "")
                record["website"] = url
                record["_domain"] = domain
                record["_snippet"] = scored.get("snippet", "")
                record["_query"] = query
                # V2 score fields
                record["_website_score"] = scored["_website_score"]
                record["_official_score"] = scored["_official_score"]
                record["_industry_score"] = scored["_industry_score"]
                record["_country_score"] = scored["_country_score"]
                record["_role_score"] = scored["_role_score"]
                record["_contact_likelihood_score"] = scored["_contact_likelihood_score"]
                record["_select_reason"] = scored["_select_reason"]
                record["_reject_reason"] = scored["_reject_reason"]
                record["_role_evidence"] = scored["_role_evidence"]
                record["_inferred_role_type"] = scored["_inferred_role_type"]
                scored_candidates.append(record)

            elapsed = time.time() - start_time
            eta = elapsed / (i + 1) * (len(queries) - i - 1) if i + 1 < len(queries) else 0
            print_progress("SEARCH", f"  Scored {len(scored_candidates)}/{candidate_pool_size} candidates | elapsed {elapsed:.0f}s, ETA {eta:.0f}s")

            if i < len(queries) - 1 and len(scored_candidates) < candidate_pool_size:
                delay = random.uniform(1.0, 2.5)
                time.sleep(delay)

        # Diversity selection
        companies = _select_diverse_candidates_v2(scored_candidates, args.num)
        print_progress("SEARCH", f"Diversity selection: {len(scored_candidates)} candidates -> {len(companies)} selected")

    else:
        # V1: original flow
        for i, query in enumerate(queries):
            if len(companies) >= args.num:
                break

            print_progress("SEARCH", f"Query {i + 1}/{len(queries)}: {query}")
            results = serper_search(query, api_key, RESULTS_PER_PAGE, args.country)
            queries_used.append({"query": query, "results_found": len(results)})

            for result in results:
                if len(companies) >= args.num:
                    break

                url = result.get("link", "")
                if not url or not is_company_url(url):
                    continue

                domain = extract_domain(url)
                if domain in seen_domains:
                    continue

                seen_domains.add(domain)
                record = create_empty_records(1)[0]
                record["company_name"] = result.get("title", "")
                record["website"] = url
                record["_domain"] = domain
                record["_snippet"] = result.get("snippet", "")
                record["_query"] = query
                companies.append(record)

            elapsed = time.time() - start_time
            eta = elapsed / (i + 1) * (len(queries) - i - 1) if i + 1 < len(queries) else 0
            print_progress("SEARCH", f"  Collected {len(companies)}/{args.num} companies | elapsed {elapsed:.0f}s, ETA {eta:.0f}s")

            if i < len(queries) - 1 and len(companies) < args.num:
                delay = random.uniform(1.0, 2.5)
                time.sleep(delay)

    # Build output
    output = {
        "metadata": {
            "industry": args.industry,
            "country": args.country,
            "keywords": args.keywords,
            "customer_types": customer_types if is_v2 else [],
            "version": args.version,
            "target_count": args.num,
            "actual_count": len(companies),
            "queries_used": queries_used,
        },
        "companies": companies,
    }

    write_json(args.output, output)

    print_progress("SEARCH", f"Done. Found {len(companies)} companies, saved to {args.output}")
    if len(companies) < args.num:
        print_progress("SEARCH", f"WARNING: Only found {len(companies)}/{args.num} target companies")

    return output


if __name__ == "__main__":
    main()
