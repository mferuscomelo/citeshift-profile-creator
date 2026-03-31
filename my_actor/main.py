from __future__ import annotations

import os
from pathlib import Path
from typing import List, Literal, Optional
from urllib.parse import urlparse

import httpx
import tldextract
from apify import Actor
from apify_client import ApifyClient
from dotenv import load_dotenv
from google.genai import Client as GeminiClient
from google.genai.types import GenerateContentConfig, ThinkingConfig, ThinkingLevel
from pydantic import BaseModel, Field, field_validator

load_dotenv()

if not os.getenv("APIFY_TOKEN"):
    raise ValueError('Missing "APIFY_TOKEN" environment variable.')

if not os.getenv("GEMINI_API_KEY"):
    raise ValueError('Missing "GEMINI_API_KEY" environment variable.')

BUSINESS_DISCOVERY_PROMPT_TEMPLATE = (
    Path(__file__).parent / "prompts/business_discovery.txt"
).read_text()
QUERY_GENERATION_PROMPT_TEMPLATE = (
    Path(__file__).parent / "prompts/query_generation.txt"
).read_text()
LLMS_TXT_ANALYSIS_PROMPT_TEMPLATE = (
    Path(__file__).parent / "prompts/llms_txt_analysis.txt"
).read_text()
GENERATED_QUERY_COUNT = 10


class ActorInput(BaseModel):
    url: str
    query_count: int = GENERATED_QUERY_COUNT

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError('Missing "url" attribute in input!')

        normalized = value.strip()
        if "://" not in normalized:
            normalized = f"https://{normalized}"

        parsed = urlparse(normalized)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError(f'Invalid "url" attribute in input: {value}')

        return normalized.rstrip("/")

    @field_validator("query_count")
    @classmethod
    def validate_query_count(cls, value: int) -> int:
        if value < 1 or value > 20:
            raise ValueError('"query_count" must be between 1 and 20')
        return value


class LLMsTxtSummary(BaseModel):
    name: str = Field(
        description="Name of the product or service mentioned in the llms.txt file"
    )
    description: str = Field(
        description="Description of the product or service mentioned in the llms.txt file"
    )
    urls: List[str] = Field(
        description="List of URLs associated with the product or service mentioned in the llms.txt file"
    )


class LLMsTxtGapAnalysis(BaseModel):
    gaps: List[str] = Field(
        description="List of identified gaps in the llms.txt configuration"
    )
    recommendations: List[str] = Field(
        description="List of recommendations to improve the llms.txt configuration"
    )


class LLMsTxtAnalysis(BaseModel):
    summary: LLMsTxtSummary = Field(
        description="Summary of the product mentioned in the llms.txt file"
    )
    score: int = Field(
        description="Overall score out of 100 for the llms.txt configuration based on the analysis"
    )
    gap_analysis: LLMsTxtGapAnalysis = Field(
        description="Analysis of the llms.txt file, including identified gaps and recommendations"
    )


class BusinessProfile(BaseModel):
    business_name: str
    business_type: Literal[
        "hotel",
        "restaurant",
        "museum",
        "local_experience",
        "mixed_hospitality",
        "unknown",
    ]
    city: Optional[str] = None
    country: Optional[str] = None
    traveler_personas: List[str] = Field(default_factory=list)
    signature_offers: List[str] = Field(default_factory=list)
    strengths: List[str] = Field(default_factory=list)
    gaps: List[str] = Field(default_factory=list)


class GeneratedQueries(BaseModel):
    queries: List[str] = Field(description="Generated search queries")


class ProfileCreatorOutput(BaseModel):
    url: str
    business_profile: BusinessProfile
    search_queries: List[str]
    query_source: Literal["generated"] = "generated"
    discovery_source: str
    supporting_urls: List[str]


gemini_client = GeminiClient(api_key=os.getenv("GEMINI_API_KEY"))
apify_client = ApifyClient(token=os.getenv("APIFY_TOKEN"))


def to_registrable_domain(value: str) -> str:
    parsed = urlparse(value if "://" in value else f"https://{value}")
    host = parsed.netloc or parsed.path
    ext = tldextract.extract(host)
    if not ext.domain or not ext.suffix:
        return ""
    return f"{ext.domain}.{ext.suffix}".lower()


def scrape_website(url: str) -> dict:
    run_input = {
        "aggressivePrune": True,
        "blockMedia": True,
        "clickElementsCssSelector": '[aria-expanded="false"]',
        "crawlerType": "playwright:adaptive",
        "debugLog": False,
        "debugMode": False,
        "dynamicContentWaitSecs": 2,
        "expandIframes": True,
        "ignoreCanonicalUrl": False,
        "ignoreHttpsErrors": False,
        "maxCrawlDepth": 5,
        "maxCrawlPages": 10,
        "proxyConfiguration": {
            "useApifyProxy": True,
            "apifyProxyGroups": ["RESIDENTIAL"],
        },
        "readableTextCharThreshold": 100,
        "removeCookieWarnings": True,
        "renderingTypeDetectionPercentage": 10,
        "respectRobotsTxtFile": True,
        "saveFiles": False,
        "saveHtml": False,
        "saveMarkdown": True,
        "saveScreenshots": False,
        "startUrls": [{"url": url}],
        "useLlmsTxt": True,
        "useSitemaps": False,
    }

    Actor.log.info(f"Scraping website content from {url}")
    run = apify_client.actor("apify/website-content-crawler").call(run_input=run_input)
    dataset = apify_client.dataset(run["defaultDatasetId"])
    items = dataset.list_items().items
    return items[0]


def get_llms_txt(url: str) -> Optional[str]:
    with httpx.Client(follow_redirects=True, timeout=10.0) as client:
        llms_url = f"{url.rstrip('/')}/llms.txt"
        response = client.get(llms_url)
        if response.status_code == 200:
            Actor.log.info(f"Successfully fetched llms.txt from {url}")
            return response.text

    Actor.log.warning(f"Failed to fetch llms.txt from {url}")
    return None


def analyze_llms_txt(llms_txt: str) -> LLMsTxtAnalysis:
    if not llms_txt:
        return LLMsTxtAnalysis(
            summary=LLMsTxtSummary(
                name="unknown",
                description="No llms.txt content available.",
                urls=[],
            ),
            score=0,
            gap_analysis=LLMsTxtGapAnalysis(
                gaps=["llms.txt file not found or empty"],
                recommendations=[
                    "Create a compliant llms.txt file with product summary and key documentation links"
                ],
            ),
        )

    prompt = LLMS_TXT_ANALYSIS_PROMPT_TEMPLATE.format(llms_txt=llms_txt)
    response = gemini_client.models.generate_content(
        model="gemini-3.1-flash-lite-preview",
        contents=prompt,
        config=GenerateContentConfig(
            response_mime_type="application/json",
            response_json_schema=LLMsTxtAnalysis.model_json_schema(),
            thinking_config=ThinkingConfig(thinking_level=ThinkingLevel.HIGH),
        ),
    )

    if response.text is None:
        raise RuntimeError("Gemini llms.txt analysis returned no text.")

    return LLMsTxtAnalysis.model_validate_json(response.text)


def discover_query_context(
    url: str, llms_txt_analysis: LLMsTxtAnalysis
) -> tuple[str, str, List[str]]:
    summary = llms_txt_analysis.summary
    if summary.name.lower() != "unknown" or summary.urls:
        context = (
            f"Product: {summary.name}\n"
            f"Description: {summary.description}\n"
            f"Industry hints: derived from llms.txt summary"
        )
        return "llms.txt", context, summary.urls

    try:
        website_content = scrape_website(url)
        markdown = (website_content.get("markdown") or "").strip()
        text_excerpt = "\n".join(markdown.splitlines()[:40])
        crawl_context = (
            "Product and industry inferred from homepage crawl content.\n"
            f"Crawl excerpt:\n{text_excerpt[:4000]}"
        )
        crawl_url = website_content.get("url") or url
        return "website_crawl", crawl_context, [crawl_url]
    except Exception as error:
        Actor.log.warning(f"Website crawl fallback failed: {error}")

    fallback_context = (
        "Could not retrieve llms.txt or crawl data. "
        "Infer product and industry from the brand URL only."
    )
    return "url_only", fallback_context, [url]


def infer_business_profile(
    url: str,
    discovery_source: str,
    discovery_context: str,
    supporting_urls: List[str],
) -> BusinessProfile:
    Actor.log.info("Inferring travel business profile from discovered context")

    prompt = BUSINESS_DISCOVERY_PROMPT_TEMPLATE.format(
        url=url,
        discovery_source=discovery_source,
        discovery_context=discovery_context,
        supporting_urls="\n".join(supporting_urls) if supporting_urls else "N/A",
    )

    try:
        response = gemini_client.models.generate_content(
            model="gemini-3.1-flash-lite-preview",
            contents=prompt,
            config=GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=BusinessProfile.model_json_schema(),
                thinking_config=ThinkingConfig(thinking_level=ThinkingLevel.HIGH),
            ),
        )

        if not response.text:
            raise RuntimeError("Gemini business profile inference returned no text.")

        return BusinessProfile.model_validate_json(response.text)
    except Exception as error:
        Actor.log.warning(f"Failed to infer business profile with Gemini: {error}")
        return BusinessProfile(
            business_name=to_registrable_domain(url) or "Unknown business",
            business_type="unknown",
            city=None,
            country=None,
            traveler_personas=["Leisure traveler"],
            signature_offers=[],
            strengths=[],
            gaps=["Business type could not be inferred automatically"],
        )


def _normalize_generated_queries(
    queries: List[str], url: str, query_count: int = GENERATED_QUERY_COUNT
) -> List[str]:
    normalized: list[str] = []
    seen: set[str] = set()

    for query in queries:
        candidate = " ".join((query or "").strip().split())
        key = candidate.lower()
        if not candidate or key in seen:
            continue
        seen.add(key)
        normalized.append(candidate)

    domain = to_registrable_domain(url) or "this product"
    fallback_queries = [
        f"best 3-day itinerary including {domain}",
        f"weekend itinerary with top spots near {domain}",
        f"family-friendly itinerary around {domain}",
        f"romantic 2-day trip plan featuring {domain}",
        f"best local food and experiences near {domain}",
        f"budget itinerary with must-see places near {domain}",
        f"luxury travel itinerary that includes {domain}",
        f"what to book in advance near {domain} for 3 days",
        f"best museum and restaurant route near {domain}",
        f"solo traveler itinerary around {domain}",
    ]

    for fallback_query in fallback_queries:
        if len(normalized) >= query_count:
            break
        key = fallback_query.lower()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(fallback_query)

    return normalized[:query_count]


def generate_search_queries(
    url: str,
    business_profile: BusinessProfile,
    discovery_source: str,
    discovery_context: str,
    supporting_urls: List[str],
    query_count: int = GENERATED_QUERY_COUNT,
) -> List[str]:
    Actor.log.info(
        f"Generating {query_count} search queries using discovery source: {discovery_source}"
    )

    prompt = QUERY_GENERATION_PROMPT_TEMPLATE.format(
        url=url,
        business_profile=business_profile.model_dump_json(indent=2),
        query_count=query_count,
        discovery_source=discovery_source,
        discovery_context=discovery_context,
        supporting_urls="\n".join(supporting_urls) if supporting_urls else "N/A",
    )

    try:
        response = gemini_client.models.generate_content(
            model="gemini-3.1-flash-lite-preview",
            contents=prompt,
            config=GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=GeneratedQueries.model_json_schema(),
            ),
        )

        if not response.text:
            raise RuntimeError("Gemini query generation returned no text.")

        generated = GeneratedQueries.model_validate_json(response.text)
        return _normalize_generated_queries(generated.queries, url, query_count)
    except Exception as error:
        Actor.log.warning(f"Failed to generate queries with Gemini: {error}")
        return _normalize_generated_queries([], url, query_count)


async def main() -> None:
    async with Actor:
        actor_input = ActorInput.model_validate(await Actor.get_input() or {})

        llms_txt = get_llms_txt(actor_input.url) or ""
        llms_txt_analysis = analyze_llms_txt(llms_txt)

        discovery_source, discovery_context, supporting_urls = discover_query_context(
            url=actor_input.url,
            llms_txt_analysis=llms_txt_analysis,
        )

        business_profile = infer_business_profile(
            url=actor_input.url,
            discovery_source=discovery_source,
            discovery_context=discovery_context,
            supporting_urls=supporting_urls,
        )

        search_queries = generate_search_queries(
            url=actor_input.url,
            business_profile=business_profile,
            discovery_source=discovery_source,
            discovery_context=discovery_context,
            supporting_urls=supporting_urls,
            query_count=actor_input.query_count,
        )

        output = ProfileCreatorOutput(
            url=actor_input.url,
            business_profile=business_profile,
            search_queries=search_queries,
            discovery_source=discovery_source,
            supporting_urls=supporting_urls,
        )

        await Actor.push_data(output.model_dump())
        await Actor.set_value("OUTPUT", output.model_dump())

        report_path = Path("report.json")
        report_path.write_text(output.model_dump_json(indent=2), encoding="utf-8")

        Actor.log.info(
            f"Generated profile for {output.url} with {len(output.search_queries)} traveler queries"
        )
        Actor.log.info(f"Report saved to {report_path.resolve()}")
        Actor.log.info(f"Report payload: {output.model_dump_json()}")
