"""Settings of the collection pipeline. Every value can be overridden in ../config/<hostname>.config.

  SIBILS_FTP_SERVER          FTP server of the SIBiLS chunks (anonymous login)
  SIBILS_PUBLI_COLLECTIONS   collections handled, comma-separated (pmc,medline)
  SIBILS_FTP_<COLL>_BIB      FTP folders of a collection, e.g. SIBILS_FTP_PMC_ANA
  SIBILS_FTP_<COLL>_SEN
  SIBILS_FTP_<COLL>_ANA
  SIBILS_COLL_PROCESSES      default number of worker processes, each handles one chunk at a time
                             (one per CPU when unset, see ../rdfize/resources.py)
  SIBILS_COLL_TIMEOUT        a worker without any progress for this number of seconds is killed and its chunk
                             tried again once (default 1800)
  SIBILS_TTL_PART_MB         a chunk's ttl is split into ttl.gz parts of about this size (default 500)
  SIBILS_TTL_GZ_LEVEL        gzip level of the ttl parts (default 3; on pmc ttl, 6 and 9 make files 11% smaller
                             but compress 2.7x and 6x slower)
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rdfize"))
import resources  # noqa: E402

FTP_SERVER = os.getenv("SIBILS_FTP_SERVER", "denver.lan.text-analytics.ch")
PUBLI_COLLECTIONS = [c for c in os.getenv("SIBILS_PUBLI_COLLECTIONS", "pmc,medline").split(",") if c]

# baseline only: r1/updates and the to_delete_docids lists are not handled yet
DEFAULT_FTP_DIRS = {
    "pmc": {
        "bib": "/SIBiLS_v5.0/pmc/r1/baseline/bib",
        "sen": "/SIBiLS_v5.0/pmc/r1/baseline/sen",
        "ana": "/SIBiLS_v5.0/pmc/r1/baseline/ana/v5.8",
    },
    "medline": {
        "bib": "/SIBiLS_v5.0/medline/r1/baseline/bib",
        "sen": "/SIBiLS_v5.0/medline/r1/baseline/sen",
        "ana": "/SIBiLS_v5.0/medline/r1/baseline/ana/v5.8",
    },
}

KINDS = ["bib", "sen", "ana"]


def ftp_dirs(coll):
    dirs = DEFAULT_FTP_DIRS.get(coll, {})
    result = {}
    for kind in KINDS:
        value = os.getenv(f"SIBILS_FTP_{coll.upper()}_{kind.upper()}", dirs.get(kind))
        if not value: raise ValueError(f"no FTP folder for {coll} {kind}, set SIBILS_FTP_{coll.upper()}_{kind.upper()}")
        result[kind] = value
    return result


def default_processes():
    return int(resources.setting("SIBILS_COLL_PROCESSES"))


def worker_timeout():
    return float(os.getenv("SIBILS_COLL_TIMEOUT", "1800"))


def ttl_part_bytes():
    return int(os.getenv("SIBILS_TTL_PART_MB", "500")) * 1024 * 1024


def ttl_gz_level():
    return int(os.getenv("SIBILS_TTL_GZ_LEVEL", "3"))
