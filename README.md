# CiteShift Profile Creator

Create a structured travel-business profile and traveler-style search prompts from a brand URL.

This actor is the first stage of the CiteShift workflow. It takes a business URL, analyzes available context (llms.txt first, then website crawl fallback), infers a business profile, and generates search queries for the downstream CiteShift analysis actor.

## What this actor produces

For each run, the actor outputs:

- url
- business_profile
    - business_name
    - business_type
    - city
    - country
    - traveler_personas
    - signature_offers
    - strengths
    - gaps
- search_queries
- query_source (always generated)
- discovery_source (llms.txt, website_crawl, or url_only)
- supporting_urls

The output is stored in:

- Dataset items via Actor.push_data
- Key-value store key named OUTPUT
- Local report file at report.json

## Input

Input schema is defined in .actor/input_schema.json.

Required field:

- url (string)

Optional field:

- query_count (integer, default 10, min 1, max 20)

Example input:

```json
{
    "url": "https://www.lockeliving.com/en/zurich/locke-am-platz",
    "query_count": 10
}
```

## How the pipeline works

1. Validate input URL and query_count.
2. Try fetching url/llms.txt.
3. If llms.txt is missing or weak, crawl website content using apify/website-content-crawler.
4. Infer business profile with Gemini.
5. Generate traveler-style search queries with Gemini.
6. Save output to dataset, key-value store, and report.json.

## Environment variables

Required:

- APIFY_TOKEN
- GEMINI_API_KEY

The actor loads .env during local development.

## Local development

Install dependencies:

```bash
pip install -r requirements.txt
```

Run actor locally:

```bash
apify run
```

To test with a custom input locally, update:

- storage/key_value_stores/default/INPUT.json

or use the repository input.json as a source.

## Deploy

Login and push:

```bash
apify login
apify push
```

## Project structure

- my_actor/main.py: actor pipeline implementation
- my_actor/prompts/business_discovery.txt: prompt for business profile inference
- my_actor/prompts/query_generation.txt: prompt for query generation
- my_actor/prompts/llms_txt_analysis.txt: prompt for llms.txt analysis
- .actor/input_schema.json: actor input definition
- .actor/output_schema.json: actor output links

## Notes

- Local storage under storage is for local runs only and is not automatically synced to Apify Console.
- For cloud verification, deploy and run the actor on Apify platform.
