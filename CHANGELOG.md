# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- Replay: in a file with several power-ups, the height, the events, the landing and the flight time are those of the power-up that holds the launch. The pad pressure came from the first power-up and the landing could be one from before the launch, so the apogee was wrong. A restart in flight stays part of its flight.
- Live view: a flight computer or a LoRa receiver, which send no IMU samples by design, no longer shows the warning "No valid samples". The pill says "Connected" and the text names the board. A board that has said nothing yet gets 7 s before the warning. The warning stays for a board that should stream and does not.
- Radio panel: 7 s after the last packet the state, self-test, battery and signal cells turn grey and say "stale" with their age, and no longer "go". An old "go" stayed on screen.
- Live view: a value that is pending or missing is grey too, in the Radio and the Flight computer panel.
- Radio panel: the self-test reads "pending" until the packet says it is done. It read "pass".
- A failed battery check is named `battery_high` when the reading is above 4.3 V (a wiring fault, not a low pack), and the Radio panel's battery cell is then a warning.
- `A,warn` lines of the flight computer (for example a barometer that stopped answering) show as the last warning in the Live view. The helper dropped them.
- Replay: a provisional landing that started before the pressure touchdown estimate and was revoked after it keeps the rest of the descent in view, and when the board later restarts into PAD the flight view ends before that restart instead of running into the next recording.
- Replay: when a provisional landing after the pressure touchdown estimate is revoked and the file ends in DESCENT, the flight view runs to the end of the file instead of stopping at the early estimate. Provisional landing rows are notes in the event list, so many of them cannot crowd out other events.
- The flight computer's status line (`P`) is read with its 22nd value, the Wi-Fi access point state. The helper took only 21 values, so every status line of current firmware was dropped as a bad line and the Live view's flight computer panel stayed empty. A 21-value line of older firmware is still read.

### Added
- Log flag bit 5, `landed_provisional`: a LANDED the flight computer inferred with no pressure reading, which may still be in the air. Both readers name it. The Replay view takes the first LANDED record without it as the landing, so the flight view no longer ends 3 s after an early inferred landing and cuts off the rest of a calm descent. Each provisional landing is listed and drawn as "Landing inferred (provisional)". With no pressure data, the flight time runs to the start of the at-rest landing that became final.
- Log header part 2 carries the firmware build commit; the CSV has a `# build=` line (`unknown` for a log without it) and the viewer shows it beside the firmware version.

### Fixed
- A radio frame made with the public test key is refused (`testkey`) whatever the receiver's verdict, and the Radio panel names it.
- A radio packet at latitude 0, longitude 0 or outside the globe sets no position.
- One late sample with an unbroken sequence (up to 100 ms) is a note in the Replay view, not a hole in the data. Each late sample is counted and listed on its own. Inside a late step longer than 50 ms the attitude is shown as not known, since it is not integrated across. Late-sample notes never push a warning or a flight event out of the list.
- `HEAD /api/events` answers at once with the stream's headers (no `Content-Length`); a request silent for 10 s is dropped.
- A vehicle profile with a rotation that is not axis-aligned is accepted, within a tolerance for rounded decimals. A matrix whose rows are not unit length and perpendicular is refused, even with a determinant of +1.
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
