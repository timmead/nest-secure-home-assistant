import CompanionAPI
import Foundation

/// The people, options, rooms, Detects and Tags of the demo. Follows the rules of the real ones, so that the screens can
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
        .init(id: "18b4300000000001", name: "Guard", area: "hall"),
        .init(id: "18b4300000000002", name: "Front door", area: "hall"),
        .init(id: "18b4300000000003", name: "Kitchen window", area: "kitchen"),
        .init(id: "18b4300000000004", name: "Patio door", area: "lounge"),
        .init(id: "18b4300000000005", name: "Landing", area: "upstairs"),
    ])

    private(set) var detects: Detects = {
        func item(_ number: Int, _ name: String, _ placement: Placement, battery: String = "ok") -> Detects.Item {
            Detects.Item(id: "18b430000000000\(number)", values: values(name, placement), revision: "1", battery: battery,
                         serial: "00AA00AA0000000\(number)", version: "1.3-2")
        }
        let onDoors: [Placement] = [.door, .window]
        func choices(_ names: String...) -> [OptionValue] { names.map(OptionValue.text) }
        return Detects(detects: [
            item(2, "Front door", .door), item(3, "Kitchen window", .window), item(5, "Landing", .wall, battery: "low"),
            item(4, "Patio door", .door),
        ], fields: [
            "name": .init(), "placement": .init(choices: choices("door", "window", "wall")),
            "chime": .init(choices: choices("off", "single", "double"), placements: onDoors),
            "quiet_open": .init(placements: onDoors), "motion": .init(placements: [.door]),
            "pathlight": .init(choices: choices("off", "low", "medium", "high"), placements: [.door, .wall]),
            "alarm_home": .init(), "alarm_away": .init(),
        ])
    }()

    private static func values(_ name: String, _ placement: Placement) -> [String: OptionValue] {
        ["name": .text(name), "placement": .text(placement.rawValue), "chime": .text("single"), "quiet_open": .flag(true),
         "motion": .flag(true), "pathlight": .text("low"), "alarm_home": .flag(true), "alarm_away": .flag(true)]
    }

    private var savedTags = [Tags.Item(id: "18b43000000000d1", name: "Ann's keys", serial: "00AA00AA00000011", person: "user:1",
                                        personName: "Ann", revision: "1")]
    /// What the demo reads instead of a Tag.
    static let tagToRead = TagIdentity(id: "18b43000000000d2", serial: "00AA00AA00000012", publicKey: Data([4]),
                                       challenge: Data([0]), signature: Data([0]))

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
        savedTags.removeAll { $0.person == person.id }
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

    /// Pairing with this Entry Key fails.
    static let badKey = "BADKEY"
    private static let steps = ["connect", "find", "join", "register", "save"]
    private var pairing: (job: Job, new: NewDetect)?

    mutating func pair(_ new: NewDetect) -> Job {
        if var running = pairing?.job, running.state == .running {
            running.attached = true
            return running
        }
        var job = Job(id: "j-\(nextRevision())", steps: Self.steps.map { .init(name: $0) }, attached: false)
        job.steps[0].state = .running
        pairing = (job, new)
        detects.pairing = job
        return job
    }

    /// Each question brings the pairing one step further.
    mutating func ask(_ id: Job.ID) throws -> Job {
        guard var job = pairing?.job, let new = pairing?.new, job.id == id else { throw CommandError(code: .notFound) }
        if let at = job.steps.firstIndex(where: { $0.state == .running }) {
            let fails = new.entryKey == Self.badKey && job.steps[at].name == "find"
            job.steps[at].state = fails ? .failed : .done
            if fails {
                (job.state, job.error) = (.failed, .init(code: "detect_not_found"))
            } else if at + 1 < job.steps.count {
                job.steps[at + 1].state = .running
            } else {
                job.state = .succeeded
                let id = "18b43000000000\(new.entryKey.utf8.reduce(0) { ($0 + Int($1)) % 90 } + 10)"
                if !detects.detects.contains(where: { $0.id == id }) {
                    detects.detects.append(.init(id: id, values: Self.values(new.name, new.placement), revision: nextRevision()))
                    rooms.devices.append(.init(id: id, name: new.name, area: new.area))
                }
            }
            pairing?.job = job
            detects.pairing = job.state == .running ? job : nil
        }
        return job
    }

    mutating func setDetect(_ id: Detects.Item.ID, _ values: [String: OptionValue], _ revision: String) throws -> Detects {
        guard let index = detects.detects.firstIndex(where: { $0.id == id }) else { throw CommandError(code: .notFound) }
        guard detects.detects[index].revision == revision else { throw CommandError(code: .conflict) }
        detects.detects[index].values.merge(values) { $1 }
        detects.detects[index].revision = nextRevision()
        if let device = rooms.devices.firstIndex(where: { $0.id == id }) { rooms.devices[device].name = detects.detects[index].name }
        return detects
    }

    mutating func removeDetect(_ id: Detects.Item.ID) throws -> Detects {
        guard detects.detects.contains(where: { $0.id == id }) else { throw CommandError(code: .notFound) }
        detects.detects.removeAll { $0.id == id }
        rooms.devices.removeAll { $0.id == id }
        return detects
    }

    var tags: Tags {
        Tags(tags: savedTags.map { tag in
            var tag = tag
            let person = people.people.first { $0.id == tag.person }
            tag.personName = person?.name ?? tag.personName
            tag.active = tag.enabled && person?.pin.map { $0.enabled && $0.schedule == nil } == true
            return tag
        }.sorted { $0.name < $1.name }, people: people.people.filter { $0.pin != nil }.map { .init(id: $0.id, name: $0.name) })
    }

    private func mayHaveATag(_ person: Person.ID?) throws {
        guard tags.people.contains(where: { $0.id == person }) else {
            throw CommandError(code: .init(rawValue: "invalid"), field: "person")
        }
    }

    mutating func add(_ new: NewTag) throws -> Tags {
        guard !savedTags.contains(where: { $0.id == new.id }) else { throw CommandError(code: .alreadyDone) }
        try mayHaveATag(new.person)
        savedTags.append(.init(id: new.id, name: new.name, serial: new.serial, person: new.person, personName: "",
                               revision: nextRevision()))
        return tags
    }

    mutating func setTag(_ id: Tags.Item.ID, _ change: TagChange, _ revision: String) throws -> Tags {
        guard let index = savedTags.firstIndex(where: { $0.id == id }) else { throw CommandError(code: .notFound) }
        guard savedTags[index].revision == revision else { throw CommandError(code: .conflict) }
        if let person = change.person {
            try mayHaveATag(person)
            savedTags[index].person = person
        }
        savedTags[index].name = change.name ?? savedTags[index].name
        savedTags[index].enabled = change.enabled ?? savedTags[index].enabled
        savedTags[index].revision = nextRevision()
        return tags
    }

    mutating func removeTag(_ id: Tags.Item.ID) throws -> Tags {
        guard savedTags.contains(where: { $0.id == id }) else { throw CommandError(code: .notFound) }
        savedTags.removeAll { $0.id == id }
        return tags
    }

    mutating func set(_ values: [String: OptionValue], _ revision: String) throws -> Options {
        guard revision == options.revision else { throw CommandError(code: .conflict) }
        options.values.merge(values) { $1 }
        detects.quietOpen = options.values["bypass_feature_enabled"] == .flag(true)
        options.revision = nextRevision()
        return options
    }
}
