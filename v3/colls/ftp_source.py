"""Chunk listing and download from the SIBiLS FTP server (anonymous login)."""
import ftplib
import os
import time

from coll_config import FTP_SERVER, KINDS, ftp_dirs

RETRIES = 5


def connect():
    ftp = ftplib.FTP(FTP_SERVER, timeout=120)
    ftp.login()
    return ftp


def list_dir(ftp, folder):
    # {file name: size} from a unix-style LIST
    files = {}
    def line(text):
        parts = text.split(None, 8)
        if len(parts) == 9 and not text.startswith("d"): files[parts[8]] = int(parts[4])
    ftp.retrlines(f"LIST {folder}", line)
    return files


def list_chunks(coll):
    """Chunks of a collection with the size of their 3 files, e.g.
    {"pmc25n0001": {"bib": 67387849, "sen": 57038676, "ana": 81528268}, ...}
    A chunk is listed only when its bib, sen and ana files all exist."""
    dirs = ftp_dirs(coll)
    ftp = connect()
    try:
        listing = {kind: list_dir(ftp, dirs[kind]) for kind in KINDS}
    finally:
        ftp.quit()
    chunks, incomplete = {}, []
    for name, size in listing["bib"].items():
        if not (name.startswith("bib_") and name.endswith(".json.gz")): continue
        chunk = name[4:-8]
        sizes = {"bib": size}
        for kind in ["sen", "ana"]:
            sizes[kind] = listing[kind].get(f"{kind}_{chunk}.json.gz")
        if None in sizes.values(): incomplete.append(chunk)
        else: chunks[chunk] = sizes
    return dict(sorted(chunks.items())), sorted(incomplete)


def download(coll, kind, chunk, target_dir, expected_size, progress=None):
    """Downloads <kind>_<chunk>.json.gz, resuming a partial file, retrying with backoff.
    progress(bytes_done) is called as data arrives. Returns the path."""
    name = f"{kind}_{chunk}.json.gz"
    path = f"{target_dir}/{name}"
    os.makedirs(target_dir, exist_ok=True)
    folder = ftp_dirs(coll)[kind]
    for attempt in range(1, RETRIES + 1):
        done = os.path.getsize(path) if os.path.exists(path) else 0
        if done == expected_size: return path
        if done > expected_size:
            os.remove(path)
            done = 0
        try:
            ftp = connect()
            try:
                ftp.voidcmd("TYPE I")
                with open(path, "ab") as f:
                    def write(block):
                        nonlocal done
                        f.write(block)
                        done += len(block)
                        if progress: progress(done)
                    ftp.retrbinary(f"RETR {folder}/{name}", write, blocksize=1024 * 1024, rest=done or None)
            finally:
                try: ftp.quit()
                except Exception: ftp.close()
        except (ftplib.all_errors) as e:
            print(f"WARNING, download of {name} failed (attempt {attempt}/{RETRIES}): {e}", flush=True)
            time.sleep(min(60, 5 * attempt))
    size = os.path.getsize(path) if os.path.exists(path) else 0
    if size != expected_size:
        raise IOError(f"download of {name} incomplete: {size} bytes, expected {expected_size}")
    return path
