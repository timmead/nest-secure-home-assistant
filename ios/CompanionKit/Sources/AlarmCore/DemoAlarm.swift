import CompanionAPI
import Foundation

/// An alarm without a Home Assistant, for previews, screenshots and trying the app out.
/// Its PIN is 1234.
public actor DemoAlarm: AlarmService, AlarmManagement {
    public static let pin = "1234"

    public enum Scene: String, CaseIterable, Sendable {
        case disarmed, arming, home, away
        case entryDelay = "entry_delay"
        case alarm, offline
        /// Home Assistant itself does not answer.
        case lost
        /// Home Assistant is there, but has no Guard yet.
        case setup
    }

    private let exitDelay: TimeInterval
    private let right: Right
    private let answersAfter: Duration
    private let scene: Scene
    private var state: Guard
    private var household = DemoHousehold()
    private var past: [ActivityEntry]
    private var stream: AsyncStream<ServiceUpdate>.Continuation?
    private var countdown: Task<Void, Never>?

    public init(scene: Scene = .disarmed, right: Right = .yes, exitDelay: TimeInterval = 30,
                answersAfter: Duration = .milliseconds(700)) {
        self.scene = scene
        self.right = right
        self.exitDelay = exitDelay
        self.answersAfter = answersAfter
        state = Self.house(scene)
        past = Self.history(scene)
    }

    /// What led to the scene, newest first.
    static func history(_ scene: Scene, now: Int64 = time()) -> [ActivityEntry] {
        let minute: Int64 = 60_000
        let recent: [(Int64, ActivityEntry.Kind, String?, ActivityEntry.How?, String?)] = switch scene {
        case .disarmed, .arming, .offline, .lost, .home, .setup: []
        case .away: [(45, .armedAway, "Ann", .app, nil)]
        case .entryDelay: [(0, .entryDelay, nil, nil, "Door or window opened"), (45, .armedAway, "Ann", .app, nil)]
        case .alarm: [(1, .alarm, nil, nil, "Door or window opened"), (2, .entryDelay, nil, nil, "Door or window opened"),
                      (45, .armedAway, "Ann", .app, nil)]
        }
        let before: [(Int64, ActivityEntry.Kind, String?, ActivityEntry.How?, String?)] = [
            (130, .disarmed, "Jo", .keypad, nil), (610, .armedAway, "Ann", .app, nil), (640, .disarmed, "Ann", .app, nil),
            (1130, .armedHome, nil, .keypad, nil), (1500, .disarmed, "Jo", .tag, nil),
        ]
        return (recent + before).enumerated().map { index, entry in
            ActivityEntry(id: "past\(index)", at: now - entry.0 * minute, kind: entry.1, who: entry.2, how: entry.3,
                          cause: entry.4)
        }
    }

    public func activity(limit: Int) -> Activity { Activity(entries: Array(past.prefix(limit))) }

    private func note(_ kind: ActivityEntry.Kind, who: String? = nil, how: ActivityEntry.How? = nil) {
        past.insert(ActivityEntry(id: "new\(past.count)", at: Self.time(), kind: kind, who: who, how: how), at: 0)
    }

    public static func house(_ scene: Scene) -> Guard {
        let soon = Int64((Date().timeIntervalSince1970 + 24) * 1000)
        var house = Guard(id: "18b4300000000001", name: "Guard", room: "Hallway", mode: .disarmed, phase: .disarmed, detects: [
            Detect(id: "18b4300000000002", name: "Front door", room: "Hallway", placement: .door, open: false),
            Detect(id: "18b4300000000003", name: "Kitchen window", room: "Kitchen", placement: .window, open: false),
            Detect(id: "18b4300000000004", name: "Patio door", room: "Lounge", placement: .door, open: true),
            Detect(id: "18b4300000000005", name: "Landing", room: "Upstairs", placement: .wall, open: nil,
                   battery: "low"),
        ])
        switch scene {
        case .disarmed, .setup: break
        case .arming: (house.mode, house.phase, house.countdownEnds) = (.away, .arming, soon)
        case .home, .lost: (house.mode, house.phase) = (.home, .armed)
        case .away: (house.mode, house.phase) = (.away, .armed)
        case .entryDelay:
            (house.mode, house.phase, house.countdownEnds) = (.away, .entryDelay, soon)
            house.detects[0].open = true
        case .alarm:
            (house.mode, house.phase) = (.away, .alarm)
            house.detects[0].open = true
        case .offline:
            (house.mode, house.phase, house.online) = (.home, .armed, false)
        }
        return house
    }

    public func updates() -> AsyncStream<ServiceUpdate> {
        let (updates, stream) = AsyncStream.makeStream(of: ServiceUpdate.self)
        self.stream = stream
        stream.yield(.connected(answer()))
        stream.yield(.event(Event(serverTime: Self.time(), guardian: .set(scene == .setup ? nil : state),
                                  app: .set(AppState(setupStep: scene == .setup ? .provision : .done)),
                                  delivery: .set(household.delivery))))
        if scene == .lost { stream.yield(.interrupted(.unreachable)) }
        return updates
    }

    public func retryNow() {}

    public func info() -> Info { answer() }

    private func answer() -> Info {
        Info(capabilities: ["alarm", "activity"] + (scene == .setup ? [] : ["people", "options", "rooms", "detects", "tags"]),
             versions: .init(integration: "demo", app: "demo"), may: .init(view: true, control: true, manage: true),
             disarm: right)
    }

    public func arm(_ mode: Mode, pin: String?) async throws -> Outcome {
        try? await Task.sleep(for: answersAfter)
        countdown?.cancel()
        (state.mode, state.phase) = (mode, .arming)
        state.countdownEnds = Self.time() + Int64(exitDelay * 1000)
        note(mode == .home ? .armedHome : .armedAway, who: "Ann", how: .app)
        report()
        countdown = Task {
            guard (try? await Task.sleep(for: .seconds(exitDelay))) != nil else { return }
            (state.phase, state.countdownEnds) = (.armed, nil)
            report()
        }
        return Outcome(.confirmed)
    }

    public func disarm(pin: String?) async throws -> Outcome {
        try? await Task.sleep(for: answersAfter)
        if right != .yes {
            guard right != .no else { throw CommandError(code: .notAllowed) }
            guard let pin else { throw CommandError(code: .pinRequired) }
            guard pin == Self.pin else { throw CommandError(code: .pinInvalid) }
        }
        countdown?.cancel()
        (state.mode, state.phase, state.countdownEnds) = (.disarmed, .disarmed, nil)
        note(.disarmed, who: "Ann", how: .app)
        report()
        return Outcome(.confirmed)
    }

    public func panic() async throws -> Outcome {
        try? await Task.sleep(for: answersAfter)
        countdown?.cancel()
        (state.phase, state.countdownEnds) = (.alarm, nil)
        note(.panic)
        report()
        return Outcome(.confirmed)
    }

    // MARK: Management

    private func manage<Answer>(_ body: (inout DemoHousehold) throws -> Answer) async throws -> Answer {
        try? await Task.sleep(for: answersAfter)
        let answer = try body(&household)
        reportDelivery()
        if !household.isDelivered {
            Task {
                try? await Task.sleep(for: answersAfter * 5)
                household.deliver()
                reportDelivery()
            }
        }
        return answer
    }

    private func reportDelivery() {
        stream?.yield(.event(Event(serverTime: Self.time(), delivery: .set(household.delivery))))
    }

    public func people() -> People { household.people }
    public func options() -> Options { household.options }
    public func suggestPIN() -> String { household.suggest() }
    public func retryDelivery() {}
    public func viewPIN(of person: Person) async throws -> String { try await manage { try $0.view(person) } }
    public func change(_ person: Person, _ change: PersonChange) async throws -> People {
        try await manage { try $0.change(person, change) }
    }
    public func removePIN(of person: Person) async throws -> People { try await manage { try $0.removePIN(person) } }
    public func connect(_ other: People.Other, to person: Person) async throws -> People {
        try await manage { try $0.connect(other, person) }
    }
    public func remove(_ other: People.Other) async throws -> People { try await manage { $0.remove(other) } }
    public func setOptions(_ values: [String: OptionValue], revision: String) async throws -> Options {
        try await manage { try $0.set(values, revision) }
    }

    public func tags() -> Tags { household.tags }
    public func add(_ new: NewTag) async throws -> Tags { try await manage { try $0.add(new) } }
    public func setTag(_ id: Tags.Item.ID, _ change: TagChange, revision: String) async throws -> Tags {
        try await manage { try $0.setTag(id, change, revision) }
    }
    public func removeTag(_ id: Tags.Item.ID) async throws -> Tags { try await manage { try $0.removeTag(id) } }
    /// As if a Tag had been held to the iPhone.
    public nonisolated static var tagToRead: TagIdentity { DemoHousehold.tagToRead }

    public func rooms() -> Rooms { household.rooms }
    public func setArea(_ area: Rooms.Area.ID?, of device: Rooms.Device.ID) async throws -> Rooms {
        let rooms = try await manage { try $0.setArea(area, device) }
        let name = rooms.areas.first { $0.id == area }?.name
        if device == state.id { state.room = name }
        if let index = state.detects.firstIndex(where: { $0.id == device }) { state.detects[index].room = name }
        report()
        return rooms
    }

    public func detects() -> Detects { household.detects }

    private func mayChangeDetects() throws {
        guard state.mode == .disarmed else { throw CommandError(code: .armed) }
    }

    public func setDetect(_ id: Detects.Item.ID, _ values: [String: OptionValue], revision: String) async throws -> Detects {
        let detects = try await manage { try $0.setDetect(id, values, revision) }
        reportDetects()
        return detects
    }

    public func removeDetect(_ id: Detects.Item.ID) async throws -> Detects {
        try mayChangeDetects()
        let detects = try await manage { try $0.removeDetect(id) }
        reportDetects()
        return detects
    }

    public func pair(_ new: NewDetect) async throws -> Job {
        try mayChangeDetects()
        return try await manage { $0.pair(new) }
    }

    public func job(_ id: Job.ID) async throws -> Job {
        let job = try household.ask(id)
        if job.state == .succeeded { reportDetects() }
        return job
    }

    /// The sensors on the home screen are those that are paired.
    private func reportDetects() {
        state.detects = household.detects.detects.map { item in
            var detect = state.detects.first { $0.id == item.id }
                ?? Detect(id: item.id, name: item.name, placement: item.placement, open: false)
            let area = household.rooms.devices.first { $0.id == item.id }?.area
            (detect.name, detect.placement) = (item.name, item.placement)
            detect.room = household.rooms.areas.first { $0.id == area }?.name
            detect.open = item.placement == .wall ? nil : detect.open ?? false
            return detect
        }
        report()
    }

    private func report() { stream?.yield(.event(Event(serverTime: Self.time(), guardian: .set(state)))) }

    private static func time() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }
}
