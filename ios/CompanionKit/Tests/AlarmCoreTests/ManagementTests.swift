import CompanionAPI
import Foundation
import Synchronization
import Testing
@testable import AlarmCore

/// Home Assistant's lists, with a failure or a wait where the test wants one.
private final class FakeManagement: AlarmManagement {
    struct State: Sendable {
        var household = DemoHousehold()
        var failure: (any Error)?
        var log: [String] = []
        var gates: [String: AsyncStream<Void>] = [:]
    }

    let state = Mutex(State())
    var log: [String] { state.withLock { $0.log } }

    private func answer<Answer: Sendable>(_ name: String, _ body: @Sendable (inout DemoHousehold) throws -> Answer) async throws -> Answer {
        let result: Result<Answer, any Error> = state.withLock { state in
            state.log.append(name)
            if !["people", "options", "rooms", "detects", "tags"].contains(name), let failure = state.failure { return .failure(failure) }
            return Result { try body(&state.household) }
        }
        if let gate = state.withLock({ $0.gates[name] }) { for await _ in gate { break } }
        return try result.get()
    }

    func people() async throws -> People { try await answer("people") { $0.people } }
    func change(_ person: Person, _ change: PersonChange) async throws -> People {
        try await answer("change") { try $0.change(person, change) }
    }
    func removePIN(of person: Person) async throws -> People { try await answer("remove") { try $0.removePIN(person) } }
    func viewPIN(of person: Person) async throws -> String { try await answer("view") { try $0.view(person) } }
    func suggestPIN() async throws -> String { try await answer("suggest") { $0.suggest() } }
    func connect(_ other: People.Other, to person: Person) async throws -> People {
        try await answer("connect") { try $0.connect(other, person) }
    }
    func remove(_ other: People.Other) async throws -> People { try await answer("removeOther") { $0.remove(other) } }
    func options() async throws -> Options { try await answer("options") { $0.options } }
    func setOptions(_ values: [String: OptionValue], revision: String) async throws -> Options {
        let names = values.keys.sorted().joined(separator: ",")
        return try await answer("set \(names)") { try $0.set(values, revision) }
    }
    func rooms() async throws -> Rooms { try await answer("rooms") { $0.rooms } }
    func setArea(_ area: Rooms.Area.ID?, of device: Rooms.Device.ID) async throws -> Rooms {
        try await answer("room") { try $0.setArea(area, device) }
    }
    func detects() async throws -> Detects { try await answer("detects") { $0.detects } }
    func setDetect(_ id: String, _ values: [String: OptionValue], revision: String) async throws -> Detects {
        try await answer("setDetect") { try $0.setDetect(id, values, revision) }
    }
    func removeDetect(_ id: String) async throws -> Detects { try await answer("removeDetect") { try $0.removeDetect(id) } }
    func pair(_ new: NewDetect) async throws -> Job { try await answer("pair") { $0.pair(new) } }
    func job(_ id: String) async throws -> Job { try await answer("job") { try $0.ask(id) } }
    func tags() async throws -> Tags { try await answer("tags") { $0.tags } }
    func add(_ new: NewTag) async throws -> Tags { try await answer("addTag") { try $0.add(new) } }
    func setTag(_ id: String, _ change: TagChange, revision: String) async throws -> Tags {
        try await answer("setTag") { try $0.setTag(id, change, revision) }
    }
    func removeTag(_ id: String) async throws -> Tags { try await answer("removeTag") { try $0.removeTag(id) } }
    func retryDelivery() async throws { try await answer("retry") { _ in } }
}

@MainActor private func loaded() async throws -> (PeopleStore, FakeManagement) {
    let service = FakeManagement()
    let store = PeopleStore(service: service)
    await store.load()
    return (store, service)
}

extension PeopleStore {
    fileprivate func person(_ name: String) throws -> Person { try #require(people?.people.first { $0.name == name }) }
}

@MainActor @Suite(.timeLimit(.minutes(1))) struct ManagementTests {
    @Test func aDraftSendsOnlyWhatIsDifferent() async throws {
        let (store, _) = try await loaded()
        var jo = PersonDraft(try store.person("Jo"))
        #expect(jo.change == nil)
        jo.disarm = .pin
        #expect(jo.change == PersonChange(disarm: .pin))
        jo.isLimited = true
        jo.schedule.endMinute = 600
        #expect(jo.change == PersonChange(times: .only(jo.schedule), disarm: .pin))

        var cleaner = PersonDraft(try store.person("Cleaner"))
        #expect(cleaner.isLimited && cleaner.change == nil)
        cleaner.isLimited = false
        cleaner.enabled = false
        #expect(cleaner.change == PersonChange(enabled: false, times: .always))
    }

    @Test func nothingCanBeLimitedWithoutAPIN() async throws {
        let (store, _) = try await loaded()
        var tablet = PersonDraft(try store.person("Hall tablet"))
        #expect(!tablet.canLimit)
        tablet.enabled = false
        tablet.isLimited = true
        #expect(tablet.change == nil)
        tablet.pin = "9753"
        #expect(tablet.change == PersonChange(pin: "9753", enabled: false, times: .only(tablet.schedule)))
        // The Guard refuses limits for its owner.
        #expect(!PersonDraft(try store.person("Ann")).canLimit)
    }

    @Test(arguments: ["123", "123456789", "12a4", "١٢٣٤"]) func aWrongPINIsNotSent(pin: String) async throws {
        let (store, _) = try await loaded()
        var jo = PersonDraft(try store.person("Jo"))
        jo.pin = pin
        #expect(!jo.isPINValid && jo.change == nil)
    }

    @Test func impossibleTimesAreNotSent() async throws {
        let (store, _) = try await loaded()
        var jo = PersonDraft(try store.person("Jo"))
        jo.isLimited = true
        #expect(jo.isScheduleValid)
        jo.schedule.days = []
        #expect(jo.change == nil)
        jo.schedule = Schedule(days: [1], startMinute: 60, endMinute: 60)
        #expect(jo.change == nil)
        jo.schedule = Schedule(days: [1], startMinute: 60, endMinute: 61, startDate: "2027-02-01", endDate: "2027-01-31")
        #expect(jo.change == nil)
        jo.schedule.endDate = "2027-02-01"
        #expect(jo.change != nil)
    }

    @Test func aPINThatIsTakenIsRefusedAndNothingChanges() async throws {
        let (store, _) = try await loaded()
        let before = store.people
        var tablet = PersonDraft(try store.person("Hall tablet"))
        tablet.pin = "5678"
        #expect(await store.save(tablet) == .refused(.pinNotUnique))
        #expect(store.people == before)
        tablet.pin = "9753"
        #expect(await store.save(tablet) == nil)
        #expect(try store.person("Hall tablet").pin?.state == .notYetActive)
    }

    @Test func whatSomeoneElseChangedIsReadAgain() async throws {
        let (store, service) = try await loaded()
        var jo = PersonDraft(try store.person("Jo"))
        _ = try service.state.withLock { try $0.household.change(jo.person, PersonChange(disarm: .no)) }
        jo.disarm = .pin
        #expect(await store.save(jo) == .refused(.conflict))
        #expect(try store.person("Jo").disarm == .no)
    }

    @Test func withoutAnAnswerTheListIsReadAgain() async throws {
        let (store, service) = try await loaded()
        service.state.withLock { $0.failure = Undelivered.noAnswer }
        #expect(await store.removePIN(of: try store.person("Jo")) == .noAnswer)
        #expect(service.log == ["people", "remove", "people"])
        service.state.withLock { $0.failure = Undelivered.notSent }
        #expect(await store.removePIN(of: try store.person("Jo")) == .notSent)
        #expect(service.log.last == "remove")
    }

    /// Otherwise a removed PIN would seem to be back.
    @Test func anOlderListDoesNotUndoAChange() async throws {
        let (store, service) = try await loaded()
        let (gate, open) = AsyncStream<Void>.makeStream()
        service.state.withLock { $0.gates["people"] = gate }
        let loading = Task { await store.load() }
        while service.log.count < 2 { await Task.yield() }
        #expect(await store.removePIN(of: try store.person("Jo")) == nil)
        open.yield()
        await loading.value
        #expect(try store.person("Jo").pin == nil)
        #expect(store.people?.removing.map(\.name) == ["Jo"])
    }

    @Test func aPINIsOnlyAskedForAfterFaceID() async throws {
        let service = FakeManagement()
        let store = PeopleStore(service: service, confirmView: { false })
        await store.load()
        #expect(try await store.viewPIN(of: store.person("Jo")) == nil)
        #expect(!service.log.contains("view"))
        #expect(try await PeopleStore(service: service).viewPIN(of: store.person("Jo")) == "5678")
    }

    @Test func someoneWithAPINCannotGetAnother() async throws {
        let (store, _) = try await loaded()
        let sam = try #require(store.people?.others.first)
        #expect(store.candidates(for: sam).map(\.name) == ["Hall tablet"])
        #expect(store.candidates(for: .init(id: "x", name: "x", guardOwner: true)).isEmpty)
        #expect(await store.connect(sam, to: store.candidates(for: sam)[0]) == nil)
        #expect(store.people?.others.isEmpty == true)
    }

    @Test func anOptionLooksSavedAtOnceAndGoesBackIfItIsNot() async throws {
        let service = FakeManagement()
        let store = OptionsStore(service: service)
        await store.load()
        let (gate, open) = AsyncStream<Void>.makeStream()
        service.state.withLock { $0.gates["set exit_allowance_sec"] = gate; $0.failure = CommandError(code: .init(rawValue: "failed")) }
        let saving = Task { await store.set("exit_allowance_sec", .number(30)) }
        while !store.isBusy { await Task.yield() }
        #expect(store.value("exit_allowance_sec") == .number(30))
        open.yield()
        #expect(await saving.value == .refused(.init(rawValue: "failed")))
        #expect(store.value("exit_allowance_sec") == .number(60))
    }

    @Test func whatNeedsTheMicrophoneGoesOffWithIt() async throws {
        let service = FakeManagement()
        let store = OptionsStore(service: service)
        await store.load()
        #expect(store.isAvailable("away_glass_break_enabled"))
        #expect(await store.set("microphone_enabled", .flag(false)) == nil)
        #expect(service.log.last == "set away_glass_break_enabled,microphone_enabled")
        #expect(!store.isAvailable("away_glass_break_enabled"))
        #expect(store.value("away_glass_break_enabled") == .flag(false))
    }

    @Test func aRoomLooksSavedAtOnceAndGoesBackIfItIsNot() async throws {
        let service = FakeManagement()
        let store = RoomsStore(service: service)
        await store.load()
        let door = try #require(store.rooms?.devices.first { $0.name == "Front door" })
        #expect(store.area(of: door)?.name == "Hallway")
        let (gate, open) = AsyncStream<Void>.makeStream()
        service.state.withLock { $0.gates["room"] = gate; $0.failure = CommandError(code: .init(rawValue: "failed")) }
        let saving = Task { await store.set("ensuite", of: door) }
        while !store.isBusy { await Task.yield() }
        #expect(store.area(of: door)?.spoken == "Bathroom")
        open.yield()
        #expect(await saving.value == .refused(.init(rawValue: "failed")))
        #expect(store.area(of: door)?.name == "Hallway")

        service.state.withLock { $0.failure = nil; $0.gates = [:] }
        #expect(await store.set(nil, of: door) == nil)
        #expect(store.rooms?.devices.first { $0.id == door.id }?.area == nil)
    }

    @Test func aRoomThatIsGoneIsReadAgain() async throws {
        let service = FakeManagement()
        let store = RoomsStore(service: service)
        await store.load()
        let door = try #require(store.rooms?.devices.first)
        #expect(await store.set("cellar", of: door) == .refused(.notFound))
        #expect(service.log == ["rooms", "room", "rooms"])
    }

    @Test func theDemoShowsTheNewRoomOfASensor() async throws {
        let demo = DemoAlarm(answersAfter: .zero)
        let before = DemoAlarm.house(.disarmed)
        for await update in await demo.updates() {
            guard case .event(let event) = update, case .set(let house?) = event.guardian else { continue }
            if house.detects[0].room == before.detects[0].room {
                _ = try await demo.setArea("ensuite", of: before.detects[0].id)
            } else {
                #expect(house.detects[0].room == "Ensuite")
                break
            }
        }
    }

    @MainActor private func detects() async -> (DetectsStore, FakeManagement) {
        let service = FakeManagement()
        let store = DetectsStore(service: service, askEvery: .zero)
        await store.load()
        return (store, service)
    }

    private static let new = NewDetect(entryKey: "AB12CD", placement: .window, name: "Pantry", area: "kitchen")

    @Test func aDetectHasOnlyTheSettingsOfItsPlace() async throws {
        let (store, _) = await detects()
        func settings(_ placement: Placement) throws -> [String] {
            let item = try #require(store.detects?.detects.first { $0.placement == placement })
            return ["chime", "quiet_open", "motion", "pathlight", "alarm_home", "new"].filter { store.applies($0, to: item) }
        }
        #expect(try settings(.door) == ["chime", "quiet_open", "motion", "pathlight", "alarm_home"])
        #expect(try settings(.window) == ["chime", "quiet_open", "alarm_home"])
        #expect(try settings(.wall) == ["pathlight", "alarm_home"])
    }

    @Test func aDetectsSettingLooksSavedAtOnceAndGoesBackIfItIsNot() async throws {
        let (store, service) = await detects()
        let door = try #require(store.detects?.detects.first)
        let (gate, open) = AsyncStream<Void>.makeStream()
        service.state.withLock { $0.gates["setDetect"] = gate; $0.failure = CommandError(code: .init(rawValue: "failed")) }
        let saving = Task { await store.set("chime", .text("off"), of: door) }
        while !store.isBusy { await Task.yield() }
        #expect(store.value("chime", of: door) == .text("off"))
        open.yield()
        #expect(await saving.value == .refused(.init(rawValue: "failed")))
        #expect(store.value("chime", of: door) == .text("single"))

        service.state.withLock { $0.failure = nil; $0.gates = [:] }
        #expect(await store.set("name", .text("Garden door"), of: door) == nil)
        #expect(store.item(door.id)?.name == "Garden door")
        // Somebody else was faster.
        #expect(await store.set("chime", .text("off"), of: door) == .refused(.conflict))
        #expect(await store.remove(door) == nil)
        #expect(store.item(door.id) == nil)
    }

    @Test func pairingIsFollowedToItsEnd() async throws {
        let (store, _) = await detects()
        #expect(await store.pair(Self.new) == nil)
        #expect(store.pairing?.steps.first?.state == .running)
        #expect(await store.pair(Self.new) == .refused(.busy))
        store.endPairing()
        #expect(store.pairing != nil)  // not while it is running
        await store.followPairing()
        #expect(store.pairing?.state == .succeeded)
        #expect(store.detects?.detects.last?.name == "Pantry")
        store.endPairing()
        #expect(store.pairing == nil)
    }

    @Test func aPairingThatFailedSaysWhereAndCanBeTriedAgain() async throws {
        let (store, _) = await detects()
        var new = Self.new
        new.entryKey = "BADKEY"
        #expect(await store.pair(new) == nil)
        await store.followPairing()
        #expect(store.pairing?.error?.code == "detect_not_found")
        #expect(await store.pair(Self.new) == nil)
        await store.followPairing()
        #expect(store.pairing?.state == .succeeded)
    }

    @Test func aPairingWhoseStartWasNotAnsweredIsFound() async throws {
        let (store, service) = await detects()
        #expect(await store.pair(Self.new) == nil)
        // The app was started again, and the first answer is lost.
        let other = DetectsStore(service: service, askEvery: .zero)
        service.state.withLock { $0.failure = Undelivered.noAnswer }
        #expect(await other.pair(Self.new) == nil)
        #expect(other.pairing?.id == store.pairing?.id)
        service.state.withLock { $0.failure = nil }
        await other.followPairing()
        #expect(other.pairing?.state == .succeeded)
    }

    @Test func aRefusedPairingLeavesNothingBehind() async throws {
        let (store, service) = await detects()
        service.state.withLock { $0.failure = CommandError(code: .armed) }
        #expect(await store.pair(Self.new) == .refused(.armed))
        #expect(store.pairing == nil)
    }

    @Test func onlyAClearEntryKeyIsTakenFromALabel() {
        #expect(EntryKey(" ab12cd ")?.text == "AB12CD")
        for wrong in ["", "AB12C", "AB12CDE", "AB 2CD", "ÄB12CD"] { #expect(EntryKey(wrong) == nil) }
        #expect(EntryKey(scanned: "AB12CD")?.text == "AB12CD")
        #expect(EntryKey(scanned: "1V:235A$P:D$S:09AA01$E:18B4300000000002$C:AB12CD$")?.text == "AB12CD")
        for other in ["https://example.com/AB12CD", "S:09AA01$C:AB12CD$", "1V:235A$C:AB12$", "1V:1$C:AB12CD$C:EF34GH$"] {
            #expect(EntryKey(scanned: other) == nil)
        }
    }

    @Test func theDemoShowsANewDetect() async throws {
        let demo = DemoAlarm(answersAfter: .zero)
        var updates = await demo.updates().makeAsyncIterator()
        var job = try await demo.pair(Self.new)
        while job.state == .running { job = try await demo.job(job.id) }
        while let update = await updates.next() {
            guard case .event(let event) = update, case .set(let house?) = event.guardian,
                  let pantry = house.detects.first(where: { $0.name == "Pantry" }) else { continue }
            #expect(pantry.room == "Kitchen" && pantry.open == false)
            break
        }
    }

    @MainActor private func tags() async -> (TagsStore, FakeManagement) {
        let service = FakeManagement()
        let store = TagsStore(service: service)
        await store.load()
        return (store, service)
    }

    @Test func aTagIsAddedChangedAndRemoved() async throws {
        let (store, _) = await tags()
        #expect(store.obstacle == nil && store.tags?.people.map(\.name) == ["Ann", "Jo", "Cleaner"])
        #expect(await store.add(DemoAlarm.tagToRead, name: "Bag", person: "user:2") == nil)
        let bag = try #require(store.item(DemoAlarm.tagToRead.id))
        #expect(bag.personName == "Jo" && bag.enabled && bag.active)
        #expect(await store.add(DemoAlarm.tagToRead, name: "Other", person: "user:1") == .refused(.alreadyDone))
        #expect(await store.change(bag, .init(name: "Car", person: "person:3")) == nil)
        let car = try #require(store.item(bag.id))
        #expect(car.name == "Car" && car.personName == "Cleaner" && car.enabled && !car.active)  // outside the PIN's times
        #expect(await store.change(bag, .init(enabled: false)) == .refused(.conflict))
        #expect(store.item(bag.id) == car)
        #expect(await store.remove(car) == nil && store.item(bag.id) == nil)
        #expect(await store.remove(car) == nil)  // somebody else was faster
    }

    @Test func aTagThatWasSavedWithoutAnAnswerIsAdded() async throws {
        let (store, service) = await tags()
        service.state.withLock { _ = try? $0.household.add(NewTag(id: DemoAlarm.tagToRead.id, publicKey: "", challenge: "", signature: "",
                                                                  serial: "", person: "user:2", name: "Bag")) }
        #expect(await store.add(DemoAlarm.tagToRead, name: "Bag", person: "user:2") == nil)
        service.state.withLock { $0.failure = Undelivered.noAnswer }
        #expect(await store.add(DemoAlarm.tagToRead, name: "Bag", person: "user:2") == nil)
        #expect(await store.add(DemoAlarm.tagToRead, name: "Bag", person: "user:1") == .noAnswer)
    }

    @Test func aTagGoesWithThePIN() async throws {
        let (store, service) = await tags()
        let jo = try #require(service.state.withLock { $0.household.people.people.first { $0.name == "Jo" } })
        #expect(await store.add(DemoAlarm.tagToRead, name: "Bag", person: jo.id) == nil)
        _ = try await service.removePIN(of: jo)
        await store.load()
        #expect(store.item(DemoAlarm.tagToRead.id) == nil && store.tags?.people.contains { $0.id == jo.id } == false)
    }

    @Test func whatStandsInTheWayOfAnotherTag() async throws {
        let service = FakeManagement()
        let store = TagsStore(service: service)
        #expect(store.obstacle == nil)
        await store.load()
        for number in 0..<9 {
            _ = try await service.add(NewTag(id: "\(number)", publicKey: "", challenge: "", signature: "", serial: "", person: "user:1", name: "T"))
        }
        await store.load()
        #expect(store.obstacle == .full(10))
    }

    @Test func deliveryIsOnlyMentionedWhenItNeedsAttention() {
        func delivery(_ name: String, _ state: Delivery.State, _ reason: Delivery.Reason? = nil,
                      pins: Delivery.Pins = .init()) -> Delivery {
            Delivery(groups: [.init(name: name, state: state, reason: reason)], pins: pins)
        }
        #expect(delivery("motion", .sending).optionsConcern == nil)
        #expect(delivery("motion", .pending).optionsConcern == nil)
        #expect(delivery("motion", .pending, .guardOffline).optionsConcern == .guardOffline)
        #expect(delivery("motion", .refused).optionsConcern == .refused)
        #expect(delivery("motion", .refused).peopleConcern == nil)
        #expect(delivery("detects", .refused).optionsConcern == nil)
        #expect(delivery("location", .refused).optionsConcern == nil)
        #expect(delivery("location", .refused).roomsConcern == .refused)
        #expect(delivery("location", .sending).roomsConcern == nil)
        #expect(delivery("nest_tags", .delivered, pins: .init(refused: true)).tagsConcern == nil)
        #expect(delivery("nest_tags", .sending).tagsConcern == nil)
        #expect(delivery("nest_tags", .pending).tagsConcern == nil)
        #expect(delivery("nest_tags", .pending, .retrying).tagsConcern == .late)
        #expect(delivery("nest_tags", .pending, .guardOffline).tagsConcern == .guardOffline)
        #expect(delivery("nest_tags", .pending, pins: .init(refused: true)).tagsConcern == .refused)
        #expect(delivery("nest_tags", .refused).tagsConcern == .refused && delivery("nest_tags", .refused).peopleConcern == nil)
        #expect(delivery("passcodes", .pending, .guardOffline).peopleConcern == .guardOffline)
        #expect(delivery("passcodes", .pending, pins: .init(overdue: true)).peopleConcern == .late)
    }
}
