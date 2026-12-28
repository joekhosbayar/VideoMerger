// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "VideoMerger",
    platforms: [.macOS(.v14)],
    targets: [
        .target(name: "VideoMergerCore"),
        .executableTarget(name: "VideoMergerApp", dependencies: ["VideoMergerCore"]),
        .testTarget(name: "VideoMergerCoreTests", dependencies: ["VideoMergerCore"]),
    ]
)
