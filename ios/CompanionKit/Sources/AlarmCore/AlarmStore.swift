import CompanionAPI
import Foundation
import Observation

/// What the alarm screen shows and does.
///
/// Two rules decide most of it. The state shown is only ever what the Guard reported. And a
/// command without an answer is "not confirmed", never "failed", because it may still take effect.
@MainActor @Observable
public final class AlarmStore {
    public enum Connection: Equatable, Sendable {
        case connecting
        case live
        case interrupted(Interruption)
    }

    public enum Command: Equatable, Sendable {
        case arm(Mode)
        case disarm
        case panic
    }

    public enum Notice: Equatable, Sendable {
        /// No answer in time. Goes away when the Guard reports what was asked for.
        case notConfirmed(Command)
        case failed(Command, CommandError.Code)
        /// It never left the phone.
        case notSent(Command)
    }

    public struct PINRequest: Equatable, Identifiable, Sendable {
        public var command: Command
        /// Why the last PIN did not work.
        public var problem: CommandError.Code?
        public var id: String { "\(command)" }
    }

    public enum Screen: Equatable, Sendable {
        /// Nothing has been heard yet.
        case waiting
        /// The Guard has not been set up, or not completely.
        case setup(SetupStep)
        case alarm(Guard)
    }

    public private(set) var connection = Connection.connecting
    public private(set) var guardian: Guard?
    public private(set) var app: AppState?
    public private(set) var info: Info?
    public private(set) var rights: Rights?
    /// Nil for everyone but administrators.
    public private(set) var delivery: Delivery?
    /// When Home Assistant last said anything, by this phone's clock.
    public private(set) var lastHeard: Date?
    /// Newest first. Nil until it has been loaded.
    public private(set) var activity: [ActivityEntry]?
    public private(set) var pending: Command?
    public private(set) var notice: Notice?
    public var pinRequest: PINRequest?

    @ObservationIgnored private let service: any AlarmService
    @ObservationIgnored private let now: () -> Date
    @ObservationIgnored private let confirmDisarm: () async -> Bool
    /// Home Assistant's clock minus this phone's.
    private var clockOffset: TimeInterval = 0

    /// - Parameter confirmDisarm: asks for Face ID. It protects an unlocked phone in the wrong
    ///   hands; Home Assistant decides whether the user may disarm at all.
    public init(service: any AlarmService, now: @escaping () -> Date = { Date() },
                confirmDisarm: @escaping () async -> Bool = { true }) {
        self.service = service
        self.now = now
        self.confirmDisarm = confirmDisarm
    }

    /// Run while the app is open, and cancel it when the app goes to the background: iOS stops the
    /// app there, and what it showed last would look current when it comes back.
    public func run() async {
        for await update in await service.updates() where !Task.isCancelled { take(update) }
        if connection == .live { connection = .connecting }
    }

    public func retryNow() async { await service.retryNow() }

    // MARK: What to show

    public var screen: Screen {
        if let guardian { return .alarm(guardian) }
        if let step = app?.setupStep, step != .done, step != .unknown { return .setup(step) }
        return .waiting
    }

    /// Whether the state shown is what the Guard says now. Otherwise it is the last known one.
    public var isCurrent: Bool {
        connection == .live && guardian.map { $0.online && !$0.stale } == true
    }

    /// Seconds until the Guard is armed or the alarm sounds. Nil when nothing counts down.
    public func secondsLeft(at date: Date) -> Int? {
        guard isCurrent, let guardian, guardian.phase == .arming || guardian.phase == .entryDelay,
              let ends = guardian.countdownEnds else { return nil }
        let left = Double(ends) / 1000 - (date.timeIntervalSince1970 + clockOffset)
        return max(0, Int(left.rounded(.up)))
    }

    public var openDetects: [Detect] { guardian?.detects.filter { $0.open == true } ?? [] }

    /// Whether this user can manage it now, such as `people`.
    public func canManage(_ what: String) -> Bool {
        rights?.may.manage == true && info?.capabilities.contains(what) == true
    }

    public var mayControl: Bool { rights?.may.control ?? true }

    /// Whether the button to disarm makes sense for this user.
    public var mayDisarm: Bool { mayControl && rights?.disarm != .no }

    /// Arming again while someone may be breaking in could end the entry delay or the alarm, which
    /// would go around the right to disarm.
    public func canArm(_ mode: Mode) -> Bool {
        guard isCurrent, mayControl, pending == nil, let guardian else { return false }
        return (guardian.phase == .disarmed || guardian.phase == .armed) && guardian.mode != mode
    }

    public var canDisarm: Bool {
        guard isCurrent, mayDisarm, pending == nil, let phase = guardian?.phase else { return false }
        return phase != .disarmed
    }

    /// Also when the Guard's state is old: trying costs nothing, and it may still get through.
    public var canPanic: Bool {
        connection == .live && mayControl && pending != .panic && guardian != nil && guardian?.phase != .alarm
    }

    /// Changes whenever there may be something new in `activity`.
    public struct ActivityTrigger: Equatable, Sendable {
        var isOffered: Bool
        var isLive: Bool
        var mode: Mode?
        var phase: Phase?
    }

    public var activityTrigger: ActivityTrigger {
        ActivityTrigger(isOffered: info?.capabilities.contains("activity") == true, isLive: connection == .live,
                        mode: guardian?.mode, phase: guardian?.phase)
    }

    /// If it cannot be loaded, what was loaded before stays.
    public func loadActivity() async {
        guard activityTrigger.isOffered, activityTrigger.isLive else { return }
        guard let new = try? await service.activity(limit: 100) else { return }
        // The user may have lost access while it was on its way.
        if app != nil { activity = new.entries.filter { $0.kind != .unknown } }
    }

    // MARK: What to do

    public func arm(_ mode: Mode) async {
        guard canArm(mode) else { return }
        if guardian?.pinToArm == true, rights?.disarm != .yes {
            pinRequest = PINRequest(command: .arm(mode))
        } else {
            await send(.arm(mode), pin: nil)
        }
    }

    public func disarm() async {
        guard canDisarm else { return }
        switch rights?.disarm {
        case .yes:
            guard await confirmDisarm(), canDisarm else { return }
            await send(.disarm, pin: nil)
        default: pinRequest = PINRequest(command: .disarm)
        }
    }

    public func panic() async {
        guard canPanic else { return }
        await send(.panic, pin: nil)
    }

    /// The PIN asked for in `pinRequest`. It is sent on and kept nowhere.
    public func enter(pin: String) async {
        guard let request = pinRequest, pending == nil else { return }
        await send(request.command, pin: pin)
    }

    public func dismissNotice() { notice = nil }

    private func send(_ command: Command, pin: String?) async {
        let before = pending
        pending = command
        notice = nil
        defer { if pending == command { pending = before == command ? nil : before } }
        do {
            let outcome = switch command {
            case .arm(let mode): try await service.arm(mode, pin: pin)
            case .disarm: try await service.disarm(pin: pin)
            case .panic: try await service.panic()
            }
            pinRequest = nil
            if outcome.result != .confirmed, !hasHappened(command) { notice = .notConfirmed(command) }
        } catch let error as CommandError {
            await failed(command, error.code, pin: pin)
        } catch Undelivered.notSent {
            pinRequest = nil
            notice = .notSent(command)
        } catch {
            pinRequest = nil
            if !hasHappened(command) { notice = .notConfirmed(command) }
        }
    }

    private func failed(_ command: Command, _ code: CommandError.Code, pin: String?) async {
        switch code {
        case .pinRequired:
            // The right to disarm was changed since it was last asked for.
            pinRequest = PINRequest(command: command, problem: pin == nil ? nil : code)
            await refreshInfo()
        case .pinInvalid where pin != nil:
            pinRequest = PINRequest(command: command, problem: code)
        default:
            pinRequest = nil
            notice = .failed(command, code)
            if code == .notAllowed { await refreshInfo() }
        }
    }

    private func hasHappened(_ command: Command) -> Bool {
        guard isCurrent, let guardian else { return false }
        return switch command {
        case .arm(let mode): guardian.mode == mode
        case .disarm: guardian.phase == .disarmed
        case .panic: guardian.phase == .alarm
        }
    }

    // MARK: What arrives

    private func take(_ update: ServiceUpdate) {
        switch update {
        case .connecting:
            if case .interrupted = connection { break }  // keep saying what is wrong while trying
            connection = .connecting
        case .connected(let info):
            // Live only once the state has arrived: until then, the state shown is the old one.
            if let info { learn(info) }
        case .interrupted(let reason):
            connection = .interrupted(reason)
            if reason == .signedOut || reason == .noAccess { forget() }
        case .event(let event): take(event)
        }
    }

    private func take(_ event: Event) {
        let hadApp = app
        event.guardian.apply(to: &guardian)
        event.app.apply(to: &app)
        event.me.apply(to: &rights)
        event.delivery.apply(to: &delivery)
        lastHeard = now()
        clockOffset = Double(event.serverTime) / 1000 - now().timeIntervalSince1970
        guard app != nil else {
            // Home Assistant always describes the app to those who may see the alarm.
            connection = .interrupted(.noAccess)
            forget()
            return
        }
        connection = .live
        if case .notConfirmed(let command) = notice, hasHappened(command) { notice = nil }
        if info == nil || (hadApp != nil && hadApp != app) {
            // Not awaited: a slow answer must not hold up the next event, which could be an alarm.
            Task { await refreshInfo() }
        }
    }

    private func forget() {
        guardian = nil
        app = nil
        activity = nil
        info = nil
        rights = nil
        delivery = nil
        pinRequest = nil
        notice = nil
    }

    private func refreshInfo() async {
        if let new = try? await service.info() { learn(new) }
    }

    private func learn(_ info: Info) {
        self.info = info
        rights = info.rights
    }
}
