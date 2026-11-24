#!/bin/bash
#
# Builds SIBiLS RDF with QLever, in two stages:
#   1. rdfize the publications and terminologies, check the ttl files, index them (stage1)
#      and start a build server on that index
#   2. generate the ontology, example queries, data model and VoID against the build
#      server, then index everything (final.new) and publish it on the public server
#
# usage: do-rdfize.sh local|test|prod [options]
#   options is a comma-separated list, e.g. "sample=5,novoid":
#     sample=N     rdfize only N% of the publications (1-100), output in ../out/sample-N,
#                  skips widoco and static pages, doesn't replace ../serve/static/datamodel.json
#     nodata       reuse the ttl files of a previous run
#     novoid       reuse the existing void-sibils.ttl instead of generating it
#     nopublish    build final.new but leave the public server as it is
#     keepstage1   keep the stage1 index (deleted by default to save disk space)
#     nodocs       skip widoco and static pages (widoco reads its ttl files through
#                  symlinks in ../../../sibils-widoco, check they point to this build)
#
# environment: SIBILS_PYTHON (default python), and the SIBILS_QLEVER_* variables of
# ../qlever/qlever_service.py, usually set in ../config/<hostname>.config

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
widoco_dir="../../../sibils-widoco/"

has_option() { [[ ",$options," == *",$1,"* ]]; }

sample=100
if [[ ",$options," =~ ,sample=([0-9]+), ]]; then
  sample=${BASH_REMATCH[1]}
  if (( sample < 1 || sample > 100 )); then
    echo "Error, sample must be between 1 and 100, got $sample"
    exit 3
  fi
fi
if (( sample < 100 )); then ttldir="../out/sample-$sample/ttl"; else ttldir="../out/ttl"; fi
build="$python rdfbuilder.py --platform=$platform --sample=$sample"
qopt="--sample=$sample"

echo "platform: $platform"
echo "options : $options"
echo "sample  : $sample%"
echo "ttl dir : $ttldir"

# the build server must be stopped whatever happens, it uses as much memory as the public one
trap '$qlever stop build' EXIT

if has_option nodata; then
  echo "$(date) - Skipping generating RDF data files in $ttldir"
else
  echo "$(date) - Generating RDF data files in $ttldir"
  $build BUILD_RDF sources
  $build BUILD_RDF terminology
  $build BUILD_RDF medline
  $build BUILD_RDF pmc
  # removes triples with is_more_specific_than cos parent field is inconsistent
  echo "$(date) - Fixing concept_mdd.ttl"
  ./fix_concept_mdd_ttl.sh $ttldir
fi

echo "$(date) - Checking ttl files, QLever stops at the first error"
$python validate_ttl.py --sample=$sample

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

if (( sample < 100 )) || has_option nodocs; then
  echo "$(date) - Skipping widoco and static pages"
else
  echo "$(date) - Generating widoco documentation for ontology"
  $widoco_dir/doit-sibils.sh $platform
  $build STATIC_PAGES
fi

echo "$(date) - end"
