#!/bin/bash

set -e

# usage: fix_concept_mdd_ttl.sh [ttl_dir], default ../out/ttl (sample builds pass ../out/sample-N/ttl)
ttldir=${1:-../out/ttl}
if [ ! -f $ttldir/concept_mdd.ttl ]; then
  echo "no $ttldir/concept_mdd.ttl, nothing to fix"
  exit 0
fi
grep -v "more_specific_than" $ttldir/concept_mdd.ttl > $ttldir/concept_mdd.ttl.ok
mv $ttldir/concept_mdd.ttl.ok $ttldir/concept_mdd.ttl
