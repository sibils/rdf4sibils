"""Counts of the data model, made while the publications are rdfized instead of with SPARQL
queries, which need days and too much memory on the full data.

What is counted are the "typical triples":
    (classes of the subject, property, classes or datatype of the object): number of triples
A node with several classes has them all in the key, so that the instances of a class, the uses
of a property, its domains and ranges are all sums of these counts.

1. ModelCounter, in the workers of ../colls: adds the publications one by one. The classes of the
   nodes are known at the end of a publication, and forgotten after it. The nodes described in
   other files (concepts, citing sources) are counted by IRI. One file per chunk, model/<chunk>.json.gz
2. merge_model_counts(): replaces these IRIs by their classes, read from the small ttl files
   (concepts, terminologies, citing sources), whose triples are counted too. The result is saved in
   <out_root>/model_counts.json.gz and used again as long as these files are the same
3. add_ontology(): the same for ontology.ttl and queries.ttl, generated later

Repeated triples of a publication, or of the small files, are counted once, as QLever stores them.
"""
import glob
import gzip
import os
import re
import subprocess
import sys
import time
from collections import Counter

from ApiCommon import log_it
from build_paths import out_root, ttl_dir
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "colls"))
from state import CollPaths, read_json, write_json, chunk_names  # noqa: E402
import coll_config  # noqa: E402

VERSION = 1
XSD = "http://www.w3.org/2001/XMLSchema#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
LANG_STRING = "http://www.w3.org/1999/02/22-rdf-syntax-ns#langString"
CONCEPT = "http://www.w3.org/2004/02/skos/core#Concept"

# Object of a typical triple: a tuple of classes, or one of these.
# A datatype is written ("^", IRI): it can't be mistaken for a class
STRING = ("^", XSD + "string")
NO_CLASS_IRI = ("IRI",)       # an IRI without a class
NO_CLASS_BNODE = ("BNODE",)   # a blank node without a class


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# in the workers
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
class ModelCounter:
    """Counts of the publications of a chunk. IRIs are as in the ttl files, i.e. with prefixes."""

    def __init__(self):
        self.counts = Counter()    # (subject classes, property, object classes): n
        self.elsewhere = {}        # (subject classes, property): {IRI described in another file: n}
        self.triples = 0           # triples written, including the repeated ones
        self.repeated = 0
        self.template = None       # triples of an annotation, see read_template()

    def add(self, triple_list):
        spo = set(triple_list.spo)
        types = {}
        for s, p, o in spo:
            if p == "rdf:type": types[s] = tuple(sorted(types[s] + (o,))) if s in types else (o,)
        counts, no_class = self.counts, ()
        for s, p, o in spo:
            # the most frequent cases, else see count(); a literal ending with " has no datatype
            obj = types.get(o) or (STRING if o[0] == '"' and o[-1] == '"' else None)
            if obj: counts[types.get(s, no_class), p, obj] += 1
            else: self.count(types.get(s, no_class), p, o, types, 1)
        n = len(triple_list.annotations)
        if n: self.add_annotations(triple_list, types, n)
        written = len(triple_list.spo)
        self.repeated += written - len(spo)
        self.triples += written + (n * len(self.template) if n else 0)

    def count(self, classes, p, o, types, n):
        obj = types.get(o)
        if obj is None:
            first = o[0]
            if first == '"' or first.isdigit() or first in "+-": obj = literal_type(o)
            elif first == "<": obj = NO_CLASS_IRI
            elif o.startswith("_:"): obj = NO_CLASS_BNODE
            elif o in ("true", "false"): obj = ("^", XSD + "boolean")
            else:
                iris = self.elsewhere.setdefault((classes, p), {})
                iris[o] = iris.get(o, 0) + n
                return
        self.counts[classes, p, obj] += n

    def add_annotations(self, triple_list, types, n):
        # annotations are 90% of the triples, and all have the same ones: they are counted together
        if self.template is None: self.template = read_template(*triple_list.annotation_example)
        publi_uri = triple_list.annotation_example[1]
        for s_classes, p, o in self.template:
            classes = types.get(publi_uri, ()) if s_classes == "publi" else s_classes
            if o == "concept":
                for iri, k in Counter(c for c, _ in triple_list.annotations).items(): self.count(classes, p, iri, types, k)
            elif o == "part":
                for iri, k in Counter(part for _, part in triple_list.annotations).items(): self.count(classes, p, iri, types, k)
            elif isinstance(o, str): self.count(classes, p, o, types, n)
            else: self.counts[classes, p, o] += n

    def as_json(self, chunk):
        return {"version": VERSION, "chunk": chunk, "triples": self.triples, "repeated": self.repeated,
                "counts": [[list(s), p, list(o), n] for (s, p, o), n in self.counts.items()],
                "elsewhere": [[list(s), p, iris] for (s, p), iris in self.elsewhere.items()]}


def read_template(block, publi_uri, cpt_iri, part_uri):
    """The typical triples of an annotation, read from the ttl text of one of them:
    [(subject classes or "publi", property, "concept" | "part" | class of an rdf:type | object classes)]"""
    spo = []
    for line in block.split("\n")[:-1]:   # not splitlines(), which also splits at rarer characters
        if not line.endswith(" . "): raise ValueError(f"unexpected line in an annotation: {line!r}")
        spo.append(tuple(line[:-3].split(" ", 2)))
    types = {}
    for s, p, o in spo:
        if p == "rdf:type": types[s] = types.get(s, ()) + (o,)
    result = []
    for s, p, o in spo:
        if s == publi_uri: classes = "publi"
        elif s in types: classes = types[s]
        else: raise ValueError(f"annotation node without a class: {s}")
        if o == cpt_iri: obj = "concept"
        elif o == part_uri: obj = "part"
        elif o in types: obj = types[o]
        elif p == "rdf:type": obj = o
        elif o[0] == '"' or o[0].isdigit() or o[0] in "+-": obj = literal_type(o)
        else: raise ValueError(f"unexpected object in an annotation: {s} {p} {o}")
        result.append((classes, p, obj))
    return result


def literal_type(o):
    # the literals of the ttl files (prefixed datatypes) and of serdi's N-Triples (full ones)
    if o[0] != '"':
        return ("^", XSD + ("integer" if re.fullmatch(r"[+-]?\d+", o) else "decimal"))
    end = o.rfind('"') + 1
    suffix = o[end:]
    if not suffix: return ("^", XSD + "string")
    if suffix.startswith("@"): return ("^", LANG_STRING)
    iri = suffix[2:]
    if iri.startswith("<"): iri = iri[1:-1]
    elif iri.startswith("xsd:"): iri = XSD + iri[4:]
    # QLever reports xsd:integer as xsd:int, both names are the same here
    return ("^", XSD + "integer" if iri == XSD + "int" else iri)


# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# after the rdfication
# - - - - - - - - - - - - - - - - - - - - - - - - - - - -
class Triples:
    """Triples of small ttl files, as (subject, property, object) in N-Triples form without < >
    for the IRIs. Blank nodes are renamed, to be unique over the files."""

    def __init__(self, files):
        self.files = files

    def __iter__(self):
        for i, path in enumerate(self.files):
            proc = subprocess.Popen(["serdi", "-i", "turtle", "-o", "ntriples", "-p", f"f{i}_", path],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for line in proc.stdout:
                s, p, o = line.decode("utf-8").rstrip("\n")[:-2].split(" ", 2)
                yield (s[1:-1] if s[0] == "<" else s), p[1:-1], (o[1:-1] if o[0] == "<" else o)
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            if proc.wait() != 0: raise ValueError(f"can't read {path}: {err[:500]}")


class ModelCounts:
    """Counts of the whole build. Classes, properties and datatypes are full IRIs."""

    def __init__(self):
        self.counts = Counter()       # (subject classes, property, object classes): n
        self.class_iris = Counter()   # (subject classes, class): n, for the rdf:type triples: the types
                                      # of the class itself are in ontology.ttl, see add_ontology
        self.chunks = {}              # {collection: [chunks counted, chunks of the collection]}
        self.concepts_known = True    # False before the terminologies are rdfized
        self.triples = 0

    def complete(self):
        return self.concepts_known and all(n == total for n, total in self.chunks.values())

    def note(self):
        """A sentence on the origin of the counts."""
        parts = " and ".join(f"{n:,} of the {total:,} {coll} chunks" for coll, (n, total) in self.chunks.items())
        if self.complete(): return f"Counts computed on the whole dataset ({parts})"
        text = f"Counts computed during the rdfication ({parts}), not on the whole dataset"
        if not self.concepts_known: text += "; the terminologies aren't there yet: every cited concept is counted as a skos:Concept"
        return text

    # - - - building - - -
    def add(self, classes, p, o, types, n=1):
        """o: an IRI, a blank node or a literal, as in Triples"""
        self.triples += n
        if p == RDF_TYPE:
            self.class_iris[classes, o] += n
            return
        obj = types.get(o)
        if not obj:   # not described in these files, or described without a class
            if o[0] == '"': obj = literal_type(o)
            elif o.startswith("_:"): obj = NO_CLASS_BNODE
            else: obj = NO_CLASS_IRI
        self.counts[classes, p, obj] += n

    def add_files(self, files):
        """Counts the triples of ttl files, returns the classes of their subjects."""
        types, several = {}, set()
        last = None
        same = {}    # one tuple for all the nodes of a class
        for s, p, o in Triples(files):
            # a subject described at two places may have repeated triples
            if s != last and s in types: several.add(s)
            last = s
            old = types.setdefault(s, ())
            if p == RDF_TYPE and o not in old:
                new = tuple(sorted(old + (o,)))
                types[s] = same.setdefault(new, new)
        last, triples, kept = None, set(), set()
        def flush():
            for s, p, o in triples: self.add(types[s], p, o, types)
        for t in Triples(files):
            if t[0] in several:
                kept.add(t)
                continue
            if t[0] != last:
                flush()
                last, triples = t[0], set()
            triples.add(t)
        flush()
        triples = kept
        flush()
        return {s: t for s, t in types.items() if t}

    def add_chunk(self, data, long_iri, types):
        if data.get("version") != VERSION: raise ValueError(f"model counts of {data.get('chunk')}: unknown version")
        self.triples += data["triples"] - data["repeated"]
        for s, p, o, n in data["counts"]:
            o = tuple(o) if o[0] in ("^", "IRI", "BNODE") else tuple(long_iri(c) for c in o)
            self.counts[tuple(long_iri(c) for c in s), long_iri(p), o] += n
        for s, p, iris in data["elsewhere"]:
            s, p = tuple(long_iri(c) for c in s), long_iri(p)
            if p == RDF_TYPE:
                for iri, n in iris.items(): self.class_iris[s, long_iri(iri)] += n
                continue
            by_type = Counter()
            for iri, n in iris.items(): by_type[types(long_iri(iri))] += n
            for obj, n in by_type.items(): self.counts[s, p, obj] += n

    def add_ontology(self, files):
        """Adds ontology.ttl and queries.ttl, then the types of the classes themselves."""
        types = self.add_files(files)
        for (s, cls), n in self.class_iris.items(): self.counts[s, RDF_TYPE, types.get(cls, NO_CLASS_IRI)] += n
        self.class_iris = Counter()

    # - - - reading - - -
    def class_uses(self):
        """{class: {property: Counter of the types of the objects}}"""
        result = {}
        for (s, p, o), n in self.counts.items():
            for cls in s:
                uses = result.setdefault(cls, {}).setdefault(p, Counter())
                for t in object_types(o): uses[t] += n
        return result

    def property_uses(self):
        """{property: (number of triples, Counter of the classes of the subjects, Counter of the types of the objects)}"""
        result = {}
        for (s, p, o), n in self.counts.items():
            total, domains, ranges = result.get(p) or (0, Counter(), Counter())
            for cls in s or (None,): domains[cls] += n
            for t in object_types(o): ranges[t] += n
            result[p] = (total + n, domains, ranges)
        return result

    # - - - file - - -
    def as_json(self):
        return {"version": VERSION, "chunks": self.chunks, "concepts_known": self.concepts_known, "triples": self.triples,
                "counts": [[list(s), p, list(o), n] for (s, p, o), n in self.counts.items()],
                "class_iris": [[list(s), c, n] for (s, c), n in self.class_iris.items()]}

    @classmethod
    def from_json(cls, data):
        m = cls()
        m.chunks, m.concepts_known, m.triples = data["chunks"], data["concepts_known"], data["triples"]
        for s, p, o, n in data["counts"]: m.counts[tuple(s), p, tuple(o)] += n
        for s, c, n in data["class_iris"]: m.class_iris[tuple(s), c] += n
        return m


def object_types(o):
    """[class or datatype IRI], or [None] for a node without a class"""
    if o[0] == "^": return o[1:]
    if o in (NO_CLASS_IRI, NO_CLASS_BNODE): return (None,)
    return o


def model_files(chunks_n):
    """({collection: ([count files of the done chunks], chunks of the collection)}, [done chunks without counts])"""
    files, missing = {}, []
    for coll in coll_config.PUBLI_COLLECTIONS:
        paths = CollPaths(coll, chunks_n)
        done = paths.done_chunks()
        have = [c for c in done if os.path.exists(paths.chunk_model(c))]
        missing.extend(f"{coll} {c}" for c in done if c not in set(have))
        files[coll] = ([paths.chunk_model(c) for c in have], max(len(chunk_names(paths)), len(done)))
    return files, missing


def has_model_counts(chunks_n):
    """False for a build rdfized before the counts existed; stops if only some of its chunks have them."""
    files, missing = model_files(chunks_n)
    if not any(f for f, _ in files.values()): return False
    if missing:
        sys.exit(f"ERROR, no model counts for {len(missing)} done chunk(s): {', '.join(missing[:20])}{' ...' if len(missing) > 20 else ''}\n"
                 "Delete their record collections/<collection>/state/done/<chunk>.json, then resume the collection to redo them")
    return True


def merge_model_counts(ns, chunks_n=0):
    """ModelCounts of the chunks done so far and of the small ttl files, without the ontology."""
    t0 = time.time()
    files, _ = model_files(chunks_n)
    ttl = ttl_dir(chunks_n)
    small = sorted(glob.glob(f"{ttl}/concept_*.ttl")) + [f for f in (f"{ttl}/terminologies.ttl", f"{ttl}/citing-sources.ttl") if os.path.exists(f)]
    # terminologies.ttl is written last, after the concepts of all of them. The chunks done since then
    # cite concepts that aren't in these files yet
    last_chunk = max((os.path.getmtime(f) for paths, _ in files.values() for f in paths), default=0)
    termino = f"{ttl}/terminologies.ttl"
    concepts_known = os.path.exists(termino) and os.path.getmtime(termino) >= last_chunk
    if not concepts_known: small = [f for f in small if f.endswith("citing-sources.ttl")]

    path = f"{out_root(chunks_n)}/model_counts.json.gz"
    stamp = [[os.path.basename(f), os.path.getsize(f), os.path.getmtime(f)] for f in small + [f for paths, _ in files.values() for f in paths]]
    totals = {coll: [len(paths), total] for coll, (paths, total) in files.items()}
    saved = read_json(path)
    if saved and saved.get("version") == VERSION and saved.get("stamp") == stamp and saved["chunks"] == totals:
        log_it("INFO", f"model counts: {path} is up to date")
        return ModelCounts.from_json(saved)

    model = ModelCounts()
    model.chunks, model.concepts_known = totals, concepts_known
    log_it("INFO", f"model counts: reading {len(small)} terminology files")
    known = model.add_files(small)
    concept_url = ns.sibilc.url
    def types(iri):
        t = known.get(iri)
        if t: return t
        return (CONCEPT,) if not concepts_known and iri.startswith(concept_url) else NO_CLASS_IRI

    urls = {space.pfx: space.url for space in ns.namespaces}
    def long_iri(short):
        pfx, name = short.split(":", 1)
        return urls[pfx] + name

    for coll, (paths, _) in files.items():
        log_it("INFO", f"model counts: merging {len(paths)} {coll} chunks")
        for i, f in enumerate(paths):
            data = read_json(f)
            if data is None:
                sys.exit(f"ERROR, can't read {f}: delete it and collections/{coll}/state/done/{os.path.basename(f)[:-8]}.json, "
                         f"then resume {coll} to redo this chunk")
            model.add_chunk(data, long_iri, types)
            if (i + 1) % 200 == 0: log_it("INFO", f"model counts: {i + 1} {coll} chunks merged")
    write_json(path, dict(model.as_json(), stamp=stamp), gz=True)
    log_it("INFO", f"model counts: {model.triples:,} triples, {len(model.counts)} kinds, in {time.time() - t0:.0f} s, saved in {path}")
    return model
