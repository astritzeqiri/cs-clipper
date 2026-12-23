# Changelog

## 0.2.0

- Settings, including FACEIT keys, can only be changed from the PC running CS Clipper, or from remote devices you enabled for rendering. Other devices on the network can still browse, upload and watch.
- Requests from other websites can no longer change anything.
- Fixed an error on every match page on macOS and Linux, where rendering in CS2 is not available.
- The recorder finds ffmpeg on `PATH` instead of a fixed folder.
- Example files use made-up players and matches.
- The recorder tests run on macOS and Linux too.
- Fresh installs use Python 3.12, because the demo parser does not support 3.15 yet.
- New icon, README and guide.

## 0.1.0

- Highlight detection, clip cutting, FACEIT match list, web dashboard and CLI.
- Rendering in CS2 through HLAE on Windows.
