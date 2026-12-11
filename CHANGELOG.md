# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- The flight computer's status line (`P`) is read with its 22nd value, the Wi-Fi access point state. The helper took only 21 values, so every status line of current firmware was dropped as a bad line and the Live view's flight computer panel stayed empty. A 21-value line of older firmware is still read.

### Added
- Log header part 2 carries the firmware build commit; the CSV has a `# build=` line (`unknown` for a log without it) and the viewer shows it beside the firmware version.

### Fixed
- A page that fell behind the event stream was dropped without being told and froze with no error. Its stream now ends, so the browser connects again and gets the current status; the page shows "Reconnecting" meanwhile, not "Helper stopped", and a download progress bar left standing is replaced by a note. A page that stops reading altogether no longer holds its stream open: a write blocked for 5 s ends it.
- A download, list or record request made as a connection ended could be sent to the next board connected. Requests not yet sent are now cleared when the connection ends or another board is chosen, and the page is told. A new download, list or recording is refused until the newly chosen board has reported its status (shown as "Connecting", with none of the previous board's readings).

## [0.1.0] - not released

The first version: a proof of concept.

### Added
- Live view: a 3D rocket that follows the board, scrolling plots, a raw sample console and a "No live data" state.
- Flight log download over USB, checked by size and CRC-32, saved as `.bin` and `.csv`.
- A file list with launch and downloaded marks; a download is acknowledged to the board after it is saved.
- GPS UTC time records; downloads are named by their date.
- Flight computer status panel and ground receiver radio panel in the Live view.
- Replay view: plots, 3D attitude, events, summary tiles and a list of every data problem. It works from static files and at phone width.
- Attitude estimate that reports whether it is referenced to gravity, gyro only, drifting or lost.
- Synthetic flight generator, also from a trajectory table, and a simulated board for `--demo`.
- Board allowlist by USB serial number; the helper listens on `127.0.0.1` only.
- The flight log format and the USB protocol, at version 1 (`docs/`).
- The Peregrine-1 vehicle profile.
- Leak check and secret scan in pre-commit and CI.
- README, roadmap and screenshots of synthetic data.
