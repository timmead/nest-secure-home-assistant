import Foundation

public enum Mode: String, ContractEnum { case disarmed, home, away, unknown }

public enum Phase: String, ContractEnum {
    case disarmed, arming, armed
    case entryDelay = "entry_delay"
    case alarm, unknown
}

public enum Placement: String, ContractEnum { case door, window, wall, object, unknown }

/// Whether the signed-in user may disarm.
public enum Right: String, ContractEnum { case no, pin, yes, unknown }

public enum SetupStep: String, ContractEnum { case provision, enrol, finish, done, unknown }

public struct Guard: Decodable, Equatable, Sendable {
    public struct Power: Decodable, Equatable, Sendable {
        public var mains: Bool
        public var batteryPercent: Int?
        public var battery: String?

        public init(mains: Bool, batteryPercent: Int?, battery: String?) {
            self.mains = mains
            self.batteryPercent = batteryPercent
            self.battery = battery
        }

        enum CodingKeys: String, CodingKey { case mains, batteryPercent = "battery_pct", battery }
    }

    /// The code's type is open in the contract, so only the text is read.
    public struct Problem: Decodable, Equatable, Sendable {
        public var label: String?
        public init(label: String?) { self.label = label }
    }

    public var id: String
    public var name: String
    public var online: Bool
    /// Home Assistant has lost the app, so all of this may be out of date.
    public var stale: Bool
    public var lastReport: String?
    /// Nil or unknown: the Guard's mode is not known. Never show that as disarmed.
    public var mode: Mode?
    public var phase: Phase?
    /// Milliseconds since 1970 by Home Assistant's clock.
    public var countdownEnds: Int64?
    public var pinToArm: Bool
    public var tampered: Bool
    public var power: Power
    public var problems: [Problem]
    public var detects: [Detect]
    /// The area of its device in Home Assistant.
    public var room: String?

    public init(id: String, name: String, room: String? = nil, online: Bool = true, stale: Bool = false, lastReport: String? = nil,
                mode: Mode?, phase: Phase?, countdownEnds: Int64? = nil, pinToArm: Bool = false,
                tampered: Bool = false, power: Power = Power(mains: true, batteryPercent: 100, battery: "ok"),
                problems: [Problem] = [], detects: [Detect] = []) {
        self.id = id
        self.name = name
        self.room = room
        self.online = online
        self.stale = stale
        self.lastReport = lastReport
        self.mode = mode
        self.phase = phase
        self.countdownEnds = countdownEnds
        self.pinToArm = pinToArm
        self.tampered = tampered
        self.power = power
        self.problems = problems
        self.detects = detects
    }

    enum CodingKeys: String, CodingKey {
        case id, name, room, online, stale, mode, phase, tampered, power, problems, detects
        case lastReport = "last_report"
        case countdownEnds = "countdown_ends"
        case pinToArm = "pin_to_arm"
    }
}

public struct Detect: Decodable, Equatable, Identifiable, Sendable {
    public var id: String
    public var name: String
    public var room: String?
    public var placement: Placement?
    public var online: Bool
    /// Nil on a wall, or when not known.
    public var open: Bool?
    public var lastMotion: String?
    public var tampered: Bool
    public var battery: String?

    public init(id: String, name: String, room: String? = nil, placement: Placement?, online: Bool = true,
                open: Bool?, lastMotion: String? = nil, tampered: Bool = false, battery: String? = "ok") {
        self.id = id
        self.name = name
        self.room = room
        self.placement = placement
        self.online = online
        self.open = open
        self.lastMotion = lastMotion
        self.tampered = tampered
        self.battery = battery
    }

    enum CodingKeys: String, CodingKey {
        case id, name, room, placement, online, open, tampered, battery
        case lastMotion = "last_motion"
    }
}

/// How the Home Assistant app itself is doing.
public struct AppState: Decodable, Equatable, Sendable {
    public var reachable: Bool
    public var tooOld: Bool
    public var setupStep: SetupStep?

    public init(reachable: Bool = true, tooOld: Bool = false, setupStep: SetupStep? = .done) {
        self.reachable = reachable
        self.tooOld = tooOld
        self.setupStep = setupStep
    }

    enum CodingKeys: String, CodingKey { case reachable, tooOld = "too_old", setupStep = "setup_step" }
}

/// What the signed-in user may do. It can change at any time.
public struct Rights: Decodable, Equatable, Sendable {
    public var may: Info.May
    /// Nil: the app is too old to decide, so always send a PIN.
    public var disarm: Right?

    public init(may: Info.May, disarm: Right?) {
        self.may = may
        self.disarm = disarm
    }
}

public struct Info: Decodable, Equatable, Sendable {
    public struct Versions: Decodable, Equatable, Sendable {
        public var integration: String
        public var app: String?
        public init(integration: String, app: String?) {
            self.integration = integration
            self.app = app
        }
    }

    public struct May: Decodable, Equatable, Sendable {
        public var view: Bool
        public var control: Bool
        public var manage: Bool
        public init(view: Bool, control: Bool, manage: Bool) {
            self.view = view
            self.control = control
            self.manage = manage
        }
    }

    public var contract: ContractRange
    /// What this Home Assistant calls itself on the network. Nil: the integration is older than 0.3.2.
    public var instanceID: String?
    public var capabilities: [String]
    public var versions: Versions
    public var app: AppState
    public var may: May
    public var disarm: Right?

    public var rights: Rights { Rights(may: may, disarm: disarm) }

    enum CodingKeys: String, CodingKey {
        case contract, capabilities, versions, app, may, disarm
        case instanceID = "instance_id"
    }

    public init(contract: ContractRange = ContractRange(version: contractVersion, oldest: contractVersion),
                capabilities: [String] = ["alarm"], versions: Versions, app: AppState = AppState(),
                may: May, disarm: Right?) {
        self.contract = contract
        self.capabilities = capabilities
        self.versions = versions
        self.app = app
        self.may = may
        self.disarm = disarm
    }
}

public struct Outcome: Decodable, Equatable, Sendable {
    public enum Result: String, ContractEnum {
        case confirmed
        case notConfirmed = "not_confirmed"
        case unknown
    }

    public var result: Result
    public init(_ result: Result) { self.result = result }
}

/// What changed in one section of an event. Missing and null mean different things.
public enum Change<Value: Decodable & Equatable & Sendable>: Equatable, Sendable {
    case none
    case set(Value?)

    public func apply(to value: inout Value?) {
        if case .set(let new) = self { value = new }
    }
}

public struct Event: Decodable, Equatable, Sendable {
    /// Milliseconds since 1970. Count down against this, not the phone's clock.
    public var serverTime: Int64
    public var guardian: Change<Guard>
    public var app: Change<AppState>
    public var me: Change<Rights>
    /// Only for administrators.
    public var delivery: Change<Delivery>

    public init(serverTime: Int64, guardian: Change<Guard> = .none, app: Change<AppState> = .none,
                me: Change<Rights> = .none, delivery: Change<Delivery> = .none) {
        self.serverTime = serverTime
        self.guardian = guardian
        self.app = app
        self.me = me
        self.delivery = delivery
    }

    enum CodingKeys: String, CodingKey { case serverTime = "server_time", sections }
    enum Section: String, CodingKey { case guardian = "guard", app, me, delivery = "settings" }

    public init(from decoder: any Decoder) throws {
        let event = try decoder.container(keyedBy: CodingKeys.self)
        serverTime = try event.decode(Int64.self, forKey: .serverTime)
        let sections = try event.nestedContainer(keyedBy: Section.self, forKey: .sections)
        func change<Value>(_ key: Section) throws -> Change<Value> {
            sections.contains(key) ? .set(try sections.decodeIfPresent(Value.self, forKey: key)) : .none
        }
        guardian = try change(.guardian)
        app = try change(.app)
        me = try change(.me)
        delivery = try change(.delivery)
    }
}

/// Something that happened to the alarm.
public struct ActivityEntry: Decodable, Equatable, Identifiable, Sendable {
    public enum Kind: String, ContractEnum {
        case disarmed
        case armedHome = "armed_home"
        case armedAway = "armed_away"
        case entryDelay = "entry_delay"
        case alarm, panic, tampered
        case glassBreak = "glass_break"
        case moved, unknown
    }

    public enum How: String, ContractEnum { case keypad, tag, app, unknown }

    public var id: String
    /// Milliseconds since 1970.
    public var at: Int64
    public var kind: Kind
    /// Nil: the Guard did not say who.
    public var who: String?
    public var how: How?
    /// What set it off, in English.
    public var cause: String?
    public var device: String?

    public var date: Date { Date(timeIntervalSince1970: Double(at) / 1000) }

    public init(id: String, at: Int64, kind: Kind, who: String? = nil, how: How? = nil, cause: String? = nil,
                device: String? = nil) {
        self.id = id
        self.at = at
        self.kind = kind
        self.who = who
        self.how = how
        self.cause = cause
        self.device = device
    }
}

/// Newest first.
public struct Activity: Decodable, Equatable, Sendable {
    public var entries: [ActivityEntry]
    public init(entries: [ActivityEntry]) { self.entries = entries }
}
