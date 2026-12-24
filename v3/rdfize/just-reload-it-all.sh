#!/bin/bash
#
# Rebuilds the final QLever index from the existing ttl files and publishes it,
# without rdfizing or regenerating the ontology, data model or VoID.
#
# usage: just-reload-it-all.sh local|test|prod [chunks=N]

set -e

if [[ "$1" != "local" && "$1" != "test" && "$1" != "prod" ]]; then
  echo "Error, invalid platorm name, expected local, test or prod"
  exit 3
fi

platform=$1
echo "platform: $platform"

this_dir=$(dirname $0)
cd $this_dir

config_file="../config/$(hostname).config"
if [ -f "$config_file" ]; then source "$config_file"; fi
python=${SIBILS_PYTHON:-python}

chunks=0
if [[ "$2" =~ ^chunks=([0-9]+)$ ]]; then chunks=${BASH_REMATCH[1]}; fi

echo "$(date) - Checking ttl files"
$python validate_ttl.py --chunks=$chunks

echo "$(date) - Indexing everything"
# as in do-rdfize.sh: a full build pauses the public server while it indexes
trap '$python ../qlever/qlever_service.py resume public' EXIT
if (( chunks == 0 )) && [[ "${SIBILS_QLEVER_PAUSE_PUBLIC:-1}" != "0" ]]; then
  $python ../qlever/qlever_service.py pause public
fi
$python ../qlever/qlever_service.py index final --chunks=$chunks

echo "$(date) - Publishing the new index on the public server"
$python ../qlever/qlever_service.py publish --chunks=$chunks
$python release_info.py --chunks=$chunks

echo "$(date) - end"
