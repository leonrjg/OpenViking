# This is our product

This repository is a maintained fork of OpenViking, shipped as a macOS app. It is not a wrapper, patch set or experiment.

- Change behaviour where it belongs, in the server, Studio or app source. Do not override it from the launcher, or add scripts around it.
- Our defaults are the product's defaults. Someone who installs the app should not need a terminal or a config file for normal use.
- Finished work is committed with its tests in this repository. Nothing the product needs may live outside it.
- Upstream is a source of updates, not an authority. Keep changes easy to merge, but never choose a worse product to keep the diff small.
- Remove what our app does not use instead of working around it.

## Where things are

- `main` is the latest upstream release plus our work. Merge upstream releases into it, not upstream's `main`.
- `openviking/` is the server, `web-studio/` is Studio. Studio has two interfaces: `web-studio/legacy` is what the app opens, `web-studio/src` is the new one. Change both.
- `packaging/macos/` is the app: `main.swift` is the window, `claude.swift` is what "Connect Claude" does, `server.py` starts the server, `build.sh` builds it all into `build/macos/`.

## Checking a change

In this order, so that mistakes show before the slow steps. Fix and repeat a step before going on to the next.

1. The tests next to what changed: `scripts/test_server.py tests/<folder or file>`. For Studio, `npm test` and `npm run lint` in `web-studio/`.
2. All tests of the part you changed, such as `scripts/test_server.py tests/server`. Everything (`scripts/test_server.py`) takes over 10 minutes: run it only before a release or after merging upstream.
3. The app: `packaging/macos/build.sh`, then `packaging/macos/test_app.py` (server) and `packaging/macos/test_window.py` (window; it needs a Mac without OpenViking data).
4. Commit.

After a change in `crates/`, `src/` or `third_party/`, build first: the tests use the compiled parts from the last build. After merging an upstream release, run `scripts/test_server.py --record <release>` first.

`tests/known-failures.txt` lists what fails on the plain upstream release, so that it does not count. It has not been recorded for v0.5.9 yet; until then a failure may be upstream's.
