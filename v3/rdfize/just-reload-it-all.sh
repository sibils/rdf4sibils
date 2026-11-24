#!/bin/bash
#
# Rebuilds the final QLever index from the existing ttl files and publishes it,
# without rdfizing or regenerating the ontology, data model or VoID.
#
# usage: just-reload-it-all.sh local|test|prod [sample=N]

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

sample=100
if [[ "$2" =~ ^sample=([0-9]+)$ ]]; then sample=${BASH_REMATCH[1]}; fi

echo "$(date) - Checking ttl files"
$python validate_ttl.py --sample=$sample

echo "$(date) - Indexing everything"
$python ../qlever/qlever_service.py index final --sample=$sample

echo "$(date) - Publishing the new index on the public server"
$python ../qlever/qlever_service.py publish --sample=$sample

echo "$(date) - end"
