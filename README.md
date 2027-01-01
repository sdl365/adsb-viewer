# ADS-B Viewer

A desktop app that shows live aircraft around your location on a map, using the public
adsb.fi and adsb.lol feeds. No API key is needed.

- Altitude colours, labels and range rings
- Optional NOAA weather radar overlay (continental US)
- Optional aircraft from your own receivers (PiAware, dump1090, readsb, tar1090)

## Download

Get `ADS-B-Viewer-v1.5.zip` from the Releases page. It holds everything in one folder,
for both Windows and Linux. Extract the whole zip before running anything.

**Windows 10 or 11, 64-bit:** double-click `ADS-B Viewer.exe`. Nothing else to install.

**Linux (Debian, Ubuntu, Mint):**

    sudo apt install python3-pyqt5
    python3 app/adsb_viewer.py

The first time, enter your location in the Settings window and click Save.

## Run from this repository

    sudo apt install python3-pyqt5
    python3 adsb_viewer.py

See [CHANGELOG.md](CHANGELOG.md) for what changed in each version.
