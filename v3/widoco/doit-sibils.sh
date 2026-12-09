#!/bin/bash
#
# Generates the widoco documentation of the SIBiLS ontology (served by FastAPI at /rdf-ontology)
#
# usage: doit-sibils.sh local|test|prod <ttl_dir> <work_dir>
#   ttl_dir   directory of the build's ontology.ttl, citing-sources.ttl and terminologies.ttl
#   work_dir  receives sibils.ttl and the widoco output sibils.html/ (deleted first)
# environment: SIBILS_WIDOCO_JAR (default ../../../sibils-widoco/widoco.jar, relative to this
#   directory), SIBILS_PYTHON (default python3)
#
# Copied from ../../v2/widoco-related/doit-sibils.sh: it read its ttl files through symlinks
# in sibils-widoco, so it could only document one build.

set -e

if [[ $# -ne 3 || ( "$1" != "local" && "$1" != "test" && "$1" != "prod" ) ]]; then
  echo "usage: $0 local|test|prod <ttl_dir> <work_dir>"
  exit 1
fi
platform=$1
ttl_dir=$(realpath "$2")
mkdir -p "$3"
work_dir=$(realpath "$3")

this_dir=$(realpath "$(dirname $0)")
python=${SIBILS_PYTHON:-python3}
jar=${SIBILS_WIDOCO_JAR:-$this_dir/../../../sibils-widoco/widoco.jar}
if [ ! -f "$jar" ]; then
  echo "Error: widoco jar not found: $jar (set SIBILS_WIDOCO_JAR)"
  exit 2
fi
for f in ontology.ttl citing-sources.ttl terminologies.ttl; do
  if [ ! -f "$ttl_dir/$f" ]; then echo "Error: missing $ttl_dir/$f"; exit 2; fi
done

echo "ttl  dir: $ttl_dir"
echo "work dir: $work_dir"
echo "jar     : $jar"

cd "$work_dir"
output_dir=sibils.html
rm -rf $output_dir

echo "concat relevant files into sibils.ttl"

cat "$ttl_dir/ontology.ttl" > sibils.ttl

echo -e "#\n# Citing sources\n#" >> sibils.ttl
grep -v "@prefix" "$ttl_dir/citing-sources.ttl" >> sibils.ttl

echo -e "#\n# Terminologies\n#" >> sibils.ttl
grep -v "@prefix" "$ttl_dir/terminologies.ttl" >> sibils.ttl


echo "make sure sibils.ttl has 'local' prefixes"

local_pattern="http:\/\/local.sibils.org\/rdf"
test_pattern="https:\/\/test.sibils.org\/rdf"
prod_pattern="https:\/\/purl.expasy.org\/sibils\/rdf"
sed -i "s/$test_pattern/$local_pattern/g" sibils.ttl
sed -i "s/$prod_pattern/$local_pattern/g" sibils.ttl

echo "generate widoco documentation files"

# NOTE: if we omit annotation properties we hide skos:altLabel and skos:prefLabel
java -jar "$jar" -ontFile sibils.ttl -rewriteAll -webVowl -includeAnnotationProperties -uniteSections -noPlaceHolderText -outFolder $output_dir


echo "fixing widoco JSON output"

$python "$this_dir/fix_sibils_webowl_data_ontology_header.py" $output_dir/doc/webvowl/data/ontology.json

echo "fixing widoco HTML output"

$python "$this_dir/fix_widoco_output.py" $output_dir/doc/index-en.html
mv $output_dir/doc/index-en.html $output_dir/doc/index-en.html.ori
mv $output_dir/doc/index-en.html.fixed $output_dir/doc/index-en.html

echo "get rid of some extra spaces created by widoco"

sed -i 's/N C I T C/NCIT_C/g' $output_dir/doc/index-en.html
sed -i 's/O B I 0/OBI_0/g' $output_dir/doc/index-en.html
sed -i 's/G E N O 0/GENO_0/g' $output_dir/doc/index-en.html
sed -i 's/C A R O 0/CARO_0/g' $output_dir/doc/index-en.html
sed -i 's/C L 0/CL_0/g' $output_dir/doc/index-en.html
sed -i 's/C H E B I/CHEBI/g' $output_dir/doc/index-en.html

if [[ "$platform" == "test" ]]; then
  sed -i "s/$local_pattern/$test_pattern/g" $output_dir/doc/index-en.html
fi

if [[ "$platform" == "prod" ]]; then
  sed -i "s/$local_pattern/$prod_pattern/g" $output_dir/doc/index-en.html
fi


echo "end"
