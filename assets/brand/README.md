# Brand assets

`icon.svg` is the master. It is the shield outline, stroke `#70BDD8` (20 units, round joins), on a transparent 200×200 canvas. Every PNG is rendered from it by `build.py`. To change any of them, edit the SVG and re-run the script (setup instructions are at the top of `build.py`), then commit the results.

| File | Size | Used by |
|---|---|---|
| `app/secure_alarm_companion/icon.png` | 128×128, transparent | Home Assistant app store |
| `app/secure_alarm_companion/logo.png` | 250×100, transparent | Home Assistant app store page |
| `custom_components/secure_alarm_companion/brand/icon.png` | 256×256, transparent | Integration icon (Home Assistant 2026.3+) |
| `custom_components/secure_alarm_companion/brand/icon@2x.png` | 512×512, transparent | Integration icon, high-DPI |
| `assets/brand/ios-icon-1024.png` | 1024×1024, white, opaque | iOS app icon (copy into the asset catalog when the app exists) |

The logo's wordmark (`#64757E`) uses a system sans-serif font, so a re-render on another machine can differ slightly.
