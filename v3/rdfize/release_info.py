import argparse
import glob
import json
import os
import sys
from datetime import datetime

from build_paths import check_chunks, colls_dir, qlever_root, static_dir

# Writes <static_dir>/release-info.json, read by ../serve/main.py for /release-info:
# the numbers of the build, from the records of ../colls and the metadata of the newest full index.
#
# usage: release_info.py [--chunks N]


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def get_release_info(chunks):
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
    # final.new until it is published
    metas = [f"{qlever_root(chunks)}/{d}/sibils.meta-data.json" for d in ("final.new", "final")]
    meta_file = next((m for m in metas if os.path.exists(m)), None)
    if meta_file is None: sys.exit(f"ERROR, no full index in {qlever_root(chunks)}")
    with open(meta_file) as f: meta = json.load(f)
    # UTC in the metadata
    built = datetime.fromisoformat(meta["date-of-index-build"].replace("Z", "+00:00")).astimezone()
    date = built.strftime("%Y-%m-%d")

    publis, nb_chunks = {}, {}
    for coll in ("pmc", "medline"):
        records = glob.glob(f"{colls_dir(chunks)}/{coll}/state/done/*.json")
        if not records: sys.exit(f"ERROR, no {coll} chunk done in {colls_dir(chunks)}")
        publis[coll] = 0
        for r in records:
            with open(r) as f: publis[coll] += json.load(f)["publis"]
        nb_chunks[coll] = len(records)

    info = {
        # these three are strings, as they always were in /release-info
        "version": date,
        "updated": date,
        "nb-publications": str(sum(publis.values())),
        "nb-publications-pmc": str(publis["pmc"]),
        "nb-publications-medline": str(publis["medline"]),
        "nb-triples": str(meta["num-triples"]["normal"]),
    }
    if chunks: info["test-build"] = f"first {nb_chunks['pmc']} pmc and {nb_chunks['medline']} medline chunks only"
    return info


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunks", type=check_chunks, default=0)
    chunks = ap.parse_args().chunks
    info = get_release_info(chunks)
    path = f"{static_dir(chunks)}/release-info.json"
    os.makedirs(static_dir(chunks), exist_ok=True)
    # FastAPI may read it at the same time
    with open(path + ".tmp", "w") as f: json.dump(info, f, indent=1)
    os.replace(path + ".tmp", path)
    print("saved", path, json.dumps(info))
