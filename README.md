<div align="center">

  <img src="docs/images/cbrd-logo.png" alt="Cold Bore R&amp;D" width="420" />

  <h1>ares-1</h1>

  <p>
    A flight data viewer for model rockets. It runs on your own computer, in a browser, with no internet.
  </p>

<p>
  <img src="https://img.shields.io/badge/version-0.1.0-blue" alt="version 0.1.0" />
  <img src="https://img.shields.io/badge/python-3.11%2B-3776ab" alt="Python 3.11 or newer" />
  <img src="https://img.shields.io/badge/tested%20on-Windows%2011-lightgrey" alt="tested on Windows 11" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license" /></a>
</p>

<h4>
  <a href="#installation">Install</a>
  <span> · </span>
  <a href="#screenshots">Screenshots</a>
  <span> · </span>
  <a href="https://github.com/ColdBore-RD/ares-1/issues">Report Bug</a>
  <span> · </span>
  <a href="https://github.com/ColdBore-RD/ares-1/issues">Request Feature</a>
</h4>
</div>

<br />

<!-- Table of Contents -->
<details>
<summary><strong>Table of Contents</strong></summary>

- [About the Project](#about-the-project)
- [Features](#features)
- [Getting Started](#getting-started)
- [Usage](#usage)
- [What the numbers mean](#what-the-numbers-mean)
- [Screenshots](#screenshots)
- [Secrets](#secrets)
- [Tech Stack](#tech-stack)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [FAQ](#faq)
- [Troubleshooting](#troubleshooting)
- [License](#license)
- [Contact](#contact)
- [Acknowledgements](#acknowledgements)

</details>

<!-- About the Project -->
## About the Project

**See what your rocket did, and how far to trust each number.** ares-1 shows a flight computer's data live over USB, downloads a flight log, and replays the flight with a 3D rocket, linked plots and events. The first vehicle is Peregrine-1, a 3D-printed model rocket, with the Kestrel v1 flight computer.

This repository holds the viewer only. The firmware for the flight computer and the ground receiver is not published. You can try everything but the status and radio panels with the built-in simulated board, or write your own firmware to the [USB protocol](docs/usb-protocol.md).

- **Live:** plug in a flight computer board and a 3D rocket follows the board as you tilt it, with scrolling plots and a raw sample console.
- **Download:** list the logs on the board and fetch one over USB. The file is checked byte for byte, saved as `.bin` and `.csv`, and only then acknowledged to the board.
- **Status and radio:** shows what a flight computer says about itself over USB, and what a ground receiver heard over radio.
- **Replay:** scrub or play a flight. Holes in the data, failed checksums and restarts are drawn and listed. Nothing is filled in.

**Status:** v0.1.0, a proof of concept, not released. The demo, the replay and the tests work on Windows 11 with Python 3.11 and 3.14 and Node 22. On one bench board with a real IMU these were checked: the live stream at the sensor's own rate with no lost samples, the direction of tilt (by eye), recovery by itself after the sensor lost power, and a byte-identical download of a stored synthetic log. CI runs the tests on Linux. Not tested yet: a real flight log (every flight shown here is **synthetic**), the status and radio panels with real hardware, other boards, macOS, and a real board on Linux.

<!-- Features -->
## Features

| Part | What it does |
|---|---|
| Live view | 3D rocket that follows the board, scrolling plots of acceleration and rotation rate, raw sample console, sample rate from the board's clock, a clear "No live data" state |
| Download | a file list with each log's size and CRC-32, whether it holds a launch and whether it was downloaded; `dump` over USB with a checksum per line and a CRC-32 for the file; missing ranges are asked for again; the result is saved as `.bin` and `.csv`, never replaces a file, and is then acknowledged with `ack` |
| Download names | `<date>_<vehicle>_f<flight_id>_<crc32>`, with the date from the log's GPS time record when it has one |
| Flight computer panel | flight state, log state, free flash, arm check, self-test and last warning, from a board that sends status lines; values are marked stale after 3 s of silence |
| Radio panel | packets and losses, flight state, self-test, battery, signal and last position with its age, from the frames a ground receiver accepted; the laptop holds no radio key |
| Replay view | altitude, vertical speed, acceleration, rotation rate, temperature, battery, flight states and events; 3D attitude; summary tiles; a list of every data problem; works from static files and at phone width |
| Attitude estimate | gyro integration with a gravity reference only while the board is still; it says when it is gyro only, drifting or lost |
| Synthetic flight generator | writes a complete flight log from a built-in model or from a trajectory table, with optional faults (a restart, a failed record, a 70 ms stall) |
| Simulated board | `--demo` streams samples and serves one flight log with no hardware |
| Board allowlist | the helper opens only boards whose USB serial number is on your local list |
| Formats | the [flight log format](docs/log-format.md) and the [USB protocol](docs/usb-protocol.md), both version 1, in use |
| Vehicle profiles | `web/vehicles/<id>.json`: sensor scale factors, the sensor-to-rocket axis mapping, airframe dimensions for the 3D model |

<!-- Getting Started -->
## Getting Started

<!-- Prerequisites -->
### Prerequisites

- Python 3.11 or newer. The helper uses the standard library only.
- A current browser.
- For a real board: `pyserial`, and a board that speaks the [USB protocol](docs/usb-protocol.md).
- For the JavaScript tests: Node 22 or newer. Nothing is installed from npm.

<!-- Installation -->
### Installation

There is nothing to build. Get the repository and run the demo from its folder:

```bash
git clone https://github.com/ColdBore-RD/ares-1.git
cd ares-1
python -m ares serve --demo
```

It starts a small local server and opens `http://127.0.0.1:8765/`. A simulated board streams samples of a board that someone tilts by hand, and it holds one synthetic flight log.

<!-- Use it with a board -->
### Use it with a board

```bash
python -m pip install pyserial
```

1. Copy `config/boards.example.json` to `config/boards.local.json` and enter the USB serial number of your board. That file is not tracked by git.
2. Run `python -m ares`. If exactly one board from your list is plugged in, the helper connects to it.

The helper opens **only** boards on your list:

- A board is matched by its whole USB serial number, never by a port name. A port with no serial number is refused.
- Serials under `"never"` are refused even if they are also listed under `"boards"`. Use it for a board that must not be disturbed.
- With no list, or a list that cannot be read, every board is refused.
- The page shows the last four characters of a serial, never the whole serial.
- The port is opened with DTR and RTS low, to keep the board from resetting when the port opens. This held on the first board it was tried with; another board or driver can still reset.
- The board is found by its serial number, and the port is then opened by the name the system gave it. A board swapped in that instant is not noticed.

<!-- Running Tests -->
### Running Tests

```bash
python -m unittest discover -s tests
npm test
python tools/leak_check.py --all --history
```

The same three commands run in CI, with the pre-commit hooks and a secret scan of every commit.

The leak check reads every tracked file and, with `--history`, every version of every file in every commit. Its generic patterns (addresses, user paths, coordinates) run everywhere. Names of people and machines, and serial numbers written without separators, are found only through a private term list that stays on the maintainer's machine, so CI does not check those.

<!-- Usage -->
## Usage

```text
python -m ares serve --demo
```

1. **Live** shows the simulated stream. Try "Record", then "List files" and "Download flight log", then "Open in replay".
2. **Replay**, "Open the demo flight", shows a made-up flight to 291 m with a restart at ejection, one record that fails its check and one late sample (a 70 ms stall), so you can see how the viewer reports them.

The page marks synthetic data with a badge in both views.

<!-- Replay with no helper -->
### Replay with no helper

Replay needs only the files in `web/`. Any static file server will do:

```bash
cd web
python -m http.server 8765 --bind 127.0.0.1
```

Open `http://127.0.0.1:8765/`, then open a `.bin` or `.csv` log, or the demo flight. The log file stays in the browser; it is not uploaded anywhere.

<!-- Other commands -->
### Other commands

```text
python -m ares synth --out flight.bin          write a synthetic flight log (and its truth file)
python -m ares synth --out f.bin --trajectory traj.csv
                                               the same, from a table: time s, altitude m, velocity m/s, axial acceleration m/s2
python -m ares decode flight.bin               write flight.csv next to a log
python -m ares serve --port 8800 --no-browser
```

<!-- Layout -->
### Layout

| Path | What |
|---|---|
| `ares/` | the helper: log format, USB protocol, radio packet reader, allowlist, serial session, web server, synthetic flight generator, simulated board |
| `web/` | the page (plain JavaScript modules, no build step): decoder, data model, flight analysis, attitude estimate, plots, 3D rocket |
| `web/vehicles/` | vehicle profiles |
| `web/demo/` | the synthetic demo flight and the values it was made from |
| `docs/` | the log format and the USB protocol |
| `tests/` | Python and JavaScript tests, with small synthetic logs |
| `tools/leak_check.py` | stops personal and machine details from entering the repository |

To add a vehicle, copy `web/vehicles/peregrine-1.json` and change the numbers. The axis mapping must be a rotation: measure it with gravity on the bench, one face up at a time.

<!-- What the numbers mean -->
## What the numbers mean

The viewer tries to be exact about its limits:

- **Attitude** comes from the gyro, with the accelerometer as a tilt reference only while the board is still and reads about 1 g. Under thrust and in free fall the accelerometer does not show where "down" is, so from launch the attitude is gyro only and its error grows with time. The view always shows which of these applies.
- **Heading is relative.** There is no compass, so rotation about the vertical drifts.
- **Lost attitude.** After a restart, a hole in the data or a gyro at the end of its range, the attitude is not known. The rocket is drawn as a ghost until the board is still again.
- **Altitude and vertical speed** come from air pressure, relative to the pressure on the pad. Vertical speed is the slope of a short fit, and it is not computed where samples are a second apart.
- **Time after a restart is approximate.** The flight computer's clock starts again, and the time it was off is not in the log.
- **Touchdown** is estimated from pressure. "Landing detected" is the later moment when the flight computer itself changed state. A landing it inferred with no pressure data stays "provisional" (flag bit 5) until it is final, and only a final one ends the flight view.
- **Raw values are kept.** Every sample keeps its raw counts; the table under the replay plots shows them beside the converted values.

<!-- Screenshots -->
## Screenshots

Every screenshot shows synthetic data from the built-in generator.

**Replay of the synthetic demo flight** (v0.1.0, `--demo`, desktop width).

<div align="center">
  <img src="docs/screenshots/replay.png" alt="Replay view: 3D rocket, summary tiles, altitude and acceleration plots with events" />
</div>

**Live view with the simulated board** (v0.1.0, `--demo`).

<div align="center">
  <img src="docs/screenshots/live.png" alt="Live view: 3D rocket, scrolling plots and the raw sample console" />
</div>

**A restart during the flight** (v0.1.0, `--demo`). After a restart the attitude is not known, so the rocket is drawn as a ghost.

<div align="center">
  <img src="docs/screenshots/replay-restart.png" alt="Replay view at a restart: the rocket is drawn as a ghost and the issue is listed" />
</div>

**Replay at phone width** (v0.1.0, static files, 390 px wide).

<div align="center">
  <img src="docs/screenshots/replay-phone.png" alt="Replay view at phone width" width="260" />
</div>

<!-- Secrets -->
## Secrets

The project has no passwords, keys or accounts. What it protects is private data:

- **Board serial numbers** live in `config/boards.local.json`, which git does not track. The tracked `config/boards.example.json` holds placeholders. The page never shows a whole serial.
- **Positions.** A real flight log can hold GPS positions. They place your launch site, so treat a real log as private. Every position in this repository is synthetic and near latitude 0, longitude 0.
- **Downloads and recordings** go to `data/`, which git does not track. A file is never replaced: a new name is chosen.
- **The network.** The helper listens on `127.0.0.1` only, and there is no option to listen on another address. It answers only requests that name it as `127.0.0.1` or `localhost`, and commands only from its own page.
- **The page** loads nothing from the internet: no CDN, no web fonts, no analytics, no map tiles. A content security policy in `web/index.html` makes the browser refuse any request to another address.
- **The repository** is checked by `tools/leak_check.py` and gitleaks before every commit and in CI.

<!-- Tech Stack -->
## Tech Stack

<details>
  <summary>Helper</summary>
  <ul>
    <li>Python 3.11 or newer, standard library only (<code>http.server</code>, <code>struct</code>, <code>threading</code>)</li>
    <li>pyserial, only when a real port is opened</li>
  </ul>
</details>

<details>
  <summary>Page</summary>
  <ul>
    <li>Plain JavaScript modules, HTML and CSS; no framework and no build step</li>
    <li>Three.js 0.180.0 for the 3D rocket, vendored in <code>web/vendor/</code></li>
    <li>Canvas plots written for this project</li>
    <li>Inter, JetBrains Mono and Orbitron fonts, vendored</li>
  </ul>
</details>

<details>
  <summary>Tests and checks</summary>
  <ul>
    <li>Python <code>unittest</code>; Node's built-in test runner</li>
    <li>pre-commit with gitleaks and the leak check; GitHub Actions</li>
  </ul>
</details>

<!-- Roadmap -->
## Roadmap

* [x] Live USB stream with a 3D rocket, plots and a raw console
* [x] Flight log download over USB, verified, to `.bin` and `.csv`
* [x] Replay with attitude, events and every data problem shown
* [x] Synthetic flight generator and a simulated board
* [ ] A first real flight log
* [ ] Simulation prediction over the real flight
* [ ] Flight summary card with error bands
* [ ] Firmware replay lab
* [ ] Motor and drag fits that predict the next flight
* [ ] Onboard video synced to the plots

[ROADMAP.md](ROADMAP.md) has every idea with what it needs from the sensors, what it cannot honestly show, and the bigger bets further out.

<!-- Contributing -->
## Contributing

Issues and pull requests are welcome. Before you open a PR:

- Run the three test commands above, and `pre-commit install` once after you clone.
- Do not commit a real flight log, a real position, a board serial number, a personal name or a local path. The leak check stops the common cases, not all of them.
- A change to a file format or to the USB protocol changes its document in `docs/` in the same PR.
- Add a line to [CHANGELOG.md](CHANGELOG.md).

<!-- FAQ -->
## FAQ

- **Does it need the internet?**
  + No. The page and its libraries are local files, and the browser is told to refuse every other address.
- **Does it work with my flight computer?**
  + Live view and download need a board that speaks the [USB protocol](docs/usb-protocol.md). Replay needs a log in the [log format](docs/log-format.md) or its CSV. An importer for other makers' files is on the roadmap.
- **Why is the rocket sometimes a ghost?**
  + The attitude is not known at that moment: after a restart, after a hole in the data, or when the gyro was at the end of its range. The viewer shows that instead of a guess.
- **Can I open it from my phone?**
  + Replay works at phone width when the files are served on the phone itself or on the same computer. The helper does not listen on the network.
- **Is it safe to share a flight log?**
  + A real log can hold GPS positions. Share it only if you are content to share the launch site.

<!-- Troubleshooting -->
## Troubleshooting

<details>
<summary>Symptoms, causes and fixes</summary>

| Symptom | Cause | Fix |
|---|---|---|
| "No allowlist" or every board is refused | `config/boards.local.json` is missing, cannot be read, or does not hold this board's serial | Copy `config/boards.example.json`, enter the whole USB serial number, start the helper again |
| "The port is in use by another program" | A serial monitor or another tool holds the port | Close it there; the helper connects by itself |
| "Connected, but the board sends no valid samples" | The firmware runs but its sensor does not answer | Check the sensor's wiring; the firmware tries again by itself |
| Live view shows "No live data" | No sample for more than half a second: the board was unplugged or its sensor lost power | Plug it in or restore power; the view recovers by itself |
| "Connected to the flight computer. It sends status, not live samples." | Normal: the flight sketch logs to its flash | Read the Flight computer panel; use "Download flight log" for the data |
| "Connected. This firmware sends no live samples." | The board runs a download-only firmware | Use "Download flight log", or flash a firmware that streams |
| The demo does not start: port 8765 is in use | Another copy is running | Stop it, or start with `--port 8800` |
| One `api/status` error in the browser console in static mode | The page looks for the helper and there is none | Nothing: replay does not need the helper |
| `npm test` fails at once | Node is older than 22 | Install Node 22 or newer |

</details>

<!-- License -->
## License

Distributed under the MIT License. See [LICENSE](LICENSE) for more information. Third-party files in `web/vendor/` keep their own licences ([web/vendor/README.md](web/vendor/README.md)).

Model rocketry has safety codes and laws. This software displays data; it does not make a flight safe.

<!-- Contact -->
## Contact

Cold Bore R&D. Questions, bugs and ideas: [GitHub issues](https://github.com/ColdBore-RD/ares-1/issues).

Project link: [https://github.com/ColdBore-RD/ares-1](https://github.com/ColdBore-RD/ares-1)

<!-- Acknowledgements -->
## Acknowledgements

- [Three.js](https://threejs.org/) for the 3D view
- [Inter](https://rsms.me/inter/), [JetBrains Mono](https://www.jetbrains.com/lp/mono/) and [Orbitron](https://github.com/theleagueof/orbitron) for the type
- [Awesome README Template](https://github.com/Louis3797/awesome-readme-template) and [Awesome README](https://github.com/matiassingers/awesome-readme) for this README's layout
