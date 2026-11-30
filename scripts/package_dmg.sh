#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="LiveSub"
DISPLAY_NAME="LiveSub 同传字幕"
BUNDLE_ID="com.ivan.LiveSub"
VERSION="${VERSION:-1.1.0}"
BUILD_NUMBER="${BUILD_NUMBER:-2}"
ARCH_MODE="${1:-universal}" # universal | arm64 | x86_64

DIST_DIR="$ROOT_DIR/dist"
APP_BUNDLE="$DIST_DIR/$APP_NAME.app"
CONTENTS_DIR="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"

DMG_BASENAME="${APP_NAME}-${VERSION}-macOS-${ARCH_MODE}"
DMG_PATH="$DIST_DIR/${DMG_BASENAME}.dmg"
SHA_PATH="${DMG_PATH}.sha256"
STAGE_DIR="$ROOT_DIR/.build/dmg-stage"
ICONSET_DIR="$ROOT_DIR/.build/AppIcon.iconset"

cd "$ROOT_DIR"

echo "==> [1/6] Building $APP_NAME (release, arch=$ARCH_MODE)..."
case "$ARCH_MODE" in
  universal)
    swift build -c release --arch arm64 --arch x86_64
    BIN_PATH="$(swift build -c release --arch arm64 --arch x86_64 --show-bin-path)/$APP_NAME"
    ;;
  arm64)
    swift build -c release --arch arm64
    BIN_PATH="$(swift build -c release --arch arm64 --show-bin-path)/$APP_NAME"
    ;;
  x86_64)
    swift build -c release --arch x86_64
    BIN_PATH="$(swift build -c release --arch x86_64 --show-bin-path)/$APP_NAME"
    ;;
  *)
    echo "Usage: $0 [universal|arm64|x86_64]" >&2
    exit 1
    ;;
esac

if [[ ! -x "$BIN_PATH" ]]; then
  echo "Error: compiled binary not found at $BIN_PATH" >&2
  exit 1
fi

echo "==> Binary architectures:"
lipo -info "$BIN_PATH"

echo "==> [2/6] Generating macOS AppIcon.icns..."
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

    ctx.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.22))
    ctx.setLineWidth(max(1.0, s * 0.015))
    ctx.addPath(bgPath)
    ctx.strokePath()

    let barColor1 = CGColor(red: 0.45, green: 0.94, blue: 1.0, alpha: 0.96)
    let barColor2 = CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 0.94)
    let barColor3 = CGColor(red: 0.55, green: 0.98, blue: 0.78, alpha: 0.85)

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

    let line1 = CGRect(x: s * 0.22, y: s * 0.34, width: s * 0.56, height: s * 0.075)
    ctx.setFillColor(barColor2)
    ctx.addPath(CGPath(roundedRect: line1, cornerWidth: s * 0.037, cornerHeight: s * 0.037, transform: nil))
    ctx.fillPath()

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

echo "==> [3/6] Assembling $APP_BUNDLE..."
mkdir -p "$DIST_DIR"
rm -rf "$APP_BUNDLE"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

cp "$BIN_PATH" "$MACOS_DIR/$APP_NAME"
chmod +x "$MACOS_DIR/$APP_NAME"
printf 'APPL????' > "$CONTENTS_DIR/PkgInfo"

if command -v iconutil >/dev/null 2>&1; then
  iconutil -c icns "$ICONSET_DIR" -o "$RESOURCES_DIR/AppIcon.icns"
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
    <string>$DISPLAY_NAME</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>$VERSION</string>
    <key>CFBundleVersion</key>
    <string>$BUILD_NUMBER</string>
    <key>LSApplicationCategoryType</key>
    <string>public.app-category.productivity</string>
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

echo "==> [4/6] Cleaning extended attributes & signing $APP_BUNDLE..."
xattr -cr "$APP_BUNDLE"
SIGN_IDENTITY="${CODESIGN_IDENTITY:--}"
if [[ "$SIGN_IDENTITY" == "-" ]]; then
  codesign --force --deep --sign - --identifier "$BUNDLE_ID" "$APP_BUNDLE"
else
  codesign --force --deep --options runtime --timestamp --sign "$SIGN_IDENTITY" --identifier "$BUNDLE_ID" "$APP_BUNDLE"
fi
codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE"

echo "==> [5/6] Preparing DMG staging folder..."
rm -rf "$STAGE_DIR"
mkdir -p "$STAGE_DIR"

ditto "$APP_BUNDLE" "$STAGE_DIR/$APP_NAME.app"
ln -s /Applications "$STAGE_DIR/Applications"

if [[ -f "$ROOT_DIR/LiveSub使用说明书.pdf" ]]; then
  cp "$ROOT_DIR/LiveSub使用说明书.pdf" "$STAGE_DIR/LiveSub使用说明书.pdf"
  xattr -c "$STAGE_DIR/LiveSub使用说明书.pdf" 2>/dev/null || true
fi

cat > "$STAGE_DIR/首次安装与打开说明.txt" <<'EOF'
LiveSub macOS 版安装与首次打开说明
========================================

【系统要求】
- macOS 15.0 (Sequoia) 及以上
- 支持 Apple Silicon (M1/M2/M3/M4) 与 Intel Mac（Universal 通用版本）

【安装步骤】
1. 将本窗口中的「LiveSub.app」拖拽到「Applications（应用程序）」文件夹中。
2. 从「应用程序」文件夹或聚焦搜索（Spotlight）打开 LiveSub。

【重要：首次打开若提示“无法验证开发者”或“已损坏，无法打开”】
因为本安装包采用自签名（未经过 Apple 付费开发者公证），通过微信、浏览器或隔空投送下载到新 Mac 后，macOS 安全机制会拦截首次启动。任选以下一种方式放行即可：

方式一（推荐，一步解决）：
打开「终端（Terminal）」，复制粘贴下面命令并回车：

    xattr -cr /Applications/LiveSub.app

然后再双击「应用程序」里的 LiveSub 即可正常打开。

方式二（系统设置放行）：
1. 先双击一次 LiveSub，弹出拦截提示后点「完成」；
2. 打开「系统设置 → 隐私与安全性」；
3. 拉到页面最底部，在“安全性”一栏找到 LiveSub 提示，点击「仍要打开」并输入开机密码确认。

【首次使用配置】
1. 点击悬浮条右上角齿轮「设置」→「模型与 API」，选择同传引擎（支持 Google Gemini、阿里云百炼千问 Qwen3.8 国内直连+实时克隆、OpenAI Realtime、火山豆包 2.0 国内直连、自定义 Realtime 兼容接口），填入对应密钥并点击「测试当前模型连接」验证；各平台密钥独立存于 macOS 钥匙串，也可在悬浮条顶部下拉菜单随时一键切换引擎。
2. 首次点击「开始同传」时，允许「麦克风」与「录屏与系统录音」权限（仅用于采集会议音频，不录屏）。
3. 详细功能（双向字幕、耳机持续同传、个人音色复刻、导出会议纪要等）请参阅本安装包内附带的《LiveSub使用说明书.pdf》。
EOF

if [[ -f "$RESOURCES_DIR/AppIcon.icns" ]]; then
  cp "$RESOURCES_DIR/AppIcon.icns" "$STAGE_DIR/.VolumeIcon.icns"
  if command -v SetFile >/dev/null 2>&1; then
    SetFile -c icnC "$STAGE_DIR/.VolumeIcon.icns" || true
    SetFile -a C "$STAGE_DIR" || true
  fi
fi

echo "==> [6/6] Building compressed DMG at $DMG_PATH..."
rm -f "$DMG_PATH" "$SHA_PATH"
hdiutil create \
  -volname "LiveSub $VERSION" \
  -srcfolder "$STAGE_DIR" \
  -ov \
  -format UDZO \
  -imagekey zlib-level=9 \
  "$DMG_PATH"

echo "==> Verifying DMG integrity..."
hdiutil verify "$DMG_PATH"
shasum -a 256 "$DMG_PATH" > "$SHA_PATH"

echo ""
echo "==> Packaging complete!"
ls -lh "$DMG_PATH" "$SHA_PATH"
cat "$SHA_PATH"
