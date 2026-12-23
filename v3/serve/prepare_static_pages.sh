#!/bin/bash
#
# Fills a static directory served by FastAPI with the build's widoco documentation and downloads
#
# usage: prepare_static_pages.sh <ttl_dir> <static_dir> <widoco_dir>
#   ttl_dir     the build's ttl files
#   static_dir  ../serve/static for a full build, <out>/chunks-N/static for a test build
#   widoco_dir  work directory of ../widoco/doit-sibils.sh, holding sibils.html/doc
# The publications of a full build are hundreds of GB: instead of a second copy in tar archives,
# their ttl.gz files are hard linked into downloads/data_<collection>/, with an index page and a
# list of urls. Test builds get the tar archives. static_dir must be on the filesystem of ttl_dir.
# A static_dir other than this directory's static/ also gets the fixed assets (icons, css,
# swagger, redoc), so FastAPI can serve it alone: fastapi_service.sh start chunks=N

set -e

if [ $# -ne 3 ]; then
  echo "usage: $0 <ttl_dir> <static_dir> <widoco_dir>"
  exit 1
fi
ttl_dir=$(realpath "$1")
mkdir -p "$2"
static_dir=$(realpath "$2")
widoco_dir=$(realpath "$3")

base_dir=$(realpath "$(dirname $0)")

echo "ttl    dir: $ttl_dir"
echo "static dir: $static_dir"
echo "widoco dir: $widoco_dir"

if [ "$static_dir" != "$base_dir/static" ]; then
  echo "copying fixed assets to static"
  for f in favicon32.png sib.png navstyles.css swagger-ui-bundle.js swagger-ui.css redoc.standalone.js; do
    cp "$base_dir/static/$f" "$static_dir/"
  done
fi

echo "copying widoco output to static"

rm -rf "$static_dir/sparql"
mkdir "$static_dir/sparql"
cp -r "$widoco_dir/sibils.html/doc" "$static_dir/sparql/"

echo "clean useless files"
rm "$static_dir/sparql/doc/index-en.html.ori" "$static_dir/sparql/doc/webvowl/data/ontology.json.ori"

echo "copying rdf_data to static"
rm -rf "$static_dir/downloads"
mkdir -p "$static_dir/downloads"
cd "$ttl_dir"

# archive members are bare file names, whatever the build
if [ "$static_dir" == "$base_dir/static" ]; then
  for coll in pmc medline; do
    dir="$static_dir/downloads/data_$coll"
    mkdir "$dir"
    # find + xargs: thousands of names may not fit on a command line
    find . -maxdepth 1 -name "data_$coll*.ttl.gz" -print0 | sort -z | xargs -0 -r ln -t "$dir" || {
      echo "ERROR, can't hard link the ttl.gz files into $dir: it must be on the filesystem of $ttl_dir" >&2
      exit 1
    }
    (cd "$dir"
     ls | grep '\.ttl\.gz$' > files.txt || true
     {
       echo "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>SIBiLS RDF, $coll files</title></head><body>"
       echo "<h1>SIBiLS RDF, $coll files</h1>"
       echo "<p>$(wc -l < files.txt) compressed ttl files. Their names are also listed in <a href=\"files.txt\">files.txt</a>.</p><ul>"
       while read -r f; do echo "<li><a download href=\"$f\">$f</a> ($(( ($(stat -c %s "$f") + 1048575) / 1048576 )) MB)</li>"; done < files.txt
       echo "</ul></body></html>"
     } > index.html)
  done
else
  tar cvf "$static_dir/downloads/data_pmc_ttl_gz.tar" data_pmc*.ttl.gz
  tar cvf "$static_dir/downloads/data_medline_ttl_gz.tar" data_medline*.ttl.gz
fi
tar cvf "$static_dir/downloads/terminologies_ttl.tar" termino*.ttl concept_*.ttl

cp citing-sources.ttl ontology.ttl void-sibils.ttl queries.ttl "$static_dir/downloads/"

echo "done"
