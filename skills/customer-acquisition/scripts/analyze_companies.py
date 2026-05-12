"""Phase 3: Analyze companies using Replicate AI (openai/gpt-5.2).

Supports V2 score-aware analysis (injects V2 scoring context into prompt),
company name cleaning, own-company detection, and post-analysis target validation.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).parent))
from utils import load_env, read_json, write_json, print_progress, print_error, _tokens_from_text

try:
    import replicate
except ImportError:
    print_error("replicate not installed. Run: pip install replicate")
    sys.exit(1)

SYSTEM_PROMPT = """你是一位资深的B2B业务分析师，专精于国际市场客户开发。你的任务是根据抓取到的公司官网信息，全面评估每家公司的客户价值，并生成可直接用于业务跟进的分析报告。

## 分析要求

1. **基于抓取信息客观评估**，不要编造信息。如果信息不足以判断，明确标注"信息不足"。
2. **市场匹配判断要准确**：如果用户目标市场是美国，而这家公司明显是中国企业且主要面向国内市场，应如实标注地区不匹配。
3. **区分客户公司与我司信息**：`待分析公司` 是潜在客户，`我司信息` 只是用于判断业务匹配。严禁把我司名称、我司国家、我司产品当成客户公司的 `company_name`、`country` 或官网信息。
4. **所有输出必须是合法的 JSON 格式**，不要在 JSON 外附加任何文字。

## 输出 JSON 结构

{
  "company_name": "公司英文名称（从官网提取）",
  "country": "公司所在国家/地区（如 United States, China, Germany 等）",
  "industry_keywords": ["关键词1", "关键词2", "关键词3"],
  "supply_chain_role": "制造商/批发商/品牌商/服务商/渠道商/其他",

  "ai_summary": "（这是一段完整可读的分析摘要，必须包含以下全部7个要点，用编号分段）

【1.公司概况】这家公司是做什么的，主营产品或服务是什么，属于什么行业，处在产业链的什么位置（制造商/批发商/品牌商/服务商/渠道商）。

【2.市场与地区】这家公司服务的市场和区域是什么，是否与用户要求的目标地区匹配。如果目标地区是北美但这家公司主要面向中国国内市场，要明确指出不匹配。

【3.潜在需求】从官网公开信息推断这家公司可能需要什么资源、什么服务、什么供应能力（如原材料采购、OEM代工、海外渠道代理、技术合作等）。

【4.近期动态】这家公司最近有没有动态线索，如新产品发布、参加展会、业务扩张、招聘信息、博客/新闻更新等。这些都可以作为开发信的切入点。如果未发现近期动态，明确说明。

【5.匹配理由】明确说明为什么这家公司值得联系，从行业匹配、地区匹配、产品匹配、潜在合作点等角度分析。如果匹配度低，也要说明原因。

【6.缺失信息】列出分析中缺失的关键信息，如没有找到邮箱、没有明确联系人、没有定价信息、没有明显近期动态等。

【7.置信度评分】给出0-100分的置信度分数，表示对"这是一家值得开发的潜在客户"的信心。100分=非常有价值且信息充分，0分=完全不相关或信息严重不足。",

  "business_match_points": "（简洁明确的业务匹配切入点描述，2-4句话）从价格优势、交期优势、定制能力、过往案例匹配、供应链能力、认证资质等角度分析我司最适合从什么角度切入。这一列决定了后续开发信不会写成泛泛而谈。",

  "market_match": "High/Medium/Low",
  "confidence_score": 75,
  "outreach_suggestion": "开发信切入建议（含邮件主题建议，要具体、可操作）",
  "contact_name": "官网明确出现的个人姓名；如果只是部门、职位、团队、邮箱前缀、建议联系对象、信息不足或推测结果，必须填空字符串。不要填写 Sales Team、Overseas Sales、President、信息不足、建议联系... 等非个人姓名内容"
}"""


# ---------------------------------------------------------------------------
# Profile loading (unchanged)
# ---------------------------------------------------------------------------

def load_profile(profile_path):
    """Load and validate a company profile JSON file."""
    try:
        profile = read_json(profile_path)
        if not profile.get("company_name"):
            print_error(f"WARNING: profile.json missing 'company_name' field, ignoring profile.")
            return None
        return profile
    except Exception as e:
        print_error(f"WARNING: Failed to load profile {profile_path}: {e}")
        return None


def build_profile_section(profile, my_company, my_products):
    """Build a structured '我司信息' section from profile.json data."""
    company_name = my_company or profile.get("company_name", "")
    one_line_intro = profile.get("one_line_intro", "")

    lines = []
    lines.append("公司名称: {company_name}")
    if one_line_intro:
        lines.append(f"一句话介绍: {one_line_intro}")

    products = profile.get("products", [])
    if products:
        lines.append("")
        lines.append("--- 产品线 ---")
        for p in products:
            sp = p.get("key_selling_points", [])
            sp_text = "；".join(sp) if sp else ""
            lines.append(f"• {p['name']}")
            if sp_text:
                lines.append(f"  卖点: {sp_text}")

    competencies = profile.get("core_competencies", [])
    if competencies:
        lines.append("")
        lines.append("--- 核心竞争力 ---")
        for c in competencies:
            lines.append(f"• {c['competency']}: {c.get('evidence', c.get('description', ''))}")

    cases = [cs for cs in profile.get("case_studies", []) if cs.get("usable_in_outreach")]
    if cases:
        international = [c for c in cases if c.get("country") and c["country"] not in ("中国",)]
        domestic = [c for c in cases if c.get("country") in ("中国",)]
        selected = (international[:7] + domestic[:3])[:10]
        lines.append("")
        lines.append("--- 代表性案例 ---")
        for cs in selected:
            proj = cs.get("project_en", cs.get("project", ""))
            country = cs.get("country", "")
            prods = ", ".join(cs.get("products_used", []))
            highlight = cs.get("key_highlight", "")
            lines.append(f"• {proj}（{country}）| 产品: {prods} | 亮点: {highlight}")

    usps = profile.get("unique_selling_points", [])
    if usps:
        lines.append("")
        lines.append("--- 独特卖点 ---")
        for u in usps:
            lines.append(f"• {u}")

    certs = profile.get("certifications", [])
    if certs:
        lines.append("")
        lines.append("--- 资质认证 ---")
        for c in certs:
            lines.append(f"• {c}")

    models = profile.get("cooperation_models", [])
    if models:
        lines.append("")
        lines.append("--- 合作模式 ---")
        for m in models:
            lines.append(f"• {m['model']}: {m.get('description', '')}")

    guide = profile.get("customer_matching_guide", [])
    if guide:
        lines.append("")
        lines.append("--- 客户匹配指南（请据此判断待分析公司属于哪种类型，并参考对应建议） ---")
        for g in guide:
            pp = "；".join(g.get("priority_points", []))
            lines.append(f"• {g['customer_type']}: 重点强调 {pp}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# V2 company name cleaning and own-company detection
# ---------------------------------------------------------------------------

def _clean_company_name(name):
    """Clean company name by removing common suffixes and boilerplate."""
    if not name:
        return name
    # Remove " - Home", " | Official Site", etc.
    name = re.split(r"\s*[|\-–—]\s*(?:Home|Welcome|Official Site|首页|欢迎|官方网站)\s*$", name, flags=re.IGNORECASE)[0]
    # Remove " - WordPress", " | Shopify", etc.
    name = re.split(r"\s*[|\-–—]\s*(?:WordPress|Shopify|Wix|Squarespace|Weebly|GitHub Pages)\s*$", name, flags=re.IGNORECASE)[0]
    # Remove trailing pipe/dash sections that look like taglines
    parts = re.split(r"\s*[|\-–—]\s+", name)
    if len(parts) > 1:
        main = parts[0].strip()
        rest = " ".join(parts[1:]).strip()
        if len(rest) > len(main) or re.match(r"^(Home|Welcome|首页|欢迎)", rest, re.IGNORECASE):
            name = main
    name = name.strip()
    if len(name) > 80:
        name = name[:80].rstrip()
    return name


def _name_fingerprint(name):
    """Create a normalized fingerprint for name comparison."""
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (name or "").lower())


def _domain_fallback_name(company):
    """Generate a company name from the domain as fallback."""
    domain = company.get("_domain", "") or urlparse(company.get("website", "")).netloc
    if domain.startswith("www."):
        domain = domain[4:]
    stem = domain.split(".")[0] if domain else ""
    return stem.replace("-", " ").replace("_", " ").title()


def _looks_like_own_company(name, domain, profile):
    """Check if a name matches the user's own company (prevents AI confusion)."""
    if not name or not profile:
        return False
    value_fp = _name_fingerprint(name)
    own_names = [
        profile.get("company_name"),
    ]
    for own_name in own_names:
        own_fp = _name_fingerprint(str(own_name or ""))
        if own_fp and (own_fp in value_fp or value_fp in own_fp):
            return True
    return False


# ---------------------------------------------------------------------------
# V2 country alias matching
# ---------------------------------------------------------------------------

def _country_aliases(country):
    """Get country alias list for flexible matching."""
    country_lower = (country or "").strip().lower()
    alias_map = {
        "usa": ["usa", "united states", "america", ".us"],
        "united states": ["usa", "united states", "america", ".us"],
        "美国": ["usa", "united states", "america", ".us", "美国"],
        "uk": ["uk", "united kingdom", "britain", ".uk"],
        "united kingdom": ["uk", "united kingdom", "britain", ".uk"],
        "英国": ["uk", "united kingdom", "britain", ".uk", "英国"],
        "canada": ["canada", "canadian", ".ca"],
        "加拿大": ["canada", "canadian", ".ca", "加拿大"],
        "brazil": ["brazil", "brasil", "brazilian", ".br"],
        "brasil": ["brazil", "brasil", "brazilian", ".br"],
        "巴西": ["brazil", "brasil", "brazilian", ".br", "巴西"],
        "china": ["china", "chinese", ".cn"],
        "中国": ["china", "chinese", ".cn", "中国"],
        "japan": ["japan", "japanese", ".jp"],
        "日本": ["japan", "japanese", ".jp", "日本"],
        "south korea": ["south korea", "korea", "korean", ".kr"],
        "韩国": ["south korea", "korea", "korean", ".kr", "韩国"],
        "uae": ["uae", "united arab emirates", ".ae"],
        "saudi arabia": ["saudi arabia", ".sa"],
        "australia": ["australia", "australian", ".au"],
        "germany": ["germany", "german", ".de"],
    }
    return alias_map.get(country_lower, [country_lower] if country_lower else [])


def _country_matches(value, target_country):
    """Check if a value text mentions the target country (via aliases)."""
    text = (value or "").lower()
    aliases = _country_aliases(target_country)
    return bool(aliases and any(alias in text for alias in aliases))


def _matches_target_requirements(company, target_country="", target_industry=""):
    """Post-analysis validation: check if the AI analysis still matches target country/industry."""
    if target_country:
        country_text = " ".join(
            str(company.get(k, ""))
            for k in ("country", "_location", "_domain", "website")
        ).lower()
        aliases = _country_aliases(target_country)
        if not any(alias in country_text for alias in aliases):
            return False

    if target_industry:
        haystack = " ".join(
            str(company.get(k, ""))
            for k in (
                "company_name", "industry", "_description",
                "_about_text", "_products_services", "ai_summary", "business_match_points",
            )
        ).lower()
        tokens = _tokens_from_text(target_industry)
        if tokens and not any(token in haystack for token in tokens):
            return False

    return True


# ---------------------------------------------------------------------------
# Prompt building (V2-enhanced)
# ---------------------------------------------------------------------------

def build_user_prompt(company, my_company, my_products, profile=None):
    """Build the user prompt for AI analysis. V2: injects scoring context."""
    company_section = f"""请分析以下公司信息，评估其作为客户的潜在价值。

=== 待分析公司 ===
公司名称: {company.get('company_name', 'N/A')}
网站: {company.get('website', company.get('url', 'N/A'))}
域名: {company.get('_domain', 'N/A')}

公司简介/描述:
{company.get('_description', 'N/A')}

About页面内容:
{company.get('_about_text', 'N/A')[:3000]}

产品/服务:
{company.get('_products_services', 'N/A')[:2000]}

所在地: {company.get('_location', 'N/A')}
邮箱: {company.get('email', 'N/A')}
电话: {company.get('phone', 'N/A')}
LinkedIn: {company.get('_linkedin', 'N/A')}
社媒链接: {json.dumps(company.get('_social_links', {}), ensure_ascii=False) if company.get('_social_links') else 'N/A'}
"""

    # V2: inject scoring context if available
    if company.get("_select_reason") or company.get("_role_evidence"):
        company_section += f"""

V2 candidate selection context:
select_reason: {company.get('_select_reason', '')}
inferred_role_type: {company.get('_inferred_role_type', '')}
role_evidence: {company.get('_role_evidence', '')}
scores: official={company.get('_official_score', '')}, industry={company.get('_industry_score', '')}, country={company.get('_country_score', '')}, role={company.get('_role_score', '')}, contact_likelihood={company.get('_contact_likelihood_score', '')}, website={company.get('_website_score', '')}
"""

    if profile:
        # V2: mark profile section to prevent AI confusion
        company_section += "\n\n=== 我司信息（仅用于业务匹配，不是待分析客户） ===\n"
        company_section += "下面资料属于发起开发的我方公司，只能用于判断合作切入点。\n"
        company_section += "不要把这里的公司名称、所在地、产品写入待分析公司的 company_name/country。\n\n"
        company_section += build_profile_section(profile, my_company, my_products)
    elif my_company and my_products:
        company_section += f"""
=== 我司信息 ===
公司名称: {my_company}
主要产品/服务: {my_products}
"""
    else:
        company_section += """
=== 我司信息 ===
未提供，请仅基于公司信息进行客观分析。
"""

    return company_section + "\n请严格按照 JSON 格式返回分析结果。"


# ---------------------------------------------------------------------------
# AI response parsing (unchanged)
# ---------------------------------------------------------------------------

def parse_ai_response(response_text):
    """Parse AI response, handling markdown code blocks and raw JSON."""
    text = response_text.strip()

    code_block_match = re.search(r"```(?:json)?\s*\n?([\s\S]*?)\n?```", text)
    if code_block_match:
        text = code_block_match.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    brace_start = text.find("{")
    brace_end = text.rfind("}")
    if brace_start != -1 and brace_end != -1:
        try:
            return json.loads(text[brace_start:brace_end + 1])
        except json.JSONDecodeError:
            pass

    return None


# ---------------------------------------------------------------------------
# Contact name cleaning (unchanged)
# ---------------------------------------------------------------------------

def clean_contact_name(value):
    """Keep contact_name conservative: only explicit individual names survive."""
    if not value:
        return ""

    name = str(value).strip()
    if not name:
        return ""

    name = re.sub(r"\s*[（(][^（）()]*[）)]\s*$", "", name).strip()
    lowered = name.lower()
    invalid_text = [
        "info", "sales", "support", "contact", "team", "department", "dept",
        "office", "service", "customer", "marketing", "overseas", "general",
        "admin", "company", "manager", "director", "president", "ceo",
        "unknown", "not available", "not found", "n/a", "none",
        "信息不足", "无法", "建议", "联系", "部门", "团队", "销售", "采购", "负责人", "邮箱",
    ]
    if any(token in lowered for token in invalid_text):
        return ""

    if "@" in name or "http" in name.lower():
        return ""
    if re.search(r"[/\\|;；、]", name):
        return ""
    if re.search(r"\d", name):
        return ""
    if len(name) > 40:
        return ""
    if re.fullmatch(r"[A-Z]{3,}", name):
        return ""

    return name


# ---------------------------------------------------------------------------
# Single company analysis (unchanged)
# ---------------------------------------------------------------------------

def analyze_single_company(company, my_company, my_products, max_retries=2, profile=None):
    """Analyze a single company using Replicate API. Returns merged data dict."""
    user_prompt = build_user_prompt(company, my_company, my_products, profile=profile)

    for attempt in range(max_retries + 1):
        try:
            output = replicate.run(
                "openai/gpt-5.2",
                input={
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )

            if isinstance(output, list):
                response_text = "".join(output)
            else:
                response_text = str(output)

            analysis = parse_ai_response(response_text)

            if analysis is None:
                print_error(f"  Failed to parse AI response (attempt {attempt + 1})")
                if attempt < max_retries:
                    time.sleep(2)
                    continue
                analysis = {
                    "parse_error": True,
                    "raw_response": response_text[:2000],
                    "ai_summary": response_text[:500],
                    "confidence_score": 0,
                }

            return analysis

        except Exception as e:
            print_error(f"  Replicate API error (attempt {attempt + 1}): {str(e)[:200]}")
            if attempt < max_retries:
                time.sleep(3)
                continue
            return {
                "parse_error": True,
                "error": str(e)[:500],
                "ai_summary": "",
                "confidence_score": 0,
            }


# ---------------------------------------------------------------------------
# V2 merge with name cleaning and own-company detection
# ---------------------------------------------------------------------------

def merge_ai_fields(company, analysis, profile=None):
    """Merge AI analysis fields into the existing unified record.
    V2: adds company name cleaning, own-company detection.
    """
    if analysis.get("parse_error"):
        company["parse_error"] = True
        company["_ai_error"] = analysis.get("error", "AI response parse failed")
        return company

    # V2: company name with cleaning and own-company detection
    ai_name = analysis.get("company_name", "")
    if ai_name and not _looks_like_own_company(ai_name, company.get("_domain", ""), profile):
        company["company_name"] = _clean_company_name(ai_name)
    else:
        company["company_name"] = _clean_company_name(company.get("company_name", ""))
    if _looks_like_own_company(company.get("company_name", ""), company.get("_domain", ""), profile):
        company["company_name"] = _domain_fallback_name(company)

    # Country from AI, fallback to scraped location
    country = analysis.get("country", "") or company.get("_location", "")
    if _looks_like_own_company(country, company.get("_domain", ""), profile):
        country = company.get("_location", "")
    if country and len(country) > 50:
        country = country[:50]
    company["country"] = country

    # Industry keywords as comma-separated string
    industry_kw = analysis.get("industry_keywords", [])
    if isinstance(industry_kw, list):
        company["industry"] = ", ".join(str(k) for k in industry_kw[:5])
    else:
        company["industry"] = str(industry_kw)

    # Other AI fields
    company["company_role"] = analysis.get("supply_chain_role", "")
    # contact_name: prefer V2 scrape-stage name, use AI name only if scrape didn't find one
    ai_contact = clean_contact_name(analysis.get("contact_name", ""))
    if ai_contact and not company.get("contact_name"):
        company["contact_name"] = ai_contact
    company["ai_summary"] = analysis.get("ai_summary", "")
    company["business_match_points"] = analysis.get("business_match_points", "")
    company["outreach_content"] = analysis.get("outreach_suggestion", "")

    # Store AI metadata in underscore-prefixed keys
    company["_market_match"] = analysis.get("market_match", "")
    company["_confidence_score"] = analysis.get("confidence_score", 0)

    return company


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Phase 3: AI analysis via Replicate")
    parser.add_argument("--input", required=True, help="Input JSON from Phase 2")
    parser.add_argument("--output", default="analyzed_results.json", help="Output JSON file")
    parser.add_argument("--my-company", default="", help="Your company name (optional, overrides profile)")
    parser.add_argument("--my-products", default="", help="Your products/services description (optional, overrides profile)")
    parser.add_argument("--my-profile", default="", help="Path to company-profile skill's profile.json (optional, enriches AI analysis)")
    parser.add_argument("--max-retries", type=int, default=2, help="Max retries per company")
    parser.add_argument("--target-country", default="", help="Target country for post-analysis validation (V2)")
    parser.add_argument("--target-industry", default="", help="Target industry for post-analysis validation (V2)")
    parser.add_argument("--version", choices=["v1", "v2"], default="v2", help="Pipeline version")
    args = parser.parse_args()

    load_env()

    api_token = os.environ.get("REPLICATE_API_TOKEN")
    if not api_token:
        print_error("REPLICATE_API_TOKEN not set in .env file.")
        sys.exit(1)

    scraped_data = read_json(args.input)
    companies = scraped_data.get("companies", [])
    is_v2 = args.version == "v2"

    print_progress("ANALYZE", f"Version: {args.version}")

    # Load profile if provided
    profile = None
    if args.my_profile:
        profile = load_profile(args.my_profile)
        if profile:
            if not args.my_company:
                args.my_company = profile.get("company_name", "")
            if not args.my_products:
                prods = profile.get("products", [])
                args.my_products = "; ".join(p.get("name", "") for p in prods[:3])
            print_progress("ANALYZE", f"Loaded company profile: {profile.get('company_name', '')}")

    # Use target country/industry from input metadata if not explicitly provided
    metadata = scraped_data.get("metadata", {})
    target_country = args.target_country or metadata.get("country", "")
    target_industry = args.target_industry or metadata.get("industry", "")

    # Warn if no company info at all
    if not args.my_company and not args.my_products and not profile:
        print_progress("ANALYZE", "WARNING: --my-company/--my-products not provided and no profile loaded. AI analysis will lack match scoring context.")

    # Filter out failed companies
    viable = [c for c in companies if c.get("_scrape_status") != "failed"]
    skipped = len(companies) - len(viable)

    print_progress("ANALYZE", f"Loaded {len(companies)} companies, {skipped} failed, {len(viable)} to analyze")

    analyzed = []
    filtered_out = 0
    start_time = time.time()

    for i, company in enumerate(viable):
        domain = company.get("_domain", "unknown")
        print_progress("ANALYZE", f"  [{i+1}/{len(viable)}] Analyzing {domain}...")

        analysis = analyze_single_company(company, args.my_company, args.my_products, args.max_retries, profile=profile)

        merged = merge_ai_fields(company, analysis, profile=profile)

        # V2: post-analysis target validation
        if is_v2 and (target_country or target_industry):
            if not _matches_target_requirements(merged, target_country, target_industry):
                print_progress("ANALYZE", f"    -> FILTERED: does not match target requirements")
                filtered_out += 1
                continue

        analyzed.append(merged)

        confidence = analysis.get("confidence_score", 0)
        match = analysis.get("market_match", "N/A")
        elapsed = time.time() - start_time
        eta = elapsed / (i + 1) * (len(viable) - i - 1) if i + 1 < len(viable) else 0
        print_progress("ANALYZE", f"    -> match:{match}, confidence:{confidence} | elapsed {elapsed:.0f}s, ETA {eta:.0f}s")

        # Rate limiting
        if i < len(viable) - 1:
            time.sleep(1)

    output = {
        "metadata": {
            "total_input": len(companies),
            "analyzed": len(analyzed),
            "skipped_failed": skipped,
            "filtered_v2": filtered_out if is_v2 else 0,
            "my_company": args.my_company,
            "my_products": args.my_products,
            "profile_used": bool(profile),
            "version": args.version,
        },
        "companies": analyzed,
    }

    write_json(args.output, output)

    # Summary
    high_match = sum(1 for c in analyzed if c.get("ai_summary", "") and "High" in c.get("ai_summary", ""))
    medium_match = sum(1 for c in analyzed if c.get("ai_summary", "") and "Medium" in c.get("ai_summary", ""))
    low_match = sum(1 for c in analyzed if c.get("ai_summary", "") and "Low" in c.get("ai_summary", ""))

    print_progress("ANALYZE", f"Done. Analyzed {len(analyzed)} companies.")
    if filtered_out:
        print_progress("ANALYZE", f"  Filtered out {filtered_out} (did not match target requirements)")
    print_progress("ANALYZE", f"  High match: {high_match}, Medium: {medium_match}, Low: {low_match}")
    print_progress("ANALYZE", f"Results saved to {args.output}")


if __name__ == "__main__":
    main()
