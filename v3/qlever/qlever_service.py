#!/usr/bin/env python3
"""Build QLever indexes of the SIBiLS ttl files and run the QLever servers.

Uses the qlever CLI (pip install qlever) with a container runtime (docker by default).

usage (from any directory):
  qlever_service.py index stage1|final [--chunks N]   build an index from the ttl files
  qlever_service.py start build|public [--chunks N]   start a server: build = stage1 index, public = final index
  qlever_service.py stop build|public                 stop a server
  qlever_service.py publish [--chunks N]              stop public, make final.new the final index, start public
  qlever_service.py rollback [--chunks N]             stop public, swap final and final.old, start public
  qlever_service.py insert build FILE... [--chunks N]  add small ttl files to the running build server
  qlever_service.py status                            show running servers
  qlever_service.py clean stage1 [--chunks N]         remove the stage1 index

Indexes, under <out>/qlever (see build_paths.py):
  stage1     data + terminologies, queried while building the ontology, data model and VoID
  final.new  everything, built while the public server still runs on final
  final      served by the public server; final.old is kept for rollback

Profiles:
  build   port SIBILS_QLEVER_BUILD_PORT (7020), long timeout, for the build steps only
  public  port SIBILS_QLEVER_PORT (7019), short timeout, behind nginx

Other settings, all optional, usually set in ../config/<hostname>.config:
  SIBILS_QLEVER_SYSTEM         docker (default) or podman
  SIBILS_QLEVER_IMAGE          container image
  SIBILS_QLEVER_MEMORY         memory for queries (11G)
  SIBILS_QLEVER_CACHE          result cache size (2G)
  SIBILS_QLEVER_THREADS        simultaneous queries (8)
  SIBILS_QLEVER_PUBLIC_TIMEOUT default and maximum query time on the public server (300s)
  SIBILS_QLEVER_BUILD_TIMEOUT  same on the build server (2400s)
  SIBILS_QLEVER_ACCESS_TOKEN   token for settings, cache commands and updates;
                               when unset, one is generated and kept in <out>/qlever/access-token
  SIBILS_QLEVER_DIR            root of the full build indexes, when not ../out/qlever
"""
import argparse, glob, json, os, secrets, shutil, subprocess, sys, time, urllib.error, urllib.parse, urllib.request

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
RDFIZE_DIR = os.path.join(THIS_DIR, "..", "rdfize")
sys.path.insert(0, RDFIZE_DIR)
from build_paths import ttl_dir, qlever_root, check_chunks, SIBILS_GRAPH  # noqa: E402

NAME = "sibils"
# the image used for the benchmarks in README-fix-and-benchmarks.md
DEFAULT_IMAGE = "docker.io/adfreiburg/qlever:commit-7f8b3be50d"
# files generated from the stage1 index, so not part of it
DERIVED_FILES = {"ontology.ttl", "queries.ttl", "void-sibils.ttl"}
GZ_STREAMS = 16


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
    "build": {"port": lambda: env("SIBILS_QLEVER_BUILD_PORT", "7020"), "stage": "stage1",
              "timeout": lambda: env("SIBILS_QLEVER_BUILD_TIMEOUT", "2400s")},
    "public": {"port": lambda: env("SIBILS_QLEVER_PORT", "7019"), "stage": "final",
               "timeout": lambda: env("SIBILS_QLEVER_PUBLIC_TIMEOUT", "300s")},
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
# input streams: one sequential stream for the plain ttl files, and the gz files
# split into groups of similar size, one stream each. The parallel parser can't be
# used: the files repeat their @prefix lines and hold multi-line literals.
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def size_groups(files, k):
    groups = [[0, []] for _ in range(k)]
    for f in sorted(files, key=os.path.getsize, reverse=True):
        g = min(groups, key=lambda x: x[0])
        g[0] += os.path.getsize(f)
        g[1].append(f)
    return [sorted(g[1]) for g in groups if g[1]]


def link_or_copy(src, dst):
    # the container only sees the index directory, so files are hard linked into it
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def multi_input_json(index_dir, plain, gz):
    entries = []
    if plain:
        entries.append({"cmd": "cat " + " ".join(f"input/{os.path.basename(f)}" for f in plain),
                        "format": "ttl", "graph": SIBILS_GRAPH, "parallel": "false"})
    os.makedirs(f"{index_dir}/groups", exist_ok=True)
    for i, group in enumerate(size_groups(gz, min(GZ_STREAMS, len(gz)) if gz else 0)):
        with open(f"{index_dir}/groups/g{i:02d}.txt", "w") as f:
            f.write("".join(f"input/{os.path.basename(x)}\n" for x in group))
        entries.append({"cmd": f"xargs zcat < groups/g{i:02d}.txt",
                        "format": "ttl", "graph": SIBILS_GRAPH, "parallel": "false"})
    return ", ".join(json.dumps(e) for e in entries)


def write_qleverfile(index_dir, root, mij=None, profile=None):
    path = f"{index_dir}/Qleverfile"
    if mij is None:
        # keep the [index] section written by the index command
        mij = read_qleverfile_value(path, "MULTI_INPUT_JSON")
    port = PROFILES[profile]["port"]() if profile else PROFILES["build"]["port"]()
    timeout = PROFILES[profile]["timeout"]() if profile else PROFILES["build"]["timeout"]()
    lines = [
        "# generated by v3/qlever/qlever_service.py, edits are overwritten",
        "[data]",
        f"NAME        = {NAME}",
        "DESCRIPTION = SIBiLS RDF",
        "",
        "[index]",
        "INPUT_FILES      = input/*",
        f"MULTI_INPUT_JSON = {mij}",
        'SETTINGS_JSON    = {"num-triples-per-batch": 5000000}',
        "VOCABULARY_TYPE  = on-disk-compressed",
        "STXXL_MEMORY     = 6G",
        "ULIMIT           = 50000",
        "",
        "[server]",
        # the CLI's alive checks use HOST_NAME, default the machine's hostname: on lin-202
        # a connection to its own public name hangs for 2 minutes, localhost doesn't
        "HOST_NAME          = localhost",
        f"PORT               = {port}",
        f"ACCESS_TOKEN       = {access_token(root)}",
        f"MEMORY_FOR_QUERIES = {env('SIBILS_QLEVER_MEMORY', '11G')}",
        f"CACHE_MAX_SIZE     = {env('SIBILS_QLEVER_CACHE', '2G')}",
        f"NUM_THREADS        = {env('SIBILS_QLEVER_THREADS', '8')}",
        f"TIMEOUT            = {timeout}",
        "",
        "[runtime]",
        f"SYSTEM = {system()}",
        f"IMAGE  = {env('SIBILS_QLEVER_IMAGE', DEFAULT_IMAGE)}",
        f"INDEX_CONTAINER  = sibils-qlever-index-{os.path.basename(index_dir)}",
    ]
    if profile: lines.append(f"SERVER_CONTAINER = {container(profile)}")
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
def cmd_index(stage, chunks):
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
    src = ttl_dir(chunks)
    root = qlever_root(chunks)
    files = sorted(glob.glob(f"{src}/*.ttl") + glob.glob(f"{src}/*.ttl.gz"))
    if stage == "stage1":
        files = [f for f in files if os.path.basename(f) not in DERIVED_FILES]
        index_dir = f"{root}/stage1"
    else:
        missing = [d for d in sorted(DERIVED_FILES) if not os.path.exists(f"{src}/{d}")]
        if missing: log("WARNING, final index built without", ", ".join(missing))
        index_dir = f"{root}/final.new"
    if not files: die(f"no ttl files in {src}")

    shutil.rmtree(index_dir, ignore_errors=True)
    os.makedirs(f"{index_dir}/input")
    for f in files: link_or_copy(f, f"{index_dir}/input/{os.path.basename(f)}")
    plain = [f for f in files if f.endswith(".ttl")]
    gz = [f for f in files if f.endswith(".ttl.gz")]
    log(f"indexing {len(plain)} ttl and {len(gz)} ttl.gz files from {src} into {index_dir}")
    write_qleverfile(index_dir, root, mij=multi_input_json(index_dir, plain, gz))

    t0 = time.time()
    rc = qlever(index_dir, "index", "--overwrite-existing")
    logfile = f"{index_dir}/{NAME}.index-log.txt"
    # qlever-index can exit 0 after a failed build, so the log decides
    ok = os.path.exists(logfile) and "Index build completed" in open(logfile, errors="replace").read()
    if rc != 0 or not ok:
        die(f"index build failed (rc={rc}), see {logfile}")
    # the input links are only needed while indexing
    shutil.rmtree(f"{index_dir}/input")
    log(f"index {stage} built in {round(time.time() - t0)} s: {index_dir}")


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


def cmd_start(profile, chunks):
    root = qlever_root(chunks)
    index_dir = f"{root}/{PROFILES[profile]['stage']}"
    if not os.path.exists(f"{index_dir}/{NAME}.meta-data.json"):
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
    qlever(index_dir, "settings", "max-num-threads-per-query=16")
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
    ap.add_argument("command", choices=["index", "start", "stop", "publish", "rollback", "status", "clean", "insert"])
    ap.add_argument("target", nargs="?")
    ap.add_argument("files", nargs="*", help="ttl files, for insert")
    ap.add_argument("--chunks", type=check_chunks, default=0, help="test build on the first N chunks of each collection (default 0: full build)")
    a = ap.parse_args()
    # build_paths uses paths relative to the rdfize directory
    files = [os.path.abspath(f) for f in a.files]
    os.chdir(RDFIZE_DIR)
    if a.command == "index":
        if a.target not in ("stage1", "final"): die("expected: index stage1|final")
        cmd_index(a.target, a.chunks)
    elif a.command in ("start", "stop"):
        if a.target not in PROFILES: die(f"expected: {a.command} build|public")
        cmd_start(a.target, a.chunks) if a.command == "start" else cmd_stop(a.target)
    elif a.command == "publish":
        cmd_publish(a.chunks)
    elif a.command == "rollback":
        cmd_rollback(a.chunks)
    elif a.command == "insert":
        if a.target not in PROFILES or not files: die("expected: insert build|public FILE...")
        cmd_insert(a.target, files, a.chunks)
    elif a.command == "status":
        cmd_status()
    elif a.command == "clean":
        if a.target != "stage1": die("expected: clean stage1")
        shutil.rmtree(f"{qlever_root(a.chunks)}/stage1", ignore_errors=True)
        log("removed", f"{qlever_root(a.chunks)}/stage1")


if __name__ == "__main__":
    main()
