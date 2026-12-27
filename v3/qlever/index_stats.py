#!/usr/bin/env python3
"""Records and draws the memory, CPU, disk space and progress of the QLever index builds.

usage:
  index_stats.py record <qlever dir> <stats.tsv> [--every MINUTES] [--while PATTERN]
      Looks at the index build of <qlever dir> every minute and adds a line to the tsv file every
      15 minutes (5 for the stage1 sample), at each new step and at the end. It only reads the logs
      and the directories. Ends once the final index is built, or when no process matches PATTERN.
  index_stats.py plot <stats.tsv or user@host:/path/stats.tsv> [stage1|final] [--png FILE] [--no-window]
      Draws the last index in the file, or the one given (needs matplotlib).

Columns: time; index; step; hours since the start of the index; memory of QLever in GB: now, highest since
the previous line, highest since the start; CPU cores used: average and highest since the previous line,
cores of the host; GB on disk without the ttl files: index and temporary files
now, highest so far, files of the finished index only; free GB on the disk; chunks read, chunks to read;
triples read, triples to read (without the terminologies); triples done in the current step.
"""
import argparse, glob, json, os, re, shutil, subprocess, sys, time
from datetime import datetime

COLUMNS = ["time", "index", "step", "hours", "mem_gb", "mem_max_gb", "mem_peak_gb", "cpu_avg", "cpu_max", "cpus", "disk_gb", "disk_peak_gb",
           "index_files_gb", "free_gb", "chunks_read", "chunks_total", "triples_read", "triples_total", "step_triples"]
NAME = "sibils"
STAMP = r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+ - INFO: "
STEP_LINE = re.compile(STAMP + r"(Parsing input|Merging partial|Converting triples|Creating permutations (\w+) and (\w+)"
                       r"|Adding [\d,]+ triples to|Index build completed)")
PROGRESS = re.compile(r"INFO: Triples (parsed|converted|sorted): ([\d,]+)")
INDEX_FILE = re.compile(NAME + r"\.((internal\.)?index\.(spo|sop|osp|ops|pso|pos)(\.meta)?|index\.patterns"
                        r"|vocabulary\.(codebooks|words\.(internal|external)(\.\w+)?))")
DATA_FILE = re.compile(r"data_([a-z]+)_([A-Za-z0-9]+?)(?:_\d+)?\.ttl\.gz")


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# record
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def read_log(path):
    """([(start time, step)], triples read, triples done in the current step)"""
    text = open(path, errors="replace").read()
    steps, pos = [], 0
    for m in STEP_LINE.finditer(text):
        what = m[2]
        if what.startswith("Parsing"): step = "reading"
        elif what.startswith("Merging"): step = "vocabulary"
        elif what.startswith("Converting"): step = "converting"
        elif what.startswith("Adding"): step = "internal"
        elif what.startswith("Index build"): step = "completed"
        # the permutations that follow "Adding" are those of the internal triples, same step
        elif steps and steps[-1][1] == "internal" and "internal done" not in steps[-1]:
            steps[-1] = steps[-1] + ("internal done",)
            pos = m.end()
            continue
        else: step = f"{m[3]}+{m[4]}"
        steps.append((datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S").timestamp(), step))
        pos = m.end()
    read = [m[2] for m in PROGRESS.finditer(text) if m[1] == "parsed"]
    total = re.search(r"Number of triples created[^:]*: ([\d,]+)", text)
    current = [m[2] for m in PROGRESS.finditer(text, pos)]
    number = lambda s: int(s.replace(",", ""))
    return ([s[:2] for s in steps], number(total[1]) if total else number(read[-1]) if read else 0,
            number(current[-1]) if current else 0)


def usage_samples(path):
    """[(time, GB of memory, CPU cores used)]"""
    # one line per second: elapsed_s, timestamp_ms, rss, ...
    try:
        with open(path) as f:
            head = f.readline().rstrip("\n").split("\t")
            t, r, c = head.index("timestamp_ms"), head.index("rss"), head.index("cpu_percent")
            out = []
            for line in f:
                cols = line.split("\t")
                try: out.append((int(cols[t]) / 1000, float(cols[r]) / 1e9, float(cols[c]) / 100))
                except (ValueError, IndexError): pass
            return out
    except (OSError, ValueError):
        return []


def disk_usage(index_dir):
    """(GB of the index and its temporary files, GB of the files of the finished index)"""
    total = final = 0
    for d, dirs, names in os.walk(index_dir):
        if "input" in dirs: dirs.remove("input")   # hard links to the ttl files
        for name in names:
            try: size = os.path.getsize(os.path.join(d, name))
            except OSError: continue   # temporary files come and go
            total += size
            if INDEX_FILE.fullmatch(name): final += size
    return total / 1e9, final / 1e9


class Chunks:
    """Chunks read by QLever: each input stream is a zcat over the files of groups/gNN.txt, in order,
    so the file it has open tells how far it is."""

    def __init__(self, index_dir, out_dir):
        self.groups = [[os.path.basename(l.strip()) for l in open(g) if l.strip()]
                       for g in sorted(glob.glob(f"{index_dir}/groups/g*.txt"))]
        self.where = {f: (g, i) for g, files in enumerate(self.groups) for i, f in enumerate(files)}
        self.done = [0] * len(self.groups)
        self.started = set()
        self.files = {}   # chunk: number of files
        for f in self.where:
            m = DATA_FILE.fullmatch(f)
            if m: self.files[m.group(1, 2)] = self.files.get(m.group(1, 2), 0) + 1
        self.total = len(self.files)
        self.triples = 0
        for coll, chunk in self.files:
            try:
                with open(f"{out_dir}/collections/{coll}/state/done/{chunk}.json") as r: self.triples += json.load(r)["triples"]
            except (OSError, ValueError, KeyError): pass

    def read(self, reading):
        if not reading: return self.total
        seen = {}
        for fd in glob.glob("/proc/[0-9]*/fd/*"):
            try: target = os.readlink(fd)
            except OSError: continue
            if "/input/" not in target: continue
            at = self.where.get(os.path.basename(target))
            if at: seen[at[0]] = max(at[1], seen.get(at[0], 0))
        for g in range(len(self.groups)):
            if g in seen:
                self.started.add(g)
                self.done[g] = max(self.done[g], seen[g])
            # its zcat is over: everything was read (not if it was never seen, it may not have started)
            elif g in self.started: self.done[g] = len(self.groups[g])
        if not self.started: return None
        left = dict(self.files)
        for g, n in enumerate(self.done):
            for f in self.groups[g][:n]:
                m = DATA_FILE.fullmatch(f)
                if m: left[m.group(1, 2)] -= 1
        return sum(1 for n in left.values() if n == 0)


def record(root, tsv, every, pattern):
    if not os.path.exists(tsv):
        with open(tsv, "w") as f: f.write("\t".join(COLUMNS) + "\n")
    out_dir = os.path.dirname(os.path.abspath(root))
    state = {}      # of the index being built
    finished = {}   # index: start time of its last completed build
    while True:
        logs = glob.glob(f"{root}/*/{NAME}.index-log.txt")
        try:
            if logs:
                log = max(logs, key=os.path.getmtime)
                index_dir = os.path.dirname(log)
                index = "stage1" if os.path.basename(index_dir) == "stage1" else "final"
                steps, triples, step_triples = read_log(log)
                if steps and finished.get(index) != steps[0][0]:
                    start, step = steps[0][0], steps[-1][1]
                    if state.get("key") != (index, start):
                        state = {"key": (index, start), "written": 0, "step": "", "disk_peak": 0,
                                 "chunks": Chunks(index_dir, out_dir)}
                    disk, final = disk_usage(index_dir)
                    state["disk_peak"] = max(state["disk_peak"], disk)
                    now = time.time()
                    chunks_read = state["chunks"].read(step == "reading")
                    if step != state["step"] or now - state["written"] >= (every or (5 if index == "stage1" else 15)) * 60 - 5:
                        use = usage_samples(f"{index_dir}/{NAME}.index.resource-usage-log.tsv")
                        since = [u for u in use if u[0] > state["written"]]
                        end = steps[-1][0] if step == "completed" else now
                        row = [datetime.fromtimestamp(end).strftime("%Y-%m-%d %H:%M:%S"), index, step, f"{(end - start) / 3600:.3f}",
                               f"{use[-1][1]:.2f}" if use else "", f"{max(u[1] for u in since):.2f}" if since else "",
                               f"{max(u[1] for u in use):.2f}" if use else "",
                               f"{sum(u[2] for u in since) / len(since):.2f}" if since else "",
                               f"{max(u[2] for u in since):.2f}" if since else "", os.cpu_count(), f"{disk:.1f}", f"{state['disk_peak']:.1f}",
                               f"{final:.1f}", f"{shutil.disk_usage(index_dir).free / 1e9:.0f}",
                               "" if chunks_read is None else chunks_read, state["chunks"].total, triples,
                               state["chunks"].triples, step_triples]
                        with open(tsv, "a") as f: f.write("\t".join(map(str, row)) + "\n")
                        state.update(written=now, step=step)
                    if step == "completed":
                        finished[index] = start
                        if index == "final": return
        except Exception as e:   # e.g. a directory renamed meanwhile: next look in a minute
            print(datetime.now().strftime("%F %T"), "WARNING", repr(e), flush=True)
        if pattern and subprocess.run(["pgrep", "-f", pattern], stdout=subprocess.DEVNULL).returncode != 0:
            print(datetime.now().strftime("%F %T"), "the build is over", flush=True)
            return
        time.sleep(60)


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# plot
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"
BLUE, ORANGE = "#257de0", "#f47230"


def load(source):
    if re.match(r"[^/]+:", source):
        host, path = source.split(":", 1)
        res = subprocess.run(["ssh", host, "cat", path], capture_output=True, text=True)
        if res.returncode != 0: sys.exit(f"can't read {source}: {res.stderr.strip()}")
        text = res.stdout
    else:
        text = open(source).read()
    lines = [l.split("\t") for l in text.splitlines()]
    return [dict(zip(lines[0], l)) for l in lines[1:] if len(l) == len(lines[0])] if lines else []


def plot(source, index, png, window):
    rows = load(source)
    index = index or (rows[-1]["index"] if rows else "final")
    rows = [r for r in rows if r["index"] == index]
    # the last build of this index: hours start again at 0
    for i in range(len(rows) - 1, 0, -1):
        if float(rows[i]["hours"]) < float(rows[i - 1]["hours"]):
            rows = rows[i:]
            break
    if not rows: sys.exit(f"no data for the {index} index yet in {source}")
    import matplotlib
    if not window: matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 10, "text.color": INK, "axes.labelcolor": MUTED, "xtick.color": MUTED,
                         "ytick.color": MUTED, "axes.edgecolor": GRID, "axes.spines.top": False, "axes.spines.right": False})

    def series(col, scale=1.0, keep=lambda r: True):
        pts = [(float(r["hours"]), float(r[col]) / scale) for r in rows if r[col] != "" and keep(r)]
        return [p[0] for p in pts], [p[1] for p in pts]

    def line(ax, pts, color, label=None):
        ax.plot(*pts, color=color, lw=2, marker="o", ms=4 if len(pts[0]) < 60 else 0, label=label, solid_capstyle="round")

    last = rows[-1]
    fig, axes = plt.subplots(5, 1, sharex=True, figsize=(11, 12), layout="constrained")
    state = "completed" if last["step"] == "completed" else f"step: {last['step']}"
    fig.suptitle(f"QLever {index} index: {state}, {float(last['hours']):.1f} h, last value {last['time'][:16]}",
                 x=0.01, ha="left", fontsize=13, fontweight="bold")
    mem, cpu, disk, chunks, triples = axes

    line(mem, series("mem_max_gb"), ORANGE, "highest since the previous point")
    line(mem, series("mem_gb"), BLUE, "at that time")
    mem.set_title(f"Memory of QLever (GB), peak {float(last['mem_peak_gb'] or 0):.1f}", loc="left", fontsize=10)
    line(cpu, series("cpu_max"), ORANGE, "highest since the previous point")
    line(cpu, series("cpu_avg"), BLUE, "average since the previous point")
    cpu.set_title(f"CPU cores used by QLever, of {last['cpus']}", loc="left", fontsize=10)
    line(disk, series("disk_gb"), BLUE, "index and temporary files")
    line(disk, series("index_files_gb"), ORANGE, "files of the finished index")
    disk.set_title(f"Disk space (GB), peak {float(last['disk_peak_gb']):,.0f}, {float(last['free_gb']):,.0f} free", loc="left", fontsize=10)
    for ax in (mem, cpu, disk): ax.legend(loc="upper left", bbox_to_anchor=(0.45, 1.16), ncols=2, frameon=False, fontsize=9)

    line(chunks, series("chunks_read"), BLUE)
    total = int(last["chunks_total"])
    chunks.axhline(total, color=MUTED, lw=1.5, dashes=(6, 4), zorder=1)
    chunks.set_title(f"Chunks read: {int(last['chunks_read'] or 0):,} of {total:,} (dashed line)", loc="left", fontsize=10)
    line(triples, series("triples_read", 1e9), BLUE)
    if int(last["triples_total"]): triples.axhline(int(last["triples_total"]) / 1e9, color=MUTED, lw=1.5, dashes=(6, 4), zorder=1)
    triples.set_title(f"Triples read (billions): {int(last['triples_read']) / 1e9:.2f} of about "
                      f"{int(last['triples_total']) / 1e9:.2f} (dashed line)", loc="left", fontsize=10)
    triples.set_xlabel("hours since the start of the index")

    # steps: a thin line at each start, names in the last panel
    starts = [r for i, r in enumerate(rows) if (i == 0 or r["step"] != rows[i - 1]["step"])]
    end = max(float(last["hours"]), 0.01)
    shown = -1
    for r in starts:
        x = float(r["hours"])
        if r["step"] == "completed": continue
        for ax in axes: ax.axvline(x, color=GRID, lw=1, zorder=0)
        if (x - shown) / end > 0.075 or shown < 0:   # names that would overlap are skipped
            triples.text(x, 0.04, " " + r["step"], transform=triples.get_xaxis_transform(), fontsize=8, color=MUTED)
            shown = x
    for ax in axes:
        ax.set_ylim(bottom=0)
        ax.grid(axis="y", color=GRID, lw=1)
        ax.set_axisbelow(True)
        ax.tick_params(length=0)
        ax.yaxis.set_major_formatter(lambda v, _: f"{v:,.10g}")
    axes[0].set_xlim(0, end * 1.02)
    if png:
        fig.savefig(png, dpi=130)
        print(f"saved {png}")
    if window: plt.show()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("record")
    r.add_argument("root"); r.add_argument("tsv")
    r.add_argument("--every", type=float, default=0)
    r.add_argument("--while", dest="pattern", default="")
    p = sub.add_parser("plot")
    p.add_argument("source"); p.add_argument("index", nargs="?", choices=["stage1", "final"])
    p.add_argument("--png"); p.add_argument("--no-window", action="store_true")
    a = ap.parse_args()
    if a.command == "record": record(a.root.rstrip("/"), a.tsv, a.every, a.pattern)
    else: plot(a.source, a.index, a.png, not a.no_window)


if __name__ == "__main__": main()
