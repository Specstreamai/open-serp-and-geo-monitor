#!/usr/bin/env node
// open-serp-and-geo-monitor (Node.js 18+, zero dependencies). Same behavior and same report
// bytes as monitor.py. Live calls read SPECSTREAM_API_KEY (free $2 credit on sign up, no card:
// https://specstream.ai/workspace).
//
//   node monitor.mjs --offline-sample
//   node monitor.mjs --config monitor.example.yaml --out-dir reports
//   node monitor.mjs --config monitor.yaml --previous reports/report.csv --out-dir reports

import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const VERSION = "1.0.0";
const HERE = dirname(fileURLToPath(import.meta.url));
const API_BASE = process.env.SPECSTREAM_API_BASE || "https://api.specstream.ai/v1";
const SIGNUP_URL = "https://specstream.ai/workspace";
const SAMPLE_PATH = join(HERE, "sample_results.json");
const DEFAULT_CONFIG = join(HERE, "monitor.example.json");
const USER_AGENT = `open-serp-and-geo-monitor/${VERSION}`;
export const AUTHORITY_BATCH = 10;
const MAX_NUM = 10;
export const POSITION_POINTS = [30, 20, 15, 10, 8, 6, 4, 3, 2, 2];
const CSV_FIELDS = ["query", "entity", "domain", "role", "rank", "mentions", "points",
  "previous_rank", "rank_change"];

export class MonitorError extends Error {}

// Config -------------------------------------------------------------------------------------

function scalar(text) {
  text = text.trim();
  if (text.length >= 2 && text[0] === text[text.length - 1] && (text[0] === '"' || text[0] === "'")) {
    return text.slice(1, -1);
  }
  if (/^[0-9]+$/.test(text)) return parseInt(text, 10);
  return text;
}

function partition(s) {
  const i = s.indexOf(":");
  return [s.slice(0, i), s.slice(i + 1)];
}

export function parseYamlSubset(text) {
  const out = {};
  let key = null;
  let item = null;
  const lines = text.split(/\r?\n/);
  for (let n = 0; n < lines.length; n++) {
    const lineno = n + 1;
    const line = lines[n].replace(/\s+$/, "");
    const stripped = line.trim();
    if (!stripped || stripped.startsWith("#")) continue;
    const indent = line.length - line.replace(/^ +/, "").length;
    if (indent === 0) {
      if (!stripped.includes(":")) throw new MonitorError(`config line ${lineno}: expected \`key: value\``);
      const [k, v] = partition(stripped);
      key = k.trim();
      item = null;
      if (v.trim()) { out[key] = scalar(v); key = null; } else { out[key] = []; }
      continue;
    }
    if (key === null) throw new MonitorError(`config line ${lineno}: indented line outside a list`);
    if (stripped.startsWith("- ") || stripped === "-") {
      const body = stripped.slice(1).trim();
      if (body.includes(":") && !(body[0] === '"' || body[0] === "'")) {
        const [k, v] = partition(body);
        item = { [k.trim()]: scalar(v) };
        out[key].push(item);
      } else {
        item = null;
        out[key].push(scalar(body));
      }
      continue;
    }
    if (item !== null && stripped.includes(":")) {
      const [k, v] = partition(stripped);
      item[k.trim()] = scalar(v);
      continue;
    }
    throw new MonitorError(`config line ${lineno}: not in the supported YAML subset`);
  }
  return out;
}

function hostname(url) {
  try { return new URL(url).hostname; } catch { return ""; }
}

export function cleanDomain(raw) {
  let text = String(raw ?? "").trim().toLowerCase();
  if (!text.includes("://")) text = "http://" + text;
  let host = hostname(text).replace(/^\.+|\.+$/g, "");
  if (host.startsWith("www.")) host = host.slice(4);
  if (!host.includes(".")) throw new MonitorError(`not a domain: '${raw}'`);
  return host;
}

export function loadConfig(path) {
  const text = readFileSync(path, "utf8");
  const data = path.endsWith(".json") ? JSON.parse(text) : parseYamlSubset(text);
  return normalizeConfig(data);
}

export function normalizeConfig(data) {
  const entities = [];
  const seen = new Set();
  for (const role of ["brands", "competitors"]) {
    for (const e of data[role] || []) {
      if (!e || typeof e !== "object" || !e.domain) throw new MonitorError(`each of ${role} needs a domain`);
      const domain = cleanDomain(e.domain);
      if (seen.has(domain)) continue;
      seen.add(domain);
      entities.push({ name: String(e.name || domain), domain, role: role === "brands" ? "brand" : "competitor" });
    }
  }
  if (!entities.some((e) => e.role === "brand")) throw new MonitorError("the config needs at least one brand");
  const queries = [];
  for (let q of data.queries || []) {
    q = String(q).trim();
    if (q && !queries.includes(q)) queries.push(q);
  }
  if (!queries.length) throw new MonitorError("the config needs at least one query");
  let num = data.num ?? MAX_NUM;
  num = Math.max(1, Math.min(MAX_NUM, parseInt(num, 10)));
  return { entities, queries, num };
}

// Scoring ------------------------------------------------------------------------------------

export function hostOf(url) {
  let host = hostname(String(url ?? "")).toLowerCase().replace(/^\.+|\.+$/g, "");
  return host.startsWith("www.") ? host.slice(4) : host;
}

export function matches(host, domain) {
  return host === domain || host.endsWith("." + domain);
}

export function scoreQuery(sources, entities, num) {
  sources = (sources || []).slice(0, num);
  return entities.map((e) => {
    let rank = null, points = 0, mentions = 0;
    const name = e.name.toLowerCase();
    sources.forEach((s, i) => {
      if (matches(hostOf(s.url), e.domain)) {
        if (rank === null) rank = i + 1;
        points += POSITION_POINTS[i];
      }
      const text = `${s.title || ""} ${s.snippet || ""}`.toLowerCase();
      if (text.includes(name) || text.includes(e.domain)) mentions += 1;
    });
    return { entity: e.name, domain: e.domain, role: e.role, rank, mentions, points };
  });
}

export function tenths(numer, denom) {
  if (denom <= 0) return "0.0";
  const t = Math.floor((numer * 20 + denom) / (2 * denom));
  return `${Math.floor(t / 10)}.${t % 10}`;
}

export function fmt1(x) {
  if (x === null || x === undefined) return "";
  const t = Math.floor(Number(x) * 10 + 0.5);
  return `${Math.floor(t / 10)}.${t % 10}`;
}

export function rankChange(prev, cur) {
  if (prev === null && cur === null) return "";
  if (prev === null) return "new";
  if (cur === null) return "lost";
  const d = prev - cur;
  return d > 0 ? `+${d}` : `${d}`;
}

// Data ---------------------------------------------------------------------------------------

const data = (body) => (body && typeof body === "object" && "data" in body ? body.data : body || {});

async function apiGet(path, params, apiKey) {
  if (!apiKey) {
    throw new MonitorError(`no API key: set SPECSTREAM_API_KEY (free $2 credit, no card: ${SIGNUP_URL}), or run with --offline-sample`);
  }
  const url = `${API_BASE}${path}?${new URLSearchParams(params)}`;
  let resp;
  try {
    resp = await fetch(url, { headers: { Authorization: `Bearer ${apiKey}`, Accept: "application/json", "User-Agent": USER_AGENT } });
  } catch (e) {
    throw new MonitorError(`network error on ${path}: ${e.message}`);
  }
  if (resp.status === 401) throw new MonitorError(`401: the API key was refused. New key: ${SIGNUP_URL}`);
  if (resp.status === 402) throw new MonitorError(`402: the balance is used up. Top up at ${SIGNUP_URL}`);
  if (!resp.ok) throw new MonitorError(`HTTP ${resp.status} on ${path}`);
  return resp.json();
}

export function authorityBatches(domains) {
  const out = [];
  for (let i = 0; i < domains.length; i += AUTHORITY_BATCH) out.push(domains.slice(i, i + AUTHORITY_BATCH));
  return out;
}

class LiveSource {
  constructor(apiKey) { this.apiKey = apiKey; }
  async search(query, num) {
    const body = data(await apiGet("/web-search", { q: query, speed: "fast", num: String(num) }, this.apiKey));
    return body.sources || [];
  }
  async authority(domains) {
    const out = {};
    for (const chunk of authorityBatches(domains)) {
      const body = data(await apiGet("/authority", { domains: chunk.join(",") }, this.apiKey));
      for (const r of body.results || []) out[r.domain] = r;
    }
    return out;
  }
}

class SampleSource {
  constructor(path = SAMPLE_PATH) { this.data = JSON.parse(readFileSync(path, "utf8")); }
  async search(query) { return ((this.data.searches || {})[query] || {}).sources || []; }
  async authority(domains) {
    const table = this.data.authority || {};
    const out = {};
    for (const d of domains) if (d in table) out[d] = table[d];
    return out;
  }
}

// Report -------------------------------------------------------------------------------------

export function parseCsv(text) {
  const rows = [];
  let row = [], field = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"') {
        if (text[i + 1] === '"') { field += '"'; i++; } else quoted = false;
      } else field += c;
    } else if (c === '"') quoted = true;
    else if (c === ",") { row.push(field); field = ""; }
    else if (c === "\n") { row.push(field); rows.push(row); row = []; field = ""; }
    else if (c !== "\r") field += c;
  }
  if (field || row.length) { row.push(field); rows.push(row); }
  return rows;
}

export function readPrevious(path) {
  const prev = new Map();
  const rows = parseCsv(readFileSync(path, "utf8"));
  if (!rows.length) return prev;
  const head = rows[0];
  for (const r of rows.slice(1)) {
    const rec = Object.fromEntries(head.map((h, i) => [h, r[i]]));
    const rank = rec.rank || "";
    prev.set(`${rec.query ?? ""}\u0000${rec.domain ?? ""}`, /^[0-9]+$/.test(rank) ? parseInt(rank, 10) : null);
  }
  return prev;
}

function csvCell(value) {
  const text = value === null || value === undefined ? "" : String(value);
  return /[,"\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function mdCell(value) {
  return (value === null || value === undefined ? "" : String(value)).replace(/\|/g, "\\|").replace(/\n/g, " ");
}

export async function run(config, source, now, previous = null) {
  const { entities, queries, num } = config;
  const perQuery = [];
  for (const q of queries) {
    for (const row of scoreQuery(await source.search(q, num), entities, num)) {
      row.query = q;
      const key = `${q}\u0000${row.domain}`;
      const prevRank = previous !== null && previous.has(key) ? previous.get(key) : null;
      row.previous_rank = prevRank;
      row.rank_change = previous !== null ? rankChange(prevRank, row.rank) : "";
      perQuery.push(row);
    }
  }
  const authority = await source.authority(entities.map((e) => e.domain));
  const summary = entities.map((e) => {
    const mine = perQuery.filter((r) => r.domain === e.domain);
    const ranked = mine.map((r) => r.rank).filter((x) => x !== null);
    const a = authority[e.domain] || {};
    const points = mine.reduce((acc, r) => acc + r.points, 0);
    return {
      entity: e.name, domain: e.domain, role: e.role, points,
      share_of_voice: tenths(points, queries.length),
      ranked: ranked.length, top3: ranked.filter((x) => x <= 3).length,
      best_rank: ranked.length ? Math.min(...ranked) : null,
      mentions: mine.reduce((acc, r) => acc + r.mentions, 0),
      domain_authority: fmt1(a.domain_authority),
      global_rank: a.global_rank ?? null,
      referring_domains: a.referring_domains ?? null,
    };
  });
  const order = new Map(entities.map((e, i) => [e.domain, i]));
  summary.sort((x, y) => (y.points - x.points) || (order.get(x.domain) - order.get(y.domain)));
  return { now, num, queries, rows: perQuery, summary, has_previous: previous !== null };
}

export function toCsv(result) {
  const lines = [CSV_FIELDS.join(",")];
  for (const r of result.rows) lines.push(CSV_FIELDS.map((f) => csvCell(r[f])).join(","));
  return lines.join("\n") + "\n";
}

export function toMarkdown(result, sample = false) {
  const out = ["# Search visibility report", ""];
  out.push(`Run at ${result.now}. ${result.queries.length} queries, top ${result.num} results each, by SpecStream fast web search.`);
  if (sample) {
    out.push("");
    out.push("Offline sample: these results are a bundled illustration, not a live run.");
  }
  out.push("", "## Share of voice", "",
    "| Entity | Domain | Role | Share of voice % | Queries ranked | Top 3 | Best rank | Mentions | Domain Authority | Global rank | Referring domains |",
    "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|");
  for (const s of result.summary) {
    out.push(`| ${mdCell(s.entity)} | ${s.domain} | ${s.role} | ${s.share_of_voice} | ${s.ranked} | ${s.top3} | ${mdCell(s.best_rank)} | ${s.mentions} | ${s.domain_authority} | ${mdCell(s.global_rank)} | ${mdCell(s.referring_domains)} |`);
  }
  out.push("", "## Rank by query", "");
  let head = "| Query | Entity | Rank | Mentions | Points |";
  let rule = "|---|---|---:|---:|---:|";
  if (result.has_previous) { head += " Previous | Change |"; rule += "---:|---:|"; }
  out.push(head, rule);
  for (const r of result.rows) {
    let line = `| ${mdCell(r.query)} | ${mdCell(r.entity)} | ${mdCell(r.rank)} | ${r.mentions} | ${r.points} |`;
    if (result.has_previous) line += ` ${mdCell(r.previous_rank)} | ${mdCell(r.rank_change)} |`;
    out.push(line);
  }
  out.push("", "Share of voice: each result position earns points (1st 30, 2nd 20, 3rd 15, 4th 10, " +
    "5th 8, 6th 6, 7th 4, 8th 3, 9th 2, 10th 2; 100 for a full page), averaged over all " +
    "queries. Mentions: results whose title or snippet names the entity, the text answer " +
    "engines read when they cite the web.", "");
  return out.join("\n");
}

function parseArgs(argv) {
  const args = { config: null, outDir: "reports", previous: null, offlineSample: false, now: null };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const [flag, inline] = a.includes("=") ? [a.slice(0, a.indexOf("=")), a.slice(a.indexOf("=") + 1)] : [a, null];
    const value = () => (inline !== null ? inline : argv[++i]);
    if (flag === "--config") args.config = value();
    else if (flag === "--out-dir") args.outDir = value();
    else if (flag === "--previous") args.previous = value();
    else if (flag === "--now") args.now = value();
    else if (flag === "--offline-sample") args.offlineSample = true;
    else if (flag === "-h" || flag === "--help") {
      console.log("usage: monitor.mjs [--config FILE] [--out-dir DIR] [--previous CSV] [--offline-sample] [--now TS]");
      process.exit(0);
    } else throw new MonitorError(`unknown argument: ${a}`);
  }
  return args;
}

export async function main(argv = process.argv.slice(2)) {
  let result, outDir;
  try {
    const args = parseArgs(argv);
    const config = loadConfig(args.config || DEFAULT_CONFIG);
    const source = args.offlineSample ? new SampleSource() : new LiveSource(process.env.SPECSTREAM_API_KEY);
    const now = args.now || new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
    const previous = args.previous && existsSync(args.previous) ? readPrevious(args.previous) : null;
    result = await run(config, source, now, previous);
    outDir = args.outDir;
    mkdirSync(outDir, { recursive: true });
    writeFileSync(join(outDir, "report.md"), toMarkdown(result, args.offlineSample));
    writeFileSync(join(outDir, "report.csv"), toCsv(result));
  } catch (e) {
    if (e instanceof MonitorError) { console.error(`monitor: ${e.message}`); return 1; }
    throw e;
  }
  for (const s of result.summary) {
    console.log(`${s.entity.padEnd(24)} ${s.share_of_voice.padStart(6)}%  ranked ${s.ranked}/${result.queries.length}`);
  }
  console.log(`wrote ${join(outDir, "report.md")} and ${join(outDir, "report.csv")}`);
  return 0;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main().then((code) => process.exit(code));
}
