# RetroAmp

A tiny, always-on-top mini player for **Spotify on Windows** that wears classic **Winamp 2.x skins** (`.wsz`).
It can run as a classic-sized player window or as a slim strip that sits right on the Windows taskbar.

No Spotify login, developer account or API key is needed. RetroAmp reads and controls whatever the
Spotify desktop app is playing through Windows' own media controls.

## Features

- **Classic skins**: loads any Winamp 2.x-style `.wsz` skin, including older skins with quirky,
  truncated RLE bitmaps that most image libraries reject.
- **Now playing**: scrolling artist and title, elapsed or remaining time (click the timer), play state,
  position bar.
- **Controls**: previous, play, pause, stop, next, seek, shuffle and repeat, all sent to Spotify.
- **Spectrum analyser and oscilloscope**: live visualisation of the PC's audio output (WASAPI loopback),
  drawn in the skin's own colours.
- **Spotify volume**: the volume slider and mouse wheel set Spotify's own mixer volume, not the whole PC's.
- **Taskbar mode**: a two-row strip made from the skin's windowshade bars, overlaid on the taskbar next
  to the tray.
  - It sizes itself to the taskbar and keeps clear of your app icons as they come and go.
  - It stays above the taskbar and hides automatically when a video or game goes full screen.
  - Choose Full, Compact or Mini width, a smooth or pixel-exact look, and the text size.
- **Sizes and opacity**: 0.75x to 3x for the main window, adjustable transparency, always-on-top toggle.
- **Icon from the skin**: the app icon is taken from the current skin's logo badge.

## Requirements

- Windows 10 or 11
- The Spotify **desktop** app (RetroAmp follows Spotify first and falls back to any other app using
  Windows media controls)
- Python 3.12+ to run from source or build the exe

## Download

Grab `RetroAmp.exe` from the [latest release](https://github.com/neilsandiford1/retroamp/releases/latest).
It's a single file with nothing to install. On first run it asks you to choose a classic `.wsz` skin,
because none are included. Windows SmartScreen may warn about an unrecognised app, because the exe
isn't code-signed.

## Run from source

```powershell
git clone https://github.com/neilsandiford1/retroamp.git
cd retroamp
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe retroamp.py
```

On first run RetroAmp asks you to pick a classic skin, because **none are included** in this
repository (they are third-party artwork). Download one, for example from the
[Winamp Skin Museum](https://skins.webamp.org/), or put your own `.wsz` files in the `skins` folder.

### Build a standalone exe

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

This creates `RetroAmp.exe`, a single file with no console window. The skins in `skins\` are bundled
into it, and its icon is made from the first skin's logo. With no skins present it uses RetroAmp's
own icon instead. That's how the release build is made.

## Using it

| Action | How |
|---|---|
| Move the window | Drag anywhere that isn't a control |
| Menu (skins, size, opacity, visualisation, taskbar options) | Right-click |
| Elapsed or remaining time | Click the timer |
| Spectrum, oscilloscope or off | Click the visualiser |
| Volume | Volume slider, mouse wheel, or Up/Down keys |
| Play/pause, previous, next | Buttons, or Space / Left / Right when the window has focus |
| 1x or 1.5x size | Double-click the title bar |
| Taskbar mode on or off | Windowshade button (middle of the three top-right buttons), or the menu |
| Open Spotify | Eject button, or double-click the title in taskbar mode |

Settings are saved to `%APPDATA%\RetroAmp\config.json`.

## How it works

- **Track info and control**: the Windows media session API
  (`GlobalSystemMediaTransportControlsSessionManager`) through
  [PyWinRT](https://github.com/pywinrt/pywinrt).
- **Visualiser**: WASAPI loopback capture of the default output device through
  [PyAudioWPatch](https://github.com/s0d3s/PyAudioWPatch), then an FFT with NumPy into 19 log-spaced bands.
- **Spotify volume**: the per-app mixer session through [pycaw](https://github.com/AndreMiras/pycaw).
- **Taskbar mode**: finds the tray and the taskbar's app buttons with UI Automation and keeps a
  topmost tool window over the gap between them.
- **Drawing**: Pillow composites the skin's sprites each frame and Tkinter shows the result. Taskbar
  mode can upscale with Scale2x and redraw buttons as anti-aliased vector shapes.

## Limitations

- The kbps and kHz readouts are fixed at 320 and 44, because Spotify doesn't expose the real stream
  format.
- The visualiser reacts to everything the PC plays, not just Spotify.
- The balance slider and the EQ and PL buttons are decorative. There's no playlist or search.
- Windowshade mode in the classic window isn't implemented. Taskbar mode uses the shade bars instead.

## Disclaimer

RetroAmp is an independent hobby project. It isn't affiliated with or endorsed by Winamp, Nullsoft,
Radionomy, Llama Group or Spotify. "Winamp" and "Spotify" are trademarks of their respective owners
and are used here only to describe compatibility.

## Licence

[MIT](LICENSE)
