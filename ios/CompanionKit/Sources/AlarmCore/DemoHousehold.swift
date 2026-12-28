import CompanionAPI
import Foundation

/// The people, options and rooms of the demo. Follows the rules of the real ones, so that the screens can
/// be tried with them.
struct DemoHousehold {
    private(set) var people = People(people: [
        Person(id: "user:1", name: "Ann", owner: true, disarm: .yes, pin: .init(state: .active, guardOwner: true)),
        Person(id: "user:2", name: "Jo", disarm: .yes, pin: .init(state: .active)),
        Person(id: "person:3", name: "Cleaner", disarm: nil,
               pin: .init(state: .off, schedule: Schedule(days: [2, 5], startMinute: 540, endMinute: 720))),
        Person(id: "user:4", name: "Hall tablet", disarm: .no),
    ], others: [.init(id: "g9", name: "Sam")])

    private(set) var options: Options = {
        let seconds = [0, 15, 30, 45, 60, 120, 180, 300].map(OptionValue.number)
        let glass = Options.Field(requires: "microphone_enabled")
        return Options(revision: "1", values: [
            "exit_allowance_sec": .number(60), "prealarm_home_sec": .number(30), "prealarm_away_sec": .number(30),
            "arming_requires_auth": .flag(false), "bypass_feature_enabled": .flag(true),
            "motion_detection_enabled": .flag(true), "home_motion_enabled": .flag(false),
            "away_motion_enabled": .flag(true), "pet_rejection_enabled": .flag(false),
            "microphone_enabled": .flag(true), "home_glass_break_enabled": .flag(false),
            "away_glass_break_enabled": .flag(true),
        ], fields: [
            "exit_allowance_sec": .init(choices: seconds), "prealarm_home_sec": .init(choices: seconds),
            "prealarm_away_sec": .init(choices: seconds), "arming_requires_auth": .init(),
            "bypass_feature_enabled": .init(), "motion_detection_enabled": .init(), "home_motion_enabled": .init(),
            "away_motion_enabled": .init(), "pet_rejection_enabled": .init(), "microphone_enabled": .init(),
            "home_glass_break_enabled": glass, "away_glass_break_enabled": glass,
        ])
    }()

    private(set) var rooms = Rooms(areas: [
        .init(id: "ensuite", name: "Ensuite", spoken: "Bathroom"), .init(id: "hall", name: "Hallway", spoken: "Hallway"),
        .init(id: "kitchen", name: "Kitchen", spoken: "Kitchen"), .init(id: "laundry", name: "Laundry"),
        .init(id: "lounge", name: "Lounge", spoken: "Living Room"), .init(id: "upstairs", name: "Upstairs", spoken: "Upstairs"),
    ], devices: [
        .init(id: "18b4300000000001", name: "Nest Guard", area: "hall"),
        .init(id: "18b4300000000002", name: "Front door", area: "hall"),
        .init(id: "18b4300000000003", name: "Kitchen window", area: "kitchen"),
        .init(id: "18b4300000000004", name: "Patio door", area: "lounge"),
        .init(id: "18b4300000000005", name: "Landing", area: "upstairs"),
    ])

    private var pins = ["user:1": DemoAlarm.pin, "user:2": "5678", "person:3": "24680", "g9": "1357"]
    private var changes = 1

    var delivery: Delivery {
        Delivery(users: people.people.compactMap { person in
            person.pin.map { .init(id: person.id, state: $0.state.rawValue) }
        } + people.removing.map { .init(id: $0.name, state: "removing") })
    }

    var isDelivered: Bool {
        people.removing.isEmpty && !people.people.contains { [.changing, .notYetActive].contains($0.pin?.state) }
    }

    /// The Guard has everything now.
    mutating func deliver() {
        people.removing = []
        for index in people.people.indices {
            guard let pin = people.people[index].pin else { continue }
            // Limited times count as "not now", so that the demo shows such a person.
            people.people[index].pin?.state = pin.enabled && pin.schedule == nil ? .active : .off
        }
    }

    private func index(of person: Person) throws -> Int {
        guard let index = people.people.firstIndex(where: { $0.id == person.id }) else { throw CommandError(code: .notFound) }
        return index
    }

    private mutating func nextRevision() -> String {
        changes += 1
        return "\(changes)"
    }

    mutating func change(_ person: Person, _ change: PersonChange) throws -> People {
        let index = try index(of: person)
        var new = people.people[index]
        guard new.revision == person.revision else { throw CommandError(code: .conflict) }
        if let pin = change.pin {
            guard !pins.contains(where: { $0.key != person.id && $0.value == pin }) else {
                throw CommandError(code: .pinNotUnique, field: "pin")
            }
            pins[person.id] = pin
            new.pin = new.pin ?? .init(state: .notYetActive)
            new.pin?.state = person.pin == nil ? .notYetActive : .changing
        }
        if var pin = new.pin, change.enabled != nil || change.times != nil {
            pin.enabled = change.enabled ?? pin.enabled
            switch change.times {
            case .always: pin.schedule = nil
            case .only(let schedule): pin.schedule = schedule
            case nil: break
            }
            pin.state = .changing
            new.pin = pin
        }
        if person.pin == nil, new.pin != nil { new.pin?.state = .notYetActive }
        if let right = change.disarm { new.disarm = right }
        new.revision = nextRevision()
        people.people[index] = new
        return people
    }

    mutating func removePIN(_ person: Person) throws -> People {
        let index = try index(of: person)
        pins[person.id] = nil
        people.people[index].pin = nil
        people.people[index].revision = nextRevision()
        people.removing.append(.init(name: person.name))
        return people
    }

    mutating func view(_ person: Person) throws -> String {
        let index = try index(of: person)
        guard let pin = pins[person.id] else { throw CommandError(code: .notFound) }
        people.people[index].pin?.viewed = .init(at: Date().ISO8601Format(), by: "Ann")
        return pin
    }

    func suggest() -> String {
        var pin = ""
        repeat { pin = String((0..<6).map { _ in Character(String(Int.random(in: 0...9))) }) } while pins.values.contains(pin)
        return pin
    }

    mutating func connect(_ other: People.Other, _ person: Person) throws -> People {
        let index = try index(of: person)
        guard people.people[index].pin == nil else { throw CommandError(code: .conflict) }
        people.people[index].pin = .init(state: other.state, guardOwner: other.guardOwner)
        people.people[index].revision = nextRevision()
        (pins[person.id], pins[other.id]) = (pins[other.id], nil)
        people.others.removeAll { $0.id == other.id }
        return people
    }

    mutating func remove(_ other: People.Other) -> People {
        people.others.removeAll { $0.id == other.id }
        people.removing.append(.init(name: other.name))
        pins[other.id] = nil
        return people
    }

    mutating func setArea(_ area: Rooms.Area.ID?, _ device: Rooms.Device.ID) throws -> Rooms {
        guard let index = rooms.devices.firstIndex(where: { $0.id == device }),
              area == nil || rooms.areas.contains(where: { $0.id == area }) else { throw CommandError(code: .notFound) }
        rooms.devices[index].area = area
        return rooms
    }

    mutating func set(_ values: [String: OptionValue], _ revision: String) throws -> Options {
        guard revision == options.revision else { throw CommandError(code: .conflict) }
        options.values.merge(values) { $1 }
        options.revision = nextRevision()
        return options
    }
}
