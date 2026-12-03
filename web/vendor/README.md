# Vendored libraries

The page loads nothing from the internet. These files are copied, unchanged except where noted, from npm packages.

| Files | Package | Version | Licence |
|---|---|---|---|
| `three/three.module.min.js`, `three/three.core.min.js`, `three/addons/controls/OrbitControls.js` | `three` | 0.180.0 | MIT (`three/LICENSE`) |
| `fonts/inter-latin-*.woff2` | `@fontsource/inter` | 5.2.8 | SIL OFL 1.1 (`fonts/LICENSE-inter.txt`) |
| `fonts/jetbrains-mono-latin-*.woff2` | `@fontsource/jetbrains-mono` | 5.x | SIL OFL 1.1 (`fonts/LICENSE-jetbrains-mono.txt`) |
| `fonts/orbitron-latin-*.woff2` | `@fontsource/orbitron` | 5.3.0 | SIL OFL 1.1 (`fonts/LICENSE-orbitron.txt`) |

One line of `three/addons/controls/OrbitControls.js` is changed: it imports `../../three.module.min.js` instead of the bare name `three`, so the page needs no import map and no build step.

To update a library: run `npm pack <package>@<version> --ignore-scripts` in a scratch folder, unpack the archive, and copy the same files.
