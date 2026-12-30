#!/usr/bin/env python3
"""Tries the counts of the data model on the full index, and reports what works and how long it takes.

The data model is counted during the rdfization (model_counts.py), and VoID computed on a sample
of the chunks (stage1), because these queries may need more memory or time than available on
the whole data. This optional step runs them on the full index anyway, one at a time, from
the cheapest to the most expensive.
A query that fails is recorded and never stops the others.

usage: exact_counts.py [--chunks N] [--void] [--no-server] [--summary]
  --chunks N    the test build on the first N chunks (default: the full build)
  --void        also try the VoID generator (thousands of queries), at the end
  --no-server   use the server already running on the build port: don't start, restart or stop any
  --summary     only print the summary of the results so far

It pauses the public server (no room for both in memory), starts a "counts" server on the
newest full index (see ../qlever/qlever_service.py), then puts the public server back.

Output, in <out>/exact-counts:
  results.jsonl          one line per query: duration, success or error, rows, peak memory
  datamodel.exact.json   the data model with exact counts; never replaces the published one.
                         Its failed_queries list tells what is missing in it
  void-sibils.exact.ttl  with --void
A second run on the same index only redoes the failed queries. After a new index build, the
previous results are renamed results.<date of their index>.jsonl.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, THIS_DIR)
sys.path.insert(0, os.path.join(THIS_DIR, "..", "qlever"))

import qlever_service as qs  # noqa: E402
from build_paths import out_root, static_dir, check_chunks  # noqa: E402
from datamodel_builder import DataModelBuilder, EndpointClient, log_it  # noqa: E402

TOTALS = [
    ("total triples", "select (count(*) as ?n) where { ?s ?p ?o }"),
    ("triples per property", "select ?p (count(*) as ?n) where { ?s ?p ?o } group by ?p"),
    ("instances per class", "select ?c (count(*) as ?n) where { ?s a ?c } group by ?c"),
]

# classes describing the ontology and the dataset, not the publications: they aren't sampled
METADATA = ("http://www.w3.org/2002/07/owl#", "http://www.w3.org/1999/02/22-rdf-syntax-ns#", "http://www.w3.org/ns/shacl#",
            "http://rdfs.org/ns/void#", "http://www.w3.org/ns/sparql-service-description#")


def short(query):
    # for the summary: what is counted, then the last part of the IRIs, i.e. class and property
    kind = "by type of ?" + query.split("select ?")[2].split()[0] if query.count("select ?") > 1 else query[:60]
    return " ".join([kind] + [re.split(r"[/#]", iri)[-1] for iri in re.findall(r"<([^>]+)>", query)])


def label_of(query):
    # the query on one line, without its prefixes and comments
    lines = [li for li in query.splitlines() if not re.match(r"\s*(PREFIX|#)", li)]
    return " ".join(" ".join(lines).split())


class RecordingClient(EndpointClient):
    """Runs each query once, records it, and answers with no rows when it fails, so that
    DataModelBuilder goes on. Successful answers of an earlier run are reused."""

    def __init__(self, server_url, results_file, server_log, restart):
        super().__init__(server_url)
        self.results_file, self.server_log, self.restart = results_file, server_log, restart
        self.done, self.failed = {}, {}
        self.records = []
        for rec in read_results(results_file):
            self.records.append(rec)
            if rec["success"]: self.done[rec["query"]] = rec
        self.new = 0

    def run_query(self, query):
        key = label_of(query)
        if key in self.done: return self.answer(self.done[key])
        if key in self.failed: return self.answer(self.failed[key])   # already tried in this run
        t0 = time.time()
        response = super().run_query(query)
        rec = {"query": key, "started": round(t0), "seconds": response["duration"],
               "success": response["success"], "rows": response["rows"]}
        if response["success"]:
            rec["bindings"] = response["results"]["bindings"]
        else:
            rec["error"] = f"{response['error_type']}: {response['error_msg']}"[:1500]
        peak = max((rss for t, rss in qs.rss_samples(self.server_log) if t0 - 1 <= t <= time.time() + 1), default=None)
        if peak: rec["peak_memory_gb"] = round(peak / 1e9, 1)
        # a query that needs more than the RAM can kill the server: the next ones need a new one
        if not rec["success"] and not qs.server_running("counts"):
            rec["server_died"] = True
        with open(self.results_file, "a") as f: f.write(json.dumps(rec) + "\n")
        self.records.append(rec)
        self.new += 1
        (self.done if rec["success"] else self.failed)[key] = rec
        log_it("INFO" if rec["success"] else "FAILED", f"{rec['seconds']} s, {rec['rows']} rows,",
               f"{rec.get('peak_memory_gb', '?')} GB:", key[:160], "" if rec["success"] else rec["error"][:300])
        if rec.get("server_died"):
            log_it("WARNING, the server died during this query, restarting it")
            self.restart()
        return self.answer(rec)

    def answer(self, rec):
        return {"success": True, "duration": rec["seconds"], "rows": rec["rows"],
                "results": {"bindings": rec.get("bindings", [])}}


def read_results(path):
    if not os.path.exists(path): return
    with open(path) as f:
        for line in f:
            try: yield json.loads(line)
            except ValueError: continue   # a line cut by a crash


def rows(client, query):
    return client.run_query(query)["results"]["bindings"]


def run_by_cost(builder, client):
    """Runs the data model queries from the cheapest to the most expensive, by number of
    instances or triples concerned; DataModelBuilder then finds their answers already there."""
    counts = {}
    for name, query in TOTALS:
        log_it("INFO", name)
        counts[name] = rows(client, query)
    per_class = {r["c"]["value"]: int(r["n"]["value"]) for r in counts["instances per class"] if r["c"]["type"] == "uri"}
    per_prop = {r["p"]["value"]: int(r["n"]["value"]) for r in counts["triples per property"]}

    tasks = []
    for cls, n in sorted(per_class.items(), key=lambda x: x[1]):
        for r in rows(client, builder.class_prop_query.replace("$class_long_IRI", cls)):
            prop = r["property"]["value"]
            query = builder.class_use_query.replace("$class_long_IRI", cls).replace("$prop_long_IRI", prop)
            # the type of the objects is looked up for every triple of the pair
            tasks.append((min(per_prop.get(prop, n), n * 100), query))
    for prop, n in per_prop.items():
        for template in builder.prop_use_queries.values():
            tasks.append((n, template.replace("$prop_long_IRI", prop)))
    log_it("INFO", f"{len(tasks)} queries on {len(per_class)} classes and {len(per_prop)} properties")
    for _, query in sorted(tasks): client.run_query(query)


def missing_in_sample(client, builder, chunks):
    """(classes, class and property pairs) of the full index that the sample doesn't have."""
    try:
        with open(static_dir(chunks) + "/describe-model.json") as f: bindings = json.load(f)["results"]["bindings"]
    except (OSError, ValueError, KeyError):
        return None
    known = {(b["subject_class"]["value"], b["property"]["value"]) for b in bindings}
    known_classes = {c for c, _ in known}
    classes, pairs = [], []
    record = client.done.get(label_of(TOTALS[2][1]))
    for r in (record or {}).get("bindings", []):
        cls = r["c"]["value"]
        if r["c"]["type"] != "uri" or cls.startswith(METADATA): continue
        if cls not in known_classes:
            classes.append((cls, int(r["n"]["value"])))
            continue
        rec = client.done.get(label_of(builder.class_prop_query.replace("$class_long_IRI", cls)))
        for p in (rec or {}).get("bindings", []):
            if (cls, p["property"]["value"]) not in known: pairs.append((cls, p["property"]["value"]))
    return sorted(classes), sorted(pairs)


def summary(client, builder, chunks):
    # the last try of each query counts
    last = {rec["query"]: rec for rec in client.records}
    ok = [r for r in last.values() if r["success"]]
    ko = [r for r in last.values() if not r["success"]]
    print(f"\n=== exact counts: {len(ok)} queries succeeded, {len(ko)} failed, "
          f"{sum(r['seconds'] for r in last.values()) / 3600:.2f} h in total, results in {client.results_file}")
    print("slowest:")
    for r in sorted(last.values(), key=lambda r: -r["seconds"])[:10]:
        print(f"  {r['seconds']:>10} s {r.get('peak_memory_gb', '?'):>5} GB {'ok    ' if r['success'] else 'FAILED'} {short(r['query'])}")
    if ko: print("failed:")
    for r in ko[:20]:
        print(f"  after {r['seconds']} s{', server died' if r.get('server_died') else ''}: {short(r['query'])}\n      {r['error'][:200]}")
    if len(ko) > 20: print(f"  ... {len(ko) - 20} more")
    missing = missing_in_sample(client, builder, chunks)
    if missing is None:
        print("no describe-model.json to compare with")
    else:
        classes, pairs = missing
        print(f"in the full index but not in the published data model: {len(classes)} classes, {len(pairs)} properties of a known class")
        for c, n in classes: print(f"  {c} ({n:,} instances)")
        for c, p in pairs[:50]: print(f"  {c}  {p}")


def save_datamodel(builder, client, path):
    # every query already ran, or is one of the small ones on the definitions
    builder.retrieve_and_save_model(path + ".tmp")
    with open(path + ".tmp", encoding="utf-8") as f: data = json.load(f)
    data["counts_from"] = "full index"
    data["failed_queries"] = sorted(client.failed)
    with open(path + ".tmp", "w", encoding="utf-8") as f: json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(path + ".tmp", path)
    log_it("INFO", f"saved {path}")


def try_void(out, url):
    log_it("INFO", "trying the VoID generator on the full index")
    t0 = time.time()
    path = f"{out}/void-sibils.exact.ttl"
    with open(f"{out}/void.log", "w") as log:
        rc = subprocess.call(["bash", "../void-related/doit-sibils.sh", path], stdout=log, stderr=log,
                             env=dict(os.environ, QLEVER_URL=url))
    log_it("INFO" if rc == 0 else "FAILED", f"VoID generator: exit status {rc} after {round(time.time() - t0)} s,",
           f"output {path}, log {out}/void.log")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--chunks", type=check_chunks, default=0)
    ap.add_argument("--void", action="store_true")
    ap.add_argument("--no-server", action="store_true")
    ap.add_argument("--summary", action="store_true")
    a = ap.parse_args()
    os.chdir(THIS_DIR)

    out = out_root(a.chunks) + "/exact-counts"
    os.makedirs(out, exist_ok=True)
    results = f"{out}/results.jsonl"
    index_dir = qs.full_index_dir(a.chunks)
    if not qs.is_index(index_dir): qs.die(f"no index in {index_dir}")
    with open(f"{index_dir}/{qs.NAME}.meta-data.json") as f: built = json.load(f)["date-of-index-build"]

    # results of another index don't count
    stamp = f"{out}/index-date.txt"
    previous = open(stamp).read().strip() if os.path.exists(stamp) else None
    if previous != built and not a.summary:
        if previous and os.path.exists(results):
            os.replace(results, f"{out}/results.{previous.replace(':', '')}.jsonl")
        with open(stamp, "w") as f: f.write(built + "\n")

    def start():
        qs.cmd_start("counts", a.chunks)

    def restart():
        if a.no_server: qs.die("the server died, start it again and rerun: the queries done are kept")
        start()

    url = f"http://localhost:{qs.PROFILES['counts']['port']()}"
    client = RecordingClient(url, results, f"{index_dir}/{qs.NAME}.server.resource-usage-log.tsv", restart)
    builder = DataModelBuilder(url)
    builder.client = client
    if a.summary: return summary(client, builder, a.chunks)

    # a plain kill must also stop the counts server and put the public one back
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        if not a.no_server:
            qs.cmd_pause()
            start()
        run_by_cost(builder, client)
        save_datamodel(builder, client, f"{out}/datamodel.exact.json")
        if a.void: try_void(out, url)
    finally:
        if not a.no_server:
            qs.cmd_stop("counts")
            qs.cmd_resume()
    summary(client, builder, a.chunks)


if __name__ == "__main__":
    main()
