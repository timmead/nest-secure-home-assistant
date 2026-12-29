# iOS app

For Home Assistant with the Secure Alarm Companion integration 0.3.1 or later. With 0.3.2 it also finds Home Assistant again after its address has changed. iOS 27, iPhone only. The design is in [the plan](../docs/superpowers/specs/2026-12-26-ios-companion-app-design.md).

| Folder | Holds |
|---|---|
| `App/` | Screens, and what needs an iPhone: Face ID, the sign-in sheet, finding Home Assistant |
| `CompanionKit/Sources/CompanionAPI` | The [contract](../contract/companion/README.md) in Swift |
| `CompanionKit/Sources/HAClient` | Sign-in, websocket, and the session in the Keychain |
| `CompanionKit/Sources/AlarmCore` | What the screens show and do, and the demo alarm |
| `UITests/` | Walks through the app with the demo alarm, and signs in to a small fake Home Assistant |

Administrators find *People and PINs*, *Detects*, *Tags*, *Rooms* and *Alarm options* under *Settings*. They need version 0.9.0 or later of the Home Assistant app. *Rooms* needs 0.10.0 with integration 0.4.0, *Detects* 0.12.0 with 0.5.0, and *Tags* 0.13.0 with 0.6.0.

## Build

Needs Xcode 27 and XcodeGen. The Xcode project is generated and not in git, so change `project.yml`.

```bash
brew install xcodegen
```

```bash
cd ios && xcodegen && open SecureAlarmCompanion.xcodeproj
```

To run it on an iPhone, choose your team under *Signing & Capabilities*. XcodeGen forgets that choice; the environment variable `DEVELOPMENT_TEAM` keeps it.

## Test

| What | How |
|---|---|
| The package. Also works on Linux | `swift test --package-path ios/CompanionKit` |
| The client against a real Home Assistant and the simulated Guard | `scripts/test-ios-client.sh` |
| The app, in a simulator | Test in Xcode, or the command below |

GitHub runs the first two and builds the third. It does not run the UI tests, because the simulator stalls its runners. Run them on a Mac before opening a pull request:

```bash
cd ios && xcodebuild test -project SecureAlarmCompanion.xcodeproj -scheme SecureAlarmCompanion -destination 'platform=iOS Simulator,name=iPhone 18 Pro' -parallel-testing-enabled NO
```

To see a state without an alarm, start a debug build with the arguments `-demo entry_delay`. The states are in `DemoAlarm.Scene`. `-demoRight pin` makes it ask for the PIN, 1234.
