#!/usr/bin/env python3
"""Check the ttl files of a build before QLever indexes them.

QLever stops the whole index build at the first parse error, so this reports the
problems of every file at once, with file and line:
  - Turtle syntax, including invalid IRIs, with serdi (first error of each file;
    skipped with a warning when serdi isn't installed)
  - xsd:date and xsd:dateTime values that don't follow the XML Schema format

usage: validate_ttl.py [--chunks N] [--skip-collections] [--jobs J] [ttl_dir]
exit status 0 when every file is valid, 1 otherwise
"""
import argparse, glob, gzip, os, re, shutil, subprocess, sys
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_paths import ttl_dir, check_chunks  # noqa: E402

XSD = "http://www.w3.org/2001/XMLSchema#"
# date literals are always written on a single line by the rdfizers
DATE_LITERAL = re.compile(r'"([^"\\\n]*)"\^\^(?:xsd:(dateTime|date)\b|<' + re.escape(XSD) + r'(dateTime|date)>)')
TZ = r"(Z|[+-]\d{2}:\d{2})?"
VALID = {
    "date": re.compile(r"-?\d{4,}-\d{2}-\d{2}" + TZ),
    "dateTime": re.compile(r"-?\d{4,}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?" + TZ),
}
MAX_EXAMPLES = 5


def open_text(path):
    if path.endswith(".gz"): return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return open(path, encoding="utf-8", errors="replace")


def check_syntax(path):
    if not shutil.which("serdi"): return None
    if path.endswith(".gz"):
        zcat = subprocess.Popen(["zcat", path], stdout=subprocess.PIPE)
        res = subprocess.run(["serdi", "-i", "turtle", "-o", "ntriples", "-"], stdin=zcat.stdout,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        zcat.stdout.close()
        zcat.wait()
    else:
        res = subprocess.run(["serdi", "-i", "turtle", "-o", "ntriples", path],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if res.returncode == 0: return ""
    # serdi names stdin "(stdin)", put the file name back
    return res.stderr.strip().replace("(stdin)", os.path.basename(path)).replace("-:", os.path.basename(path) + ":")


def check_dates_in_text(text, max_examples=MAX_EXAMPLES):
    """Same check as check_dates on ttl text in memory: (invalid dates, dates, invalid values).
    Only the lines holding a typed literal are looked at, much faster than reading files again."""
    bad, count, examples = 0, 0, []
    pos = text.find('"^^')
    while pos >= 0:
        end = text.find("\n", pos)
        if end < 0: end = len(text)
        line = text[text.rfind("\n", 0, pos) + 1:end]
        for m in DATE_LITERAL.finditer(line):
            count += 1
            kind = m.group(2) or m.group(3)
            if not VALID[kind].fullmatch(m.group(1)):
                bad += 1
                if len(examples) < max_examples: examples.append(f'invalid xsd:{kind} "{m.group(1)}"')
        pos = text.find('"^^', end)
    return bad, count, examples


def check_dates(path):
    bad, count, examples = 0, 0, []
    with open_text(path) as f:
        for lineno, line in enumerate(f, 1):
            if "date" not in line: continue
            for m in DATE_LITERAL.finditer(line):
                count += 1
                kind = m.group(2) or m.group(3)
                if not VALID[kind].fullmatch(m.group(1)):
                    bad += 1
                    if len(examples) < MAX_EXAMPLES:
                        examples.append(f"{os.path.basename(path)}:{lineno}: invalid xsd:{kind} \"{m.group(1)}\"")
    return bad, count, examples


def check_file(path):
    return path, check_syntax(path), check_dates(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ttl_dir", nargs="?")
    ap.add_argument("--chunks", type=check_chunks, default=0)
    # the collection files are validated chunk by chunk when they are written, see ../colls
    ap.add_argument("--skip-collections", action="store_true", help="skip the data_<collection>_*.ttl.gz files")
    ap.add_argument("--jobs", type=int, default=os.cpu_count())
    a = ap.parse_args()
    if a.ttl_dir is None:
        os.chdir(os.path.dirname(os.path.abspath(__file__)))
        a.ttl_dir = ttl_dir(a.chunks)
    files = sorted(glob.glob(f"{a.ttl_dir}/*.ttl") + glob.glob(f"{a.ttl_dir}/*.ttl.gz"))
    if a.skip_collections: files = [f for f in files if not os.path.basename(f).startswith("data_")]
    if not files: sys.exit(f"ERROR, no ttl files in {a.ttl_dir}")
    if not shutil.which("serdi"):
        print("WARNING, serdi not found, Turtle syntax not checked (dnf install serd)")

    syntax_errors, bad_dates, dates = 0, 0, 0
    with Pool(a.jobs) as pool:
        for path, syntax, (bad, count, examples) in pool.imap_unordered(check_file, files):
            dates += count
            if syntax:
                syntax_errors += 1
                print("SYNTAX", syntax)
            if bad:
                bad_dates += bad
                for e in examples: print("DATE", e)
                if bad > len(examples): print(f"DATE {os.path.basename(path)}: {bad - len(examples)} more")

    print(f"checked {len(files)} files in {a.ttl_dir}: {syntax_errors} with syntax errors, "
          f"{bad_dates} invalid dates out of {dates}")
    sys.exit(1 if syntax_errors or bad_dates else 0)


if __name__ == "__main__":
    main()
