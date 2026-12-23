import itertools
import re
import uuid
import urllib.parse
import unicodedata


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# Blank node labels must be unique over all the ttl files: QLever reads several
# files as one stream, where equal labels are the same node.
# With a prefix unique to the process's output (the chunk name, see ../colls/chunk_worker.py)
# labels are <prefix>_<counter>: the random uuids used otherwise can't be compressed,
# they were half of the size of the ttl.gz files.
# The counter is padded with zeros so that the alphabetical order of the labels is the order
# of creation: linked nodes then get close ids in QLever, whose index is 8% smaller than
# without padding, and 36% smaller than with uuids (measured on 16M triples).
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
_bn_prefix = None
_bn_counter = itertools.count()


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def set_blank_node_prefix(prefix):
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
    # restarts the numbering; None: back to uuids
    global _bn_prefix, _bn_counter
    if prefix is not None and not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", prefix):
        raise ValueError(f"invalid blank node prefix {prefix!r}, expected letters and digits")
    _bn_prefix = None if prefix is None else f"_:{prefix}_"
    _bn_counter = itertools.count()


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
def getBlankNode():
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
    if _bn_prefix is None: return "_:BN" + uuid.uuid4().hex
    return "%s%08x" % (_bn_prefix, next(_bn_counter))


# - - - - - - - - - - - - - - - - - - - - - - - - - - 
def remove_accents(input_str):
# - - - - - - - - - - - - - - - - - - - - - - - - - - 
    nfkd_form = unicodedata.normalize('NFKD', input_str)
    return u"".join([c for c in nfkd_form if not unicodedata.combining(c)])



#-------------------------------------------------
class TripleList:
#-------------------------------------------------
    def __init__(self):
        self.lines = list()
    def append(self, s, p, o, punctuation="."):
        line = " ".join([s,p,o, punctuation, "\n"])
        self.lines.append(line)
    def extend(self, triple_list):
        self.lines.extend(triple_list.lines)


