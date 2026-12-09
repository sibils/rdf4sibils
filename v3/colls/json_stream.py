"""Streaming reader for the SIBiLS chunk files, without loading them whole.

A PMC ana chunk is 2.2 GB of JSON: loaded at once it would take ~10 GB of memory per
process. These readers decode one publication at a time with the C decoder of the
standard json module (JSONDecoder.raw_decode), reading the gz file in blocks.

  bib_<chunk>.json.gz  {"article_list": [ {...}, ... ], "to_delete_docids": [...]}
  sen_<chunk>.json.gz  {"<id>": [ sentence, ... ], ...}
  ana_<chunk>.json.gz  {"<id>": {"_id":..., "annotations": [...], "relations": [...]}, ...}
"""
import gzip
import json

BLOCK = 8 * 1024 * 1024
WS = " \t\n\r"


class JsonStream:

    def __init__(self, path):
        self.f = gzip.open(path, "rt", encoding="utf-8")
        self.buf = ""
        self.pos = 0
        self.eof = False
        self.decoder = json.JSONDecoder()

    def close(self):
        self.f.close()

    def compressed_pos(self):
        # compressed bytes read so far, to show the progress through a file
        try:
            return self.f.buffer.fileobj.tell()
        except (AttributeError, ValueError):
            return 0

    def _more(self):
        if self.eof: return False
        data = self.f.read(BLOCK)
        if not data:
            self.eof = True
            return False
        self.buf = self.buf[self.pos:] + data
        self.pos = 0
        return True

    def peek(self):
        # next non-blank character, without consuming it ("" at the end of the file)
        while True:
            while self.pos < len(self.buf) and self.buf[self.pos] in WS: self.pos += 1
            if self.pos < len(self.buf): return self.buf[self.pos]
            if not self._more(): return ""

    def expect(self, char):
        c = self.peek()
        if c != char: raise ValueError(f"expected {char!r}, got {c!r} at offset {self.pos}")
        self.pos += 1

    def value(self):
        self.peek()
        while True:
            try:
                obj, end = self.decoder.raw_decode(self.buf, self.pos)
            except json.JSONDecodeError:
                if self._more(): continue
                raise
            # a number cut by the end of the block decodes fine but wrongly: read on
            if end == len(self.buf) and self._more(): continue
            self.pos = end
            return obj

    def items(self):
        # key, value pairs of a top-level object
        self.expect("{")
        if self.peek() == "}":
            self.pos += 1
            return
        while True:
            key = self.value()
            self.expect(":")
            yield key, self.value()
            c = self.peek()
            self.pos += 1
            if c == "}": return
            if c != ",": raise ValueError(f"expected ',' or '}}', got {c!r}")

    def array(self):
        # elements of an array starting at the current position
        self.expect("[")
        if self.peek() == "]":
            self.pos += 1
            return
        while True:
            yield self.value()
            c = self.peek()
            self.pos += 1
            if c == "]": return
            if c != ",": raise ValueError(f"expected ',' or ']', got {c!r}")


def bib_articles(path, stats=None):
    # articles of a bib chunk; the other top-level keys (to_delete_docids) are skipped
    s = JsonStream(path)
    if stats is not None: stats["bib_pos"] = s.compressed_pos
    try:
        s.expect("{")
        while s.peek() != "}":
            key = s.value()
            s.expect(":")
            if key == "article_list":
                yield from s.array()
            else:
                s.value()
            if s.peek() == ",": s.pos += 1
    finally:
        s.close()


def id_items(path):
    s = JsonStream(path)
    try:
        yield from s.items()
    finally:
        s.close()


class Lookup:
    """Values of a {id: value} stream, read in step with the bib file.

    The three files of a chunk list the publications in the same order, so get() usually
    finds the next item. Items read ahead are kept until asked for: if the order differs,
    memory grows up to the whole file, never more. max_pending reports the worst case."""

    def __init__(self, iterator):
        self.it = iterator
        self.pending = {}
        self.max_pending = 0
        self.done = False

    def get(self, key):
        if key in self.pending: return self.pending.pop(key)
        while not self.done:
            try:
                k, v = next(self.it)
            except StopIteration:
                self.done = True
                break
            if k == key: return v
            self.pending[k] = v
            if len(self.pending) > self.max_pending: self.max_pending = len(self.pending)
        return None


def assembled_publications(bib_path, sen_path, ana_path, stats):
    # the publication objects read by PmcRdfizer and MedlineRdfizer, one at a time
    sen = Lookup(id_items(sen_path))
    ana = Lookup(id_items(ana_path))
    for doc in bib_articles(bib_path, stats):
        pid = str(doc.get("_id") or "")
        sentences = sen.get(pid)
        annots = ana.get(pid) or {}
        if sentences is None: stats["missing_sen"] += 1
        if not annots: stats["missing_ana"] += 1
        yield {"_id": pid, "document": doc, "sentences": sentences or [],
               "annotations": annots.get("annotations") or [], "relations": annots.get("relations") or []}
    stats["max_pending"] = max(sen.max_pending, ana.max_pending)
