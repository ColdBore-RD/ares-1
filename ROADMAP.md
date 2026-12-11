# Roadmap

Version 1 is a proof of concept: a live view, a download, a replay with summary tiles, a flight computer status panel and a radio panel. This page lists what could come next. A few entries are started, and each of those says what is built and what is left; the rest are not built. Nothing here is a promise.

Each idea has the same five lines:

- **You see:** what appears on the screen.
- **Needs:** data, firmware and hardware.
- **Honest with today's sensors?** Today's sensors are a 6-axis IMU (32 g, 2000 degrees per second, logged at 100 Hz), a barometer, a GPS receiver (about one fix per second) and a LoRa radio. There is no compass, no airspeed sensor and no time code in the video.
- **Effort:** S is days, M is one or two weeks, L is a month or more of evenings.
- **Unlocked by:** the first flight or bench step that gives it real data.

The flights it refers to:

| Name | What it is |
|---|---|
| Bench | no flight; the synthetic flight or a board on the desk is enough |
| Flight 1 | the first real log with IMU and barometer data |
| Flight 1 + GPS | the same, with GPS records in the log |
| Flight 1 + video | the same, with the onboard camera file |
| Flight 2 | a second log of the same rocket |
| Radio | a ground receiver board that passes LoRa packets to USB |
| Next board | a new revision of the flight computer |

## What comes first

Recommended order. The first three need no flight, so the first real log is useful the hour it is downloaded.

1. **Simulation overlay** (1.1). Small, and the import path exists: the generator already reads a trajectory table.
2. **Flight summary card with error bands** (1.1). It turns the first log into one picture, and the error bands keep it honest.
3. **Firmware replay lab** (1.1). Every flight becomes a regression test of the flight logic. This protects the next flight more than any plot.
4. **Motor dyno and drag fit, closed into "predict the next flight"** (1.3). This is the scientific centre: measure, correct the model, predict, fly, compare.
5. **Onboard video synced to the plots** (2.0). The feature people will want to watch.

Two small ones fit beside these. The bench calibration assistant (1.1) should come before the dyno and the drag fit, because thrust and drag are only as good as the offsets. The GPS ground track (1.2) waits only for a log with GPS records.

## 1.1 First flight debrief

### Simulation prediction over the real flight
- **You see:** the predicted altitude, speed and acceleration as dashed curves under the measured ones, aligned at launch, with the difference at burnout, apogee and landing.
- **Needs:** a trajectory table from a simulator (time, altitude, velocity, acceleration). An import with column mapping for the CSV export of common simulators. No firmware change.
- **Honest?** Yes. The comparison is exact where the measured value is exact (altitude, axial acceleration). Speed is compared against the barometer slope, which is noisy near apogee.
- **Effort:** S.
- **Unlocked by:** Bench (against the synthetic flight), then Flight 1.

### Flight summary card
- **You see:** one card: apogee, burn time, peak acceleration, maximum speed, time to apogee, speed at ejection, descent rate, flight time, lowest battery voltage, data quality. Each value has a plus-or-minus. The card can be saved as a picture.
- **Needs:** the existing analysis, plus an error model for each value.
- **Honest?** Yes, when the error is shown. Barometer altitude assumes a standard atmosphere: a pad temperature 15 degrees C away from standard changes the altitude by about 5 %. The card asks for the pad temperature and corrects for it. The board's own temperature is not the air temperature.
- **Built:** summary tiles in the Replay view: apogee, peak acceleration, maximum vertical speed, descent rate, flight time and data quality.
- **Left:** the plus-or-minus on each value, the pad temperature correction, the other values, and saving the card as a picture.
- **Effort:** S.
- **Unlocked by:** Bench, then Flight 1.

### Error bands on every derived value
- **You see:** a shaded band around altitude, vertical speed and attitude. The attitude band grows with time since the last still moment.
- **Needs:** sensor noise measured on the bench (a still recording gives it), and the gyro bias stability.
- **Honest?** This is the point of it. Bands come from measured noise, not from data sheet best cases.
- **Effort:** M.
- **Unlocked by:** Bench.

### Bench calibration assistant
- **You see:** a guided routine in the live view: hold the board on each of six faces, then leave it still. The page shows the accelerometer offsets and scale, the gyro bias and how much each moved with temperature, and writes a calibration file for the vehicle profile.
- **Needs:** the live stream only. The log header already has fields for the offsets.
- **Honest?** Yes for accelerometer offset and gyro bias. Gyro scale cannot be calibrated by hand without a turntable; the page says so and offers a "rotate exactly ten turns" check instead.
- **Effort:** S to M.
- **Unlocked by:** Bench.

### Firmware replay lab
- **You see:** a real log run through the flight state machine on the laptop. The states that the laptop run gives are drawn above the states that the board logged. A difference is marked. A changed threshold shows its effect on every stored flight at once.
- **Needs:** the vehicle's flight state machine built for the host (it is ordinary C++ with host tests), and an exporter here that writes a log as the sample feed that code expects. A second step feeds the samples over USB to a bench board that runs the flight code with its sensor reads replaced.
- **Honest?** Yes at the logged rate. If the board decides on samples that it does not log, the laptop run is close but not identical, and the lab must say which. The bench-board step is for a board on the desk with no motor near it.
- **Effort:** M for the laptop run, L with the board in the loop.
- **Unlocked by:** Bench (synthetic flights with faults: a restart, a hole, a slow launch), then Flight 1.

### Automatic debrief
- **You see:** a short report in plain words: "Ejection came 1.2 s after apogee, at 11 m/s downward. A delay one step shorter would open the parachute nearer the top." And flags: late or early ejection, fast descent, high roll rate, gyro at the end of its range, restart in flight, battery sag, holes in the data.
- **Needs:** rules with thresholds per vehicle. Templates, not a language model: the same log always gives the same report, offline.
- **Honest?** Yes for timing and rates. The report gives what was measured and how sure it is. It does not say that a flight was safe.
- **Effort:** M.
- **Unlocked by:** Bench, then Flight 1. It gets better with each flight that it is wrong about.

## 1.2 Where it went

### GPS ground track in metres from the pad
- **You see:** a top view: the track in metres east and north of the first fix, with range rings, the landing point, and the distance and compass bearing from the pad. No map, no tiles, no latitude or longitude on the screen unless you ask for it.
- **Needs:** GPS records in the log (the format has them).
- **Honest?** For the descent and the landing, yes: a few metres. For the ascent, mostly no: with about one fix per second and a boost of 10 g or more, most receivers lose lock or lag. The view draws the ascent part as "no fix" when the log says so.
- **Effort:** S.
- **Unlocked by:** Flight 1 + GPS.

### Wind estimate from descent drift
- **You see:** wind speed and direction for each layer of the descent, as arrows beside the altitude plot, and one average.
- **Needs:** GPS fixes under the parachute, and barometer altitude.
- **Honest?** Yes, as a layer average. Under a parachute the rocket moves with the air to within about 1 m/s. Layers thinner than a few fixes are noise. The swing of the rocket under the parachute adds a ripple that must be averaged out.
- **Effort:** S.
- **Unlocked by:** Flight 1 + GPS.

### Recovery walk-back
- **You see:** after a download, or from the last radio packet: "Landed 212 m from the pad, bearing 075". A large arrow view for a phone.
- **Needs:** the last GPS fix. A compass is not in the laptop: the bearing is a number that you follow with a phone compass.
- **Honest?** Yes when the last fix is from the ground. If the last fix is from the air, the page gives a predicted point and a circle of doubt (see Field mode).
- **Effort:** S.
- **Unlocked by:** Flight 1 + GPS.

## 1.3 What the rocket did

### Motor dyno
- **You see:** a thrust curve of the motor that flew, over the certified curve: peak thrust, burn time, total impulse. Motors of the same type and different lots side by side.
- **Needs:** axial acceleration in boost, the lift-off mass weighed on a scale, and the propellant mass from the motor's certification data. Certified curves entered by the user.
- **Honest?** Mostly. The accelerometer measures (thrust minus drag) divided by mass, directly and without knowing the attitude. Mass changes during the burn (modelled from the propellant mass), and drag must be added back (from the drag fit below; it is small at low speed). Expect total impulse to a few percent if the mass is weighed to a gram. A motor with an ignition spike faster than 100 Hz needs the high-rate capture of the next board. Two more limits: thrust below the rocket's weight, before it moves, is not visible, because the pad still holds the rocket; and friction on the launch rod is counted as lost thrust.
- **Effort:** M.
- **Unlocked by:** Flight 1. Lot comparison: Flight 2.

### Drag coefficient from coast
- **You see:** drag coefficient against speed for the coast phase, with a band, and one fitted value.
- **Needs:** axial acceleration in coast (in coast the accelerometer reads drag divided by mass, nothing else), speed, air density from pad pressure and the entered air temperature, the mass after burnout, the reference area from the vehicle profile.
- **Honest?** For the first seconds of coast, yes. Drag falls with the square of speed, so near apogee the signal is below the sensor noise and the fit stops there. The value includes the launch lugs, the camera pod and any wobble: it is the drag of this flight, not of the bare shape.
- **Effort:** M.
- **Unlocked by:** Flight 1.

### Predict the next flight
- **You see:** "With the measured drag and this motor's measured impulse, the next flight on motor X at mass Y reaches 365 m, plus or minus 20 m." After that flight: prediction against result, and a chart of how the prediction error shrinks from flight to flight.
- **Needs:** the two fits above, a small vertical flight model in the page (the generator has one), and motor data entered by the user.
- **Honest?** Yes if the band is shown, and if wind and launch angle are named as not modelled.
- **Effort:** M.
- **Unlocked by:** Flight 1 gives the first prediction. Flight 2 tests it.

### Flight behaviour
- **You see:** five small panels.
  - *Roll rate against speed.* A straight line means canted fins; its slope is the effective cant angle.
  - *Weathercocking.* Tilt from vertical in the first second after the rod, in degrees, and how fast it settled.
  - *Coning.* The pitch and yaw wobble in coast: frequency, size, and whether it damps.
  - *Shocks.* Ejection and landing: peak, duration, and "sensor at the end of its range" when that is the case.
  - *Under the parachute.* Descent rate against altitude, swing period and angle, spin.
- **Needs:** the 100 Hz log and the attitude estimate. Fin geometry from the vehicle profile for the cant angle.
- **Honest?** Roll rate, wobble frequency and descent rate: yes. Tilt in the first seconds: yes, to a few degrees, because gyro drift is small over seconds; it depends on a still pad before launch. The direction of the tilt is relative to how the rocket stood on the pad, since there is no compass. Shock peaks: only a lower limit, because 100 Hz misses the top of a shock that lasts a few milliseconds. Above about 5.5 turns per second the gyro is at the end of its range.
- **Effort:** M for all five; each is S alone.
- **Unlocked by:** Flight 1.

### Stability from the wobble
- **You see:** the measured pitch frequency after the rocket leaves the rod, against the frequency that the design predicts, as a check of the stability margin in flight.
- **Needs:** a clear wobble in the gyro data, the speed at that moment, and the rocket's pitch inertia (measured with a string pendulum, or from the model).
- **Honest?** Only on a flight that wobbles enough to measure. A straight flight gives no answer, which the panel says.
- **Effort:** M.
- **Unlocked by:** Flight 1, if it weathercocks.

### Ejection delay adviser
- **You see:** speed and altitude at ejection for each flight, and the delay that would have put ejection at apogee.
- **Needs:** the events that the analysis already finds.
- **Honest?** Yes for timing. Motor delays vary from motor to motor, so one flight is one sample. The choice of motor stays with the flier and the motor maker's recommendations.
- **Effort:** S.
- **Unlocked by:** Flight 1.

## 2.0 See it

### Onboard video synced to the plots
- **You see:** the video beside the plots. Scrubbing either one moves the other. Events are marked on the video timeline.
- **Needs:** the camera file, opened locally and never uploaded. The camera has no time code, so sync uses anchors: first motion and the ejection jolt are visible in both. Two anchors also correct the camera's clock rate. If the camera records sound, the page finds the ignition and ejection sounds by itself.
- **Honest?** Sync to about one frame at the anchors. Between them it depends on the camera's frame timing, which is unknown until measured.
- **Effort:** M.
- **Unlocked by:** Flight 1 + video.

### Flight reconstruction in 3D
- **You see:** the flight path in 3D, with the rocket flying along it in its measured attitude. Chase camera, pad camera and free camera. The path gets wider where it is less sure.
- **Needs:** barometer and accelerometer fusion for the vertical; attitude and acceleration for the sideways motion in ascent; GPS for the descent and the landing point.
- **Honest?** Vertical: yes. Sideways in ascent: an estimate. It comes from integrating acceleration twice through an attitude that drifts, so it is good for seconds and wrong by metres soon after. The landing point from GPS pulls the path back. Without GPS records the view is a vertical line with attitude, and says so.
- **Effort:** L.
- **Unlocked by:** Flight 1 (vertical), Flight 1 + GPS (full).

### Telemetry burned into the video
- **You see:** the onboard video with altitude, speed, acceleration and the flight state drawn over it, exported as a new file. A vertical crop for phone clips.
- **Needs:** video sync, and video encoding on the user's machine (the browser's encoder, or a local tool that the helper starts).
- **Honest?** Yes: it draws the same numbers as the plots, with the same "not known" states.
- **Effort:** M after video sync.
- **Unlocked by:** Flight 1 + video.

### Roll-stabilised video
- **You see:** the onboard video with the spin taken out, so the ground stops turning.
- **Needs:** the roll angle from the gyro, and a camera that looks along the rocket's long axis. The picture is turned about its centre and cropped to a circle or a smaller frame.
- **Honest?** For a camera that looks along the axis, yes; the roll angle from the gyro is good over one flight. For a camera that looks sideways, a turn of the picture cannot do it.
- **Effort:** M after video sync.
- **Unlocked by:** Flight 1 + video.

## 2.1 Field

### Field mode
- **You see:** during the flight: state, altitude and the last position from the radio. During the descent: a predicted landing point with a circle of doubt that shrinks. After landing: distance and bearing to walk.
- **Needs:** a ground receiver board that passes LoRa packets to USB as checksummed lines (a new line type in the USB protocol), and packets that hold position, altitude and state. The landing prediction uses the drift measured so far and the descent rate.
- **Honest?** Position at one packet per second or slower: yes. The radio often loses the rocket near the ground, so the last packet is from the air; the prediction covers the gap. A phone in the field would need the page served to it over a network, which today's helper refuses on purpose. That is a decision, not a detail.
- **Built:** the receiver line type (`L` in the USB protocol) and the Radio panel in the Live view: packets and losses, flight state, self-test, battery, signal, and the last position with its age, from the frames the receiver accepted.
- **Left:** the landing prediction with its circle of doubt, distance and bearing to walk, and a test with real hardware.
- **Effort:** L (it includes receiver firmware).
- **Unlocked by:** Radio.

### Pad board
- **You see:** a go / no-go board before launch: battery, GPS fix and satellites, sensors alive, log space, flight state, pad pressure steady, radio signal. A preflight checklist with a time stamp per step. Wind is typed in from a hand meter.
- **Needs:** a self-test packet from the flight computer over the radio or USB.
- **Honest?** It shows what the flight computer reports. A green board means the electronics answered. It does not mean the flight is safe: the range safety rules and the launch officer decide that.
- **Built:** the flight computer panel in the Live view, fed over USB by the status lines `P` and `Q` (and `T`, `W`): flight state, log state, free flash, arm check, the self-test with the failed checks by name, and the last warning. The Radio panel shows the self-test and go flag from the radio packets.
- **Left:** the go / no-go board as one view, pad pressure steady, the timed checklist, wind typed in, and a test with real hardware.
- **Effort:** M.
- **Unlocked by:** Radio (or USB on the pad for a first version).

## 2.2 Logbook and sharing

### Logbook
- **You see:** every flight in a list: date, motor, mass, apogee, notes, the parts that flew. Any two flights overlaid, the older one as a ghost in the plots and in the 3D view.
- **Needs:** a local folder of logs with one small index file. No server, no account.
- **Honest?** Yes. Overlay aligns at launch detection, and says by how much that can be off.
- **Effort:** M.
- **Unlocked by:** Bench (two synthetic flights), useful from Flight 2.

### Shareable single-file report
- **You see:** one HTML file that holds the flight and the viewer. It opens anywhere, offline.
- **Needs:** an exporter that puts the data inside the page.
- **Honest?** The default removes location: GPS records are dropped, and the ground track is kept only as metres from the pad, or dropped too. The export shows a list of what is in the file before it writes it. Time of day is removed as well.
- **Effort:** M.
- **Unlocked by:** Bench.

### Exhibit mode
- **You see:** a full-screen loop for a club table or a classroom: the flight plays, the camera moves, the numbers are large, no controls.
- **Needs:** the replay and, later, the 3D path.
- **Honest?** It carries the "synthetic" badge when the data is synthetic.
- **Effort:** S.
- **Unlocked by:** Bench.

## 3.0 Other people's rockets

### Vehicle profiles and an axis wizard
- **You see:** a profile editor: sensor scales, airframe size for the 3D model, mass. A wizard finds the sensor-to-rocket axis mapping: stand the rocket nose up, then lay it on a marked side.
- **Needs:** a schema for the profile file that exists today.
- **Honest?** Yes. The wizard refuses a mapping that is not a rotation.
- **Built:** the profile file (`web/vehicles/`) with sensor scales and the axis mapping, read by the helper and the page, which both refuse a mapping that is not a rotation (determinant +1, to within 1e-9).
- **Left:** the schema, the editor and the axis wizard.
- **Effort:** M.
- **Unlocked by:** Bench.

### Import any flight computer's CSV
- **You see:** open a CSV from another altimeter or flight computer, map its columns once, and get the same replay.
- **Needs:** a column mapper with units. Features switch off when their inputs are missing (no gyro: no attitude).
- **Honest?** Each view says which inputs it has.
- **Effort:** M.
- **Unlocked by:** Bench.

### The page talks to the board without the helper
- **You see:** "Connect" in the browser, no Python.
- **Needs:** the browser's serial interface.
- **Honest?** There is a hard limit: that interface does not give the page a board's serial number, only its maker and product numbers. The rule "open only boards on the user's list, matched by serial" cannot be kept that way. It stays out unless that rule is given up for it.
- **Effort:** M.
- **Unlocked by:** Bench.

### Formula channels
- **You see:** type a formula (`0.5 * rho * v^2`) and get a new plot, saved with the vehicle profile.
- **Needs:** a small safe expression parser. No `eval`.
- **Honest?** The plot is marked "user formula".
- **Effort:** S to M.
- **Unlocked by:** Bench.

## 4.0 Bigger bets, further down the road

These go past a viewer for one flight computer. Each says what was found when it was looked up (December 2026); check again before building. Status is one of: **planned** (wanted, after the versions above), **to explore** (worth a study first), **parked** (kept as an idea; today's hardware cannot do it).

### One open flight file for every flight computer
- **Status:** planned. The other bets below stand on it.
- **You see:** open a flight from any common altimeter or flight computer and get the same replay, comparison and sharing. One documented, neutral file holds it afterwards.
- **Needs:** the log format of this repository as the neutral file, and one importer per vendor export (this grows from "Import any flight computer's CSV" above). Sample files from owners of each device.
- **Honest?** Yes, per input: a barometer-only altimeter gives altitude and speed, and every view that needs a gyro switches off. Vendor formats change, so each importer names the firmware versions it was tested with.
- **Why it is open:** the phone and desktop programs that were found each serve their maker's own hardware.
- **Effort:** M, then S for each new device.
- **Unlocked by:** Bench, with sample files.

### Close the simulation loop
- **Status:** planned.
- **You see:** after a flight, the simulation and the flight side by side, then one step: "fit". The drag coefficient and the motor's delivered impulse are fitted to the flight, and the corrected values are written back in the form a simulator reads, so the next simulation starts from measured values, not from guesses. A chart shows prediction error shrinking from flight to flight.
- **Needs:** "Simulation prediction over the real flight", "Drag coefficient from coast", "Motor dyno" and "Predict the next flight" above. A writer for a simulator's override values (drag coefficient, mass, motor file).
- **Honest?** Yes for drag and impulse, with bands. One flight cannot separate everything: a wrong mass and a wrong drag can look alike, so the mass must be weighed. Wind and launch angle stay outside the fit.
- **Why it is open:** the common free simulator lists the import of real altimeter data as planned, not done; course material was found that does the comparison by hand in a numerics package.
- **Effort:** M after its four parts.
- **Unlocked by:** Flight 1; proven by Flight 2.

### Every flight is a static test: a shared motor data set
- **Status:** planned.
- **You see:** for a motor type: thrust curves, burn times, delivered impulse and, above all, real ejection delays, measured in flight by many fliers, by production lot. "This delay is printed as 5 s; 41 flights measured 4.1 to 6.3 s."
- **Needs:** the motor dyno, a weighed lift-off mass per flight, and the motor's lot code typed in. A sharing path that keeps the viewer offline: the viewer writes one small file with no location, no time of day and no names, and the flier submits it to a public data set by hand.
- **Honest?** Each entry carries its own uncertainty (mass, drag correction, sample rate), and entries without a weighed mass are marked. Ejection delay needs no mass at all: it is a time between two events, which is why it is the strongest part.
- **Why it is open:** thrust from flight data is taught as a hand exercise against the public certification curves. One paper argues that ripples in some published static curves come from the test stand, because flight accelerometers do not show them. No published data set of measured delays was found.
- **Effort:** M for the tool. The data set grows with its users.
- **Unlocked by:** Flight 1 for the first entry.

### Flight-test envelope for printed airframes
- **Status:** planned; waits for the next board.
- **You see:** a vibration spectrum against airspeed for each flight, with the fin and body modes tracked from flight to flight, the way a flight-test programme opens an envelope: "the fin mode drops and its damping falls above 80 m/s: do not fly faster on these fins."
- **Needs:** acceleration captured at 1 kHz or more around boost and coast (the high-rate capture of the next board revision), and a tap test on the bench to find each mode first.
- **Honest?** Not with today's 100 Hz log: it sees nothing above 50 Hz. With high-rate capture, mode frequencies are measured well; damping trends are harder and need several flights. One sensor in the nose sees fin motion only through the body.
- **Why it matters:** the stiffness of a printed fin depends on material, print direction and temperature, and it is the least known number of a printed rocket.
- **Effort:** L.
- **Unlocked by:** Next board.

### Sound as a ranging instrument
- **Status:** to explore.
- **You see:** a phone on the ground records the flight. The ejection charge is heard later than the log says it fired; the delay times the speed of sound is the distance to the rocket at that moment. Three phones give a position. The same recording gives ignition and burnout times from outside the rocket.
- **Needs:** log time tied to world time (the GPS time pulse), phone recordings with known start times, the air temperature for the speed of sound.
- **Honest?** To be found out. A clock error of 30 ms is about 10 m of range, and phone audio timestamps may be worse than that. Wind bends and shifts sound. A first study: clap tests at known distances with the phones that would be used.
- **Why it is open:** no acoustic tracking tool for model rockets was found.
- **Effort:** S for the study, M for the feature.
- **Unlocked by:** Bench (clap tests), then Flight 1 + GPS.

### The camera as a sensor
- **Status:** parked. The onboard camera flown today does not give a usable horizon.
- **You see:** the horizon and the sun in the onboard video become an absolute attitude reference. Gyro drift and the missing compass are corrected with no new sensor.
- **Needs:** a camera whose view holds the horizon for most of the flight, its lens calibration, and video sync.
- **Honest?** Only in frames where the horizon is visible and sharp. It is published work for spinning sounding rockets; no amateur tool that joins a video horizon with gyro data was found.
- **Effort:** L.
- **Unlocked by:** a different camera, then Flight 1 + video.

## What a next board revision would add

These are the things that today's board cannot give, at any effort in software.

| Addition | What it unlocks | Limits |
|---|---|---|
| Magnetometer | true heading; attitude that recovers in flight after a restart; the direction of weathercocking and of the spin under the parachute | needs calibration in the finished rocket: the battery and wiring shift it |
| High-rate capture (IMU buffer at 1 kHz or more around events) | real shock peaks at ejection and landing; the ignition transient for the motor dyno; vibration spectrum | storage and download time grow; capture only around events |
| IMU interrupt lines | sample timing without polling jitter; wake on launch | two pins |
| GPS at 5 or 10 fixes per second, with the time pulse logged | a usable ascent track when the receiver keeps lock; log time tied to world time, so ground cameras sync | lock under boost is still not certain |
| A sync mark for the camera | a light in the camera's view, or a coded beep, at times that the log records: video sync with no manual anchors | needs a camera that sees the light or records sound |
| A second pressure reading or a better static port | shows pressure errors inside the bay at ejection and at speed | space in the bay |
| Battery current | power budget per flight phase; shows a weak cell before it causes a restart | one more channel |

## Not planned

- **Cloud accounts, uploads, maps from a tile server.** The viewer stays local and offline.
- **Anything that controls the rocket.** This is a viewer. It sends no command that changes a flight.
- **Position from the IMU alone.** Double integration of a small IMU drifts by metres in seconds. The views that use it say so and lean on the barometer and GPS.
