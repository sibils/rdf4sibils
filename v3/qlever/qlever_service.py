#!/usr/bin/env python3
"""Build QLever indexes of the SIBiLS ttl files and run the QLever servers.

Uses the qlever CLI (pip install qlever) with a container runtime (docker by default).

usage (from any directory):
  qlever_service.py index stage1 [--sample S] [--chunks N]  index S chunks of each collection (default: all)
  qlever_service.py index final [--chunks N]          index all the ttl files
  qlever_service.py index-status [--chunks N]         progress and memory of the last index build
  qlever_service.py start build|public|counts [--chunks N]  start a server: build = stage1 index, public = final
                                                      index, counts = newest full index, for exact_counts.py
  qlever_service.py stop build|public|counts          stop a server
  qlever_service.py pause public                      stop public and remember its index
  qlever_service.py resume public                     start the paused public server again
  qlever_service.py publish [--chunks N]              stop public, make final.new the final index, start public
  qlever_service.py rollback [--chunks N]             stop public, swap final and final.old, start public
  qlever_service.py insert build FILE... [--chunks N]  add small ttl files to the running build server
  qlever_service.py status                            show running servers
  qlever_service.py clean stage1 [--chunks N]         remove the stage1 index

Indexes, under <out>/qlever (see build_paths.py):
  stage1     data (all, or a sample of the chunks) + terminologies, queried while building the
             ontology, data model and VoID; <out>/stage1-sample.json tells which chunks it holds
  final.new  everything, built while the public server still runs on final
  final      served by the public server; final.old is kept for rollback

Profiles:
  build   port SIBILS_QLEVER_BUILD_PORT (7020), long timeout, for the build steps only
  public  port SIBILS_QLEVER_PORT (7019), short timeout, behind nginx
  counts  the build port, a single query at a time with nearly all the RAM, very long timeout

Memory, threads, timeouts and index build settings: sized from the host, see ../rdfize/resources.py.
Other settings, all optional, usually set in ../config/<hostname>.config:
  SIBILS_QLEVER_SYSTEM         docker (default) or podman
  SIBILS_QLEVER_IMAGE          container image
  SIBILS_QLEVER_ACCESS_TOKEN   token for settings, cache commands and updates;
                               when unset, one is generated and kept in <out>/qlever/access-token
  SIBILS_QLEVER_DIR            root of the full build indexes, when not ../out/qlever; on the same
                               filesystem as the ttl files, which are hard linked into it
  SIBILS_QLEVER_DISK_PER_TRIPLE  bytes of free disk required per triple before an index build (45)
"""
import argparse, collections, glob, json, os, re, secrets, shutil, subprocess, sys, time, urllib.error, urllib.parse, urllib.request

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
RDFIZE_DIR = os.path.join(THIS_DIR, "..", "rdfize")
sys.path.insert(0, RDFIZE_DIR)
from build_paths import (ttl_dir, colls_dir, qlever_root, check_chunks, sample_file,  # noqa: E402
                         SIBILS_GRAPH)
import resources  # noqa: E402

NAME = "sibils"
# the image used for the benchmarks in README-fix-and-benchmarks.md
DEFAULT_IMAGE = "docker.io/adfreiburg/qlever:commit-7f8b3be50d"
# files generated from the stage1 index, so not part of it
DERIVED_FILES = {"ontology.ttl", "queries.ttl", "void-sibils.ttl"}
# data_<collection>_<chunk>_<part>.ttl.gz, written by ../colls
DATA_FILE = re.compile(r"data_([^_]+)_(.+)_(\d+)\.ttl\.gz")
# used when the triples of a file aren't known from the records of ../colls: a low value,
# so that the disk space needed is rather overestimated
GZ_BYTES_PER_TRIPLE = 6
# QLever's memory besides the sorter's, and what the rest of the system needs
INDEX_MEMORY_MARGIN_GB = 4


def env(key, default):
    return os.getenv(key) or default


def log(*args):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "-", *args, flush=True)


def die(*args):
    log("ERROR", *args)
    sys.exit(1)


def system():
    return env("SIBILS_QLEVER_SYSTEM", "docker")


PROFILES = {
    "build": {"port": lambda: env("SIBILS_QLEVER_BUILD_PORT", "7020"), "stage": "stage1", "prefix": "BUILD_"},
    "public": {"port": lambda: env("SIBILS_QLEVER_PORT", "7019"), "stage": "final", "prefix": ""},
    # never up together with build: same port, so that the build scripts can query it
    "counts": {"port": lambda: env("SIBILS_QLEVER_BUILD_PORT", "7020"), "stage": "final", "prefix": "COUNTS_"},
}


def server_settings(profile):
    p = PROFILES[profile]["prefix"]
    return {
        "MEMORY_FOR_QUERIES": resources.setting(f"SIBILS_QLEVER_{p}MEMORY"),
        "CACHE_MAX_SIZE": resources.setting(f"SIBILS_QLEVER_{p}CACHE"),
        "CACHE_MAX_SIZE_SINGLE_ENTRY": resources.setting(f"SIBILS_QLEVER_{p}CACHE_ENTRY"),
        "NUM_THREADS": resources.setting(f"SIBILS_QLEVER_{p}THREADS"),
        "TIMEOUT": resources.setting(f"SIBILS_QLEVER_{p or 'PUBLIC_'}TIMEOUT"),
    }


def container(profile):
    return f"sibils-qlever-{profile}"


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# access token: kept out of the Qleverfile defaults, generated once per out dir
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def access_token(root):
    token = os.getenv("SIBILS_QLEVER_ACCESS_TOKEN")
    if token: return token
    path = os.path.join(root, "access-token")
    if not os.path.exists(path):
        os.makedirs(root, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f: f.write(secrets.token_urlsafe(24))
    return open(path).read().strip()


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# input streams: one for the plain ttl files, and several for the gz files, which take
# them one by one from a shared list, see read_stream.sh. The parallel parser can't be
# used: the files repeat their @prefix lines and hold multi-line literals.
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def write_streams(index_dir, gz):
    """Writes the list of the gz files; returns the command of each stream."""
    if not gz: return []
    os.makedirs(f"{index_dir}/streams")
    shutil.copyfile(os.path.join(THIS_DIR, "read_stream.sh"), f"{index_dir}/streams/read_stream.sh")
    # largest first: the streams then end at about the same time
    names = [os.path.basename(f) for f in sorted(gz, key=lambda f: (-os.path.getsize(f), f))]
    with open(f"{index_dir}/streams/files.txt", "w") as f: f.write("".join(f"input/{n}\n" for n in names))
    with open(f"{index_dir}/streams/next", "w") as f: f.write("1\n")
    return ["bash streams/read_stream.sh"] * min(int(resources.setting("SIBILS_QLEVER_STREAMS")), len(gz))


def stream_problems(index_dir, completed):
    """What the streams failed to read; once the build is completed, every file must have been read
    once, to its end."""
    def lines(name):
        try:
            with open(f"{index_dir}/streams/{name}") as f: return f.read().splitlines()
        except FileNotFoundError: return []
    problems = lines("failed.txt")
    if not completed: return problems
    files, done = lines("files.txt"), collections.Counter(lines("done.txt"))
    missing = [f for f in files if done[f] == 0]
    again = [f for f, n in done.items() if n > 1]
    if missing: problems.append(f"{len(missing)} of {len(files)} files not read to their end: " + ", ".join(missing[:5]))
    if again: problems.append(f"{len(again)} files read more than once: " + ", ".join(again[:5]))
    return problems


def link_or_copy(src, dst, copy=True):
    # the container only sees the index directory, so files are hard linked into it
    try:
        os.link(src, dst)
    except OSError as e:
        if not copy: die(f"can't hard link {src} to {dst} ({e.strerror}): the index directory must be on the "
                         "filesystem of the ttl files (SIBILS_OUT_DIR, SIBILS_QLEVER_DIR)")
        shutil.copy2(src, dst)


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# sample of the chunks for stage1
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def spread(items, n):
    """n items evenly spread over a sorted list, first and last included."""
    if not n or n >= len(items): return list(items)
    if n == 1: return [items[len(items) // 2]]
    return [items[round(i * (len(items) - 1) / (n - 1))] for i in range(n)]


def data_chunks(files):
    # {collection: sorted chunk names} found in the names of the data files
    colls = {}
    for f in files:
        m = DATA_FILE.fullmatch(os.path.basename(f))
        if m: colls.setdefault(m.group(1), set()).add(m.group(2))
    return {c: sorted(names) for c, names in sorted(colls.items())}


def select_sample(files, n):
    """Keeps the data files of n chunks per collection (0: all) and every other file.
    The sample is spread over the chunks: the first ones hold the oldest publications."""
    info = {"sample": n, "complete": True, "collections": {}}
    keep = {}
    for coll, names in data_chunks(files).items():
        keep[coll] = set(spread(names, n))
        info["collections"][coll] = {"chunks": len(names), "sampled": len(keep[coll])}
        if len(keep[coll]) < len(names):
            info["complete"] = False
            info["collections"][coll]["names"] = sorted(keep[coll])
    selected = []
    for f in files:
        m = DATA_FILE.fullmatch(os.path.basename(f))
        if not m or m.group(2) in keep[m.group(1)]: selected.append(f)
    return selected, info


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# checks before an index build: a failure after two days is expensive
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def count_triples(files, chunks):
    """Triples of the files, from the records of ../colls, else estimated from the file sizes."""
    total, seen = 0, set()
    for f in files:
        size = os.path.getsize(f)
        m = DATA_FILE.fullmatch(os.path.basename(f))
        if m:
            key = m.group(1, 2)
            if key in seen: continue
            try:
                with open(f"{colls_dir(chunks)}/{key[0]}/state/done/{key[1]}.json") as r: total += json.load(r)["triples"]
                seen.add(key)
                continue
            except (OSError, ValueError, KeyError):
                pass
        total += size // (GZ_BYTES_PER_TRIPLE if f.endswith(".gz") else 60)
    return total


def container_file_limit():
    # hard limit of open files in a container: ulimit fails above it, and the index build with it
    res = subprocess.run([system(), "run", "--rm", "--entrypoint", "bash", env("SIBILS_QLEVER_IMAGE", DEFAULT_IMAGE),
                          "-c", "ulimit -Hn"], capture_output=True, text=True)
    out = res.stdout.strip()
    if res.returncode != 0: die(f"can't run a container with {system()}: {res.stderr.strip()[:500]}")
    return int(out) if out.isdigit() else None


def check_resources(index_dir, triples, force):
    """Stops when the host can't take the index build. Returns the open files limit to use."""
    problems = []
    free = shutil.disk_usage(index_dir).free
    needed = triples * float(env("SIBILS_QLEVER_DISK_PER_TRIPLE", "45"))
    log(f"disk: {free / 1e9:,.0f} GB free, about {needed / 1e9:,.0f} GB needed for {triples:,} triples (index and temporary files)")
    if free < needed:
        msg = f"not enough disk space for {index_dir}"
        old = os.path.join(os.path.dirname(index_dir), "final.old")
        if os.path.exists(old): msg += f"; the previous index, kept for rollback, can be deleted: {os.path.abspath(old)}"
        problems.append(msg)

    memory = resources.setting("SIBILS_QLEVER_INDEX_MEMORY")
    wanted = resources.gigabytes(memory) + INDEX_MEMORY_MARGIN_GB
    available = resources.available_gb()
    if available is not None:
        # available is in GiB, QLever's G are GB
        available *= 1.073741824
        log(f"memory: {available:.0f} GB available, sorter {memory} + {INDEX_MEMORY_MARGIN_GB} GB")
        if available < wanted:
            problems.append(f"not enough memory available for SIBILS_QLEVER_INDEX_MEMORY={memory}: stop other programs or lower it")

    batch = int(resources.setting("SIBILS_QLEVER_BATCH"))
    ulimit = int(resources.setting("SIBILS_QLEVER_ULIMIT"))
    hard = container_file_limit()
    if hard is not None and hard < ulimit:
        log(f"open files: limited to {hard} in containers, instead of {ulimit}")
        ulimit = hard
    files = 2 * (triples // batch + 1) + 1000
    log(f"open files: about {files:,} needed, limit {ulimit:,}")
    if files > ulimit: problems.append(f"too many files for the limit of {ulimit}: increase SIBILS_QLEVER_BATCH")

    for p in problems: log("WARNING" if force else "ERROR", p)
    if problems and not force: die("index build not started (--force to start it anyway)")
    return ulimit


def multi_input_json(index_dir, plain, gz):
    entries = []
    if plain:
        entries.append({"cmd": "cat " + " ".join(f"input/{os.path.basename(f)}" for f in plain),
                        "format": "ttl", "graph": SIBILS_GRAPH, "parallel": "false"})
    for cmd in write_streams(index_dir, gz):
        entries.append({"cmd": cmd, "format": "ttl", "graph": SIBILS_GRAPH, "parallel": "false"})
    return ", ".join(json.dumps(e) for e in entries)


INDEX_KEYS = ["MULTI_INPUT_JSON", "SETTINGS_JSON", "STXXL_MEMORY", "ULIMIT"]


def write_qleverfile(index_dir, root, index=None, profile="build"):
    path = f"{index_dir}/Qleverfile"
    if index is None:
        # keep the [index] section written by the index command
        index = {key: read_qleverfile_value(path, key) for key in INDEX_KEYS}
    port = PROFILES[profile]["port"]()
    server = server_settings(profile)
    lines = [
        "# generated by v3/qlever/qlever_service.py, edits are overwritten",
        "[data]",
        f"NAME        = {NAME}",
        "DESCRIPTION = SIBiLS RDF",
        "",
        "[index]",
        "INPUT_FILES      = input/*",
        *[f"{key:16} = {index[key]}" for key in INDEX_KEYS],
        "VOCABULARY_TYPE  = on-disk-compressed",
        "",
        "[server]",
        # the CLI's alive checks use HOST_NAME, default the machine's hostname: on lin-202
        # a connection to its own public name hangs for 2 minutes, localhost doesn't
        "HOST_NAME          = localhost",
        f"PORT               = {port}",
        f"ACCESS_TOKEN       = {access_token(root)}",
        *[f"{key} = {value}" for key, value in server.items()],
        "",
        "[runtime]",
        f"SYSTEM = {system()}",
        f"IMAGE  = {env('SIBILS_QLEVER_IMAGE', DEFAULT_IMAGE)}",
        f"INDEX_CONTAINER  = sibils-qlever-index-{os.path.basename(index_dir)}",
        f"SERVER_CONTAINER = {container(profile)}",
    ]
    with open(path, "w") as f: f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)  # holds the access token


def read_qleverfile_value(path, key):
    for line in open(path):
        if line.startswith(key):
            return line.split("=", 1)[1].strip()
    die(f"no {key} in {path}")


def qlever(index_dir, *args):
    # the CLI echoes the access token (server log lines, curl commands): it's masked here,
    # so that it doesn't end up in the build logs
    cmd = ["qlever", *args]
    log("running:", " ".join(cmd), "in", index_dir)
    token = read_qleverfile_value(f"{index_dir}/Qleverfile", "ACCESS_TOKEN")
    proc = subprocess.Popen(cmd, cwd=index_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace")
    for line in proc.stdout:
        sys.stdout.write(line.replace(token, "***") if token else line)
        sys.stdout.flush()
    rc = proc.wait()
    # QLever writes the token into its server log too: keep the logs private
    for logfile in glob.glob(f"{index_dir}/{NAME}.server-log.txt"):
        os.chmod(logfile, 0o600)
    return rc


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def cmd_index(stage, chunks, sample=0, force=False):
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
    src = ttl_dir(chunks)
    root = qlever_root(chunks)
    files = sorted(glob.glob(f"{src}/*.ttl") + glob.glob(f"{src}/*.ttl.gz"))
    if stage == "stage1":
        files = [f for f in files if os.path.basename(f) not in DERIVED_FILES]
        index_dir = f"{root}/stage1"
        files, info = select_sample(files, sample)
        for coll, c in info["collections"].items(): log(f"stage1 holds {c['sampled']} of the {c['chunks']} {coll} chunks")
    else:
        missing = [d for d in sorted(DERIVED_FILES) if not os.path.exists(f"{src}/{d}")]
        if missing: log("WARNING, final index built without", ", ".join(missing))
        index_dir = f"{root}/final.new"
    if not files: die(f"no ttl files in {src}")

    shutil.rmtree(index_dir, ignore_errors=True)
    os.makedirs(f"{index_dir}/input")
    triples = count_triples(files, chunks)
    ulimit = check_resources(index_dir, triples, force)
    # a full build has too much data to copy it silently
    for f in files: link_or_copy(f, f"{index_dir}/input/{os.path.basename(f)}", copy=bool(chunks))
    plain = [f for f in files if f.endswith(".ttl")]
    gz = [f for f in files if f.endswith(".ttl.gz")]
    log(f"indexing {len(plain)} ttl and {len(gz)} ttl.gz files from {src} into {index_dir}")
    write_qleverfile(index_dir, root, index={
        "MULTI_INPUT_JSON": multi_input_json(index_dir, plain, gz),
        "SETTINGS_JSON": json.dumps({"num-triples-per-batch": int(resources.setting("SIBILS_QLEVER_BATCH"))}),
        "STXXL_MEMORY": resources.setting("SIBILS_QLEVER_INDEX_MEMORY"),
        "ULIMIT": ulimit})

    t0 = time.time()
    rc = qlever(index_dir, "index", "--overwrite-existing")
    logfile = f"{index_dir}/{NAME}.index-log.txt"
    # qlever-index can exit 0 after a failed build, so the log decides
    ok = os.path.exists(logfile) and "Index build completed" in open(logfile, errors="replace").read()
    problems = stream_problems(index_dir, ok)
    for p in problems: log("ERROR, input streams:", p)
    if rc != 0 or not ok or problems:
        # an index without all the data must not be taken for a finished one, see is_index()
        if os.path.exists(f"{index_dir}/{NAME}.meta-data.json"): os.remove(f"{index_dir}/{NAME}.meta-data.json")
        die(f"index build failed (rc={rc}), see {logfile}")
    # the input links are only needed while indexing
    shutil.rmtree(f"{index_dir}/input")
    if stage == "stage1":
        # read by rdfbuilder.py, to tell what the counts of the data model and VoID cover
        with open(sample_file(chunks), "w") as f: json.dump(info, f, indent=1)
    peak = max((rss for _, rss in rss_samples(f"{index_dir}/{NAME}.index.resource-usage-log.tsv")), default=0)
    seconds = round(time.time() - t0)
    log(f"index {stage} built in {seconds} s: {index_dir}, {triples:,} triples, "
        f"{triples / max(seconds, 1) / 1e6:.2f} M/s, peak memory {peak / 1e9:.1f} GB")


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# QLever logs its memory every second, in <name>.index|server.resource-usage-log.tsv
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def rss_samples(path):
    """(time in s, memory in bytes) of a resource usage log; nothing if there's none."""
    try:
        with open(path) as f:
            header = f.readline().rstrip("\n").split("\t")
            if "timestamp_ms" not in header or "rss" not in header: return
            t, r = header.index("timestamp_ms"), header.index("rss")
            for line in f:
                cols = line.rstrip("\n").split("\t")
                try: yield int(cols[t]) / 1000, float(cols[r])
                except (ValueError, IndexError): continue
    except OSError:
        return


def cmd_index_status(chunks):
    root = qlever_root(chunks)
    logs = [f for f in glob.glob(f"{root}/*/{NAME}.index-log.txt")]
    if not logs:
        print(f"no index build in {root}")
        return
    path = max(logs, key=os.path.getmtime)
    index_dir = os.path.dirname(path)
    phase, last = "", ""
    with open(path, errors="replace") as f:
        # progress lines are separated by \r
        for line in re.split(r"[\r\n]+", f.read()):
            line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
            if not line: continue
            last = line
            if line.endswith("...") : phase = line
    samples = list(rss_samples(f"{index_dir}/{NAME}.index.resource-usage-log.tsv"))
    age = time.time() - os.path.getmtime(path)
    state = "completed" if "Index build completed" in last else f"last news {round(age)} s ago"
    print(f"index  : {os.path.abspath(index_dir)}, {state}")
    print(f"phase  : {phase}")
    print(f"last   : {last}")
    if samples:
        print(f"memory : {samples[-1][1] / 1e9:.1f} GB, peak {max(r for _, r in samples) / 1e9:.1f} GB; "
              f"running for {(samples[-1][0] - samples[0][0]) / 3600:.1f} h")
    size = 0
    for d, _, names in os.walk(index_dir):
        if os.path.basename(d) == "input": continue   # hard links to the ttl files
        for name in names:
            try: size += os.path.getsize(os.path.join(d, name))
            except OSError: pass   # temporary files come and go
    print(f"disk   : {size / 1e9:,.1f} GB used by the index and its temporary files, "
          f"{shutil.disk_usage(index_dir).free / 1e9:,.1f} GB free")


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def server_running(profile):
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
    port = PROFILES[profile]["port"]()
    data = urllib.parse.urlencode({"query": "ASK { ?s ?p ?o }"}).encode()
    req = urllib.request.Request(f"http://localhost:{port}", data=data,
                                 headers={"Accept": "application/sparql-results+json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status == 200
    except Exception:
        return False


def cmd_stop(profile):
    name = container(profile)
    out = subprocess.run([system(), "ps", "-a", "-q", "-f", f"name=^{name}$"], capture_output=True, text=True)
    if out.stdout.strip():
        log("stopping", name)
        subprocess.call([system(), "rm", "-f", name], stdout=subprocess.DEVNULL)
    else:
        log(name, "is not running")


def is_index(index_dir):
    return os.path.exists(f"{index_dir}/{NAME}.meta-data.json")


def full_index_dir(chunks):
    # the newest full index: final.new until it is published
    root = qlever_root(chunks)
    return f"{root}/final.new" if is_index(f"{root}/final.new") else f"{root}/final"


def served_dir(profile):
    # index directory (absolute) of a running server, None when it isn't running
    out = subprocess.run([system(), "inspect", "-f", '{{.State.Running}}{{range .Mounts}}|{{.Destination}}={{.Source}}{{end}}',
                          container(profile)], capture_output=True, text=True)
    parts = out.stdout.strip().split("|")
    if out.returncode != 0 or parts[0] != "true": return None
    for p in parts[1:]:
        dest, _, src = p.partition("=")
        if dest == "/index": return os.path.realpath(src)
    return None


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# pause / resume: free the memory of the public server during a full build. Its index may
# be the one of a test build, so its directory is kept in <out>/qlever/public-paused.json
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def paused_file():
    return f"{qlever_root(0)}/public-paused.json"


def cmd_pause():
    index_dir = served_dir("public")
    if index_dir is None:
        log("public server not running, nothing to pause")
        return
    os.makedirs(os.path.dirname(paused_file()), exist_ok=True)
    with open(paused_file(), "w") as f: json.dump({"index_dir": index_dir}, f)
    cmd_stop("public")


def cmd_resume():
    if not os.path.exists(paused_file()):
        log("no paused public server")
        return
    with open(paused_file()) as f: index_dir = json.load(f)["index_dir"]
    # publish may have started it since, on the new index
    if served_dir("public") is None: start_server("public", index_dir, os.path.dirname(index_dir))
    os.remove(paused_file())


def cmd_start(profile, chunks):
    root = qlever_root(chunks)
    index_dir = full_index_dir(chunks) if profile == "counts" else f"{root}/{PROFILES[profile]['stage']}"
    if profile == "counts" and served_dir("public") == os.path.realpath(index_dir):
        # both would write the same log files, and the counts need the memory
        die("the public server runs on this index, pause it first")
    start_server(profile, index_dir, root)


def start_server(profile, index_dir, root):
    if not is_index(index_dir):
        die(f"no index in {index_dir}")
    cmd_stop(profile)
    write_qleverfile(index_dir, root, profile=profile)
    if qlever(index_dir, "start", "--kill-existing-with-same-port") != 0:
        die(f"could not start the {profile} server, see {index_dir}/{NAME}.server-log.txt")
    for _ in range(120):
        if server_running(profile): break
        time.sleep(5)
    else:
        die(f"the {profile} server doesn't answer, see {index_dir}/{NAME}.server-log.txt")
    # runtime settings don't survive a restart, so they're set on every start
    qlever(index_dir, "settings", f"max-num-threads-per-query={resources.setting('SIBILS_QLEVER_QUERY_THREADS')}")
    log(f"{profile} server running on port {PROFILES[profile]['port']()} with {index_dir}")


def cmd_publish(chunks):
    root = qlever_root(chunks)
    if not os.path.exists(f"{root}/final.new/{NAME}.meta-data.json"):
        die(f"no index in {root}/final.new, run: index final")
    cmd_stop("public")
    shutil.rmtree(f"{root}/final.old", ignore_errors=True)
    if os.path.exists(f"{root}/final"): os.rename(f"{root}/final", f"{root}/final.old")
    os.rename(f"{root}/final.new", f"{root}/final")
    cmd_start("public", chunks)


def cmd_rollback(chunks):
    root = qlever_root(chunks)
    if not os.path.exists(f"{root}/final.old"): die(f"no {root}/final.old to roll back to")
    cmd_stop("public")
    os.rename(f"{root}/final", f"{root}/final.tmp")
    os.rename(f"{root}/final.old", f"{root}/final")
    os.rename(f"{root}/final.tmp", f"{root}/final.old")
    cmd_start("public", chunks)


def cmd_insert(profile, files, chunks):
    # Used to add ontology.ttl and queries.ttl, generated from the stage1 index, to the
    # build server before the data model and VoID steps, which need them. This avoids a
    # third index build. The update lives in the server's memory only: the final index
    # is built from the files.
    # One update per file, so that blank nodes keep their identity across the file.
    import rdflib
    root = qlever_root(chunks)
    port = PROFILES[profile]["port"]()
    for path in files:
        graph = rdflib.Graph().parse(path, format="turtle")
        update = f"INSERT DATA {{ GRAPH <{SIBILS_GRAPH}> {{\n{graph.serialize(format='nt')}}} }}"
        req = urllib.request.Request(f"http://localhost:{port}", data=urllib.parse.urlencode({"update": update}).encode(),
                                     headers={"Authorization": f"Bearer {access_token(root)}",
                                              "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                r.read()
        except urllib.error.HTTPError as e:
            die(f"insert of {path} failed: HTTP {e.code} {e.read()[:500]!r}")
        log(f"inserted {len(graph)} triples of {path} into the {profile} server")


def cmd_status():
    for profile in PROFILES:
        name = container(profile)
        out = subprocess.run([system(), "ps", "-f", f"name=^{name}$", "--format", "{{.Status}} {{.Mounts}}"],
                             capture_output=True, text=True)
        state = out.stdout.strip() or "not running"
        answers = "answers" if server_running(profile) else "doesn't answer"
        print(f"{profile:7} port {PROFILES[profile]['port']():5} {name}: {state}, {answers}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["index", "index-status", "start", "stop", "pause", "resume", "publish",
                                        "rollback", "status", "clean", "insert"])
    ap.add_argument("target", nargs="?")
    ap.add_argument("files", nargs="*", help="ttl files, for insert")
    ap.add_argument("--chunks", type=check_chunks, default=0, help="test build on the first N chunks of each collection (default 0: full build)")
    ap.add_argument("--sample", type=check_chunks, default=0, help="index stage1: number of chunks of each collection to index (default 0: all)")
    ap.add_argument("--force", action="store_true", help="index: start even if disk, memory or open files look insufficient")
    a = ap.parse_args()
    # build_paths uses paths relative to the rdfize directory
    files = [os.path.abspath(f) for f in a.files]
    os.chdir(RDFIZE_DIR)
    if a.command == "index":
        if a.target not in ("stage1", "final"): die("expected: index stage1|final")
        if a.sample and a.target != "stage1": die("--sample is for index stage1 only")
        cmd_index(a.target, a.chunks, a.sample, a.force)
    elif a.command == "index-status":
        cmd_index_status(a.chunks)
    elif a.command in ("pause", "resume"):
        if a.target != "public": die(f"expected: {a.command} public")
        cmd_pause() if a.command == "pause" else cmd_resume()
    elif a.command in ("start", "stop"):
        if a.target not in PROFILES: die(f"expected: {a.command} build|public|counts")
        cmd_start(a.target, a.chunks) if a.command == "start" else cmd_stop(a.target)
    elif a.command == "publish":
        cmd_publish(a.chunks)
    elif a.command == "rollback":
        cmd_rollback(a.chunks)
    elif a.command == "insert":
        if a.target not in ("build", "public") or not files: die("expected: insert build|public FILE...")
        cmd_insert(a.target, files, a.chunks)
    elif a.command == "status":
        cmd_status()
    elif a.command == "clean":
        if a.target != "stage1": die("expected: clean stage1")
        shutil.rmtree(f"{qlever_root(a.chunks)}/stage1", ignore_errors=True)
        log("removed", f"{qlever_root(a.chunks)}/stage1")


if __name__ == "__main__":
    main()
