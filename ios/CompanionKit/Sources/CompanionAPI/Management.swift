import Foundation

public enum PinState: String, ContractEnum {
    case active, off
    /// The old PIN may still work.
    case changing
    case notYetActive = "not_yet_active"
    case unknown
}

/// When a PIN works, in the time zone of Home Assistant.
public struct Schedule: Codable, Equatable, Sendable {
    /// 1 is Monday.
    public var days: [Int]
    /// Minutes after midnight. An end before the start runs past midnight.
    public var startMinute: Int
    public var endMinute: Int
    /// YYYY-MM-DD, the first and the last day.
    public var startDate: String?
    public var endDate: String?

    public init(days: [Int], startMinute: Int, endMinute: Int, startDate: String? = nil, endDate: String? = nil) {
        self.days = days
        self.startMinute = startMinute
        self.endMinute = endMinute
        self.startDate = startDate
        self.endDate = endDate
    }

    enum CodingKeys: String, CodingKey {
        case days, startMinute = "start_min", endMinute = "end_min", startDate = "start_date", endDate = "end_date"
    }
}

/// Someone in Home Assistant, who may have a PIN. The PIN itself is never in here.
public struct Person: Decodable, Equatable, Identifiable, Sendable {
    public struct Pin: Decodable, Equatable, Sendable {
        public struct Viewed: Decodable, Equatable, Sendable {
            public var at: String
            public var by: String?
            public init(at: String, by: String?) {
                self.at = at
                self.by = by
            }
        }

        public var state: PinState
        /// What an administrator chose.
        public var enabled: Bool
        /// It can be changed, but not removed or limited.
        public var guardOwner: Bool
        public var schedule: Schedule?
        public var viewed: Viewed?

        public init(state: PinState, enabled: Bool = true, guardOwner: Bool = false, schedule: Schedule? = nil,
                    viewed: Viewed? = nil) {
            self.state = state
            self.enabled = enabled
            self.guardOwner = guardOwner
            self.schedule = schedule
            self.viewed = viewed
        }

        enum CodingKeys: String, CodingKey { case state, enabled, guardOwner = "guard_owner", schedule, viewed }
    }

    public var id: String
    public var name: String
    public var owner: Bool
    /// False: deactivated in Home Assistant, so the PIN is off.
    public var active: Bool
    public var revision: String
    /// Nil: has no login.
    public var disarm: Right?
    public var pin: Pin?

    public init(id: String, name: String, owner: Bool = false, active: Bool = true, revision: String = "1",
                disarm: Right?, pin: Pin? = nil) {
        self.id = id
        self.name = name
        self.owner = owner
        self.active = active
        self.revision = revision
        self.disarm = disarm
        self.pin = pin
    }
}

public struct People: Decodable, Equatable, Sendable {
    /// A user of the Guard who belongs to nobody in Home Assistant. The PIN works.
    public struct Other: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var name: String
        public var guardOwner: Bool
        public var state: PinState

        public init(id: String, name: String, guardOwner: Bool = false, state: PinState = .active) {
            self.id = id
            self.name = name
            self.guardOwner = guardOwner
            self.state = state
        }

        enum CodingKeys: String, CodingKey { case id, name, guardOwner = "guard_owner", state }
    }

    public struct Removed: Decodable, Equatable, Sendable {
        public var name: String
        public init(name: String) { self.name = name }
    }

    /// False until the integration has sent the first list.
    public var known: Bool
    public var people: [Person]
    public var others: [Other]
    /// Removed, but the PIN may still work until the Guard confirms it.
    public var removing: [Removed]

    public init(known: Bool = true, people: [Person], others: [Other] = [], removing: [Removed] = []) {
        self.known = known
        self.people = people
        self.others = others
        self.removing = removing
    }
}

/// What to change about a person. Nil leaves it as it is.
public struct PersonChange: Encodable, Equatable, Sendable {
    public enum Times: Equatable, Sendable { case always, only(Schedule) }

    public var pin: String?
    public var enabled: Bool?
    public var times: Times?
    public var disarm: Right?

    public init(pin: String? = nil, enabled: Bool? = nil, times: Times? = nil, disarm: Right? = nil) {
        self.pin = pin
        self.enabled = enabled
        self.times = times
        self.disarm = disarm
    }

    public var isEmpty: Bool { self == PersonChange() }

    enum CodingKeys: String, CodingKey { case pin, enabled, times = "schedule", disarm }

    public func encode(to encoder: any Encoder) throws {
        var values = encoder.container(keyedBy: CodingKeys.self)
        try values.encodeIfPresent(pin, forKey: .pin)
        try values.encodeIfPresent(enabled, forKey: .enabled)
        switch times {
        case .always: try values.encodeNil(forKey: .times)
        case .only(let schedule): try values.encode(schedule, forKey: .times)
        case nil: break
        }
        try values.encodeIfPresent(disarm?.rawValue, forKey: .disarm)
    }
}

public enum OptionValue: Codable, Hashable, Sendable {
    case flag(Bool)
    case number(Int)
    case text(String)
    case notChosen
    /// Of a kind this app does not know.
    case other

    public init(from decoder: any Decoder) throws {
        let value = try decoder.singleValueContainer()
        if value.decodeNil() {
            self = .notChosen
        } else if let flag = try? value.decode(Bool.self) {
            self = .flag(flag)
        } else if let number = try? value.decode(Int.self) {
            self = .number(number)
        } else if let text = try? value.decode(String.self) {
            self = .text(text)
        } else {
            self = .other
        }
    }

    public func encode(to encoder: any Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case .flag(let flag): try value.encode(flag)
        case .number(let number): try value.encode(number)
        case .text(let text): try value.encode(text)
        case .notChosen, .other: try value.encodeNil()
        }
    }
}

/// Settings of the Guard. Home Assistant says which there are, and what each can be.
public struct Options: Decodable, Equatable, Sendable {
    public struct Field: Decodable, Equatable, Sendable {
        public var choices: [OptionValue]?
        public var labels: [String: String]?
        /// The option that must be on for this one to be on.
        public var requires: String?

        public init(choices: [OptionValue]? = nil, labels: [String: String]? = nil, requires: String? = nil) {
            self.choices = choices
            self.labels = labels
            self.requires = requires
        }
    }

    public var revision: String
    public var values: [String: OptionValue]
    public var fields: [String: Field]

    public init(revision: String, values: [String: OptionValue], fields: [String: Field]) {
        self.revision = revision
        self.values = values
        self.fields = fields
    }
}

/// The areas of Home Assistant, and the one each device is in.
public struct Rooms: Decodable, Equatable, Sendable {
    public struct Area: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var name: String
        /// What the Guard and the Detects say for it. Nil: nothing.
        public var spoken: String?
        public init(id: String, name: String, spoken: String? = nil) {
            self.id = id
            self.name = name
            self.spoken = spoken
        }
    }

    public struct Device: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var name: String
        /// The ID of an area.
        public var area: String?
        public init(id: String, name: String, area: String? = nil) {
            self.id = id
            self.name = name
            self.area = area
        }
    }

    /// False until the integration has sent the first list.
    public var known: Bool
    public var areas: [Area]
    /// The Guard first.
    public var devices: [Device]

    public init(known: Bool = true, areas: [Area], devices: [Device]) {
        self.known = known
        self.areas = areas
        self.devices = devices
    }
}

/// The paired Detects and their settings. `Detect` is what one of them senses.
public struct Detects: Decodable, Equatable, Sendable {
    public struct Item: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var values: [String: OptionValue]
        public var revision: String
        public var online: Bool
        public var battery: String?
        public var serial: String?
        public var version: String?
        /// Whether it has accepted its settings.
        public var settings: Delivery.State

        public init(id: String, values: [String: OptionValue], revision: String, online: Bool = true, battery: String? = "ok",
                    serial: String? = nil, version: String? = nil, settings: Delivery.State = .delivered) {
            self.id = id
            self.values = values
            self.revision = revision
            self.online = online
            self.battery = battery
            self.serial = serial
            self.version = version
            self.settings = settings
        }

        public var name: String { if case .text(let name) = values["name"] { name } else { "Detect" } }
        public var placement: Placement {
            if case .text(let placement) = values["placement"] { Placement(rawValue: placement) ?? .unknown } else { .unknown }
        }
    }

    public struct Field: Decodable, Equatable, Sendable {
        public var choices: [OptionValue]?
        /// Where it has an effect. Nil: everywhere.
        public var placements: [Placement]?
        public init(choices: [OptionValue]? = nil, placements: [Placement]? = nil) {
            self.choices = choices
            self.placements = placements
        }
    }

    public var detects: [Item]
    public var fields: [String: Field]
    /// False: the Guard's option is off, so no Detect has Quiet open.
    public var quietOpen: Bool
    /// The pairing that is running, whoever started it.
    public var pairing: Job?

    public init(detects: [Item], fields: [String: Field], quietOpen: Bool = true, pairing: Job? = nil) {
        self.detects = detects
        self.fields = fields
        self.quietOpen = quietOpen
        self.pairing = pairing
    }

    enum CodingKeys: String, CodingKey { case detects, fields, quietOpen = "quiet_open", pairing }
}

/// Work that takes longer than a command.
public struct Job: Decodable, Equatable, Identifiable, Sendable {
    public enum State: String, ContractEnum { case running, succeeded, partial, failed, unknown }

    public struct Step: Decodable, Equatable, Identifiable, Sendable {
        public enum State: String, ContractEnum { case pending, running, done, skipped, failed, partial, unknown }
        public var name: String
        public var state: State
        public var id: String { name }
        public init(name: String, state: State = .pending) {
            self.name = name
            self.state = state
        }
    }

    public struct Failure: Decodable, Equatable, Sendable {
        public var code: String
        public init(code: String) { self.code = code }
    }

    public var id: String
    public var state: State
    public var steps: [Step]
    public var error: Failure?
    /// It was running already, so what was just asked for was not used.
    public var attached: Bool?

    public init(id: String, state: State = .running, steps: [Step], error: Failure? = nil, attached: Bool? = nil) {
        self.id = id
        self.state = state
        self.steps = steps
        self.error = error
        self.attached = attached
    }
}

/// A Detect to pair.
public struct NewDetect: Encodable, Equatable, Sendable {
    /// Never saved.
    public var entryKey: String
    public var placement: Placement
    public var name: String
    /// The ID of an area.
    public var area: String?

    public init(entryKey: String, placement: Placement, name: String, area: String? = nil) {
        self.entryKey = entryKey
        self.placement = placement
        self.name = name
        self.area = area
    }

    enum CodingKeys: String, CodingKey { case entryKey = "entry_key", placement, name, area }

    public func encode(to encoder: any Encoder) throws {
        var values = encoder.container(keyedBy: CodingKeys.self)
        try values.encode(entryKey, forKey: .entryKey)
        try values.encode(placement.rawValue, forKey: .placement)
        try values.encode(name, forKey: .name)
        try values.encodeIfPresent(area, forKey: .area)
    }
}

/// The Tags, and who can have one.
public struct Tags: Decodable, Equatable, Sendable {
    public struct Item: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var name: String
        public var serial: String?
        /// Nil: a user of the Guard who is not in Home Assistant.
        public var person: Person.ID?
        public var personName: String
        /// What an administrator chose.
        public var enabled: Bool
        /// False: the Tag or its person's PIN is off, or it is outside the times of the PIN.
        public var active: Bool
        public var revision: String

        public init(id: String, name: String, serial: String? = nil, person: Person.ID?, personName: String,
                    enabled: Bool = true, active: Bool = true, revision: String) {
            self.id = id
            self.name = name
            self.serial = serial
            self.person = person
            self.personName = personName
            self.enabled = enabled
            self.active = active
            self.revision = revision
        }

        enum CodingKeys: String, CodingKey { case id, name, serial, person, personName = "person_name", enabled, active, revision }
    }

    /// Somebody with a PIN.
    public struct Holder: Decodable, Equatable, Identifiable, Sendable {
        public var id: Person.ID
        public var name: String
        public init(id: Person.ID, name: String) {
            self.id = id
            self.name = name
        }
    }

    public var tags: [Item]
    public var people: [Holder]
    /// The most there can be.
    public var max: Int

    public init(tags: [Item], people: [Holder], max: Int = 10) {
        self.tags = tags
        self.people = people
        self.max = max
    }
}

/// Only what is not nil changes.
public struct TagChange: Encodable, Equatable, Sendable {
    public var name: String?
    public var person: Person.ID?
    public var enabled: Bool?
    public init(name: String? = nil, person: Person.ID? = nil, enabled: Bool? = nil) {
        self.name = name
        self.person = person
        self.enabled = enabled
    }
}

/// A Tag to add: what it answered over NFC, in hexadecimal, and whose it is.
public struct NewTag: Encodable, Equatable, Sendable {
    public var id: String
    public var publicKey: String
    public var challenge: String
    public var signature: String
    public var serial: String
    public var person: Person.ID
    public var name: String

    public init(id: String, publicKey: String, challenge: String, signature: String, serial: String, person: Person.ID, name: String) {
        self.id = id
        self.publicKey = publicKey
        self.challenge = challenge
        self.signature = signature
        self.serial = serial
        self.person = person
        self.name = name
    }

    enum CodingKeys: String, CodingKey { case id, publicKey = "public_key", challenge, signature, serial, person, name }
}

/// How far saved changes have got on their way to the Guard. `Settings` in the contract.
public struct Delivery: Decodable, Equatable, Sendable {
    public enum State: String, ContractEnum { case pending, sending, refused, delivered, unknown }
    public enum Reason: String, ContractEnum { case guardOffline = "guard_offline", armed, retrying, unknown }

    public struct Group: Decodable, Equatable, Sendable {
        public var name: String
        public var state: State
        public var reason: Reason?
        public init(name: String, state: State, reason: Reason? = nil) {
            self.name = name
            self.state = state
            self.reason = reason
        }
    }

    public struct User: Decodable, Equatable, Sendable {
        public var id: String
        public var state: String
        public init(id: String, state: String) {
            self.id = id
            self.state = state
        }
    }

    public struct Pins: Decodable, Equatable, Sendable {
        public var refused: Bool
        public var overdue: Bool
        public init(refused: Bool = false, overdue: Bool = false) {
            self.refused = refused
            self.overdue = overdue
        }
    }

    public var groups: [Group]
    public var users: [User]
    public var pins: Pins?

    public init(groups: [Group] = [], users: [User] = [], pins: Pins? = Pins()) {
        self.groups = groups
        self.users = users
        self.pins = pins
    }
}

/// What administrators can do, by way of Home Assistant. Throws `CommandError` or `Undelivered`.
/// Every change answers with the new list.
public protocol AlarmManagement: Sendable {
    func people() async throws -> People
    func change(_ person: Person, _ change: PersonChange) async throws -> People
    /// Takes the PIN away. The person stays in Home Assistant.
    func removePIN(of person: Person) async throws -> People
    /// Home Assistant writes down who looked and when.
    func viewPIN(of person: Person) async throws -> String
    func suggestPIN() async throws -> String
    func connect(_ other: People.Other, to person: Person) async throws -> People
    func remove(_ other: People.Other) async throws -> People
    func options() async throws -> Options
    func setOptions(_ values: [String: OptionValue], revision: String) async throws -> Options
    func rooms() async throws -> Rooms
    /// Changes the area of the device in Home Assistant itself. Nil takes it out of any.
    func setArea(_ area: Rooms.Area.ID?, of device: Rooms.Device.ID) async throws -> Rooms
    func detects() async throws -> Detects
    func setDetect(_ id: Detects.Item.ID, _ values: [String: OptionValue], revision: String) async throws -> Detects
    func removeDetect(_ id: Detects.Item.ID) async throws -> Detects
    /// Starts the pairing. Follow it with `job`.
    func pair(_ new: NewDetect) async throws -> Job
    func job(_ id: Job.ID) async throws -> Job
    func tags() async throws -> Tags
    func add(_ new: NewTag) async throws -> Tags
    func setTag(_ id: Tags.Item.ID, _ change: TagChange, revision: String) async throws -> Tags
    func removeTag(_ id: Tags.Item.ID) async throws -> Tags
    /// Send again what the Guard refused or has not confirmed.
    func retryDelivery() async throws
}
