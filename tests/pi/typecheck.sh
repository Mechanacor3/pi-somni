#!/bin/sh
# Type-check the extension against the Pi that is installed globally. TSC_MODULES is a node_modules folder with
# typescript and @types/node; without it they are fetched into a temporary folder. Costs nothing.
set -eu
repo=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pi=$(npm root --global)/@earendil-works/pi-coding-agent
modules=${TSC_MODULES:-}
if [ -z "$modules" ]; then
	npm install --prefix "$work/tools" --ignore-scripts --no-audit --no-fund --silent typescript@5.9 @types/node@22
	modules=$work/tools/node_modules
fi
mkdir -p "$work/tests/pi" "$work/node_modules/@earendil-works" "$work/node_modules/@types"
cp -r "$repo/extensions" "$work/"
cp "$repo/tests/pi/tsconfig.json" "$repo/tests/pi/types.d.ts" "$work/tests/pi/"
echo '{"type": "module"}' > "$work/package.json"
ln -s "$pi" "$work/node_modules/@earendil-works/pi-coding-agent"
ln -s "$pi/node_modules/@earendil-works/pi-ai" "$work/node_modules/@earendil-works/pi-ai"
ln -s "$pi/node_modules/typebox" "$work/node_modules/typebox"
ln -s "$modules/@types/node" "$work/node_modules/@types/node"
cd "$work" && node "$modules/typescript/bin/tsc" -p tests/pi/tsconfig.json
echo "types: extensions/somni.ts agrees with Pi $(node -p "require('$pi/package.json').version")"
