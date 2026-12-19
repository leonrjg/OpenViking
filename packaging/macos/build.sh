#!/bin/bash
# Builds OpenViking.app for Apple silicon. Usage: packaging/macos/build.sh [work folder]
# Needs uv, cargo, npm and Xcode's command line tools. The app appears in the work
# folder, build/macos by default. A step is repeated when its sources have changed.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); repo=$(cd "$here/../.." && pwd)
work=${1:-$repo/build/macos}; mkdir -p "$work"; work=$(cd "$work" && pwd)
version=${OPENVIKING_VERSION:-$(git -C "$repo" describe --tags --abbrev=0 --match 'v[0-9]*' | sed 's/^v//')}
export MACOSX_DEPLOYMENT_TARGET=13.0

# Whether the folder $1 was made from something else than the current $2...
outdated() {
  local made=$1; shift
  sources=$(cd "$repo" && git ls-files -co --exclude-standard -z -- "$@" \
    | while IFS= read -r -d '' f; do [ ! -f "$f" ] || printf '%s\0' "$f"; done \
    | xargs -0 shasum -a 256 | shasum -a 256)
  [ "$(cat "$made/.sources" 2>/dev/null)" != "$sources" ]
}

if ! ls -d "$work"/python/cpython-3.13.*/ >/dev/null 2>&1; then
  uv python install 3.13 --install-dir "$work/python" --no-bin
fi
runtime=$(ls -d "$work"/python/cpython-3.13.*/ | head -1); runtime=${runtime%/}
python=$runtime/bin/python3.13

# Only the compiled parts of the wheel are used; the Python files come from the repository.
if outdated "$work/wheel" crates src third_party Cargo.toml Cargo.lock setup.py; then
  rm -rf "$work/wheel"
  (cd "$repo" && OV_SKIP_STUDIO_BUILD=1 OV_SKIP_OV_BUILD=1 OV_REQUIRE_RAGFS_BUILD=1 OPENVIKING_VERSION=$version \
    SETUPTOOLS_SCM_PRETEND_VERSION_FOR_OPENVIKING=$version \
    uv build --wheel --python "$python" --out-dir "$work/wheel")
  echo "$sources" > "$work/wheel/.sources"
fi
if outdated "$work/site" uv.lock; then
  rm -rf "$work/site"
  # Left out for size: LiteLLM (model providers without their own client in OpenViking)
  # and telemetry export over gRPC (the HTTP exporter remains).
  (cd "$repo" && uv export --frozen --no-dev --no-emit-project --no-emit-workspace \
    --prune litellm --prune opentelemetry-exporter-otlp-proto-grpc \
    --format requirements-txt -o "$work/requirements.txt" >/dev/null)
  uv pip install --python "$python" --target "$work/site" --no-deps --require-hashes \
    --python-platform aarch64-apple-darwin     --only-binary :all: --no-binary sgmllib3k -r "$work/requirements.txt"
  echo "$sources" > "$work/site/.sources"
fi
if outdated "$work/studio" web-studio frontend; then
  rm -rf "$work/studio"
  (cd "$repo/web-studio" && npm ci && npm run build -- --base=/studio/)
  mkdir -p "$work/studio" && cp -R "$repo/web-studio/dist/." "$work/studio/"
  echo "$sources" > "$work/studio/.sources"
fi

app=$work/OpenViking.app; res=$app/Contents/Resources
rm -rf "$app"; mkdir -p "$app/Contents/MacOS" "$res"
cp -Rc "$runtime" "$res/python"
site=$res/python/lib/python3.13/site-packages
cp -Rc "$work/site/." "$site/"
uv pip install --python "$python" --target "$site" --no-deps "$work"/wheel/*.whl
packages=(openviking openviking_cli openviking_gateway)
for package in "${packages[@]}"; do find "$site/$package" -name '*.py' -delete; done
(cd "$repo"
  git ls-files -co --exclude-standard -- "${packages[@]}" | while IFS= read -r f; do
    if [ -f "$f" ] && { [[ $f == *.py ]] || [ -f "$site/$f" ]; }; then echo "$f"; fi
  done | rsync -a --files-from=- ./ "$site/")
rm -rf "$site/openviking/web_studio/dist"
cp -Rc "$work/studio" "$site/openviking/web_studio/dist"
rm -f "$site/.sources" "$site/openviking/web_studio/dist/.sources"
"$python" -I "$here/trim.py" "$res/python"
cp "$here/server.py" "$res/"; cp "$repo/LICENSE" "$res/"

swiftc -O -target arm64-apple-macos$MACOSX_DEPLOYMENT_TARGET -o "$app/Contents/MacOS/OpenViking" "$here/main.swift" "$here/claude.swift"
strip -x "$app/Contents/MacOS/OpenViking"
icons=$work/OpenViking.iconset; rm -rf "$icons"; mkdir "$icons"
for size in 16 32 128 256; do
  sips -z $size $size "$repo/docs/images/ov-logo-square.png" --out "$icons/icon_${size}x$size.png" >/dev/null
  sips -z $((size * 2)) $((size * 2)) "$repo/docs/images/ov-logo-square.png" --out "$icons/icon_${size}x$size@2x.png" >/dev/null
done
iconutil -c icns -o "$res/OpenViking.icns" "$icons"
cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>io.github.leonrjg.openviking</string>
  <key>CFBundleName</key><string>OpenViking</string>
  <key>CFBundleExecutable</key><string>OpenViking</string>
  <key>CFBundleIconFile</key><string>OpenViking</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$version</string>
  <key>CFBundleVersion</key><string>$version</string>
  <key>LSMinimumSystemVersion</key><string>$MACOSX_DEPLOYMENT_TARGET</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSLocalNetworkUsageDescription</key><string>OpenViking can use the models of a Wilkes on another computer.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST

# Ad-hoc signatures, inside out: libraries, interpreter, app.
find "$res/python" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 | xargs -0 codesign --force --sign - 2>/dev/null
codesign --force --sign - "$res/python/bin/python3.13"
codesign --force --sign - "$app"

# Transparent file system compression; copies made with ditto or Finder still work.
ditto --hfsCompression "$app" "$app.compressed"; rm -rf "$app"; mv "$app.compressed" "$app"
codesign --verify --deep --strict "$app"
du -sh "$app"
