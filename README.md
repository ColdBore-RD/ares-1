# ares-1

A flight data viewer for model rockets. It runs on your own computer, in a browser, with no internet.

- **Live:** plug in a flight computer board and a 3D rocket follows the board as you tilt it, with scrolling plots and a raw sample console.
- **Download:** fetch a flight log over USB. The file is checked byte for byte and saved as `.bin` and `.csv`.
- **Replay:** scrub or play a flight: 3D attitude, altitude, speed, acceleration, rotation, temperature, battery, flight states and events. Holes in the data, failed checksums and restarts are drawn and listed. Nothing is filled in.

![Replay of the synthetic demo flight](docs/img/replay.png)

Status: **version 1, a proof of concept.** The first vehicle is Peregrine-1, a 3D-printed model rocket, with the Kestrel v1 flight computer. Every screenshot here shows **synthetic** data from the built-in generator. No real flight has been recorded with it yet.

## Try it without hardware

You need Python 3.11 or newer. Nothing is installed.

```
python -m ares serve --demo
```

Run it in the folder of this repository. It starts a small local server and opens `http://127.0.0.1:8765/`. A simulated board streams samples of a board that someone tilts by hand, and it holds one synthetic flight log:

1. **Live** shows the simulated stream. Try "Record" and "Download flight log", then "Open in replay".
2. **Replay**, "Open the demo flight", shows a made-up flight to 291 m with a restart at ejection, one record that fails its check and one hole in the data, so you can see how the viewer reports them.

The page marks synthetic data with a badge in both views.

| | |
|---|---|
| ![Live view](docs/img/live.png) | ![A restart during the flight](docs/img/replay-restart.png) |
| Live view with the simulated board | After a restart the attitude is not known: the rocket is drawn as a ghost |

### Replay with no helper at all

Replay needs only the files in `web/`. Any static file server will do:

```
cd web
python -m http.server 8765 --bind 127.0.0.1
```

Open `http://127.0.0.1:8765/`, then open a `.bin` or `.csv` log, or the demo flight. The log file stays in the browser; it is not uploaded anywhere. The page works at phone and tablet widths.

<img src="docs/img/replay-phone.png" alt="Replay at phone width" width="260">

## Use it with a board

1. Install pyserial: `python -m pip install pyserial`.
2. Copy `config/boards.example.json` to `config/boards.local.json` and enter the USB serial number of your board. That file is not tracked by git.
3. Run `python -m ares`. If exactly one board from your list is plugged in, the helper connects to it.

The board must speak the line protocol in [docs/usb-protocol.md](docs/usb-protocol.md): one checksummed text line per IMU sample, and a `dump` command for stored logs. The log file format is in [docs/log-format.md](docs/log-format.md). Both are proposals at version 1.

The helper opens **only** boards on your list:

- A board is matched by its whole USB serial number, never by a port name. A port with no serial number is refused.
- Serials under `"never"` are refused even if they are also listed under `"boards"`. Use it for a board that must not be disturbed.
- With no list, or a list that cannot be read, every board is refused.
- The page shows the last four characters of a serial, never the whole serial.
- The port is opened with DTR and RTS low, to keep the board from resetting when the port opens. This held on the first board it was tried with; another board or driver can still reset.
- The board is found by its serial number, and the port is then opened by the name the system gave it. A board swapped in that instant is not noticed.

## What the numbers mean, and what they cannot tell you

The viewer tries to be exact about its limits:

- **Attitude** comes from the gyro, with the accelerometer as a tilt reference only while the board is still and reads about 1 g. Under thrust and in free fall the accelerometer does not show where "down" is, so from launch the attitude is gyro only and its error grows with time. The view always shows which of these applies.
- **Heading is relative.** There is no compass, so rotation about the vertical drifts.
- **Lost attitude.** After a restart, a hole in the data or a gyro at the end of its range, the attitude is not known. The rocket is drawn as a ghost until the board is still again.
- **Altitude and vertical speed** come from air pressure, relative to the pressure on the pad. Vertical speed is the slope of a short fit, and it is not computed where samples are a second apart.
- **Time after a restart is approximate.** The flight computer's clock starts again, and the time it was off is not in the log.
- **Touchdown** is estimated from pressure. "Landing detected" is the later moment when the flight computer itself changed state.
- **Raw values are kept.** Every sample keeps its raw counts; the table under the replay plots shows them beside the converted values.

## Privacy and safety

- The helper listens on `127.0.0.1` only. There is no option to listen on another address.
- The page loads nothing from the internet: no CDN, no web fonts, no analytics, no map tiles. A content security policy in `web/index.html` makes the browser refuse any request to another address. Libraries and fonts are in `web/vendor/` with their licences.
- The helper answers only requests that name it as `127.0.0.1` or `localhost`, and commands only from its own page.
- A real flight log can hold GPS positions. They place your launch site, so treat a real log as private. Every position in this repository is synthetic and near latitude 0, longitude 0.
- Downloads and recordings go to `data/`, which is not tracked by git. A file is never replaced: a new name is chosen.

## Other commands

```
python -m ares synth --out flight.bin          write a synthetic flight log (and its truth file)
python -m ares synth --out f.bin --trajectory traj.csv
                                               the same, from a table: time s, altitude m, velocity m/s, axial acceleration m/s2
python -m ares decode flight.bin               write flight.csv next to a log
python -m ares serve --port 8800 --no-browser
```

## Layout

| Path | What |
|---|---|
| `ares/` | the helper (Python standard library; pyserial only for a real port): log format, USB protocol, allowlist, serial session, web server, synthetic flight generator, simulated board |
| `web/` | the page (plain JavaScript modules, no build step): decoder, data model, flight analysis, attitude estimate, plots, 3D rocket |
| `web/vehicles/` | vehicle profiles: sensor scale factors, the sensor-to-rocket axis mapping, airframe dimensions for the 3D model |
| `web/demo/` | the synthetic demo flight and the values it was made from |
| `docs/` | the log format and the USB protocol |
| `tests/` | Python and JavaScript tests, with small synthetic logs |
| `tools/leak_check.py` | stops personal and machine details from entering the repository |

To add a vehicle, copy `web/vehicles/peregrine-1.json` and change the numbers. The axis mapping must be a rotation: measure it with gravity on the bench, one face up at a time.

## Tests

```
python -m unittest discover -s tests
npm test
python tools/leak_check.py --all --history
```

`npm test` needs Node 22 or newer and installs nothing. The same three commands run in CI, with the pre-commit hooks and a secret scan of every commit.

The leak check reads every tracked file and, with `--history`, every version of every file in every commit. Its generic patterns (addresses, user paths, coordinates) run everywhere. Names of people and machines, and serial numbers written without separators, are found only through a private term list that stays on the maintainer's machine, so CI does not check those.

## Roadmap

[ROADMAP.md](ROADMAP.md) lists what could come next and what each idea needs from the sensors.

## Licence

MIT, see [LICENSE](LICENSE). Third-party files in `web/vendor/` keep their own licences ([web/vendor/README.md](web/vendor/README.md)).

Model rocketry has safety codes and laws. This software displays data; it does not make a flight safe.
