#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="LiveSub"
BUNDLE_ID="com.ivan.LiveSub"
BUILD_CONFIG="${1:-release}"
DIST_DIR="$ROOT_DIR/dist"
APP_BUNDLE="$DIST_DIR/$APP_NAME.app"
CONTENTS_DIR="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"

cd "$ROOT_DIR"

echo "==> Building $APP_NAME ($BUILD_CONFIG)..."
swift build -c "$BUILD_CONFIG"

BIN_PATH="$(swift build -c "$BUILD_CONFIG" --show-bin-path)/$APP_NAME"
if [[ ! -x "$BIN_PATH" ]]; then
  echo "Error: compiled binary not found at $BIN_PATH" >&2
  exit 1
fi

echo "==> Generating macOS app icon..."
ICONSET_DIR="$ROOT_DIR/.build/AppIcon.iconset"
rm -rf "$ICONSET_DIR"
mkdir -p "$ICONSET_DIR"

swift - <<'SWIFT' "$ICONSET_DIR"
import AppKit
import CoreGraphics
import Foundation

let iconsetPath = CommandLine.arguments[1]
let sizes: [(Int, String)] = [
    (16, "icon_16x16.png"),
    (32, "icon_16x16@2x.png"),
    (32, "icon_32x32.png"),
    (64, "icon_32x32@2x.png"),
    (128, "icon_128x128.png"),
    (256, "icon_128x128@2x.png"),
    (256, "icon_256x256.png"),
    (512, "icon_256x256@2x.png"),
    (512, "icon_512x512.png"),
    (1024, "icon_512x512@2x.png")
]

func renderIcon(size: Int) -> Data? {
    let s = CGFloat(size)
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: size,
        pixelsHigh: size,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else { return nil }

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    guard let ctx = NSGraphicsContext.current?.cgContext else {
        NSGraphicsContext.restoreGraphicsState()
        return nil
    }

    let inset = s * 0.08
    let rect = CGRect(x: inset, y: inset, width: s - inset * 2, height: s - inset * 2)
    let corner = s * 0.22
    let bgPath = CGPath(roundedRect: rect, cornerWidth: corner, cornerHeight: corner, transform: nil)

    ctx.saveGState()
    ctx.addPath(bgPath)
    ctx.clip()

    let colorSpace = CGColorSpaceCreateDeviceRGB()
    let colors = [
        CGColor(red: 0.06, green: 0.14, blue: 0.26, alpha: 1.0),
        CGColor(red: 0.05, green: 0.38, blue: 0.48, alpha: 1.0),
        CGColor(red: 0.09, green: 0.58, blue: 0.56, alpha: 1.0)
    ] as CFArray
    if let gradient = CGGradient(colorsSpace: colorSpace, colors: colors, locations: [0.0, 0.55, 1.0]) {
        ctx.drawLinearGradient(
            gradient,
            start: CGPoint(x: rect.minX, y: rect.maxY),
            end: CGPoint(x: rect.maxX, y: rect.minY),
            options: []
        )
    }
    ctx.restoreGState()

    // Subtle border
    ctx.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.22))
    ctx.setLineWidth(max(1.0, s * 0.015))
    ctx.addPath(bgPath)
    ctx.strokePath()

    // Draw two stylized subtitle bars + audio wave bars
    let barColor1 = CGColor(red: 0.45, green: 0.94, blue: 1.0, alpha: 0.96)
    let barColor2 = CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 0.94)
    let barColor3 = CGColor(red: 0.55, green: 0.98, blue: 0.78, alpha: 0.85)

    // Top wave bars
    let waveHeights: [CGFloat] = [0.11, 0.20, 0.28, 0.18, 0.24, 0.14]
    let waveW = s * 0.048
    let waveGap = s * 0.036
    let totalWaveW = CGFloat(waveHeights.count) * waveW + CGFloat(waveHeights.count - 1) * waveGap
    let startX = (s - totalWaveW) / 2.0
    let waveMidY = s * 0.64

    ctx.setFillColor(barColor1)
    for (idx, hFactor) in waveHeights.enumerated() {
        let h = s * hFactor
        let x = startX + CGFloat(idx) * (waveW + waveGap)
        let r = CGRect(x: x, y: waveMidY - h / 2.0, width: waveW, height: h)
        let p = CGPath(roundedRect: r, cornerWidth: waveW / 2, cornerHeight: waveW / 2, transform: nil)
        ctx.addPath(p)
        ctx.fillPath()
    }

    // Subtitle line 1 (translated primary)
    let line1 = CGRect(x: s * 0.22, y: s * 0.34, width: s * 0.56, height: s * 0.075)
    ctx.setFillColor(barColor2)
    ctx.addPath(CGPath(roundedRect: line1, cornerWidth: s * 0.037, cornerHeight: s * 0.037, transform: nil))
    ctx.fillPath()

    // Subtitle line 2 (secondary original)
    let line2 = CGRect(x: s * 0.28, y: s * 0.22, width: s * 0.44, height: s * 0.055)
    ctx.setFillColor(barColor3)
    ctx.addPath(CGPath(roundedRect: line2, cornerWidth: s * 0.027, cornerHeight: s * 0.027, transform: nil))
    ctx.fillPath()

    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])
}

for (sz, filename) in sizes {
    if let data = renderIcon(size: sz) {
        let out = URL(fileURLWithPath: iconsetPath).appendingPathComponent(filename)
        try? data.write(to: out)
    }
}
SWIFT

echo "==> Assembling $APP_BUNDLE..."
rm -rf "$APP_BUNDLE"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

cp "$BIN_PATH" "$MACOS_DIR/$APP_NAME"
chmod +x "$MACOS_DIR/$APP_NAME"

if command -v iconutil >/dev/null 2>&1; then
  iconutil -c icns "$ICONSET_DIR" -o "$RESOURCES_DIR/AppIcon.icns" || true
fi

cat > "$CONTENTS_DIR/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh-Hans</string>
    <key>CFBundleExecutable</key>
    <string>$APP_NAME</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>$BUNDLE_ID</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>$APP_NAME</string>
    <key>CFBundleDisplayName</key>
    <string>LiveSub 同传字幕</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.1.0</string>
    <key>CFBundleVersion</key>
    <string>2</string>
    <key>LSMinimumSystemVersion</key>
    <string>15.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSAudioCaptureUsageDescription</key>
    <string>LiveSub 需要捕获系统或会议软件音频，以便实时识别并翻译对方说的话。</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>LiveSub 需要访问麦克风，以便实时识别并翻译您说的话（双向字幕）。</string>
</dict>
</plist>
EOF

echo "==> Ad-hoc signing $APP_BUNDLE..."
codesign --force --deep --sign - --identifier "$BUNDLE_ID" "$APP_BUNDLE"

echo "==> Installing to /Applications/$APP_NAME.app..."
rm -rf "/Applications/$APP_NAME.app"
cp -R "$APP_BUNDLE" "/Applications/$APP_NAME.app"
if [[ -x "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister" ]]; then
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "/Applications/$APP_NAME.app" || true
fi

echo "==> Done! Installed at: /Applications/$APP_NAME.app (and $APP_BUNDLE)"
