// swift-tools-version: 6.2
// Everything that needs no screen. It also builds on Linux, where it is tested without a Mac.
import PackageDescription

var dependencies: [Package.Dependency] = []
var crypto: [Target.Dependency] = []
#if os(Linux)
// Apple's systems have CryptoKit; this is the same interface for Linux.
dependencies = [.package(url: "https://github.com/apple/swift-crypto.git", from: "3.0.0")]
crypto = [.product(name: "Crypto", package: "swift-crypto")]
#endif

let package = Package(
    name: "CompanionKit",
    platforms: [.iOS("27.0"), .macOS("26.0")],
    products: [
        .library(name: "CompanionKit", targets: ["CompanionAPI", "HAClient", "AlarmCore", "GuardBLE"]),
    ],
    dependencies: dependencies,
    targets: [
        // The contract with the integration: contract/companion in this repository.
        .target(name: "CompanionAPI"),
        // Home Assistant's sign-in and websocket.
        .target(name: "HAClient", dependencies: ["CompanionAPI"] + crypto),
        // What the alarm screen shows and does, and a demo to show it with.
        .target(name: "AlarmCore", dependencies: ["CompanionAPI"] + crypto),
        // Sets up a Guard over Bluetooth, without the Bluetooth itself.
        .target(name: "GuardBLE", dependencies: crypto),
        // Runs the client against a real Home Assistant and a simulated Guard: tests/ios.
        .executableTarget(name: "companion-probe", dependencies: ["CompanionAPI", "HAClient", "AlarmCore", "GuardBLE"]),
        .testTarget(name: "CompanionAPITests", dependencies: ["CompanionAPI"]),
        .testTarget(name: "HAClientTests", dependencies: ["HAClient"]),
        .testTarget(name: "AlarmCoreTests", dependencies: ["AlarmCore"] + crypto),
        .testTarget(name: "GuardBLETests", dependencies: ["GuardBLE"]),
    ]
)
