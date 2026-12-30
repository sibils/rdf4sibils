#!/bin/bash
#
# Builds SIBiLS RDF with QLever, in two stages:
#   1. rdfize the publications and terminologies, check the ttl files, index a sample of the
#      publications with all the terminologies (stage1) and start a build server on that index
#   2. generate the ontology and data model from the counts made during the rdfization, the
#      example queries, and VoID from the build server, then index everything (final.new) and
#      publish it on the public server
#
# usage: do-rdfize.sh local|test|prod [options]
#   options is a comma-separated list, e.g. "chunks=4,processes=3,novoid":
#     chunks=N     test build on the first N chunks of each collection, everything it generates
#                  goes to <out>/chunks-N (static pages in <out>/chunks-N/static, served by
#                  ../serve/fastapi_service.sh start chunks=N), the full build is never touched
#     processes=M  worker processes of the collection rdfization (default SIBILS_COLL_PROCESSES)
#     sample=S     chunks of each collection indexed in stage1, spread over the collection
#                  (default SIBILS_SAMPLE_CHUNKS, else 20; 0: all of them). VoID is computed on this
#                  sample
#     from=STEP    start at a later step, after a failure, with the files of the previous run:
#                    stage1   index stage1 and everything after (same as nodata)
#                    derived  ontology, queries, data model, VoID, with the existing stage1 index
#                    final    index everything
#                    publish  publish the index built in final.new
#     nodata       reuse the ttl files of a previous run (collections and terminologies)
#     novoid       reuse the existing void-sibils.ttl instead of generating it
#     nopublish    build final.new but leave the public server as it is
#     keepstage1   keep the stage1 index (deleted by default to save disk space)
#     nodocs       skip widoco and static pages
#     exactcounts  at the end, count the data model again with queries on the full index, to check
#                  the counts of the rdfization, and report what fails and how long it takes, see
#                  exact_counts.py. The public server is down meanwhile
#
# A full build pauses the public server of this host while it indexes (they don't fit in memory
# together) and starts it again at the end, also after a failure; SIBILS_QLEVER_PAUSE_PUBLIC=0
# to leave it running. Test builds never pause it, except for exactcounts.
# Memory and CPU settings are sized from the host, see resources.py.
# A full build takes days: run it in tmux or with nohup. Progress of an index build:
#   ../qlever/qlever_service.py index-status
#
# The publications of the collections (pmc, then medline) are rdfized by ../colls/colls.py,
# which resumes an interrupted run: running this script again continues where it stopped.
# Their progress: ../colls/colls.py pmc status [chunks=N]
#
# environment: SIBILS_PYTHON (default python), SIBILS_OUT_DIR, the SIBILS_QLEVER_* variables of
# ../qlever/qlever_service.py and the SIBILS_FTP_* / SIBILS_COLL_* ones of ../colls/coll_config.py,
# usually set in ../config/<hostname>.config

set -e

if [[ "$1" != "local" && "$1" != "test" && "$1" != "prod" ]]; then
  echo "Error, invalid platorm name, expected local, test or prod"
  exit 3
fi

export SIBILS_SPARQL_ENGINE="${SIBILS_SPARQL_ENGINE:-qlever}"
if [[ "$SIBILS_SPARQL_ENGINE" != "qlever" ]]; then
  echo "Error, v3 builds with QLever only, SIBILS_SPARQL_ENGINE is '$SIBILS_SPARQL_ENGINE'; use v2 for Virtuoso"
  exit 3
fi

platform=$1
options=$2

this_dir=$(dirname $0)
cd $this_dir

config_file="../config/$(hostname).config"
if [ -f "$config_file" ]; then source "$config_file"; fi

python=${SIBILS_PYTHON:-python}
qlever="$python ../qlever/qlever_service.py"

has_option() { [[ ",$options," == *",$1,"* ]]; }

chunks=0
if [[ ",$options," =~ ,chunks=([0-9]+), ]]; then chunks=${BASH_REMATCH[1]}; fi
collopt=""
if (( chunks > 0 )); then collopt="chunks=$chunks"; fi
if [[ ",$options," =~ ,processes=([0-9]+), ]]; then collopt="$collopt processes=${BASH_REMATCH[1]}"; fi
sample=${SIBILS_SAMPLE_CHUNKS:-20}
if [[ ",$options," =~ ,sample=([^,]*), ]]; then sample=${BASH_REMATCH[1]}; fi
if ! [[ "$sample" =~ ^[0-9]+$ ]]; then echo "Error, invalid sample '$sample', expected a number of chunks"; exit 3; fi
# steps: 1 data, 2 stage1, 3 derived, 4 final, 5 publish
first=1
if has_option nodata; then first=2; fi
if [[ ",$options," =~ ,from=([^,]*), ]]; then
  case "${BASH_REMATCH[1]}" in
    stage1) first=2;; derived) first=3;; final) first=4;; publish) first=5;;
    *) echo "Error, invalid from=${BASH_REMATCH[1]}, expected stage1, derived, final or publish"; exit 3;;
  esac
fi
outdir=${SIBILS_OUT_DIR:-../out}
if (( chunks > 0 )); then outroot="$outdir/chunks-$chunks"; else outroot="$outdir"; fi
ttldir="$outroot/ttl"
build="$python rdfbuilder.py --platform=$platform --chunks=$chunks"
colls="$python ../colls/colls.py"
qopt="--chunks=$chunks"

echo "platform: $platform"
echo "options : $options"
echo "chunks  : $chunks (0: everything)"
echo "sample  : $sample chunks per collection in stage1 (0: all)"
echo "ttl dir : $ttldir"
$python resources.py

# the build server must be stopped whatever happens, it uses as much memory as the public one,
# which is started again if it was paused
trap '$qlever stop build; $qlever resume public' EXIT

pause_public() {
  if (( chunks == 0 )) && [[ "${SIBILS_QLEVER_PAUSE_PUBLIC:-1}" != "0" ]]; then $qlever pause public; fi
}

if (( first > 1 )); then
  echo "$(date) - Skipping generating RDF data files in $ttldir"
else
  echo "$(date) - Generating RDF data files in $ttldir"
  $build BUILD_RDF sources
  # pmc first: medline skips the publications found in pmc
  $colls pmc run $collopt platform=$platform
  $colls medline run $collopt platform=$platform
  # after the collections: it reads the concepts they cite
  $build BUILD_RDF terminology
  # removes triples with is_more_specific_than cos parent field is inconsistent
  echo "$(date) - Fixing concept_mdd.ttl"
  ./fix_concept_mdd_ttl.sh $ttldir
fi

if (( first <= 2 )); then
echo "$(date) - Checking ttl files, QLever stops at the first error"
# the collection files were validated chunk by chunk
$python validate_ttl.py --chunks=$chunks --skip-collections

echo "$(date) - Stage 1: indexing a sample of the data and the terminologies"
pause_public
$qlever index stage1 --sample $sample $qopt
fi

if (( first <= 3 )); then
echo "$(date) - Starting the build server"
pause_public
$qlever start build $qopt

echo "$(date) - Generating RDF ontology file"
$build BUILD_RDF ontology

echo "$(date) - Generating RDF example queries file"
$build BUILD_RDF queries

# VoID counts class and property definitions too
echo "$(date) - Adding ontology and queries to the build server"
$qlever insert build $ttldir/ontology.ttl $ttldir/queries.ttl $qopt

echo "$(date) - Generating data model and /describe/model files"
$build MODEL

if has_option novoid; then
  echo "$(date) - Skipped generating RDF void metadata file"
  if [ ! -f $ttldir/void-sibils.ttl ] && [ -f ../out/ttl/void-sibils.ttl ]; then
    cp ../out/ttl/void-sibils.ttl $ttldir/
  fi
else
  echo "$(date) - Generating RDF void metadata file"
  $build BUILD_RDF void
fi

$qlever stop build
if ! has_option keepstage1; then $qlever clean stage1 $qopt; fi
fi

if (( first <= 4 )); then
echo "$(date) - Stage 2: indexing everything"
pause_public
$qlever index final $qopt
fi

if has_option nopublish; then
  echo "$(date) - Not publishing, the new index is in final.new"
else
  echo "$(date) - Publishing the new index on the public server"
  $qlever publish $qopt
  # datamodel.json and describe-model.json go online with the index they describe
  $build PUBLISH_MODEL
fi

echo "$(date) - Writing the release information shown by /release-info"
$python release_info.py --chunks=$chunks

if has_option nodocs; then
  echo "$(date) - Skipping widoco and static pages"
else
  echo "$(date) - Generating widoco documentation for ontology in $outroot/widoco"
  ../widoco/doit-sibils.sh $platform $ttldir $outroot/widoco
  echo "$(date) - Generating static pages"
  $build STATIC_PAGES
fi

if has_option exactcounts; then
  echo "$(date) - Trying the exact counts on the full index"
  # an experiment: its failure isn't one of the build
  $python exact_counts.py --chunks=$chunks || echo "WARNING, exact counts failed, see above"
fi

echo "$(date) - end"
