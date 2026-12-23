<p align="center">
  <img src="docs/images/icon.png" alt="CS Clipper" width="112" />
</p>

<h1 align="center">CS Clipper</h1>

<p align="center">
  Your best Counter-Strike 2 moments, found in the demo and cut into clips.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Counter--Strike%202-Demos-FF7A1A?style=flat-square" alt="Counter-Strike 2 demos" />
  <img src="https://img.shields.io/badge/macOS%20%7C%20Linux%20%7C%20Windows-34D399?style=flat-square" alt="Runs on macOS, Linux and Windows" />
  <img src="https://img.shields.io/badge/Python-3.11%E2%80%933.14-3776AB?style=flat-square" alt="Python 3.11 to 3.14" />
  <a href="https://github.com/astritzeqiri/cs-clipper/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/astritzeqiri/cs-clipper/ci.yml?branch=main&style=flat-square&label=CI" alt="CI status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" alt="MIT license" /></a>
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#your-first-clips">First clips</a> ·
  <a href="docs/guide.md">Guide</a>
</p>

Point CS Clipper at your FACEIT demos and it finds the aces, clutches, multi-kills and other moments worth keeping, for **any player in the match**. Pick the ones you like and get a video file for each, from a web dashboard or the command line. Everything runs on your own computer.

**A demo is not a video.** A `.dem` file records what happened in the match, not the picture. CS Clipper reads it to find *when* the highlights happen, then gets the footage in one of two ways:

| | You need | Works on |
|---|---|---|
| **Cut from a recording** | A video of the match, for example from OBS | macOS, Linux, Windows |
| **Render in CS2** | CS2 and [HLAE](https://github.com/advancedfx/advancedfx), no recording | Windows |

## Features

- **Highlights found for you** — aces, clutches, multi-kills, entry frags, no-scopes, wallbangs, smoke kills and headshot streaks, each with a score.
- **Any player** — yourself, a teammate or an opponent. Switching is instant, because each demo is read only once.
- **Clean cuts** — time between kills is trimmed, so a 2K with kills 50 seconds apart becomes a clip of about 10 seconds.
- **Clip gallery** — watch, download and delete your clips, by match and by player.
- **FACEIT matches** — list your recent matches and upload a demo from any device on your network.
- **Your scoring** — change how much each kind of highlight counts.

## Screenshots

<p align="center">
  <img src="screenshots/match.webp" alt="Match page with the score and both teams' players, showing kills, damage, headshots and highlight count" width="100%" />
  <br />
  <sub><b>Match</b>: pick any players from either team.</sub>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="screenshots/highlights.webp" alt="List of highlights with type, description, round, time, length and score" />
      <br />
      <sub><b>Highlights</b>: best first, filtered by type.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="screenshots/demos.webp" alt="List of demos with map, score, top fraggers, size and number of highlights" />
      <br />
      <sub><b>Demos</b>: everything in your demos folder.</sub>
    </td>
  </tr>
</table>

<sub>The screenshots show sample data.</sub>

## Installation

You'll need [uv](https://docs.astral.sh/uv/), Node.js 22.12 or newer, and [ffmpeg](https://ffmpeg.org/download.html) on your `PATH`.

```bash
git clone https://github.com/astritzeqiri/cs-clipper.git
cd cs-clipper
make install
make serve
```

Then open <http://127.0.0.1:8765>.

<details>
<summary>Windows, or without <code>make</code></summary>

```powershell
uv sync
npm --prefix web install
npm --prefix web run build
uv run clipper serve
```

</details>

## Your first clips

1. In **Settings**, enter the full paths of your demos, recordings and output folders. Add your SteamID64 to be preselected in every match.
2. On FACEIT, open a match room, choose **Watch demo** and save the file in your demos folder.
3. In **Demos**, choose **Rescan folder**, tick the demo and choose **Analyze selected**.
4. Open the match, pick players and tick the highlights you want.
5. Under **Make clips**, cut them from a recording or render them in CS2. For a recording, enter the time in the video when round 1 goes live, once per match.

No footage yet? `uv run clipper placeholder 1` makes a stand-in video for demo 1, with the match clock, score and kill feed.

The same steps work from the terminal:

```bash
uv run clipper scan
uv run clipper analyze 1 --all
uv run clipper cut 1 -r /path/to/match.mp4 --round1-at 1:46.4 --top 5
```

The [guide](docs/guide.md) covers every setting, the FACEIT API key, all commands and how highlights are scored.

## Good to know

- **Demos expire on FACEIT**, usually after a few weeks, so save the ones you care about.
- **Automatic demo downloads need FACEIT's approval.** A normal API key lists your matches; [downloading them](docs/guide.md#getting-a-faceit-api-key) takes a separate token.
- **Close CS2 and FACEIT before rendering.** Rendering starts CS2 in insecure mode for local playback, and refuses to run while either is open. See the [recorder README](recorder/README.md).

## Security

CS Clipper has no login and listens only on your own computer. `clipper serve --lan` opens it to your network, where others can browse, upload, cut and delete clips; rendering and settings stay limited to your PC unless you allow more. Never expose it to the internet. See [network access](docs/guide.md#on-your-local-network), and [SECURITY.md](SECURITY.md) to report a vulnerability.

## Development

```bash
make dev     # API and web app with live reload, on http://127.0.0.1:5173
make test
```

See the [project layout](docs/guide.md#project-layout), the [changelog](CHANGELOG.md) for what's new, or the [project page](https://astrit.dev/cs-clipper/).

## License

[MIT](LICENSE). This is an unofficial community project, not affiliated with Valve, FACEIT or HLAE.
