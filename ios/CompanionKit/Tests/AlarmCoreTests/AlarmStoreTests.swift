import CompanionAPI
import Foundation
import Synchronization
import Testing
@testable import AlarmCore

/// Home Assistant as the test wants it.
private final class FakeAlarm: AlarmService {
    let stream: AsyncStream<ServiceUpdate>
    let push: AsyncStream<ServiceUpdate>.Continuation
    private let state: Mutex<State>

    struct State: Sendable {
        var info: Info
        var answers: [Result<Outcome, any Error>] = []
        var commands: [String] = []
        var activity: Activity?
        /// A command waits here until the test lets it go on.
        var gate: AsyncStream<Void>?
    }

    init(right: Right? = .yes, control: Bool = true) {
        (stream, push) = AsyncStream.makeStream()
        state = Mutex(State(info: Info(capabilities: ["alarm", "activity"], versions: .init(integration: "1", app: "1"),
                                       may: .init(view: true, control: control, manage: false), disarm: right)))
    }

    var commands: [String] { state.withLock { $0.commands } }
    func change(_ body: (inout State) -> Void) { state.withLock { body(&$0) } }

    func updates() -> AsyncStream<ServiceUpdate> { stream }
    func retryNow() {}
    func info() throws -> Info { state.withLock { $0.info } }

    private func answer(_ command: String) async throws -> Outcome {
        let (gate, answer) = state.withLock { state in
            state.commands.append(command)
            return (state.gate, state.answers.isEmpty ? .success(Outcome(.confirmed)) : state.answers.removeFirst())
        }
        if let gate { for await _ in gate { break } }
        return try answer.get()
    }

    func activity(limit: Int) throws -> Activity {
        guard let activity = state.withLock({ $0.activity }) else { throw Undelivered.noAnswer }
        return activity
    }
    func arm(_ mode: Mode, pin: String?) async throws -> Outcome { try await answer("arm \(mode) \(pin ?? "-")") }
    func disarm(pin: String?) async throws -> Outcome { try await answer("disarm \(pin ?? "-")") }
    func panic() async throws -> Outcome { try await answer("panic") }
}

private func house(_ mode: Mode?, _ phase: Phase?, ends: Int64? = nil, pinToArm: Bool = false) -> Guard {
    Guard(id: "g", name: "Guard", mode: mode, phase: phase, countdownEnds: ends, pinToArm: pinToArm)
}

private func event(_ guardian: Guard?, time: Int64 = 0) -> ServiceUpdate {
    .event(Event(serverTime: time, guardian: .set(guardian), app: .set(AppState())))
}

@MainActor private func until(_ what: String, _ true: () -> Bool) async {
    let deadline = ContinuousClock.now + .seconds(5)
    while !`true`() {
        guard .now < deadline else { Issue.record("never: \(what)"); return }
        try? await Task.sleep(for: .milliseconds(1))
    }
}

@MainActor private func start(_ alarm: FakeAlarm, _ guardian: Guard?, now: Date = Date(timeIntervalSince1970: 0),
                              face: Bool = true) async -> AlarmStore {
    let store = AlarmStore(service: alarm, now: { now }, confirmDisarm: { face })
    Task { await store.run() }
    alarm.push.yield(.connected(try? alarm.info()))
    alarm.push.yield(event(guardian))
    await until("live") { store.connection == .live }
    return store
}

@MainActor @Suite(.timeLimit(.minutes(1))) struct AlarmStoreTests {
    @Test func theStateIsOnlyWhatTheGuardReported() async {
        let alarm = FakeAlarm()
        let store = await start(alarm, house(.disarmed, .disarmed))
        await store.arm(.away)
        #expect(alarm.commands == ["arm away -"])
        #expect(store.guardian?.mode == .disarmed)  // answered, and still not reported
        alarm.push.yield(event(house(.away, .arming)))
        await until("arming") { store.guardian?.phase == .arming }
    }

    @Test func oneCommandAtATimeExceptPanic() async {
        let alarm = FakeAlarm()
        let store = await start(alarm, house(.away, .armed))
        let (gate, open) = AsyncStream.makeStream(of: Void.self)
        alarm.change { $0.gate = gate }
        let disarming = Task { await store.disarm() }
        await until("pending") { store.pending == .disarm }
        await store.arm(.home)
        #expect(!store.canDisarm && store.canPanic)
        alarm.change { $0.gate = nil }
        await store.panic()
        #expect(store.pending == .disarm)
        open.finish()
        await disarming.value
        #expect(alarm.commands == ["disarm -", "panic"])
        #expect(store.pending == nil)
    }

    @Test func noAnswerIsNotAFailure() async {
        let alarm = FakeAlarm()
        let store = await start(alarm, house(.disarmed, .disarmed))
        alarm.change { $0.answers = [.success(Outcome(.notConfirmed)), .failure(Undelivered.noAnswer),
                                     .failure(Undelivered.notSent)] }
        await store.arm(.home)
        #expect(store.notice == .notConfirmed(.arm(.home)))
        await store.arm(.home)
        #expect(store.notice == .notConfirmed(.arm(.home)))
        alarm.push.yield(event(house(.home, .armed)))  // it worked after all
        await until("cleared") { store.notice == nil }
        await store.arm(.away)
        #expect(store.notice == .notSent(.arm(.away)))
    }

    @Test func theActivityStaysWhenItCannotBeLoadedAgain() async {
        let alarm = FakeAlarm()
        let store = await start(alarm, house(.disarmed, .disarmed))
        await store.loadActivity()
        #expect(store.activity == nil)
        let entry = ActivityEntry(id: "1", at: 1, kind: .disarmed, who: "Ann", how: .keypad)
        alarm.change { $0.activity = Activity(entries: [entry, ActivityEntry(id: "2", at: 0, kind: .unknown)]) }
        await store.loadActivity()
        #expect(store.activity == [entry])
        alarm.change { $0.activity = nil }
        await store.loadActivity()
        #expect(store.activity == [entry])
        alarm.push.yield(.interrupted(.noAccess))
        await until("forgotten") { store.activity == nil }
    }

    @Test func anOldIntegrationIsNotAskedForActivity() async {
        let alarm = FakeAlarm()
        alarm.change { $0.info.capabilities = ["alarm"]; $0.activity = Activity(entries: []) }
        let store = await start(alarm, house(.disarmed, .disarmed))
        await store.loadActivity()
        #expect(!store.activityTrigger.isOffered && store.activity == nil)
    }

    @Test func theDemoRemembersWhatWasDone() async throws {
        let demo = DemoAlarm(scene: .disarmed, answersAfter: .zero)
        let before = await demo.activity(limit: 100).entries
        #expect(before == before.sorted { $0.at > $1.at })
        _ = try await demo.arm(.home, pin: nil)
        _ = try await demo.disarm(pin: nil)
        let after = await demo.activity(limit: 100).entries
        #expect(after.prefix(2).map(\.kind) == [.disarmed, .armedHome])
        #expect(Set(after.map(\.id)).count == after.count)
    }

    @Test func anOldStateIsNeverCurrent() async {
        let alarm = FakeAlarm()
        let store = await start(alarm, house(.home, .armed))
        #expect(store.isCurrent)
        for change in [\Guard.online, \.stale] {
            var old = house(.home, .armed)
            old[keyPath: change].toggle()
            alarm.push.yield(event(old))
            await until("old") { !store.isCurrent }
            #expect(!store.canDisarm && !store.canArm(.away))
            alarm.push.yield(event(house(.home, .armed)))
            await until("current") { store.isCurrent }
        }
        alarm.push.yield(.interrupted(.unreachable))
        await until("lost") { store.connection == .interrupted(.unreachable) }
        #expect(!store.isCurrent && store.guardian?.mode == .home && !store.canPanic)
        alarm.push.yield(.connecting)
        alarm.push.yield(.connected(nil))
        try? await Task.sleep(for: .milliseconds(20))
        #expect(!store.isCurrent)  // connected, but nothing new heard yet
    }

    @Test func afterTheBackgroundTheStateIsOldUntilHeardAgain() async {
        let store = AlarmStore(service: DemoAlarm(scene: .home))
        let first = Task { await store.run() }
        await until("live") { store.isCurrent }
        first.cancel()
        await first.value
        #expect(!store.isCurrent && store.guardian?.mode == .home)
        Task { await store.run() }
        await until("live again") { store.isCurrent }
    }

    @Test func anUnknownStateOffersNothingAndIsNotDisarmed() async {
        let alarm = FakeAlarm()
        let store = await start(alarm, house(.unknown, .unknown))
        #expect(!store.canArm(.home) && !store.canArm(.away) && store.canDisarm)
        alarm.push.yield(event(house(nil, nil)))
        await until("nothing known") { store.guardian?.phase == nil }
        #expect(!store.canArm(.home) && !store.canDisarm)
    }

    @Test func armingIsNotOfferedDuringTheEntryDelayOrAnAlarm() async {
        for phase in [Phase.entryDelay, .alarm, .arming] {
            let store = await start(FakeAlarm(), house(.home, phase))
            #expect(!store.canArm(.away) && store.canDisarm)
        }
    }

    @Test func theCountdownFollowsHomeAssistantsClock() async {
        let phone = Date(timeIntervalSince1970: 5_000)  // over an hour behind
        let alarm = FakeAlarm()
        let store = await start(alarm, nil, now: phone)
        alarm.push.yield(event(house(.away, .arming, ends: 10_030_000), time: 10_000_000))
        await until("arming") { store.guardian != nil }
        #expect(store.secondsLeft(at: phone) == 30)
        #expect(store.secondsLeft(at: phone + 29.5) == 1)
        #expect(store.secondsLeft(at: phone + 40) == 0)
        alarm.push.yield(event(house(.away, .arming), time: 10_000_000))
        await until("no end given") { store.guardian?.countdownEnds == nil }
        #expect(store.secondsLeft(at: phone) == nil)
    }

    @Test func theRightToDisarmDecidesHow() async {
        let yes = FakeAlarm(right: .yes)
        await start(yes, house(.home, .armed)).disarm()
        #expect(yes.commands == ["disarm -"])

        let refusedFace = FakeAlarm(right: .yes)
        await start(refusedFace, house(.home, .armed), face: false).disarm()
        #expect(refusedFace.commands == [])

        for right in [Right.pin, .unknown, nil] {
            let alarm = FakeAlarm(right: right)
            let store = await start(alarm, house(.home, .armed))
            await store.disarm()
            #expect(alarm.commands == [] && store.pinRequest?.command == .disarm)
            await store.enter(pin: "1234")
            #expect(alarm.commands == ["disarm 1234"] && store.pinRequest == nil)
        }

        let no = await start(FakeAlarm(right: .no), house(.home, .armed))
        #expect(!no.canDisarm && no.canArm(.away) && no.canPanic)
        let viewer = await start(FakeAlarm(right: .no, control: false), house(.home, .armed))
        #expect(!viewer.canArm(.away) && !viewer.canPanic)
    }

    @Test func aWrongPINIsAskedForAgain() async {
        let alarm = FakeAlarm(right: .pin)
        let store = await start(alarm, house(.home, .armed))
        await store.disarm()
        alarm.change { $0.answers = [.failure(CommandError(code: .pinInvalid)),
                                     .failure(CommandError(code: .pinLockedOut))] }
        await store.enter(pin: "1111")
        #expect(store.pinRequest?.problem == .pinInvalid && store.notice == nil)
        await store.enter(pin: "2222")
        #expect(store.pinRequest == nil && store.notice == .failed(.disarm, .pinLockedOut))
    }

    @Test func aRightThatWasTakenAwayIsNoticed() async {
        let alarm = FakeAlarm(right: .yes)
        let store = await start(alarm, house(.home, .armed))
        alarm.change { $0.answers = [.failure(CommandError(code: .pinRequired))]; $0.info.disarm = .pin }
        await store.disarm()
        #expect(store.pinRequest == .init(command: .disarm) && store.rights?.disarm == .pin)
        alarm.change { $0.answers = [.failure(CommandError(code: .notAllowed))]; $0.info.disarm = .no }
        await store.enter(pin: "1234")
        #expect(store.notice == .failed(.disarm, .notAllowed) && !store.canDisarm)
    }

    @Test func aRightThatWasGivenIsNoticedAtOnce() async {
        let alarm = FakeAlarm(right: .no)
        let store = await start(alarm, house(.home, .armed))
        #expect(!store.canDisarm)
        let rights = Rights(may: .init(view: true, control: true, manage: false), disarm: .yes)
        alarm.push.yield(.event(Event(serverTime: 0, me: .set(rights))))
        await until("offered") { store.canDisarm }
    }

    @Test func armingAsksForAPINOnlyWhenTheGuardDoes() async {
        let alarm = FakeAlarm(right: .pin)
        let store = await start(alarm, house(.disarmed, .disarmed, pinToArm: true))
        await store.arm(.home)
        #expect(store.pinRequest?.command == .arm(.home) && alarm.commands == [])
        let without = FakeAlarm(right: .yes)
        await start(without, house(.disarmed, .disarmed, pinToArm: true)).arm(.home)
        #expect(without.commands == ["arm home -"])
    }

    @Test func lostAccessLeavesNothingOnTheScreen() async {
        let alarm = FakeAlarm()
        let store = await start(alarm, house(.home, .armed))
        alarm.push.yield(.event(Event(serverTime: 0, guardian: .set(nil), app: .set(nil))))
        await until("no access") { store.connection == .interrupted(.noAccess) }
        #expect(store.guardian == nil && store.screen == .waiting)
    }

    @Test func beforeSetupItSaysSo() async {
        let alarm = FakeAlarm()
        let store = await start(alarm, nil)
        #expect(store.screen == .waiting)
        alarm.push.yield(.event(Event(serverTime: 0, app: .set(AppState(setupStep: .provision)))))
        await until("setup") { store.screen == .setup(.provision) }
    }

    @Test func theDemoArmsAndDisarms() async {
        let store = AlarmStore(service: DemoAlarm(right: .pin, exitDelay: 0.05, answersAfter: .zero))
        Task { await store.run() }
        await until("live") { store.isCurrent }
        await store.arm(.away)
        await until("armed") { store.guardian?.phase == .armed }
        await store.disarm()
        await store.enter(pin: "0000")
        #expect(store.pinRequest?.problem == .pinInvalid)
        await store.enter(pin: DemoAlarm.pin)
        await until("disarmed") { store.guardian?.phase == .disarmed }
    }
}
