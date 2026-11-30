// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "LiveSub",
    defaultLocalization: "zh-Hans",
    platforms: [
        .macOS(.v15)
    ],
    products: [
        .library(name: "LiveSubCore", targets: ["LiveSubCore"]),
        .executable(name: "LiveSub", targets: ["LiveSub"])
    ],
    targets: [
        .target(
            name: "LiveSubCore",
            linkerSettings: [
                .linkedFramework("Accelerate"),
                .linkedFramework("CoreAudio"),
                .linkedFramework("AudioToolbox"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("Security"),
                .linkedFramework("AppKit")
            ]
        ),
        .executableTarget(
            name: "LiveSub",
            dependencies: ["LiveSubCore"],
            linkerSettings: [
                .linkedFramework("SwiftUI"),
                .linkedFramework("AppKit"),
                .linkedFramework("CoreAudio"),
                .linkedFramework("AVFoundation")
            ]
        ),
        .testTarget(
            name: "LiveSubCoreTests",
            dependencies: ["LiveSubCore"]
        )
    ]
)
