# iOS app

For Home Assistant with the Secure Alarm Companion integration 0.3.1 or later. With 0.3.2 it also finds Home Assistant again after its address has changed. iOS 27, iPhone only. The design is in [the plan](../docs/superpowers/specs/2026-12-26-ios-companion-app-design.md).

| Folder | Holds |
|---|---|
| `App/` | Screens, and what needs an iPhone: Face ID, the sign-in sheet, finding Home Assistant |
| `CompanionKit/Sources/CompanionAPI` | The [contract](../contract/companion/README.md) in Swift |
| `CompanionKit/Sources/HAClient` | Sign-in, websocket, and the session in the Keychain |
| `CompanionKit/Sources/AlarmCore` | What the screens show and do, and the demo alarm |
| `UITests/` | Walks through the app with the demo alarm, and signs in to a small fake Home Assistant |

Administrators find *People and PINs* and *Alarm options* under *Settings*. Both need version 0.9.0 or later of the Home Assistant app.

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
| The app | Test in Xcode |

To see a state without an alarm, start a debug build with the arguments `-demo entry_delay`. The states are in `DemoAlarm.Scene`. `-demoRight pin` makes it ask for the PIN, 1234.
