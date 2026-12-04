# open-serp-and-geo-monitor

[![SpecStream DA: github.com](https://api.specstream.ai/v1/badge/authority?domain=github.com)](https://specstream.ai/backlinks-api) [![License: MIT](https://img.shields.io/badge/License-MIT-black.svg)](LICENSE) ![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-black.svg) ![Node 18+](https://img.shields.io/badge/node-18%2B-black.svg)

An open source brand visibility, SERP rank and share of voice tracker that runs on your own machine or in GitHub Actions. Give it the queries your buyers search and the domains you compete with. It runs every query through live SpecStream web search, finds where each domain ranks, counts how often each brand is named in the results answer engines read, scores share of voice, adds Domain Authority from the SpecStream Link Graph, and writes a Markdown report and a CSV with the rank change since last week.

It does the weekly job that hosted rank and GEO trackers sell for $199 to $999 a month, for cents.

Zero dependency: `monitor.py` needs only Python 3.8+, `monitor.mjs` needs only Node.js 18+, and both write byte identical reports.

## Quick start

Try it with the bundled offline sample (no key, no network):

```bash
git clone https://github.com/Specstreamai/open-serp-and-geo-monitor
cd open-serp-and-geo-monitor
python3 monitor.py --offline-sample
cat reports/report.md
```

Run it live. A new SpecStream account comes with $2 of credit and no card, enough for 2,000 fast searches: [specstream.ai/workspace](https://specstream.ai/workspace).

```bash
export SPECSTREAM_API_KEY=your_key
cp monitor.example.yaml monitor.yaml   # put in your brand, competitors and queries
python3 monitor.py --config monitor.yaml
node monitor.mjs --config monitor.yaml   # same report from Node.js
```

Next week, pass last week's CSV to get the rank change column:

```bash
python3 monitor.py --config monitor.yaml --previous reports/report.csv
```

## What the report holds

| Column | What it measures |
|---|---|
| Share of voice % | Position points a domain earns across all queries, averaged per query. 1st earns 30, 2nd 20, 3rd 15, 4th 10, 5th 8, 6th 6, 7th 4, 8th 3, 9th 2, 10th 2, so a domain holding the whole first page scores 100. |
| Rank | Position of the domain's first result for the query (subdomains count, `www.` is ignored), blank when it is not in the top results. |
| Mentions | Results whose title or snippet names the brand or its domain: the text answer engines read when they cite the web, so it tracks whether you are part of the sources an AI answer is built from. |
| Domain Authority, Global rank, Referring domains | From the SpecStream Link Graph, which scores 223.9M domains from its own web index. |
| Change | `+3` moved up three places, `-1` moved down one, `new` entered the results, `lost` left them. |

`report.csv` has one row per query and domain: `query, entity, domain, role, rank, mentions, points, previous_rank, rank_change`.

## Config

JSON, or this small YAML subset (top level `key: value`, lists of plain items, lists of flat maps, full line `#` comments; no nesting beyond that):

```yaml
num: 10                 # results read per query, 1 to 10
brands:
  - name: Example Co
    domain: example.com
competitors:
  - name: Example Net
    domain: example.net
queries:
  - "best web data api for agents"
  - "backlinks api pricing"
```

## Weekly reports in GitHub Actions

1. Fork or copy this repository and commit your `monitor.yaml`.
2. Add your key as the repository secret `SPECSTREAM_API_KEY` (Settings, Secrets and variables, Actions).
3. `.github/workflows/weekly-monitor.yml` runs every Monday at 06:00 UTC (or by hand with Run workflow). It fetches last week's report for the change column, writes the new report to the run summary and keeps it as the `visibility-report` artifact for 90 days.

With no secret set, the workflow runs the offline sample, so a fresh fork stays green.

## What it costs

Each query is one fast search at $1 per 1,000, and each run makes one authority call per 10 tracked domains at $0.50 per 1,000 calls of 1 to 10 domains. 50 queries and 3 domains every week come to about $0.22 a month. A search with no results is still one search; an authority call the index does not answer costs nothing.

Prices and the API: [specstream.ai/backlinks-api](https://specstream.ai/backlinks-api), [specstream.ai/search-api](https://specstream.ai/search-api), [specstream.ai/pricing](https://specstream.ai/pricing).

## API calls it makes

```bash
curl -G https://api.specstream.ai/v1/web-search \
  -H "Authorization: Bearer $SPECSTREAM_API_KEY" \
  --data-urlencode "q=backlinks api pricing" -d speed=fast -d num=10

curl -G https://api.specstream.ai/v1/authority \
  -H "Authorization: Bearer $SPECSTREAM_API_KEY" \
  -d domains=example.com,example.net,example.org
```

## Tests

```bash
python3 -m unittest -v test_monitor.py
```

The suite checks the config parser, rank matching, share of voice math, the rank change, authority batching, that no key reaches the output, and that the Python and Node.js reports are byte identical.

## Related data and plans

* Link graph on the same key: [Backlinks API](https://specstream.ai/backlinks-api)
* Open samples with DOIs: [Open Web Authority 100K](https://zenodo.org/records/24798026) and [Open Web Authority 10K](https://zenodo.org/records/24770306)
* API reference, quickstarts and the MCP server: [specstream.ai/docs](https://specstream.ai/docs)
* Every request ready to run in Postman: [SpecStream API collection](https://www.postman.com/specstream-9463290/specstream/collection/b1o0cmn/specstream-api)
* Ready datasets searched in plain words: [dataset finder](https://specstream.ai/tools/dataset-finder)
* Current offers: [specstream.ai/deals](https://specstream.ai/deals)
* Monthly plans: Starter $49, Growth $199 and Scale $499, each fee paid back as API credit; Enterprise from $2,500 a month. Every new account starts with $2 of credit, no card: [specstream.ai/pricing](https://specstream.ai/pricing)

## License

MIT, by [SpecStream](https://specstream.ai). The offline sample uses the reserved example domains; its search results are an illustration, not a live run.
