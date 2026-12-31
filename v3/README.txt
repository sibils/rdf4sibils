# -----------------------------
# Building RDF for sibils - v3 (QLever)
# -----------------------------


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# Quick start - full build + serve (on rdfizer, from this directory)
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

# python and settings of the host; the qlever command must be in the PATH too (~/.local/bin)
source config/$(hostname).config; export PATH=$(dirname $SIBILS_PYTHON):$HOME/.local/bin:$PATH

# 1. inputs: cited pmids and terminologies (details in steps 1 and 4)
./pmid_queries/get-all-pmids.sh
./rdfize/get_terminologies.sh local
python ./rdfize/generate_grant_terminology.py

# 2. for a new release only: delete the ttl files and counts of the previous one, otherwise its
#    chunks are considered as done and are not rdfized again. The index being served is not touched
python ./colls/colls.py pmc reset
python ./colls/colls.py medline reset

# 3. full build, about 2 days; publishes the new index on the public QLever server at the end
nohup ./rdfize/do-rdfize.sh test > out/build.log 2>&1 &
python ./colls/colls.py pmc status                    # then medline status
python ./qlever/qlever_service.py index-status

# 4. web pages (the public QLever server is already started by the build)
./serve/fastapi_service.sh stop; ./serve/fastapi_service.sh start

After a failure, run the command of 3. again without the reset: done chunks are kept. To skip the
steps already done, add from=stage1, from=derived, from=final or from=publish (see step 4).
"test" is the platform of an index served on rdfizer, see "Platform" in step 4 before changing it.

What is computed when:
- data model and the ontology's domains and ranges: counted during the rdfization, on all the data
- VoID: queries on a sample only (20 chunks per collection, see sample=S), before the full index


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# Step 1 - Collect pmids relevant for SIB resources
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

./pmid_queries/get-all-pmids.sh

=> produces

./out/pmids/all-pmids.txt


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# Steps 2 and 3 (v2 only, removed from v3 in 2026-12)
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

v3 rdfizes every publication of the pmc and medline collections from FTP chunks (see
"Collections" below), not only the cited ones fetched from the API. The scripts that
fetched the cited publications are in ../v2 (coll_queries, fetch_json).

Step 1 is still needed: ./out/pmids/*-pmid.txt marks the publications cited by SIB
resources (dcterms:isReferencedBy).


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# Step 4 - Build RDF from sibils collections and terminologies
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

# get a tar.gz from server and decompresses it to ./out/terminologies
# get grant data and generates grant grant_terminology
# CAUTION 1 : you need a ssh key that is authorized on rdfizer server called by script
# terminology source dir: SIBILS_TERMINOLOGY_DIR in ./config/<hostname>.config
# CAUTION 2 : my-current-version.txt needs to be manually edited cos contains inconsistencies

./rdfize/get_terminologies.sh local
python ./rdfize/generate_grant_terminology.py

# rdfize the publications of pmc then medline (../colls/colls.py, resumable, see below)
# build RDF files for terminologies and the concepts cited by these publications
# (the data model is counted during the rdfization of the publications)
# check them (validate_ttl.py), index a sample with QLever (stage1) and start a build server
# generate the ontology, datamodel.json and describe-model.json from the counts, the example
# queries, and VoID with queries on the sample
# index everything (final.new) and publish it on the public QLever server, with the data model
# generate widoco ontology documentation and static resources for fastapi

Script usage: ./rdfize/do-rdfize.sh <platform> [options]
  platform: local, test or prod, see "Platform" below
  options, comma-separated:
    chunks=N     test build on the first N chunks of each collection, see below
    processes=M  worker processes of the collection rdfization
    sample=S     chunks of each collection indexed in stage1, used for VoID only
                 (default SIBILS_SAMPLE_CHUNKS or 20, 0: all)
    from=STEP    restart at stage1, derived, final or publish, after a failure
    nodata       reuse the ttl files of a previous run (same as from=stage1)
    novoid       reuse the existing void-sibils.ttl
    nopublish    build the final index but leave the public server as it is
    keepstage1   keep the stage1 index
    nodocs       skip widoco and static pages
    exactcounts  at the end, check the data model counts with queries on the full index: not needed
                 for a build, about 35 h with the public server down (see below)

Widoco (./widoco/doit-sibils.sh) reads ontology.ttl, citing-sources.ttl and terminologies.ttl
of the build's ttl directory and works in <out>/widoco; the jar is SIBILS_WIDOCO_JAR (default
../../sibils-widoco/widoco.jar). ./serve/prepare_static_pages.sh then puts its output and the
downloads in the build's static directory: ./serve/static for a full build.
./rdfize/release_info.py writes release-info.json there, shown by /release-info: date of the index
(also used as version), publications and triples of the build.

./rdfize/do-rdfize.sh <platform>

Before the first build: ./void-generator/build.sh (see VoID below).
Inputs: the FTP server (SIBILS_FTP_SERVER), ./out/terminologies and ./out/pmids.
Outputs: SIBILS_OUT_DIR (default ./out). Python: SIBILS_PYTHON in ./config/<hostname>.config,
packages in ./requirements.txt.

# Platform

It sets the public address of the SPARQL service (public_sparql_IRI in ./rdfize/api_platform.py).
Choose it for the host that will serve the index, not for the one that builds it:
  local   http://localhost/sparql
  test    http://rdfizer.lan.text-analytics.ch/sparql
  prod    https://sparql.sibils.org/sparql
SIBILS_PUBLIC_SPARQL_URL, when set, replaces this address (used on lin-202).
The IRIs of the data are the same on every platform.

The address is written by the build (platform given to do-rdfize.sh) in:
- ontology.ttl       link to the SPARQL endpoint in the abstract; the version text also ends with
                     the platform name
- queries.ttl        schema:target of the example queries
- void-sibils.ttl    service, endpoint and default dataset
- their copies in the static directory (downloads/), and the widoco documentation (sparql/doc/),
  shown by /rdf-ontology
The three ttl files are also in the index: choose the platform before the build.

It is written by FastAPI at each request (PLATFORM_KEY in ./config/<hostname>.config; restart
FastAPI after a change) in:
- /sparql-editor     the server that receives the queries of the editor
- /sparql-service    the address shown and the code examples

# Test builds, for development

./rdfize/do-rdfize.sh local "chunks=2,processes=2"

Only the first N chunks of each collection (in name order) are rdfized, as if they were
the whole collection. Every step of a full build runs, but everything goes to <out>/chunks-N
(ttl, collection state, qlever indexes, widoco, and static/ with datamodel.json,
describe-model.json, the widoco documentation and the downloads), so the full build is never
touched. The public server then serves the test index; to serve the test static pages too:
  ./serve/fastapi_service.sh stop; ./serve/fastapi_service.sh start chunks=N
and without chunks=N to go back to ./serve/static.

# Collections

python ./colls/colls.py <pmc|medline> start|resume|run|stop|status|reset [options]  (--help for all)

Each chunk (bib, sen and ana files on FTP, ~5,000 pmc or 30,000 medline publications) is
handled by one worker process: download, publications streamed and rdfized in memory,
ttl.gz parts of ~SIBILS_TTL_PART_MB validated with serdi, then a done record. Blank nodes are
named <chunk>_<number>: unique over all the files, and the same from one run to the next. The
number is padded with zeros, which makes the QLever index smaller. A stopped or
crashed run resumes where it was: done chunks are skipped, failed and unfinished ones redone.
A chunk whose worker is killed, or makes no progress for SIBILS_COLL_TIMEOUT seconds (default
1800), is tried again once, then counted as failed.
  python ./colls/colls.py pmc start processes=7        in the background
  python ./colls/colls.py pmc status [watch]           %, speed (publis/s, triples/s), memory, ETA
  python ./colls/colls.py pmc stop [now]               after the chunks in progress, or at once
  python ./colls/colls.py pmc resume
  python ./colls/colls.py pmc reset                    deletes the run and its ttl files
Run pmc before medline: medline skips the publications found in pmc.
Cited concepts are kept per chunk and merged in collections/<coll>/cited_concepts.json.gz,
which BUILD_RDF terminology reads; it stops if those of a done chunk are lost. Files: see ./colls/state.py. Settings: ./colls/coll_config.py
and ./config/<hostname>.config. Baseline only: r1/updates and deletions are not handled yet.

# QLever

python ./qlever/qlever_service.py (run with --help) wraps the qlever CLI and docker:
  index stage1|final, index-status, start|stop build|public|counts, pause|resume public, insert,
  publish, rollback, status, clean
Settings: SIBILS_QLEVER_* in ./config/<hostname>.config, documented in the script. Memory, threads
and timeouts are sized from the host when unset, separately for the index build and for each server:
python ./rdfize/resources.py prints and documents them.
- build server: port 7020, long timeout, only up during do-rdfize.sh
- public server: port 7019, 300 s timeout (30 min on rdfizer, see config/rdfizer.config), behind nginx (./nginx/nginx-rdf4sibils-qlever.conf)
- indexes in ./out/qlever (or SIBILS_QLEVER_DIR): stage1, final.new, final, final.old.
  publish swaps final.new in, rollback swaps final.old back.
- the access token is SIBILS_QLEVER_ACCESS_TOKEN, or generated in ./out/qlever/access-token
- an index build first checks the free disk, available memory and open files limit, and doesn't
  start if they're too low (--force to start anyway). index-status shows its progress.
- a full build pauses the public server of the same host while it indexes, and starts it again

Data model: datamodel.json (concept hopper page), describe-model.json (/describe/model) and the
ontology's domains and ranges come from counts made during the rdfization, on all the triples,
without any query (./rdfize/model_counts.py). Each chunk has its counts in
collections/<coll>/model/<chunk>.json.gz, checked against the number of triples of its ttl files.
They are merged at the ontology step in <out>/model_counts.json.gz.
- To see the data model at any time, even during the rdfization (from ./rdfize):
    python rdfbuilder.py --platform=<platform> MODEL
  It writes both json files in <out>; "counts_from" tells how many chunks they cover, and
  "complete" is false until all of them are done and the terminologies rdfized.
- They go to the static directory only once complete, just after the new index is published:
    python rdfbuilder.py --platform=<platform> PUBLISH_MODEL
- If the counts of a done chunk are lost, these steps stop and name the chunk to redo. Collections
  rdfized before these counts existed still use the queries on the stage1 sample.
- A triple repeated within a publication is counted once, as in QLever; one repeated in two
  publications would be counted twice.

Two-stage build: VoID is computed with queries, so a sample of the data is indexed first (stage1):
sample=S chunks of each collection, spread over the collection, with all the terminologies.
ontology.ttl and queries.ttl are then added to the build server with a SPARQL update, because VoID
needs them, and the final index is built from all the files: the full data is indexed only once.
When the sample isn't the whole data, void-sibils.ttl says that its counts come from a sample. A
class or property absent from the sample is missing in it.

Exact counts with queries (optional, to check the counts above): python ./rdfize/exact_counts.py [--chunks N] [--void], or the exactcounts
option, runs the data model queries on the full index, from the cheapest to the most expensive.
It reports which ones fail, their time and memory, and the classes and properties that the
sample missed. Results in <out>/exact-counts; the published files aren't changed. The public
server is down meanwhile. A second run only redoes the failed queries.

Differences with Virtuoso (v2):
- QLever only returns Turtle and N-Triples for CONSTRUCT/DESCRIBE: /describe converts to
  JSON-LD and RDF/XML with rdflib, but direct /sparql users lose those two formats
- /describe .html is rendered by FastAPI (Virtuoso's x-nice-microdata is gone)
- /describe/model is computed at build time (describe-model.json in the static directory)
- queries must declare their prefixes, QLever has no built-in ones
- QLever reports xsd:integer values as xsd:int (mapped back in datamodel.json)
- all literals are written on one line (newlines escaped), as Turtle requires for "..."

Security: nginx refuses cmd=, access-token= and update= in the URL, removes any
Authorization header, limits methods and rate. Updates and settings need the access
token, which stays private. Known gap, accepted for now: a form POST body isn't
inspected by nginx, so cmd=clear-cache (and other read-only commands such as cmd=stats)
sent that way still reach QLever, which doesn't require the token for them. The worst
effect is an emptied result cache, i.e. slower repeated queries. qlever-server
(commit 7f8b3be) has no option to restrict these commands, and an njs body filter would
need a subrequest that buffers whole results in nginx. To close it: a QLever version
that checks the token for these commands (to be requested upstream).
The QLever server log holds the token: qlever_service.py makes it private and masks
the token in its own output.

VoID: generated by ./void-related/doit-sibils.sh against the build server, with the
VoID generator in ./void-generator: a copy of sib-swiss/void-generator 0.9 with a fix
for its group-by path (./void-related/void-generator-qlever-group-by-fix.patch;
upstream main has the same fix, checked 2026-11-30). The raw output is written to
<out>/void/void-sibils.ttl, and rdfbuilder.py copies it to the ttl dir with the
public SPARQL endpoint in place of the build server.
The jar isn't in git, build it once per machine (and after changing the source):

./void-generator/build.sh

It needs Maven and a JDK 17 or newer; the script picks one (JAVA_HOME, else the newest
in /usr/lib/jvm), because on RHEL mvn otherwise uses /etc/java/maven.conf (Java 11 on
lin-202). Running the jar also needs Java 17 or newer.
v2 and the Cellosaurus VoID still use ../../sibils-void-generator, left unchanged.


# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
# Step 5 - Start the service(s)
# - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

./serve/fastapi_service.sh start

# the public QLever server is normally already started after step 4
python ./qlever/qlever_service.py start public
