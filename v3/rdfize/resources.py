#!/usr/bin/env python3
"""Default settings of the long steps, sized from the CPUs and RAM of the host.

usage: resources.py      print the settings in use on this host, and where they come from

Every value is overridden by its environment variable, usually set in ../config/<hostname>.config:

  rdfication
  SIBILS_COLL_PROCESSES        worker processes: one per CPU (a worker is CPU-bound and uses ~200 MB)

  index build
  SIBILS_QLEVER_INDEX_MEMORY   STXXL_MEMORY, for sorting: 65% of the RAM, at most 60G (the value QLever's
                               authors use for OSM planet, 100 B triples)
  SIBILS_QLEVER_BATCH          triples per batch: 10M from 48 GB of RAM, else 5M. Sets the peak memory of
                               the parsing (30M exhausted 30 GB) and the number of open files, 2 per batch
  SIBILS_QLEVER_STREAMS        ttl.gz input streams read in parallel: one per CPU, at most 16
  SIBILS_QLEVER_ULIMIT         open files

  servers: memory for queries (includes the cache) / cache / largest cached result / simultaneous
  queries / timeout. <P> is empty for the public server, BUILD_ or COUNTS_ for the others
  SIBILS_QLEVER_<P>MEMORY  SIBILS_QLEVER_<P>CACHE  SIBILS_QLEVER_<P>CACHE_ENTRY  SIBILS_QLEVER_<P>THREADS
  SIBILS_QLEVER_PUBLIC_TIMEOUT  SIBILS_QLEVER_BUILD_TIMEOUT  SIBILS_QLEVER_COUNTS_TIMEOUT
    public   serves for months: leaves 40% of the RAM to the system, whose disk cache holds the index
    build    a few big queries on the sample index, while the ontology, data model and VoID are built
    counts   one huge query at a time on the full index, see exact_counts.py
  SIBILS_QLEVER_QUERY_THREADS  threads of one query: one per CPU, at most 16
"""
import os


def cpus():
    # the CPUs this process may use, fewer than os.cpu_count() in a container or under taskset
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


def meminfo_gb(key):
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith(key + ":"): return int(line.split()[1]) / 1024 / 1024
    except OSError:
        pass
    return None


def ram_gb():
    # 16 when unknown: small enough to be safe
    return meminfo_gb("MemTotal") or 16.0


def available_gb():
    return meminfo_gb("MemAvailable")


def share(fraction, most=None):
    # a share of the RAM as a QLever memory size, e.g. "40G"
    gb = max(1, int(ram_gb() * fraction))
    return f"{min(gb, most) if most else gb}G"


# name: default. Functions, so that nothing is computed for a value that is overridden
DEFAULTS = {
    "SIBILS_COLL_PROCESSES": lambda: str(cpus()),
    "SIBILS_QLEVER_INDEX_MEMORY": lambda: share(0.65, 60),
    "SIBILS_QLEVER_BATCH": lambda: "10000000" if ram_gb() >= 48 else "5000000",
    "SIBILS_QLEVER_STREAMS": lambda: str(min(cpus(), 16)),
    "SIBILS_QLEVER_ULIMIT": lambda: "1048576",
    "SIBILS_QLEVER_QUERY_THREADS": lambda: str(min(cpus(), 16)),

    "SIBILS_QLEVER_MEMORY": lambda: share(0.58),
    "SIBILS_QLEVER_CACHE": lambda: share(0.20),
    "SIBILS_QLEVER_CACHE_ENTRY": lambda: share(0.08),
    "SIBILS_QLEVER_THREADS": lambda: "8",
    "SIBILS_QLEVER_PUBLIC_TIMEOUT": lambda: "300s",

    "SIBILS_QLEVER_BUILD_MEMORY": lambda: share(0.73),
    "SIBILS_QLEVER_BUILD_CACHE": lambda: share(0.08),
    "SIBILS_QLEVER_BUILD_CACHE_ENTRY": lambda: share(0.04),
    "SIBILS_QLEVER_BUILD_THREADS": lambda: "2",
    "SIBILS_QLEVER_BUILD_TIMEOUT": lambda: "2400s",

    "SIBILS_QLEVER_COUNTS_MEMORY": lambda: share(0.80),
    "SIBILS_QLEVER_COUNTS_CACHE": lambda: "1G",
    "SIBILS_QLEVER_COUNTS_CACHE_ENTRY": lambda: "1G",
    "SIBILS_QLEVER_COUNTS_THREADS": lambda: "1",
    "SIBILS_QLEVER_COUNTS_TIMEOUT": lambda: "86400s",
}


def setting(name):
    # a value set to nothing or "auto" counts as unset
    value = os.getenv(name, "").strip()
    return value if value and value != "auto" else DEFAULTS[name]()


def gigabytes(size):
    # "40G", "512M", "40 GB" -> number of GB
    s = str(size).upper().replace(" ", "").rstrip("B")
    units = {"K": 1e-6, "M": 1e-3, "G": 1.0, "T": 1e3}
    if s and s[-1] in units: return float(s[:-1]) * units[s[-1]]
    return float(s) / 1e9


def main():
    available = available_gb()
    print(f"host: {cpus()} CPUs, {ram_gb():.1f} GB RAM" + (f", {available:.1f} GB available" if available else ""))
    for name in DEFAULTS:
        value = setting(name)
        source = "config" if value == os.getenv(name, "").strip() else "computed"
        print(f"  {name:34} {value:>10}  {source}")


if __name__ == "__main__":
    main()
