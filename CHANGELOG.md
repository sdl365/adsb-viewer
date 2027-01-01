# ADS-B Viewer – Changelog

The version number lives in `VERSION` near the top of `adsb_viewer.py` and is shown in
the window's title bar. For each new release: raise `VERSION`, then add an entry at the
top of this file describing what changed.

## v1.5 – 2027-01-01
- New "Data sources" panel on the map, switched on or off with the "Sources" toolbar box.
  It lists every online service and receiver, and shows which are in use, how many
  aircraft each reports in range, how old the data is, which are on standby, and why
  any have failed.

## v1.4 – 2026-12-30
- Optional: add aircraft from your own receivers (PiAware, ADS-B Exchange image,
  dump1090 / readsb / tar1090) on the local network. Settings → Aircraft data →
  "Online services plus my receivers".
- List several receivers (default: piaware.local, adsbexchange.local); the first that
  answers on the current network is used, and it looks again every minute if none do.
- The online services are always used too, so a location far from your receivers
  still shows every aircraft. Where both report a plane, the fresher position wins and
  registration/type come from the online data.
- "Test" button in Settings shows which receivers answer and how many aircraft each tracks.

## v1.3 – 2026-12-30
- Weather radar now comes from NOAA MRMS (National Weather Service), a
  quality-controlled mosaic: no clutter/clear-air speckle, no seams between radars,
  and updates every 2 minutes (was 5).
- Radar colour key updated to match the MRMS colour scale.
- Version number shown in the window title bar.
- Airplane icon for the window and taskbar.

## v1.2 – 2026-12-30
- Weather radar overlay (continental US), switched on with the "Radar" toolbar box
  or in Settings.
- Weather radar colour key, shown while radar is on.

## v1.1 – 2026-12-30
- Address search falls back to the US Census Bureau geocoder when OpenStreetMap
  can't find an address.

## v1.0 – 2026-12-28
- First release: live aircraft around your location on a map, with altitude
  colours, labels, and Windows package.
