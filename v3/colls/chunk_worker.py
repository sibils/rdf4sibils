"""Processing of one chunk, in a worker process of the supervisor (see colls.py):

  download   bib, sen, ana files from FTP (resumed if partial)
  rdfize     publications streamed and assembled in memory (json_stream), rdfized with
             PmcRdfizer / MedlineRdfizer, their dates checked, written to ttl.gz parts of
             ~SIBILS_TTL_PART_MB
  validate   each part with serdi (Turtle syntax, exact triple count)
  commit     cited concepts, data model counts, pmids (pmc), then the done record; downloads deleted

Live progress goes to state/running/<chunk>.json, the final record to state/done/<chunk>.json.
Nothing of a chunk counts until its done record exists: a chunk that fails or is killed is
started again from scratch, so it can't be counted twice.
"""
import glob
import os
import resource
import shutil
import subprocess
import sys
import time
import traceback
from array import array
from bisect import bisect_left
from collections import Counter

COLLS_DIR = os.path.dirname(os.path.abspath(__file__))
RDFIZE_DIR = os.path.join(COLLS_DIR, "..", "rdfize")
sys.path.insert(0, RDFIZE_DIR)

import coll_config  # noqa: E402
import ftp_source  # noqa: E402
from json_stream import assembled_publications  # noqa: E402
from state import CollPaths, write_json, add_annotations  # noqa: E402

PROGRESS_EVERY = 2.0     # seconds between two updates of the running file
MAX_LOGGED_ERRORS = 20


def rss_mb():
    try:
        with open("/proc/self/statm") as f: pages = int(f.read().split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 1024 / 1024)
    except OSError:
        return 0


def peak_rss_mb():
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)


class Progress:
    """Writes the running file of the chunk, at most every PROGRESS_EVERY seconds."""

    def __init__(self, paths, chunk, total_bytes):
        self.path = paths.chunk_running(chunk)
        self.info = {"chunk": chunk, "pid": os.getpid(), "started": time.time(),
                     "phase": "starting", "phase_started": time.time(), "download_bytes": total_bytes}
        self.last = 0
        self.flush(force=True)

    def phase(self, name, **values):
        self.info.update(phase=name, phase_started=time.time(), **values)
        self.flush(force=True)

    def update(self, **values):
        self.info.update(values)
        self.flush()

    def flush(self, force=False):
        now = time.time()
        if not force and now - self.last < PROGRESS_EVERY: return
        self.last = now
        self.info.update(updated=now, rss_mb=rss_mb(), peak_rss_mb=peak_rss_mb())
        write_json(self.path, self.info)


class PartWriter:
    """ttl.gz parts of a chunk, written under .tmp names and renamed by commit()."""

    def __init__(self, prefix, header, part_bytes, gz_level):
        import gzip
        self.gzip = gzip
        self.prefix, self.header = prefix, header
        self.part_bytes, self.gz_level = part_bytes, gz_level
        self.parts = []
        self.f = None

    def _open(self):
        path = f"{self.prefix}{len(self.parts):03d}.ttl.gz.tmp"
        self.parts.append(path)
        self.f = self.gzip.open(path, "wt", encoding="utf-8", compresslevel=self.gz_level)
        self.f.write(self.header)

    def write(self, ttl):
        if self.f is None: self._open()
        self.f.write(ttl)

    def maybe_rotate(self):
        # called between publications: a publication never spans two parts
        if self.f is not None and self.f.buffer.fileobj.tell() >= self.part_bytes:
            self.f.close()
            self.f = None

    def close(self):
        if self.f is not None: self.f.close()
        self.f = None

    def final_names(self):
        return [p[:-4] for p in self.parts]

    def commit(self):
        for p in self.parts: os.replace(p, p[:-4])


def ttl_header(ns):
    lines = [item.getTtlPrefixDeclaration() for item in ns.namespaces]
    return "\n".join(lines) + "\n\n"


def load_pmc_pmids(path):
    # sorted array of the pmids rdfized from pmc, written by the medline supervisor
    pmids = array("q")
    if path and os.path.exists(path):
        with open(path, "rb") as f: pmids.frombytes(f.read())
    return pmids


def in_sorted(arr, value):
    i = bisect_left(arr, value)
    return i < len(arr) and arr[i] == value


def count_triples_and_check(path):
    """Exact triple count and Turtle syntax check with serdi; (None, "") without serdi."""
    if not shutil.which("serdi"): return None, ""
    zcat = subprocess.Popen(["zcat", path], stdout=subprocess.PIPE)
    serdi = subprocess.Popen(["serdi", "-i", "turtle", "-o", "ntriples", "-"], stdin=zcat.stdout,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    zcat.stdout.close()
    count = 0
    while True:
        block = serdi.stdout.read(16 * 1024 * 1024)
        if not block: break
        count += block.count(b"\n")
    err = serdi.stderr.read().decode("utf-8", "replace").strip()
    rc = serdi.wait()
    zcat.wait()
    if rc != 0: return count, err.replace("(stdin)", os.path.basename(path)).replace("-:", os.path.basename(path) + ":")
    return count, ""


def process_chunk(coll, chunk, sizes, run):
    """Entry point of a worker process. Returns (chunk, "done"|"failed"|"stopped", message)."""
    paths = CollPaths(coll, run["chunks"])
    log = open(paths.chunk_log(chunk), "a")
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    os.chdir(RDFIZE_DIR)   # the rdfizers use paths relative to the rdfize directory
    print(f"{time.strftime('%F %T')} [{os.getpid()}] INFO, chunk {coll} {chunk} starts", flush=True)
    try:
        record = run_chunk(paths, coll, chunk, sizes, run)
        write_json(paths.chunk_done(chunk), record)
        if os.path.exists(paths.chunk_failed(chunk)): os.remove(paths.chunk_failed(chunk))
        shutil.rmtree(paths.chunk_download(chunk), ignore_errors=True)
        print(f"{time.strftime('%F %T')} INFO, chunk {chunk} done: {record['publis']} publis, "
              f"{record['triples']} triples in {record['seconds']} s", flush=True)
        return chunk, "done", ""
    except Exception as e:
        tb = traceback.format_exc()
        print(tb, flush=True)
        for p in glob.glob(f"{paths.ttl_prefix(chunk)}*.tmp"): os.remove(p)
        write_json(paths.chunk_failed(chunk), {"chunk": chunk, "time": time.time(), "error": str(e), "traceback": tb})
        return chunk, "failed", str(e)
    finally:
        try: os.remove(paths.chunk_running(chunk))
        except FileNotFoundError: pass


def run_chunk(paths, coll, chunk, sizes, run):
    from api_platform import ApiPlatform
    from namespace_registry import NamespaceRegistry
    from source_rdfizer import SourceRdfizer
    from pmc_rdfizer import PmcRdfizer
    from medline_rdfizer import MedlineRdfizer
    from rdf_utils import set_blank_node_prefix
    from model_counts import ModelCounter
    from validate_ttl import check_dates_in_text

    t_start = time.time()
    progress = Progress(paths, chunk, sum(sizes.values()))

    # leftovers of an earlier attempt at this chunk
    for p in glob.glob(f"{paths.ttl_prefix(chunk)}*"): os.remove(p)

    # - - - download - - -
    progress.phase("download", downloaded=0)
    target = paths.chunk_download(chunk)
    files, offset = {}, 0
    for kind in coll_config.KINDS:
        def on_data(done, base=offset):
            progress.update(downloaded=base + done)
        files[kind] = ftp_source.download(coll, kind, chunk, target, sizes[kind], on_data)
        offset += sizes[kind]
    t_download = time.time() - progress.info["phase_started"]
    progress.update(downloaded=offset)

    # - - - rdfize - - -
    ns = NamespaceRegistry(ApiPlatform(run["platform"]))
    src_rdfizer = SourceRdfizer(ns)
    rdfizer_class = PmcRdfizer if coll == "pmc" else MedlineRdfizer
    skip_pmids = load_pmc_pmids(run.get("pmc_pmids_file")) if coll == "medline" else array("q")

    writer = PartWriter(paths.ttl_prefix(chunk), ttl_header(ns), coll_config.ttl_part_bytes(), coll_config.ttl_gz_level())
    set_blank_node_prefix(chunk)   # chunk names are unique over the collections
    cited, pmids_out = {}, []
    model = ModelCounter()
    counts = Counter()
    stream_stats = Counter()
    progress.phase("rdfize", publis=0, triples=0, bib_fraction=0.0)
    t0 = time.time()
    bib_size = sizes["bib"]
    for publi in assembled_publications(files["bib"], files["sen"], files["ana"], stream_stats):
        counts["read"] += 1
        pid = publi["_id"]
        doc = publi["document"]
        if not pid:
            counts["skipped_no_id"] += 1
            continue
        if coll == "medline" and skip_pmids:
            try:
                if in_sorted(skip_pmids, int(doc.get("pmid") or pid)):
                    counts["skipped_in_pmc"] += 1
                    continue
            except ValueError:
                pass
        try:
            rdfizer = rdfizer_class(ns, src_rdfizer, publi)
            ttl = rdfizer.get_ttl_for_publi()
        except Exception as e:
            counts["errors"] += 1
            if counts["errors"] <= MAX_LOGGED_ERRORS:
                print(f"ERROR, publication {pid} of {chunk} not rdfized: {e!r}\n{traceback.format_exc()}", flush=True)
            continue
        if not ttl:
            counts["skipped_by_rdfizer"] += 1   # retractions, errata
            continue
        bad, _, examples = check_dates_in_text(ttl)
        if bad:
            counts["bad_dates"] += bad
            if counts["bad_dates"] <= MAX_LOGGED_ERRORS: print("DATE", pid, *examples, flush=True)
        writer.write(ttl)
        model.add(rdfizer.triples)
        counts["publis"] += 1
        # every triple line ends with " . \n" (rdf_utils.TripleList): close enough for live speed
        counts["triples_est"] += ttl.count(" . \n")
        add_annotations(cited, pid, publi["annotations"])
        if coll == "pmc" and doc.get("pmid"): pmids_out.append(str(doc["pmid"]))
        if counts["read"] % 50 == 0:
            writer.maybe_rotate()
            elapsed = max(time.time() - t0, 0.001)
            pos = stream_stats["bib_pos"]() if callable(stream_stats.get("bib_pos")) else 0
            progress.update(publis=counts["publis"], read=counts["read"], triples=counts["triples_est"],
                            bib_fraction=round(min(pos / bib_size, 1.0), 4) if bib_size else 0,
                            publis_per_s=round(counts["publis"] / elapsed, 1),
                            triples_per_s=round(counts["triples_est"] / elapsed))
    writer.close()
    t_rdfize = time.time() - t0

    # - - - validate - - -
    progress.phase("validate", parts=len(writer.parts), validated=0)
    t0 = time.time()
    triples, syntax_errors, bad_dates = 0, [], counts["bad_dates"]
    for i, part in enumerate(writer.parts):
        if run.get("validate", True):
            n, err = count_triples_and_check(part)
            if err: syntax_errors.append(err)
            if n is not None: triples += n
        progress.update(validated=i + 1)
    t_validate = time.time() - t0
    if syntax_errors or bad_dates:
        raise ValueError(f"invalid ttl: {len(syntax_errors)} syntax error(s), {bad_dates} invalid date(s): "
                         + "; ".join(syntax_errors)[:2000])
    if not run.get("validate", True) or not shutil.which("serdi"):
        triples = counts["triples_est"]
    elif model.triples != triples:
        raise ValueError(f"the data model counts have {model.triples} triples, the ttl files {triples}")

    # - - - commit - - -
    progress.phase("commit")
    write_json(paths.chunk_cited(chunk), cited, gz=True)
    write_json(paths.chunk_model(chunk), model.as_json(chunk), gz=True)
    if coll == "pmc":
        tmp = paths.chunk_pmids(chunk) + ".tmp"
        with open(tmp, "w") as f: f.write("\n".join(pmids_out) + ("\n" if pmids_out else ""))
        os.replace(tmp, paths.chunk_pmids(chunk))
    writer.commit()
    ttl_files = writer.final_names()
    seconds = round(time.time() - t_start, 1)
    return {
        "chunk": chunk, "collection": coll, "finished": time.time(), "pid": os.getpid(),
        "seconds": seconds, "download_s": round(t_download, 1), "rdfize_s": round(t_rdfize, 1),
        "validate_s": round(t_validate, 1),
        "download_bytes": sum(sizes.values()),
        "read": counts["read"], "publis": counts["publis"], "triples": triples,
        "triples_exact": bool(run.get("validate", True) and shutil.which("serdi")),
        "repeated_triples": model.repeated,
        "skipped_in_pmc": counts["skipped_in_pmc"], "skipped_by_rdfizer": counts["skipped_by_rdfizer"],
        "skipped_no_id": counts["skipped_no_id"], "errors": counts["errors"],
        "missing_sen": stream_stats["missing_sen"], "missing_ana": stream_stats["missing_ana"],
        "max_pending": stream_stats["max_pending"],
        "publis_per_s": round(counts["publis"] / max(t_rdfize, 0.001), 1),
        "triples_per_s": round(triples / max(t_rdfize, 0.001)),
        "peak_rss_mb": peak_rss_mb(),
        "ttl_files": [os.path.basename(f) for f in ttl_files],
        "ttl_bytes": sum(os.path.getsize(f) for f in ttl_files),
        "cited_terminologies": len(cited),
        "cited_concepts": sum(len(t["cited_concepts"]) for t in cited.values()),
    }
