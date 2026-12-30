#!/usr/bin/env python3
"""Rdfization of whole SIBiLS collections (pmc, medline), chunk by chunk from FTP.

usage: colls.py <collection> <command> [options]

commands
  start     start a run in the background (refused if the collection was already started:
            use resume, or reset first)
  resume    continue a stopped or crashed run: done chunks are skipped, failed ones retried;
            options not given again are those of the previous run
  run       start or resume, then wait until the run ends (for do-rdfize.sh); exit status 0
            when every chunk is done
  stop      stop after the chunks being processed ("stop now": kill them, they are redone on resume)
  status    progress, speed, memory, ETA, running and failed chunks ("status watch": refresh every 10 s)
  reset     delete everything of the collection run: state, downloads, cited concepts,
            model counts, ttl files

options (key=value or flags)
  chunks=N               only the first N chunks, as if they were the whole collection; output in
                         <out>/chunks-N. Every command of a test run needs the same chunks=N
  processes=M            worker processes, each handling one chunk (default SIBILS_COLL_PROCESSES)
  platform=local|test|prod   API platform (default PLATFORM_KEY of the host config, else prod)
  reset-cited-concepts   start/resume with empty cited concepts (rebuilt from the chunks done from now on)
  novalidate             don't check the ttl files with serdi (triple counts are then estimates)
  force                  medline: run even if pmc isn't complete (its pmids are then partly not skipped)
  yes                    reset: don't ask for confirmation

Settings and FTP folders: see coll_config.py. File layout: see state.py.
"""
import glob
import multiprocessing
import os
import shutil
import signal
import subprocess
import sys
import time
from array import array

COLLS_DIR = os.path.dirname(os.path.abspath(__file__))
RDFIZE_DIR = os.path.join(COLLS_DIR, "..", "rdfize")
sys.path.insert(0, COLLS_DIR)
sys.path.insert(0, RDFIZE_DIR)

import coll_config  # noqa: E402
import ftp_source  # noqa: E402
from state import (CollPaths, read_json, write_json, supervisor_pid, load_cited, save_cited,  # noqa: E402
                   merge_cited)

FLAGS = {"reset-cited-concepts", "novalidate", "force", "yes", "now", "watch"}
SAVE_CITED_EVERY = 600   # seconds


def log(*things):
    print(time.strftime("%F %T"), *things, flush=True)


def die(msg, code=1):
    print("ERROR,", msg, file=sys.stderr, flush=True)
    sys.exit(code)


def parse_options(tokens):
    opts = {}
    for t in tokens:
        if "=" in t:
            k, v = t.split("=", 1)
            if k not in ("chunks", "processes", "platform"): die(f"unknown option {k}")
            opts[k] = v
        elif t in FLAGS:
            opts[t] = True
        else:
            die(f"unknown option {t}")
    for k in ("chunks", "processes"):
        if k in opts:
            try: opts[k] = int(opts[k])
            except ValueError: die(f"{k} must be a number")
    if opts.get("chunks", 0) < 0: die("chunks must be 0 (everything) or more")
    if "processes" in opts and opts["processes"] < 1: die("processes must be 1 or more")
    if opts.get("platform", "prod") not in ("local", "test", "prod"): die("platform must be local, test or prod")
    return opts


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# chunk selection
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def chunk_list(paths, refresh=False):
    chunks = None if refresh else read_json(paths.chunk_list)
    if chunks is None:
        log(f"listing {paths.coll} chunks on {coll_config.FTP_SERVER}")
        chunks, incomplete = ftp_source.list_chunks(paths.coll)
        if incomplete:
            log(f"WARNING, {len(incomplete)} chunk(s) without their 3 files skipped: {', '.join(incomplete[:10])}")
        if not chunks: die(f"no chunk found on FTP for {paths.coll}")
        write_json(paths.chunk_list, chunks)
    return chunks


def selected_chunks(paths, chunks_n):
    chunks = chunk_list(paths)
    names = sorted(chunks)
    if chunks_n: names = names[:chunks_n]
    return {n: chunks[n] for n in names}


def pmc_status(chunks_n):
    pmc = CollPaths("pmc", chunks_n)
    listed = read_json(pmc.chunk_list)
    if listed is None: return pmc, None, 0
    names = sorted(listed)[:chunks_n] if chunks_n else sorted(listed)
    done = set(pmc.done_chunks())
    return pmc, len(names), sum(1 for n in names if n in done)


def write_pmc_pmids(paths, chunks_n):
    # the pmids of the done pmc chunks, as a sorted array of int64 read by the medline workers
    pmc = CollPaths("pmc", chunks_n)
    ids = set()
    for chunk in pmc.done_chunks():
        try:
            with open(pmc.chunk_pmids(chunk)) as f:
                for line in f:
                    line = line.strip()
                    if line.isdigit(): ids.add(int(line))
        except FileNotFoundError:
            pass
    arr = array("q", sorted(ids))
    path = os.path.abspath(f"{paths.state}/pmc_pmids.bin")
    with open(path + ".tmp", "wb") as f: arr.tofile(f)
    os.replace(path + ".tmp", path)
    log(f"medline will skip {len(arr)} pmids found in {len(pmc.done_chunks())} pmc chunks")
    return path


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# start / resume / run
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def prepare_run(coll, opts, resume):
    chunks_n = opts.get("chunks", 0)
    paths = CollPaths(coll, chunks_n)
    if supervisor_pid(paths): die(f"{coll} is already running (pid {supervisor_pid(paths)}), see: colls.py {coll} status")
    previous = read_json(paths.run)
    if previous and not resume and paths.done_chunks():
        die(f"{coll} was already started ({len(paths.done_chunks())} chunks done): use resume, or reset first")
    paths.make_dirs()
    run = dict(previous or {}) if resume else {}
    run.update({
        "collection": coll, "chunks": chunks_n,
        "processes": opts.get("processes", run.get("processes", coll_config.default_processes())),
        "platform": opts.get("platform", run.get("platform", os.getenv("PLATFORM_KEY", "prod"))),
        "validate": False if opts.get("novalidate") else (run.get("validate", True) if resume else True),
        "started": time.time(), "state": "starting",
    })
    selected = selected_chunks(paths, chunks_n)
    if coll == "medline":
        pmc, total, done = pmc_status(chunks_n)
        if total is None or done < total:
            msg = f"pmc isn't complete ({done} of {total or '?'} chunks done): medline skips the pmids of pmc"
            if not opts.get("force"): die(msg + ", run pmc first or use force")
            log("WARNING,", msg)
        run["pmc_pmids_file"] = write_pmc_pmids(paths, chunks_n)
    if opts.get("reset-cited-concepts"):
        if os.path.exists(paths.cited_all): os.remove(paths.cited_all)
        shutil.rmtree(paths.cited, ignore_errors=True)
        os.makedirs(paths.cited, exist_ok=True)
        write_json(paths.cited_reset, paths.done_chunks())
        log("cited concepts reset")
    if os.path.exists(paths.stop): os.remove(paths.stop)
    done = set(paths.done_chunks())
    todo = [c for c in selected if c not in done]
    if not todo and previous:
        # nothing to do: the record of the last run stays as it is
        return paths, previous, todo
    write_json(paths.run, run)
    log(f"{coll}: {len(selected)} chunks selected, {len(done & set(selected))} done, {len(todo)} to do, "
        f"{run['processes']} processes, output in {os.path.abspath(paths.ttl)}")
    return paths, run, todo


def launch_supervisor(paths, coll, chunks_n):
    logfile = open(f"{paths.logs}/supervisor.log", "a")
    cmd = [sys.executable, os.path.abspath(__file__), coll, "_supervise"] + ([f"chunks={chunks_n}"] if chunks_n else [])
    proc = subprocess.Popen(cmd, stdout=logfile, stderr=logfile, stdin=subprocess.DEVNULL,
                            start_new_session=True, cwd=RDFIZE_DIR)
    for _ in range(50):
        if supervisor_pid(paths): break
        if proc.poll() is not None: die(f"the supervisor exited at once, see {paths.logs}/supervisor.log")
        time.sleep(0.2)
    log(f"supervisor started (pid {proc.pid}), log: {os.path.abspath(paths.logs)}/supervisor.log")
    return proc


def cmd_start(coll, opts, resume=False, wait=False):
    paths, run, todo = prepare_run(coll, opts, resume)
    if not todo:
        log(f"{coll}: every selected chunk is done")
        merge_and_save_cited(paths)
        return 0
    proc = launch_supervisor(paths, coll, run["chunks"])
    if not wait: return 0
    last = 0
    while proc.poll() is None:
        time.sleep(5)
        if time.time() - last >= 60:
            last = time.time()
            print(status_line(paths), flush=True)
    print(status_line(paths), flush=True)
    selected = selected_chunks(paths, run["chunks"])
    missing = [c for c in selected if c not in set(paths.done_chunks())]
    if missing:
        log(f"ERROR, {coll}: {len(missing)} chunk(s) not done, see: colls.py {coll} status")
        return 1
    return 0


def merge_and_save_cited(paths):
    cited, included = load_cited(paths)
    save_cited(paths, cited, included)
    return cited


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# supervisor: runs in the background, keeps <processes> chunks in progress
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def supervise(coll, opts):
    from chunk_worker import process_chunk
    paths = CollPaths(coll, opts.get("chunks", 0))
    run = read_json(paths.run)
    with open(paths.pid + ".tmp", "w") as f: f.write(str(os.getpid()))
    os.replace(paths.pid + ".tmp", paths.pid)
    stop_now = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop_now.update(flag=True))

    selected = selected_chunks(paths, run["chunks"])
    done = set(paths.done_chunks())
    todo = [c for c in selected if c not in done]
    cited, included = load_cited(paths)
    run.update(state="running", supervisor_pid=os.getpid(), session_started=time.time(),
               session_done_before=len(done & set(selected)))
    write_json(paths.run, run)
    log(f"supervisor of {coll}: {len(todo)} chunks to do with {run['processes']} processes; "
        f"cited concepts cover {len(included)} chunks")

    # each chunk in a fresh process: memory is given back after every chunk. No multiprocessing.Pool:
    # its threads can hold a lock at the moment of a fork, which freezes the new worker, and it
    # waits forever for the result of a frozen or killed worker. This process has a single thread.
    fork = multiprocessing.get_context("fork")
    timeout = coll_config.worker_timeout()
    inflight = {}   # chunk: (process, start time)
    lost = set()    # chunks whose worker was killed or frozen, tried again once
    last_save = time.time()
    stopping = False
    try:
        while todo or inflight:
            if os.path.exists(paths.stop):
                if not stopping: log("stop asked: no new chunk, waiting for the chunks in progress")
                stopping = True
                if (open(paths.stop).read().strip() == "now"): stop_now["flag"] = True
            if stop_now["flag"]:
                log(f"stop now: killing {len(inflight)} chunk(s) in progress, they will be redone on resume")
                break   # they are killed below
            while todo and not stopping and len(inflight) < run["processes"]:
                chunk = todo.pop(0)
                worker = fork.Process(target=run_worker, args=(process_chunk, coll, chunk, selected[chunk], run), daemon=True)
                started = time.time()
                worker.start()
                inflight[chunk] = (worker, started)
            for chunk, (worker, started) in list(inflight.items()):
                problem = ""
                if worker.is_alive():
                    silence = time.time() - last_sign_of_life(paths, chunk, started)
                    if silence < timeout: continue
                    problem = f"worker frozen, no progress for {round(silence)} s"
                    worker.kill()
                worker.join()
                del inflight[chunk]
                # the worker writes the outcome: a done or a failed record
                if os.path.exists(paths.chunk_done(chunk)):
                    part = read_json(paths.chunk_cited(chunk))
                    if part is not None and chunk not in included:
                        merge_cited(cited, part)
                        included.append(chunk)
                    rec = read_json(paths.chunk_done(chunk)) or {}
                    log(f"done {chunk}: {rec.get('publis')} publis, {rec.get('triples')} triples, "
                        f"{rec.get('seconds')} s, {rec.get('publis_per_s')} publis/s, peak {rec.get('peak_rss_mb')} MB")
                    continue
                record = read_json(paths.chunk_failed(chunk))
                if not problem and record and record.get("time", 0) >= started:
                    log(f"FAILED {chunk}: {record.get('error')}")
                    continue
                problem = problem or f"worker ended without a result, exit code {worker.exitcode}"
                clean_killed_chunk(paths, chunk)
                if chunk not in lost and not stopping:
                    lost.add(chunk)
                    todo.append(chunk)
                    log(f"WARNING, {chunk}: {problem}, it will be tried again")
                else:
                    write_json(paths.chunk_failed(chunk), {"chunk": chunk, "time": time.time(), "error": problem})
                    log(f"FAILED {chunk}: {problem}")
            if time.time() - last_save > SAVE_CITED_EVERY:
                save_cited(paths, cited, included)
                last_save = time.time()
            if not stopping and not todo and not inflight: break
            if stopping and not inflight: break
            time.sleep(1)
    finally:
        for worker, _ in inflight.values(): worker.kill()
        for worker, _ in inflight.values(): worker.join()
        for f in os.listdir(paths.running): os.remove(f"{paths.running}/{f}")
        # parts of killed chunks (a chunk deletes its own leftovers anyway when it is redone)
        for f in glob.glob(f"{paths.ttl}/data_{coll}_*.tmp"): os.remove(f)
        save_cited(paths, cited, included)
        remaining = [c for c in selected if c not in set(paths.done_chunks())]
        run = read_json(paths.run) or run
        run.update(state="complete" if not remaining else ("stopped" if stopping or stop_now["flag"] else "incomplete"),
                   ended=time.time(), remaining=len(remaining), failed=len(paths.failed_chunks()))
        write_json(paths.run, run)
        for p in (paths.pid, paths.stop):
            if os.path.exists(p): os.remove(p)
        log(f"supervisor ends: {run['state']}, {len(remaining)} chunk(s) not done, {run['failed']} failed")


def run_worker(process_chunk, coll, chunk, sizes, run):
    # forked from the supervisor: its SIGTERM handler isn't for the workers
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    process_chunk(coll, chunk, sizes, run)


def last_sign_of_life(paths, chunk, started):
    # the worker updates its running file all along
    try: return max(started, os.path.getmtime(paths.chunk_running(chunk)))
    except OSError: return started


def clean_killed_chunk(paths, chunk):
    for f in [paths.chunk_running(chunk), *glob.glob(f"{paths.ttl_prefix(chunk)}*.tmp")]:
        if os.path.exists(f): os.remove(f)


def cmd_stop(coll, opts):
    paths = CollPaths(coll, opts.get("chunks", 0))
    pid = supervisor_pid(paths)
    if not pid:
        log(f"{coll} isn't running")
        return 0
    with open(paths.stop, "w") as f: f.write("now" if opts.get("now") else "graceful")
    log(f"stop asked to the supervisor (pid {pid})" + (": killing the chunks in progress" if opts.get("now")
        else ": it ends after the chunks in progress, see status"))
    return 0


def cmd_reset(coll, opts):
    paths = CollPaths(coll, opts.get("chunks", 0))
    if supervisor_pid(paths): die(f"{coll} is running, stop it first")
    ttl_files = [f for f in os.listdir(paths.ttl) if f.startswith(f"data_{coll}_")] if os.path.isdir(paths.ttl) else []
    print(f"reset {coll}: deletes {os.path.abspath(paths.root)} and {len(ttl_files)} ttl files in {os.path.abspath(paths.ttl)}")
    if not opts.get("yes"):
        if input("type yes to confirm: ").strip() != "yes":
            print("nothing deleted")
            return 1
    shutil.rmtree(paths.root, ignore_errors=True)
    for f in ttl_files: os.remove(f"{paths.ttl}/{f}")
    if coll == "pmc" and CollPaths("medline", paths.chunks).done_chunks():
        print("WARNING, medline chunks already done skipped the pmids of this pmc run: reset medline too")
    log(f"{coll} reset")
    return 0


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# status
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def fmt_duration(s):
    if s is None: return "?"
    s = int(s)
    if s < 60: return f"{s}s"
    if s < 3600: return f"{s // 60}m{s % 60:02d}s"
    if s < 86400: return f"{s // 3600}h{s % 3600 // 60:02d}m"
    return f"{s // 86400}d{s % 86400 // 3600:02d}h"


def fmt_bytes(n):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(n) < 1024 or unit == "TB": return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


def fmt_int(n):
    return f"{n:,}" if isinstance(n, int) else str(n)


def mem_available_mb():
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"): return int(line.split()[1]) // 1024
    except OSError:
        pass
    return None


def gather(paths):
    run = read_json(paths.run) or {}
    listed = read_json(paths.chunk_list) or {}
    names = sorted(listed)[:paths.chunks] if paths.chunks else sorted(listed)
    selected = set(names)
    records = []
    for c in paths.done_chunks():
        if c in selected:
            rec = read_json(paths.chunk_done(c))
            if rec: records.append(rec)
    running = []
    if os.path.isdir(paths.running):
        for f in sorted(os.listdir(paths.running)):
            if f.endswith(".json"):
                r = read_json(f"{paths.running}/{f}")
                if r: running.append(r)
    failed = [read_json(paths.chunk_failed(c)) or {"chunk": c} for c in paths.failed_chunks()]
    return run, listed, names, records, running, failed


def rates(run, records, names):
    """Chunks per second over the last hour (or the current session), and the ETA."""
    now = time.time()
    remaining = len(names) - len(records)
    recent = [r for r in records if r.get("finished", 0) >= now - 3600]
    since = run.get("session_started") or run.get("started") or now
    window_start = max(since, now - 3600)
    session = [r for r in records if r.get("finished", 0) >= window_start]
    span = now - window_start
    if len(session) >= 1 and span > 0:
        cps = len(session) / span
    elif recent:
        cps = len(recent) / 3600
    else:
        cps = 0
    eta = remaining / cps if cps > 0 and remaining > 0 else (0 if remaining == 0 else None)
    publis = sum(r.get("publis", 0) for r in session)
    triples = sum(r.get("triples", 0) for r in session)
    return cps, eta, (publis / span if span > 0 else 0), (triples / span if span > 0 else 0)


def status_line(paths):
    run, listed, names, records, running, failed = gather(paths)
    cps, eta, pps, tps = rates(run, records, names)
    pct = 100 * len(records) / len(names) if names else 0
    live = sum(r.get("publis", 0) for r in running)
    live_pps = sum(r.get("publis_per_s", 0) for r in running if r.get("phase") == "rdfize")
    mem = sum(r.get("rss_mb", 0) for r in running)
    return (f"{time.strftime('%F %T')} {paths.coll}: {len(records)}/{len(names)} chunks ({pct:.1f}%), "
            f"{len(running)} running, {len(failed)} failed, {fmt_int(sum(r.get('publis', 0) for r in records))} publis "
            f"(+{fmt_int(live)} in progress, {live_pps:.0f} publis/s now), {pps:.0f} publis/s and {tps:,.0f} triples/s "
            f"over the run, {mem} MB, ETA {fmt_duration(eta)}")


def print_status(paths):
    run, listed, names, records, running, failed = gather(paths)
    if not run:
        print(f"{paths.coll}: not started (chunks={paths.chunks})")
        return
    pid = supervisor_pid(paths)
    cps, eta, pps, tps = rates(run, records, names)
    now = time.time()
    publis = sum(r.get("publis", 0) for r in records)
    triples = sum(r.get("triples", 0) for r in records)
    ttl_bytes = sum(r.get("ttl_bytes", 0) for r in records)
    dl_bytes = sum(r.get("download_bytes", 0) for r in records)
    pct = 100 * len(records) / len(names) if names else 0
    if pid and os.path.exists(paths.stop):
        state = f"stopping (supervisor pid {pid}): " + ("killing the chunks in progress" if open(paths.stop).read().strip() == "now"
                                                         else "waiting for the chunks in progress")
    else:
        state = f"running (supervisor pid {pid})" if pid else run.get("state", "?")
    print(f"=== {paths.coll}  chunks={paths.chunks or 'all'}  {state}  {time.strftime('%F %T')}")
    print(f"options    : processes={run.get('processes')} platform={run.get('platform')} validate={run.get('validate')}"
          f"  started {time.strftime('%F %T', time.localtime(run.get('started', now)))}")
    print(f"chunks     : {len(records)}/{len(names)} done ({pct:.1f}%), {len(running)} running, {len(failed)} failed, "
          f"{len(names) - len(records) - len(running)} waiting")
    print(f"output     : {fmt_int(publis)} publis, {fmt_int(triples)} triples, {fmt_bytes(ttl_bytes)} ttl.gz "
          f"from {fmt_bytes(dl_bytes)} downloaded")
    if records:
        skipped = sum(r.get("skipped_in_pmc", 0) for r in records)
        errors = sum(r.get("errors", 0) for r in records)
        by_rdfizer = sum(r.get("skipped_by_rdfizer", 0) for r in records)
        print(f"skipped    : {fmt_int(skipped)} in pmc, {fmt_int(by_rdfizer)} retractions/errata, {fmt_int(errors)} errors")
        n = len(records)
        avg = lambda k: sum(r.get(k, 0) for r in records) / n  # noqa: E731
        print(f"per chunk  : {avg('seconds'):.0f} s (download {avg('download_s'):.0f}, rdfize {avg('rdfize_s'):.0f}, "
              f"validate {avg('validate_s'):.0f}), {avg('publis_per_s'):.1f} publis/s, {avg('triples_per_s'):,.0f} triples/s, "
              f"peak memory {max(r.get('peak_rss_mb', 0) for r in records)} MB")
    print(f"speed      : {cps * 3600:.1f} chunks/h, {pps:.0f} publis/s, {tps:,.0f} triples/s (last hour of this run)")
    print(f"ETA        : {fmt_duration(eta)}" + (f"  (about {time.strftime('%F %H:%M', time.localtime(now + eta))})" if eta else ""))
    total_rss = sum(r.get("rss_mb", 0) for r in running)
    avail = mem_available_mb()
    try:
        free = shutil.disk_usage(paths.ttl).free
    except OSError:
        free = None
    print(f"memory     : {total_rss} MB used by the running chunks, {avail if avail is not None else '?'} MB available on the host")
    if free is not None: print(f"disk       : {fmt_bytes(free)} free for {os.path.abspath(paths.ttl)}")
    cited = read_json(paths.cited_all)
    print(f"cited      : concepts cover {len(cited['chunks']) if cited else 0} of {len(records)} done chunks"
          + (" (merged on stop and every 10 min)" if pid else ""))
    if running:
        print("running    :")
        print(f"  {'chunk':16} {'phase':9} {'progress':>9} {'publis':>8} {'publis/s':>9} {'triples/s':>11} {'mem MB':>7} {'peak MB':>8} {'elapsed':>8}")
        for r in running:
            phase = r.get("phase", "?")
            if phase == "download":
                prog = 100 * r.get("downloaded", 0) / max(r.get("download_bytes", 1), 1)
            elif phase == "rdfize":
                prog = 100 * r.get("bib_fraction", 0)
            elif phase == "validate":
                prog = 100 * r.get("validated", 0) / max(r.get("parts", 1), 1)
            else:
                prog = 0
            stale = " (no news for %s)" % fmt_duration(now - r["updated"]) if now - r.get("updated", now) > 120 else ""
            print(f"  {r.get('chunk', '?'):16} {phase:9} {prog:8.1f}% {fmt_int(r.get('publis', 0)):>8} "
                  f"{r.get('publis_per_s', 0):>9} {r.get('triples_per_s', 0):>11,} {r.get('rss_mb', 0):>7} "
                  f"{r.get('peak_rss_mb', 0):>8} {fmt_duration(now - r.get('started', now)):>8}{stale}")
    if failed:
        print("failed     : (retried on resume)")
        for f in failed[:10]:
            print(f"  {f.get('chunk')}: {str(f.get('error', '?'))[:150]}")
        if len(failed) > 10: print(f"  ... {len(failed) - 10} more in {paths.failed}")
    if records:
        print("last done  :")
        for r in sorted(records, key=lambda r: r.get("finished", 0))[-5:]:
            print(f"  {r['chunk']:16} {fmt_int(r.get('publis')):>8} publis {fmt_int(r.get('triples')):>13} triples "
                  f"{r.get('seconds')} s, {r.get('publis_per_s')} publis/s, {r.get('triples_per_s', 0):,} triples/s, "
                  f"peak {r.get('peak_rss_mb')} MB")


def cmd_status(coll, opts):
    paths = CollPaths(coll, opts.get("chunks", 0))
    if not opts.get("watch"):
        print_status(paths)
        return 0
    try:
        while True:
            print("\033[2J\033[H", end="")
            print_status(paths)
            time.sleep(10)
    except KeyboardInterrupt:
        return 0


def main():
    args = sys.argv[1:]
    if len(args) < 2 or args[0] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0 if args and args[0] in ("-h", "--help") else 2)
    coll, command, tokens = args[0], args[1], args[2:]
    if coll not in coll_config.PUBLI_COLLECTIONS: die(f"unknown collection {coll}, expected one of {coll_config.PUBLI_COLLECTIONS}")
    # stop now = stop with the now flag; status watch = status with the watch flag
    opts = parse_options(tokens)
    os.chdir(RDFIZE_DIR)   # build_paths and the rdfizers use paths relative to the rdfize directory
    if command == "start": sys.exit(cmd_start(coll, opts))
    if command == "resume": sys.exit(cmd_start(coll, opts, resume=True))
    if command == "run":
        paths = CollPaths(coll, opts.get("chunks", 0))
        sys.exit(cmd_start(coll, opts, resume=read_json(paths.run) is not None, wait=True))
    if command == "stop": sys.exit(cmd_stop(coll, opts))
    if command == "status": sys.exit(cmd_status(coll, opts))
    if command == "reset": sys.exit(cmd_reset(coll, opts))
    if command == "_supervise": return supervise(coll, opts)
    die(f"unknown command {command}, expected start, resume, run, stop, status or reset")


if __name__ == "__main__":
    main()
