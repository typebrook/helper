#!/usr/bin/env bash
# Flatten an EPUB into one HTML file on stdout, with plain CLI tools.
# usage: epub2html.sh book.epub [EMBED]
#   EMBED=1 (default): images/fonts inlined as base64 data: URIs (one portable file)
#   EMBED=0          : media linked as <book>_files/..., extracted beside the html
set -euo pipefail

if [ -z "${1:-}" ]; then
  cat >&2 <<EOF
usage: $(basename "$0") book.epub [EMBED] > book.html
  EMBED=1 (default): images/fonts inlined as base64 data: URIs (one portable file)
  EMBED=0          : media linked as <book>_files/..., extracted beside the html
EOF
  exit 1
fi

epub=$(realpath "$1")
embed=${2:-1}
name=$(basename "$epub" .epub)

if [ "$embed" = 1 ]; then
  dir=$(mktemp -d); trap 'rm -rf "$dir"' EXIT
  prefix=$dir
else
  dir=${name}_files; rm -rf "$dir"; mkdir -p "$dir"
  prefix=$dir
fi
unzip -qo "$epub" -d "$dir"

# container.xml -> OPF; manifest id -> href; spine order of idrefs
opf=$(grep -o 'full-path="[^"]*"' "$dir/META-INF/container.xml" | head -1 | cut -d'"' -f2)
root=$(dirname "$opf")
title=$(sed -n 's:.*<dc\:title[^>]*>\(.*\)</dc\:title>.*:\1:p' "$dir/$opf" | head -1)
mapfile -t spine < <(
  tr '\n' ' ' < "$dir/$opf" | grep -oE '<(item|itemref) [^>]*>' |
  awk '/^<item /    { match($0, /id="[^"]*"/);   id   = substr($0, RSTART+4, RLENGTH-5)
                      match($0, /href="[^"]*"/); href[id] = substr($0, RSTART+6, RLENGTH-7) }
       /^<itemref / { match($0, /idref="[^"]*"/); print href[substr($0, RSTART+7, RLENGTH-8)] }')

# Turn a path (relative to a base dir inside the book) into a data: URI or a link
uri_awk='
function uri(base, rel,   path, n, parts, out, i, mime, cmd, b64) {
  path = base "/" rel; n = split(path, parts, "/"); out = ""
  for (i = 1; i <= n; i++) {                       # normalise a/b/../c
    if (parts[i] == "..") sub(/\/?[^\/]*$/, "", out)
    else if (parts[i] != "." && parts[i] != "") out = out (out == "" ? "" : "/") parts[i]
  }
  if (!embed) return prefix "/" out
  if (out in cache) return cache[out]
  mime = tolower(out)
  mime = mime ~ /\.jpe?g$/ ? "image/jpeg" : mime ~ /\.png$/ ? "image/png" :
         mime ~ /\.gif$/  ? "image/gif"  : mime ~ /\.svg$/ ? "image/svg+xml" :
         mime ~ /\.otf$/  ? "font/otf"   : mime ~ /\.ttf$/ ? "font/ttf" :
         mime ~ /\.woff2?$/ ? "font/woff" : "application/octet-stream"
  cmd = "base64 -w0 \"" dir "/" out "\""; cmd | getline b64; close(cmd)
  return cache[out] = "data:" mime ";base64," b64
}'

# Inline the stylesheets (font url()s resolved against each CSS file)
css() {
  grep -oE '<item [^>]*media-type="text/css"[^>]*>' "$dir/$opf" |
  grep -oE 'href="[^"]*"' | cut -d'"' -f2 | while read -r f; do
    awk -v dir="$dir" -v prefix="$prefix" -v embed="$embed" -v base="$(dirname "$root/$f")" "$uri_awk"'
      { while (match($0, /url\(["'\'']?[^)"'\'']+["'\'']?\)/)) {
          u = substr($0, RSTART+4, RLENGTH-5); gsub(/["'\'']/, "", u)
          printf "%s", substr($0, 1, RSTART-1) "url(" (u ~ /^data:/ ? u : uri(base, u)) ")"
          $0 = substr($0, RSTART+RLENGTH) }
        print }' "$dir/$root/$f"
  done
}

cat <<EOF
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>$title</title>
<style>
$(css)
body { max-width: 46em; margin: 0 auto; padding: 1em; }
img { max-width: 100%; height: auto; }
</style>
</head>
<body>
EOF

for f in "${spine[@]}"; do
  id=x-$(basename "$f" | sed 's/\.[^.]*$//')
  echo "<section class=\"epub-file\" id=\"$id\">"
  sed -n '/<body/,/<\/body>/p' "$dir/$root/$f" |
  sed -E '1s/.*<body[^>]*>//; $s/<\/body>.*//' |
  # XHTML self-closing non-void tags (<span id=".."/>) break in HTML parsing
  sed -E 's#<([a-zA-Z][a-zA-Z0-9]*)([^<>]*[^<>/])?/>#<\1\2></\1>#g
          s#<(br|hr|img|col|wbr|area|input|source|meta|link)([^<>]*)></\1>#<\1\2/>#g' |
  # cross-file links -> in-page anchors
  sed -E 's|href="([^"#:]*/)?[^"#:/]+\.x?html?#([^"]*)"|href="#\2"|g
          s|href="([^"#:]*/)?([^"#:/]+)\.x?html?"|href="#x-\2"|g' |
  awk -v dir="$dir" -v prefix="$prefix" -v embed="$embed" -v base="$(dirname "$root/$f")" "$uri_awk"'
    { while (match($0, /src="[^"]+"/)) {
        u = substr($0, RSTART+5, RLENGTH-6)
        printf "%s", substr($0, 1, RSTART-1) "src=\"" (u ~ /^(data|https?):/ ? u : uri(base, u)) "\""
        $0 = substr($0, RSTART+RLENGTH) }
      print }'
  echo "</section>"
done

echo "</body>"
echo "</html>"
