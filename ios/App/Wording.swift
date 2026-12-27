import AlarmCore
import CompanionAPI
import HAClient
import SwiftUI

/// What the codes of the contract say to people.
enum Wording {
    static func name(_ mode: Mode?) -> LocalizedStringResource {
        switch mode {
        case .disarmed: "Off"
        case .home: "Home"
        case .away: "Away"
        case .unknown, nil: "Unknown"
        }
    }

    static func symbol(_ mode: Mode?) -> String {
        switch mode {
        case .disarmed: "shield.slash"
        case .home: "house.fill"
        case .away: "lock.shield.fill"
        case .unknown, nil: "questionmark"
        }
    }

    static func name(_ kind: ActivityEntry.Kind) -> LocalizedStringResource {
        switch kind {
        case .disarmed: "Turned off"
        case .armedHome: "Set to Home"
        case .armedAway: "Set to Away"
        case .entryDelay: "Entry countdown started"
        case .alarm: "Alarm"
        case .panic: "Panic alarm"
        case .tampered: "Tampered with"
        case .glassBreak: "Breaking glass heard"
        case .moved: "Moved"
        case .unknown: "Unknown"
        }
    }

    static func symbol(_ kind: ActivityEntry.Kind) -> String {
        switch kind {
        case .disarmed: symbol(Mode.disarmed)
        case .armedHome: symbol(Mode.home)
        case .armedAway: symbol(Mode.away)
        case .entryDelay: "timer"
        case .alarm, .panic: "light.beacon.max.fill"
        case .tampered, .moved: "exclamationmark.triangle.fill"
        case .glassBreak: "waveform"
        case .unknown: "questionmark"
        }
    }

    static func how(_ how: ActivityEntry.How) -> LocalizedStringResource? {
        switch how {
        case .keypad: "Keypad"
        case .tag: "Nest Tag"
        case .app: "Home Assistant"
        case .unknown: nil
        }
    }

    static func problem(_ error: SignInError) -> LocalizedStringResource {
        switch error {
        case .interrupted(let reason): problem(reason)
        case .refused: "Home Assistant did not accept the sign-in. Try again."
        case .wrongAnswer: "The answer did not belong to this sign-in. Try again."
        }
    }

    static func problem(_ reason: Interruption) -> LocalizedStringResource {
        switch reason {
        case .unreachable: "Home Assistant does not answer. Is this iPhone on your home Wi-Fi?"
        case .signedOut: "Home Assistant has ended this session."
        case .noAccess: "Your Home Assistant user may not see the alarm. Ask an administrator."
        case .integrationMissing: "Home Assistant answers, but the Secure Alarm Companion integration is not set up there."
        case .integrationTooOld: "Update the Secure Alarm Companion integration in Home Assistant."
        case .thisAppTooOld: "Update this app. Home Assistant has a newer version of the integration."
        }
    }

    static func notice(_ notice: AlarmStore.Notice) -> LocalizedStringResource {
        switch notice {
        case .notConfirmed(let command):
            switch command {
            case .arm: "The Guard has not confirmed that it is arming. It may still do so."
            case .disarm: "The Guard has not confirmed that it is disarmed. It may still do so."
            case .panic: "The Guard has not confirmed the alarm. It may still sound."
            }
        case .notSent: "Not sent: there is no connection to Home Assistant."
        case .failed(let command, let code):
            switch code {
            case .guardOffline: "The Guard is offline."
            case .appUnreachable: "Home Assistant cannot reach the Secure Alarm Companion app."
            case .appTooOld: "Update the Secure Alarm Companion app in Home Assistant."
            case .busy: "The Guard is busy with something else. Try again in a moment."
            case .refused: command == .disarm ? "The Guard refused to disarm." : "The Guard refused. A sensor or the Guard itself may need attention."
            case .notAllowed, .unauthorized: "You are not allowed to do this. Ask an administrator."
            case .pinLockedOut: "Too many wrong PINs. Wait a while before you try again."
            case .pinDisabled: "This PIN is switched off."
            case .outsideSchedule: "This PIN does not work at this time."
            default: "That did not work. Try again."
            }
        }
    }

    static func pinProblem(_ code: CommandError.Code) -> LocalizedStringResource {
        code == .pinInvalid ? "That PIN is not right." : "A PIN is needed."
    }
}
