"""Tests for open-serp-and-geo-monitor. Standard library only: python3 -m unittest -v test_monitor.py"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import monitor

HERE = Path(__file__).resolve().parent
NOW = "2026-12-03T00:00:00Z"
NODE = shutil.which("node")


def entities(*pairs):
    return [{"name": n, "domain": d, "role": "brand" if i == 0 else "competitor"}
            for i, (n, d) in enumerate(pairs)]


class FakeSource:
    def __init__(self, searches, authority=None):
        self.searches = searches
        self.authority_calls = []
        self.table = authority or {}

    def search(self, query, num):
        return self.searches.get(query, [])

    def authority(self, domains):
        self.authority_calls.append(list(domains))
        return {d: self.table[d] for d in domains if d in self.table}


class ConfigTests(unittest.TestCase):
    def test_yaml_subset_matches_json_example(self):
        y = monitor.load_config(HERE / "monitor.example.yaml")
        j = monitor.load_config(HERE / "monitor.example.json")
        self.assertEqual(y, j)
        self.assertEqual(y["num"], 10)
        self.assertEqual([e["role"] for e in y["entities"]], ["brand", "competitor", "competitor"])

    def test_yaml_subset_scalars_quotes_comments(self):
        data = monitor.parse_yaml_subset(
            "# comment\nnum: 7\nbrands:\n  - name: 'Acme, Inc'\n    domain: https://www.Acme.io/\n"
            "queries:\n  - plain query\n  - \"quoted: with colon\"\n")
        self.assertEqual(data["num"], 7)
        self.assertEqual(data["brands"], [{"name": "Acme, Inc", "domain": "https://www.Acme.io/"}])
        self.assertEqual(data["queries"], ["plain query", "quoted: with colon"])
        cfg = monitor.normalize_config(data)
        self.assertEqual(cfg["entities"][0]["domain"], "acme.io")

    def test_yaml_subset_rejects_unsupported(self):
        with self.assertRaises(monitor.MonitorError):
            monitor.parse_yaml_subset("brands:\n  nested: [1, 2]\n    deeper: x\n")

    def test_num_is_capped_at_ten(self):
        cfg = monitor.normalize_config({"num": 50, "brands": [{"domain": "a.com"}], "queries": ["q"]})
        self.assertEqual(cfg["num"], 10)

    def test_config_needs_brand_and_query(self):
        with self.assertRaises(monitor.MonitorError):
            monitor.normalize_config({"queries": ["q"]})
        with self.assertRaises(monitor.MonitorError):
            monitor.normalize_config({"brands": [{"domain": "a.com"}], "queries": []})


class ScoringTests(unittest.TestCase):
    def test_rank_matches_subdomain_and_www_not_lookalike(self):
        ents = entities(("Acme", "acme.io"))
        src = [{"url": "https://notacme.io/x"}, {"url": "https://acme.io.evil.com/"},
               {"url": "https://docs.Acme.io/api"}, {"url": "https://www.acme.io/"}]
        row = monitor.score_query(src, ents, 10)[0]
        self.assertEqual(row["rank"], 3)
        self.assertEqual(row["points"], 15 + 10)

    def test_only_top_num_results_count(self):
        ents = entities(("Acme", "acme.io"))
        src = [{"url": "https://x.com"}] * 3 + [{"url": "https://acme.io"}]
        self.assertIsNone(monitor.score_query(src, ents, 3)[0]["rank"])
        self.assertEqual(monitor.score_query(src, ents, 4)[0]["rank"], 4)

    def test_mentions_count_titles_and_snippets(self):
        ents = entities(("Acme", "acme.io"))
        src = [{"url": "https://a.com", "title": "ACME review"}, {"url": "https://b.com", "snippet": "see acme.io"},
               {"url": "https://c.com", "title": "other"}]
        self.assertEqual(monitor.score_query(src, ents, 10)[0]["mentions"], 2)

    def test_position_points_sum_to_100(self):
        self.assertEqual(sum(monitor.POSITION_POINTS), 100)
        self.assertEqual(len(monitor.POSITION_POINTS), monitor.MAX_NUM)

    def test_share_of_voice_rounding_half_up(self):
        self.assertEqual(monitor.tenths(86, 5), "17.2")
        self.assertEqual(monitor.tenths(1, 8), "0.1")  # 0.125 -> 0.1
        self.assertEqual(monitor.tenths(1, 4), "0.3")  # 0.25 -> 0.3, half up
        self.assertEqual(monitor.tenths(100, 1), "100.0")
        self.assertEqual(monitor.fmt1(70), "70.0")
        self.assertEqual(monitor.fmt1(None), "")

    def test_rank_change(self):
        self.assertEqual(monitor.rank_change(5, 2), "+3")
        self.assertEqual(monitor.rank_change(2, 5), "-3")
        self.assertEqual(monitor.rank_change(4, 4), "0")
        self.assertEqual(monitor.rank_change(None, 1), "new")
        self.assertEqual(monitor.rank_change(1, None), "lost")
        self.assertEqual(monitor.rank_change(None, None), "")


class RunTests(unittest.TestCase):
    def test_summary_sorted_by_points_then_config_order(self):
        cfg = {"entities": entities(("A", "a.com"), ("B", "b.com"), ("C", "c.com")), "queries": ["q"], "num": 10}
        src = FakeSource({"q": [{"url": "https://c.com"}, {"url": "https://x.com"}]})
        res = monitor.run(cfg, src, NOW)
        self.assertEqual([s["domain"] for s in res["summary"]], ["c.com", "a.com", "b.com"])
        self.assertEqual(res["summary"][0]["share_of_voice"], "30.0")

    def test_authority_batches_of_ten(self):
        doms = ["d%d.com" % i for i in range(23)]
        self.assertEqual([len(b) for b in monitor.authority_batches(doms)], [10, 10, 3])
        calls = []

        def fake_get(path, params, key, timeout=30.0):
            calls.append((path, params))
            return {"data": {"results": [{"domain": d, "domain_authority": 1}
                                         for d in params["domains"].split(",")]}}

        with mock.patch.object(monitor, "api_get", side_effect=fake_get):
            out = monitor.LiveSource("k").authority(doms)
        self.assertEqual(len(out), 23)
        self.assertTrue(all(p == "/authority" and len(q["domains"].split(",")) <= 10 for p, q in calls))

    def test_live_search_asks_fast_tier_and_num(self):
        seen = {}

        def fake_get(path, params, key, timeout=30.0):
            seen.update(path=path, **params)
            return {"sources": [{"url": "https://a.com"}]}

        with mock.patch.object(monitor, "api_get", side_effect=fake_get):
            out = monitor.LiveSource("k").search("best api", 10)
        self.assertEqual(seen, {"path": "/web-search", "q": "best api", "speed": "fast", "num": 10})
        self.assertEqual(out, [{"url": "https://a.com"}])

    def test_previous_csv_gives_rank_change(self):
        cfg = monitor.load_config(HERE / "monitor.example.json")
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "old.csv"
            old.write_text("query,entity,domain,role,rank\n"
                           "backlinks api pricing,Example Co,example.com,brand,4\n"
                           "\"geo brand visibility report\",Example Co,example.com,brand,2\n", encoding="utf-8")
            res = monitor.run(cfg, monitor.SampleSource(), NOW, monitor.read_previous(old))
        by = {(r["query"], r["domain"]): r for r in res["rows"]}
        self.assertEqual(by[("backlinks api pricing", "example.com")]["rank_change"], "+3")
        self.assertEqual(by[("geo brand visibility report", "example.com")]["rank_change"], "lost")
        self.assertEqual(by[("backlinks api pricing", "example.net")]["rank_change"], "new")
        self.assertIn("| Previous | Change |", monitor.to_markdown(res))

    def test_csv_quotes_and_round_trip(self):
        rows = monitor.parse_csv('a,b\n"x, ""y""",2\n')
        self.assertEqual(rows, [["a", "b"], ['x, "y"', "2"]])
        self.assertEqual(monitor.csv_cell('x, "y"'), '"x, ""y"""')

    def test_no_key_fails_clearly_and_never_leaks_a_key(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"SPECSTREAM_API_KEY": ""}), redirect_stderr(err), \
                tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(monitor.main(["--out-dir", tmp]), 1)
        self.assertIn("SPECSTREAM_API_KEY", err.getvalue())
        secret = "sk_live_secret_value_123"
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"SPECSTREAM_API_KEY": secret}), redirect_stdout(out), \
                redirect_stderr(err), tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(monitor.main(["--offline-sample", "--now", NOW, "--out-dir", tmp]), 0)
            files = (Path(tmp) / "report.md").read_text() + (Path(tmp) / "report.csv").read_text()
        self.assertNotIn(secret, out.getvalue() + err.getvalue() + files)


class OutputTests(unittest.TestCase):
    def _python(self, out_dir, config="monitor.example.json"):
        with redirect_stdout(io.StringIO()):
            code = monitor.main(["--offline-sample", "--now", NOW, "--config", str(HERE / config),
                                 "--out-dir", out_dir])
        self.assertEqual(code, 0)
        return ((Path(out_dir) / "report.md").read_bytes(), (Path(out_dir) / "report.csv").read_bytes())

    def test_offline_sample_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            md, csv_ = self._python(tmp)
        self.assertIn(b"Offline sample", md)
        self.assertIn(b"| Example Co | example.com | brand | 22.0 |", md)
        self.assertEqual(csv_.splitlines()[0], b",".join(f.encode() for f in monitor.CSV_FIELDS))
        self.assertEqual(len(csv_.splitlines()), 1 + 5 * 3)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_python_and_node_reports_are_byte_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            for config in ("monitor.example.json", "monitor.example.yaml"):
                py = self._python(os.path.join(tmp, "py"), config)
                subprocess.run([NODE, str(HERE / "monitor.mjs"), "--offline-sample", "--now", NOW,
                                "--config", str(HERE / config), "--out-dir", os.path.join(tmp, "js")],
                               check=True, capture_output=True)
                js = ((Path(tmp) / "js" / "report.md").read_bytes(), (Path(tmp) / "js" / "report.csv").read_bytes())
                self.assertEqual(py, js, config)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_python_and_node_diff_reports_are_byte_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "old.csv"
            old.write_text("query,entity,domain,role,rank\nbacklinks api pricing,Example Co,example.com,brand,4\n",
                           encoding="utf-8")
            outs = []
            for cmd in ([sys.executable, str(HERE / "monitor.py")], [NODE, str(HERE / "monitor.mjs")]):
                d = os.path.join(tmp, str(len(outs)))
                subprocess.run(cmd + ["--offline-sample", "--now", NOW, "--previous", str(old), "--out-dir", d],
                               check=True, capture_output=True)
                outs.append((Path(d) / "report.md").read_bytes() + (Path(d) / "report.csv").read_bytes())
            self.assertEqual(outs[0], outs[1])
            self.assertIn(b"+3", outs[0])


class ProseTests(unittest.TestCase):
    def test_readme_prose_has_no_dashes(self):
        text = (HERE / "README.md").read_text(encoding="utf-8")
        text = re.sub(r"```.*?```", "", text, flags=re.S)
        bad = []
        for line in text.splitlines():
            if line.lstrip().startswith("|") or line.lstrip().startswith("!["):
                continue
            prose = re.sub(r"`[^`]*`", "", line)
            prose = re.sub(r"\]\([^)]*\)", "]", prose)
            prose = re.sub(r"https?://\S+", "", prose)
            # Names are not prose: the repository name and bare domain or path link text.
            prose = prose.replace("open-serp-and-geo-monitor", "")
            prose = re.sub(r"\[[^\]\s]*[./][^\]\s]*\]", "", prose)
            if re.search("[-–—]", prose):
                bad.append(line)
        self.assertEqual(bad, [])

    def test_sample_is_labelled(self):
        data = json.loads((HERE / "sample_results.json").read_text(encoding="utf-8"))
        self.assertIn("not a live run", data["label"])


if __name__ == "__main__":
    unittest.main()
