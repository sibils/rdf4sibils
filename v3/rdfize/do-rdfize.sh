#!/bin/bash
#
# Builds SIBiLS RDF with QLever, in two stages:
#   1. rdfize the publications and terminologies, check the ttl files, index them (stage1)
#      and start a build server on that index
#   2. generate the ontology, example queries, data model and VoID against the build
#      server, then index everything (final.new) and publish it on the public server
#
# usage: do-rdfize.sh local|test|prod [options]
#   options is a comma-separated list, e.g. "chunks=4,processes=3,novoid":
#     chunks=N     test build on the first N chunks of each collection, everything it generates
#                  goes to <out>/chunks-N (static pages in <out>/chunks-N/static, served by
#                  ../serve/fastapi_service.sh start chunks=N), the full build is never touched
#     processes=M  worker processes of the collection rdfization (default SIBILS_COLL_PROCESSES)
#     nodata       reuse the ttl files of a previous run (collections and terminologies)
#     novoid       reuse the existing void-sibils.ttl instead of generating it
#     nopublish    build final.new but leave the public server as it is
#     keepstage1   keep the stage1 index (deleted by default to save disk space)
#     nodocs       skip widoco and static pages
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
outdir=${SIBILS_OUT_DIR:-../out}
if (( chunks > 0 )); then outroot="$outdir/chunks-$chunks"; else outroot="$outdir"; fi
ttldir="$outroot/ttl"
build="$python rdfbuilder.py --platform=$platform --chunks=$chunks"
colls="$python ../colls/colls.py"
qopt="--chunks=$chunks"

echo "platform: $platform"
echo "options : $options"
echo "chunks  : $chunks (0: everything)"
echo "ttl dir : $ttldir"

# the build server must be stopped whatever happens, it uses as much memory as the public one
trap '$qlever stop build' EXIT

if has_option nodata; then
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

echo "$(date) - Checking ttl files, QLever stops at the first error"
# the collection files were validated chunk by chunk
$python validate_ttl.py --chunks=$chunks --skip-collections

echo "$(date) - Stage 1: indexing data and terminologies, starting the build server"
$qlever index stage1 $qopt
$qlever start build $qopt

echo "$(date) - Generating RDF ontology file"
$build BUILD_RDF ontology

echo "$(date) - Generating RDF example queries file"
$build BUILD_RDF queries

# the data model reads class and property definitions, and VoID counts them too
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

echo "$(date) - Stage 2: indexing everything"
$qlever index final $qopt

if has_option nopublish; then
  echo "$(date) - Not publishing, the new index is in final.new"
else
  echo "$(date) - Publishing the new index on the public server"
  $qlever publish $qopt
fi

if has_option nodocs; then
  echo "$(date) - Skipping widoco and static pages"
else
  echo "$(date) - Generating widoco documentation for ontology in $outroot/widoco"
  ../widoco/doit-sibils.sh $platform $ttldir $outroot/widoco
  echo "$(date) - Generating static pages"
  $build STATIC_PAGES
fi

echo "$(date) - end"
