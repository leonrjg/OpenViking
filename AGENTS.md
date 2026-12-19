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
- `packaging/macos/` is the app: `main.swift` is the window, `server.py` starts the server, `build.sh` builds it all into `build/macos/`.

## Checking a change

- App: `packaging/macos/build.sh`, then `packaging/macos/test_app.py` (server) and `packaging/macos/test_window.py` (window; it needs a Mac without OpenViking data).
- Server: `pytest` on the tests next to what changed. Studio: `npm test` and `npm run lint` in `web-studio/`.
