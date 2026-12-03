#!/usr/bin/env python3
"""open-serp-and-geo-monitor: brand visibility, SERP rank and share of voice tracking.

Runs each target query through SpecStream fast web search ($1 per 1,000 searches), finds where
each tracked domain ranks, counts brand mentions in the result titles and snippets, scores share
of voice, adds Domain Authority from the SpecStream Link Graph ($0.50 per 1,000 calls of 1 to 10
domains), and writes a Markdown report and a CSV with the rank change since the last run.

    python3 monitor.py --offline-sample
    python3 monitor.py --config monitor.example.yaml --out-dir reports
    python3 monitor.py --config monitor.yaml --previous reports/report.csv --out-dir reports

Zero dependencies: Python 3.8+ standard library. Live calls read SPECSTREAM_API_KEY
(free $2 credit on sign up, no card: https://specstream.ai/workspace).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

__version__ = "1.0.0"

HERE = Path(__file__).resolve().parent
API_BASE = os.environ.get("SPECSTREAM_API_BASE", "https://api.specstream.ai/v1")
SIGNUP_URL = "https://specstream.ai/workspace"
SAMPLE_PATH = HERE / "sample_results.json"
DEFAULT_CONFIG = HERE / "monitor.example.json"
USER_AGENT = "open-serp-and-geo-monitor/" + __version__
AUTHORITY_BATCH = 10  # 1 to 10 domains per call bills at the $0.50 per 1,000 tier
MAX_NUM = 10  # up to 10 results per search bills at the base fast price
# Points a result earns by its position (1 to 10); they sum to 100 for a full page.
POSITION_POINTS = [30, 20, 15, 10, 8, 6, 4, 3, 2, 2]
CSV_FIELDS = ["query", "entity", "domain", "role", "rank", "mentions", "points",
              "previous_rank", "rank_change"]


class MonitorError(Exception):
    """A failure worth one clear line on stderr."""


# Config ---------------------------------------------------------------------------------------


def _scalar(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    if text.isdigit():
        return int(text)
    return text


def parse_yaml_subset(text):
    """Parse the small YAML subset documented in README: top level `key: value` scalars and
    `key:` lists of scalars (`  - text`) or flat maps (`  - name: X` then `    domain: y`).
    Full line comments (`#`) and blank lines are skipped."""
    out = {}
    key = None
    item = None
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            if ":" not in stripped:
                raise MonitorError("config line %d: expected `key: value`" % lineno)
            k, _, v = stripped.partition(":")
            key = k.strip()
            item = None
            if v.strip():
                out[key] = _scalar(v)
                key = None
            else:
                out[key] = []
            continue
        if key is None:
            raise MonitorError("config line %d: indented line outside a list" % lineno)
        if stripped.startswith("- ") or stripped == "-":
            body = stripped[1:].strip()
            if ":" in body and not (body[:1] in "\"'"):
                k, _, v = body.partition(":")
                item = {k.strip(): _scalar(v)}
                out[key].append(item)
            else:
                item = None
                out[key].append(_scalar(body))
            continue
        if item is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            item[k.strip()] = _scalar(v)
            continue
        raise MonitorError("config line %d: not in the supported YAML subset" % lineno)
    return out


def clean_domain(raw):
    text = str(raw or "").strip().lower()
    if "://" not in text:
        text = "//" + text
    host = (urllib.parse.urlsplit(text).hostname or "").strip(".")
    if host.startswith("www."):
        host = host[4:]
    if "." not in host:
        raise MonitorError("not a domain: %r" % (raw,))
    return host


def load_config(path):
    text = Path(path).read_text(encoding="utf-8")
    if str(path).endswith(".json"):
        data = json.loads(text)
    else:
        data = parse_yaml_subset(text)
    return normalize_config(data)


def normalize_config(data):
    entities = []
    seen = set()
    for role in ("brands", "competitors"):
        for e in data.get(role) or []:
            if not isinstance(e, dict) or not e.get("domain"):
                raise MonitorError("each of %s needs a domain" % role)
            domain = clean_domain(e["domain"])
            if domain in seen:
                continue
            seen.add(domain)
            entities.append({"name": str(e.get("name") or domain), "domain": domain,
                             "role": "brand" if role == "brands" else "competitor"})
    if not any(e["role"] == "brand" for e in entities):
        raise MonitorError("the config needs at least one brand")
    queries = []
    for q in data.get("queries") or []:
        q = str(q).strip()
        if q and q not in queries:
            queries.append(q)
    if not queries:
        raise MonitorError("the config needs at least one query")
    num = data.get("num", MAX_NUM)
    num = max(1, min(MAX_NUM, int(num)))
    return {"entities": entities, "queries": queries, "num": num}


# Scoring --------------------------------------------------------------------------------------


def host_of(url):
    host = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower().strip(".")
    return host[4:] if host.startswith("www.") else host


def matches(host, domain):
    return host == domain or host.endswith("." + domain)


def score_query(sources, entities, num):
    """One row per entity: first rank, mention count and position points for one query."""
    sources = list(sources or [])[:num]
    rows = []
    for e in entities:
        rank = None
        points = 0
        mentions = 0
        name = e["name"].lower()
        for i, s in enumerate(sources):
            if matches(host_of(s.get("url")), e["domain"]):
                if rank is None:
                    rank = i + 1
                points += POSITION_POINTS[i]
            text = ((s.get("title") or "") + " " + (s.get("snippet") or "")).lower()
            if name in text or e["domain"] in text:
                mentions += 1
        rows.append({"entity": e["name"], "domain": e["domain"], "role": e["role"],
                     "rank": rank, "mentions": mentions, "points": points})
    return rows


def tenths(numer, denom):
    """numer/denom rounded half up to one decimal, as text, with integers only."""
    if denom <= 0:
        return "0.0"
    t = (numer * 20 + denom) // (2 * denom)
    return "%d.%d" % (t // 10, t % 10)


def fmt1(x):
    if x is None:
        return ""
    t = int(math.floor(float(x) * 10 + 0.5))
    return "%d.%d" % (t // 10, t % 10)


def rank_change(prev, cur):
    if prev is None and cur is None:
        return ""
    if prev is None:
        return "new"
    if cur is None:
        return "lost"
    d = prev - cur
    return "+%d" % d if d > 0 else "%d" % d


# Data -----------------------------------------------------------------------------------------


def _data(body):
    return body.get("data", body) if isinstance(body, dict) else {}


def api_get(path, params, api_key, timeout=30.0):
    if not api_key:
        raise MonitorError("no API key: set SPECSTREAM_API_KEY (free $2 credit, no card: %s), "
                           "or run with --offline-sample" % SIGNUP_URL)
    url = "%s%s?%s" % (API_BASE, path, urllib.parse.urlencode(params))
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + api_key,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise MonitorError("401: the API key was refused. New key: " + SIGNUP_URL) from None
        if e.code == 402:
            raise MonitorError("402: the balance is used up. Top up at " + SIGNUP_URL) from None
        raise MonitorError("HTTP %d on %s" % (e.code, path)) from None
    except urllib.error.URLError as e:
        raise MonitorError("network error on %s: %s" % (path, e.reason)) from None


def authority_batches(domains):
    return [domains[i:i + AUTHORITY_BATCH] for i in range(0, len(domains), AUTHORITY_BATCH)]


class LiveSource:
    def __init__(self, api_key):
        self.api_key = api_key

    def search(self, query, num):
        body = _data(api_get("/web-search", {"q": query, "speed": "fast", "num": num}, self.api_key))
        return body.get("sources") or []

    def authority(self, domains):
        out = {}
        for chunk in authority_batches(domains):
            body = _data(api_get("/authority", {"domains": ",".join(chunk)}, self.api_key))
            for r in body.get("results") or []:
                out[r.get("domain")] = r
        return out


class SampleSource:
    def __init__(self, path=SAMPLE_PATH):
        self.data = json.loads(Path(path).read_text(encoding="utf-8"))

    def search(self, query, num):
        return (self.data.get("searches", {}).get(query) or {}).get("sources") or []

    def authority(self, domains):
        table = self.data.get("authority", {})
        return {d: table[d] for d in domains if d in table}


# Report ---------------------------------------------------------------------------------------


def read_previous(path):
    """{(query, domain): rank or None} from an earlier report.csv."""
    prev = {}
    rows = parse_csv(Path(path).read_text(encoding="utf-8"))
    if not rows:
        return prev
    head = rows[0]
    for r in rows[1:]:
        rec = dict(zip(head, r))
        rank = rec.get("rank") or ""
        prev[(rec.get("query", ""), rec.get("domain", ""))] = int(rank) if rank.isdigit() else None
    return prev


def parse_csv(text):
    rows, row, field, i, quoted = [], [], "", 0, False
    while i < len(text):
        c = text[i]
        if quoted:
            if c == '"':
                if i + 1 < len(text) and text[i + 1] == '"':
                    field += '"'
                    i += 1
                else:
                    quoted = False
            else:
                field += c
        elif c == '"':
            quoted = True
        elif c == ",":
            row.append(field)
            field = ""
        elif c == "\n":
            row.append(field)
            rows.append(row)
            row, field = [], ""
        elif c != "\r":
            field += c
        i += 1
    if field or row:
        row.append(field)
        rows.append(row)
    return rows


def csv_cell(value):
    text = "" if value is None else str(value)
    if any(ch in text for ch in ',"\n\r'):
        return '"' + text.replace('"', '""') + '"'
    return text


def md_cell(value):
    return ("" if value is None else str(value)).replace("|", "\\|").replace("\n", " ")


def run(config, source, now, previous=None):
    entities, queries, num = config["entities"], config["queries"], config["num"]
    per_query = []
    for q in queries:
        for row in score_query(source.search(q, num), entities, num):
            row["query"] = q
            prev_rank = previous.get((q, row["domain"])) if previous is not None else None
            row["previous_rank"] = prev_rank
            row["rank_change"] = rank_change(prev_rank, row["rank"]) if previous is not None else ""
            per_query.append(row)
    authority = source.authority([e["domain"] for e in entities])
    summary = []
    for e in entities:
        mine = [r for r in per_query if r["domain"] == e["domain"]]
        ranked = [r["rank"] for r in mine if r["rank"] is not None]
        a = authority.get(e["domain"]) or {}
        summary.append({
            "entity": e["name"], "domain": e["domain"], "role": e["role"],
            "points": sum(r["points"] for r in mine),
            "share_of_voice": tenths(sum(r["points"] for r in mine), len(queries)),
            "ranked": len(ranked), "top3": len([x for x in ranked if x <= 3]),
            "best_rank": min(ranked) if ranked else None,
            "mentions": sum(r["mentions"] for r in mine),
            "domain_authority": fmt1(a.get("domain_authority")),
            "global_rank": a.get("global_rank"),
            "referring_domains": a.get("referring_domains"),
        })
    order = {e["domain"]: i for i, e in enumerate(entities)}
    summary.sort(key=lambda s: (-s["points"], order[s["domain"]]))
    return {"now": now, "num": num, "queries": queries, "rows": per_query, "summary": summary,
            "has_previous": previous is not None}


def to_csv(result):
    lines = [",".join(CSV_FIELDS)]
    for r in result["rows"]:
        lines.append(",".join(csv_cell(r.get(f)) for f in CSV_FIELDS))
    return "\n".join(lines) + "\n"


def to_markdown(result, sample=False):
    out = ["# Search visibility report", ""]
    out.append("Run at %s. %d queries, top %d results each, by SpecStream fast web search."
               % (result["now"], len(result["queries"]), result["num"]))
    if sample:
        out.append("")
        out.append("Offline sample: these results are a bundled illustration, not a live run.")
    out += ["", "## Share of voice", "",
            "| Entity | Domain | Role | Share of voice % | Queries ranked | Top 3 | Best rank "
            "| Mentions | Domain Authority | Global rank | Referring domains |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in result["summary"]:
        out.append("| %s | %s | %s | %s | %d | %d | %s | %d | %s | %s | %s |" % (
            md_cell(s["entity"]), s["domain"], s["role"], s["share_of_voice"], s["ranked"],
            s["top3"], md_cell(s["best_rank"]), s["mentions"], s["domain_authority"],
            md_cell(s["global_rank"]), md_cell(s["referring_domains"])))
    out += ["", "## Rank by query", ""]
    head = "| Query | Entity | Rank | Mentions | Points |"
    rule = "|---|---|---:|---:|---:|"
    if result["has_previous"]:
        head += " Previous | Change |"
        rule += "---:|---:|"
    out += [head, rule]
    for r in result["rows"]:
        line = "| %s | %s | %s | %d | %d |" % (md_cell(r["query"]), md_cell(r["entity"]),
                                               md_cell(r["rank"]), r["mentions"], r["points"])
        if result["has_previous"]:
            line += " %s | %s |" % (md_cell(r["previous_rank"]), md_cell(r["rank_change"]))
        out.append(line)
    out += ["", "Share of voice: each result position earns points (1st 30, 2nd 20, 3rd 15, 4th 10, "
            "5th 8, 6th 6, 7th 4, 8th 3, 9th 2, 10th 2; 100 for a full page), averaged over all "
            "queries. Mentions: results whose title or snippet names the entity, the text answer "
            "engines read when they cite the web.", ""]
    return "\n".join(out)


def main(argv=None):
    p = argparse.ArgumentParser(prog="monitor", description="Brand visibility, SERP rank and "
                                "share of voice from SpecStream live web search.")
    p.add_argument("--config", help="JSON or YAML subset config (default monitor.example.json)")
    p.add_argument("--out-dir", default="reports")
    p.add_argument("--previous", help="an earlier report.csv, for the rank change column")
    p.add_argument("--offline-sample", action="store_true", help="bundled sample, no key or network")
    p.add_argument("--now", help="timestamp to print in the report (default: now, UTC)")
    args = p.parse_args(argv)
    try:
        config = load_config(args.config or DEFAULT_CONFIG)
        source = SampleSource() if args.offline_sample else LiveSource(os.environ.get("SPECSTREAM_API_KEY"))
        now = args.now or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        previous = None
        if args.previous and Path(args.previous).exists():
            previous = read_previous(args.previous)
        result = run(config, source, now, previous)
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.md").write_text(to_markdown(result, args.offline_sample), encoding="utf-8")
        (out / "report.csv").write_text(to_csv(result), encoding="utf-8")
    except MonitorError as e:
        print("monitor: " + str(e), file=sys.stderr)
        return 1
    for s in result["summary"]:
        print("%-24s %6s%%  ranked %d/%d" % (s["entity"], s["share_of_voice"], s["ranked"],
                                            len(result["queries"])))
    print("wrote %s and %s" % (out / "report.md", out / "report.csv"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
