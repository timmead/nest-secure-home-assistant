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

    /// The symbols on the Guard itself.
    static func symbol(_ mode: Mode?) -> String {
        switch mode {
        case .disarmed: "shield.slash"
        case .home: "shield"
        case .away: "shield.fill"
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
        case .tag: "Tag"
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

    // MARK: Management

    static func problem(_ problem: ManagementProblem, loading: Bool = false) -> LocalizedStringResource {
        switch problem {
        case .notSent: "There is no connection to Home Assistant."
        case .noAnswer:
            loading ? "Home Assistant did not answer."
                : "Home Assistant did not answer, so the change may or may not have been saved. Check it before you try again."
        case .refused(let code):
            switch code {
            case .pinNotUnique: "This PIN cannot be used. Choose another one."
            case .conflict: "This was changed somewhere else in the meantime. Check it and change it again."
            case .notFound: "This no longer exists in Home Assistant."
            case .notAllowed, .unauthorized: "Only an administrator of Home Assistant can do this."
            case .appUnreachable: "Home Assistant cannot reach the Secure Alarm Companion app."
            case .appTooOld: "Update the Secure Alarm Companion app in Home Assistant."
            case .notReady: "Finish the setup in the Secure Alarm Companion app in Home Assistant first."
            case .alreadyDone: "This has already been added."
            case .busy: "Something else is being saved. Try again in a moment."
            case .armed: "Turn the alarm off first."
            case .guardOffline: "The Guard is offline."
            default: "That did not work. Try again."
            }
        }
    }

    static func people(_ concern: DeliveryConcern) -> LocalizedStringResource {
        switch concern {
        case .refused: "The Guard did not accept the last change to the PINs. Old PINs may still work."
        case .late: "The Guard has not confirmed the last change to the PINs. Old PINs may still work."
        case .guardOffline: "The Guard is offline. Changes to PINs reach it when it is back."
        case .armed: "Changes to PINs reach the Guard once the alarm is off."
        }
    }

    static func tags(_ concern: DeliveryConcern) -> LocalizedStringResource {
        switch concern {
        case .refused: "The Guard did not accept the last change to the Tags. Removed Tags may still work."
        case .late: "The Guard has not confirmed the last change to the Tags. Removed Tags may still work."
        case .guardOffline: "The Guard is offline. Changes to Tags reach it when it is back."
        case .armed: "Changes to Tags reach the Guard once the alarm is off."
        }
    }

    static func options(_ concern: DeliveryConcern) -> LocalizedStringResource {
        switch concern {
        case .refused, .late: "The Guard did not accept the last change."
        case .guardOffline: "The Guard is offline. Changes reach it when it is back."
        case .armed: "Changes reach the Guard once the alarm is off."
        }
    }

    /// What the Guard calls a room, where that is not its name.
    static func spoken(_ area: Rooms.Area?) -> LocalizedStringResource? {
        guard let area, area.spoken != area.name else { return nil }
        return area.spoken.map { "Spoken as “\($0)”" } ?? "Not spoken"
    }

    // MARK: Detects

    static func name(_ placement: Placement) -> LocalizedStringResource {
        switch placement {
        case .door: "Door"
        case .window: "Window"
        case .wall: "Wall"
        case .object, .unknown: "Unknown"
        }
    }

    static func symbol(_ placement: Placement?, isOpen: Bool = false) -> String {
        switch placement {
        case .door: isOpen ? "door.left.hand.open" : "door.left.hand.closed"
        case .window: isOpen ? "window.casement" : "window.casement.closed"
        case .wall: "figure.walk.motion"
        case .object, .unknown, nil: "sensor"
        }
    }

    /// One of the values of a Detect's setting.
    static func choice(_ value: OptionValue) -> LocalizedStringResource {
        switch value {
        case .text("off"): "Off"
        case .text("single"): "One tone"
        case .text("double"): "Two tones"
        case .text("low"): "Low"
        case .text("medium"): "Medium"
        case .text("high"): "High"
        case .text(let text): name(Placement(rawValue: text) ?? .unknown)
        default: "Unknown"
        }
    }

    static func pairingStep(_ name: String) -> LocalizedStringResource {
        switch name {
        case "connect": "Reach the Guard"
        case "find": "Find the Detect"
        case "join": "Add it to the Guard's network"
        case "register": "Finish pairing"
        case "save": "Save it"
        default: "Continue"
        }
    }

    static func pairingFailed(_ code: String?) -> LocalizedStringResource {
        switch code {
        case "guard_unreachable": "The Guard did not answer. Check that it is online, then try again."
        case "detect_not_found": "The Detect was not found. Check the Entry Key and that the Detect's light pulses blue, and bring it closer to the Guard."
        case "detect_not_joined": "The Detect was found, but could not join the Guard. Reset it, then try again."
        case "not_saved": "The Detect was paired, but could not be saved. Reset it, then pair it again."
        case "interrupted": "The Secure Alarm Companion app was restarted. Reset the Detect, then try again."
        default: "That did not work. Try again."
        }
    }

    /// Nothing when all is well.
    static func warning(_ state: PinState?) -> LocalizedStringResource? {
        switch state {
        case .changing: "The old PIN may still work"
        case .notYetActive: "The PIN does not work yet"
        case .active, .off, .unknown, nil: nil
        }
    }

    static func notes(_ person: Person) -> [String] {
        var notes: [LocalizedStringResource] = []
        if person.owner { notes.append("Owner") }
        if let pin = person.pin {
            if !pin.enabled || !person.active {
                notes.append("PIN is off")
            } else if let schedule = pin.schedule {
                notes.append("PIN \(days(schedule.days)) \(times(schedule))")
            }
        } else {
            notes.append("No PIN")
        }
        if person.disarm == .no { notes.append("May not disarm in the app") }
        return notes.map { String(localized: $0) }
    }

    /// 1 is Monday. In the order this iPhone uses.
    static var week: [Int] {
        let first = (Calendar.current.firstWeekday + 5) % 7  // 0 is Monday
        return (0..<7).map { (first + $0) % 7 + 1 }
    }

    static func days(_ days: [Int]) -> String {
        if days.count == 7 { return String(localized: "every day") }
        let names = Calendar.current.shortWeekdaySymbols
        return week.filter(days.contains).map { names[$0 % 7] }.formatted(.list(type: .and, width: .narrow))
    }

    private static func times(_ schedule: Schedule) -> String {
        func time(_ minute: Int) -> String {
            var style = Date.FormatStyle(date: .omitted, time: .shortened)
            style.timeZone = .gmt
            return Date(timeIntervalSinceReferenceDate: Double(minute % 1440) * 60).formatted(style)
        }
        return "\(time(schedule.startMinute))–\(time(schedule.endMinute))"
    }
}
