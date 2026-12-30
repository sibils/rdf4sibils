"""Files of a collection run, under <out_root>/collections/<coll>/ (see build_paths.colls_dir):

  download/<chunk>/{bib,sen,ana}_<chunk>.json.gz   FTP files, deleted once the chunk is done
  state/run.json            options of the run (chunks, processes, platform, ...)
  state/chunks.json         chunk list from the FTP server, with file sizes
  state/supervisor.pid      pid of the running supervisor
  state/STOP                asks the supervisor to stop ("now" inside: kill the workers)
  state/running/<chunk>.json  live progress of a chunk being processed
  state/done/<chunk>.json   record of a finished chunk: the chunk is done once this file exists
  state/failed/<chunk>.json error of a failed chunk, retried on resume
  cited/<chunk>.json.gz     concepts cited by the publications of a chunk
  cited_concepts.json.gz    merge of cited/*, written on stop and at the end
  model/<chunk>.json.gz     data model counts of the triples of a chunk, see ../rdfize/model_counts.py
  pmids/<chunk>.txt         pmc only: pmids rdfized, so that medline skips them
  logs/                     supervisor.log and one log per chunk
The ttl files go to <out_root>/ttl/data_<coll>_<chunk>_<part>.ttl.gz
"""
import glob
import gzip
import json
import os
import sys
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rdfize"))
from build_paths import colls_dir, ttl_dir  # noqa: E402


class CollPaths:

    def __init__(self, coll, chunks=0):
        self.coll = coll
        self.chunks = chunks
        self.root = f"{colls_dir(chunks)}/{coll}"
        self.ttl = ttl_dir(chunks)
        self.download = f"{self.root}/download"
        self.state = f"{self.root}/state"
        self.run = f"{self.state}/run.json"
        self.chunk_list = f"{self.state}/chunks.json"
        self.pid = f"{self.state}/supervisor.pid"
        self.stop = f"{self.state}/STOP"
        self.running = f"{self.state}/running"
        self.done = f"{self.state}/done"
        self.failed = f"{self.state}/failed"
        self.cited = f"{self.root}/cited"
        self.cited_all = f"{self.root}/cited_concepts.json.gz"
        self.cited_reset = f"{self.state}/cited_reset.json"   # done chunks whose concepts were reset
        self.model = f"{self.root}/model"
        self.pmids = f"{self.root}/pmids"
        self.logs = f"{self.root}/logs"

    def make_dirs(self):
        for d in [self.download, self.running, self.done, self.failed, self.cited, self.model, self.logs, self.ttl]:
            os.makedirs(d, exist_ok=True)
        if self.coll == "pmc": os.makedirs(self.pmids, exist_ok=True)

    def chunk_download(self, chunk): return f"{self.download}/{chunk}"
    def chunk_done(self, chunk): return f"{self.done}/{chunk}.json"
    def chunk_failed(self, chunk): return f"{self.failed}/{chunk}.json"
    def chunk_running(self, chunk): return f"{self.running}/{chunk}.json"
    def chunk_cited(self, chunk): return f"{self.cited}/{chunk}.json.gz"
    def chunk_model(self, chunk): return f"{self.model}/{chunk}.json.gz"
    def chunk_pmids(self, chunk): return f"{self.pmids}/{chunk}.txt"
    def chunk_log(self, chunk): return f"{self.logs}/{chunk}.log"
    def ttl_prefix(self, chunk): return f"{self.ttl}/data_{self.coll}_{chunk}_"

    def done_chunks(self):
        return sorted(os.path.basename(f)[:-5] for f in glob.glob(f"{self.done}/*.json"))

    def failed_chunks(self):
        return sorted(os.path.basename(f)[:-5] for f in glob.glob(f"{self.failed}/*.json"))


def chunk_names(paths):
    """Names of the chunks of the run: those listed on the FTP server, the first N of a test build."""
    names = sorted(read_json(paths.chunk_list, default={}))
    return names[:paths.chunks] if paths.chunks else names


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# files are written to a temporary name and renamed, so that a reader (or a crash)
# never sees half a file
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def write_json(path, obj, gz=False):
    tmp = path + ".tmp"
    if gz:
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=3) as f: json.dump(obj, f)
    else:
        with open(tmp, "w") as f: json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        if path.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8") as f: return json.load(f)
        with open(path) as f: return json.load(f)
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError, EOFError, gzip.BadGzipFile, zlib.error):
        # a damaged file, or one being rewritten by another process: the caller retries later
        return default


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True


def supervisor_pid(paths):
    try:
        pid = int(open(paths.pid).read().strip())
    except (FileNotFoundError, ValueError):
        return None
    return pid if pid_alive(pid) else None


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# cited concepts, same structure as the one rdfbuilder.write_ttl_for_terminologies reads:
# { terminology: { "version":, "type":, "usage": n, "cited_concepts": { cpt_id: " id id" } } }
# The value of a concept keeps a few ids of citing publications, for the warnings of
# term_rdfizer about concepts missing in a terminology.
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
MAX_CITING = 36


def add_annotations(cited, publi_id, annotations):
    for ann in annotations:
        onto_id = ann.get("concept_source")
        cpt_id = ann.get("concept_id")
        if not onto_id or cpt_id is None: continue
        onto = cited.get(onto_id)
        if onto is None:
            onto = cited[onto_id] = {"version": ann.get("version"), "type": ann.get("type"), "usage": 0, "cited_concepts": {}}
        onto["usage"] += 1
        concepts = onto["cited_concepts"]
        citing = concepts.get(cpt_id)
        if citing is None:
            concepts[cpt_id] = " " + publi_id
        elif len(citing) < MAX_CITING and not citing.endswith(" " + publi_id):
            concepts[cpt_id] = citing + " " + publi_id


def merge_cited(into, other):
    for onto_id, onto in other.items():
        target = into.get(onto_id)
        if target is None:
            into[onto_id] = {"version": onto.get("version"), "type": onto.get("type"),
                             "usage": onto.get("usage", 0), "cited_concepts": dict(onto["cited_concepts"])}
            continue
        target["usage"] += onto.get("usage", 0)
        concepts = target["cited_concepts"]
        for cpt_id, citing in onto["cited_concepts"].items():
            have = concepts.get(cpt_id)
            if have is None: concepts[cpt_id] = citing
            elif len(have) < MAX_CITING: concepts[cpt_id] = have + citing
    return into


def load_cited(paths):
    """Cited concepts of the done chunks of a collection: cited_concepts.json.gz plus the
    chunks it doesn't include yet (after a crash of the supervisor, or while it runs)."""
    saved = read_json(paths.cited_all, default=None) or {"chunks": [], "terminologies": {}}
    cited = saved["terminologies"]
    included = set(saved["chunks"])
    for chunk in paths.done_chunks():
        if chunk in included: continue
        part = read_json(paths.chunk_cited(chunk), default=None)
        if part is None: continue   # reset since this chunk was done, else see missing_cited
        merge_cited(cited, part)
        included.add(chunk)
    return cited, sorted(included)


def missing_cited(paths, included):
    """Done chunks whose cited concepts are lost, i.e. not reset on purpose."""
    return sorted(set(paths.done_chunks()) - set(included) - set(read_json(paths.cited_reset, default=[])))


def save_cited(paths, cited, chunks):
    write_json(paths.cited_all, {"chunks": sorted(chunks), "terminologies": cited}, gz=True)
