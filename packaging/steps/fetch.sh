# fetch.sh [check]   downloads what is not in the cache yet; with "check" it only tells whether anything is missing
set -euo pipefail
mkdir -p /cache/src /cache/wheels
good() { echo "$1  $2" | sha256sum --check --status 2>/dev/null; }

grep -v '^#' /packaging/sources.tsv | while IFS=$'\t' read -r name version licence sha256 file url _; do
    good "$sha256" "/cache/src/$file" && continue
    [ "${1-}" = check ] && { echo "$name $version is not in the cache"; exit 1; }
    echo "fetching $url"
    curl -fsSL --retry 3 -o "/cache/src/$file.part" "$url"
    good "$sha256" "/cache/src/$file.part" || { echo "SHA-256 of $file is not the expected one"; exit 1; }
    mv "/cache/src/$file.part" "/cache/src/$file"
done

pip=(python3.13 -m pip --disable-pip-version-check --no-cache-dir download --quiet --require-hashes --no-deps --only-binary=:all:
     --dest /cache/wheels --requirement /packaging/python-requirements.txt)
if [ "${1-}" = check ]; then
    "${pip[@]}" --no-index --find-links /cache/wheels >/dev/null 2>&1 || { echo "Python packages are not in the cache"; exit 1; }
else
    "${pip[@]}" --index-url https://pypi.org/simple
fi
