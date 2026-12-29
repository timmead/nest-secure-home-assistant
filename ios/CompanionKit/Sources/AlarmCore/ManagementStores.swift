import CompanionAPI
import Foundation
import Observation

/// Why something could not be managed.
public enum ManagementProblem: Error, Equatable, Sendable {
    case refused(CommandError.Code)
    case notSent
    /// It may have been saved.
    case noAnswer

    init(_ error: any Error) {
        switch error {
        case let error as CommandError: self = .refused(error.code)
        case Undelivered.notSent: self = .notSent
        default: self = .noAnswer
        }
    }

    /// What is on the screen may no longer be how it is in Home Assistant.
    public var isOutOfDate: Bool { [.noAnswer, .refused(.conflict), .refused(.notFound)].contains(self) }
}

/// What needs attention about changes that have been saved. Normally nothing does.
public enum DeliveryConcern: Equatable, Sendable { case refused, late, guardOffline, armed }

extension Delivery {
    private func waiting(_ groups: [Group]) -> DeliveryConcern? {
        let pending = groups.filter { $0.state == .pending }
        if pending.contains(where: { $0.reason == .guardOffline }) { return .guardOffline }
        return pending.contains { $0.reason == .armed } ? .armed : nil
    }

    public var peopleConcern: DeliveryConcern? {
        if pins?.refused == true { return .refused }
        if pins?.overdue == true { return .late }
        return waiting(groups.filter { $0.name == "passcodes" })
    }

    /// The Tags go to the Guard together with the PINs, so what is wrong with those keeps them back too.
    public var tagsConcern: DeliveryConcern? {
        guard let group = groups.first(where: { $0.name == "nest_tags" }), group.state != .delivered else { return nil }
        if group.state == .refused || pins?.refused == true { return .refused }
        if group.reason == .retrying || pins?.overdue == true { return .late }
        return waiting([group])
    }

    /// The Guard's and the Detects' rooms go to the Guard together.
    public var roomsConcern: DeliveryConcern? {
        let own = groups.filter { $0.name == "location" }
        return own.contains { $0.state == .refused } ? .refused : waiting(own)
    }

    /// Only for the groups that hold the Guard's own options: Detects have their own settings.
    public var optionsConcern: DeliveryConcern? {
        let own = groups.filter { ["arm_settings", "alarm_settings", "motion", "intrusion", "security_030c"].contains($0.name) }
        return own.contains { $0.state == .refused } ? .refused : waiting(own)
    }
}

/// The people of Home Assistant and their PINs. Each change returns why it failed, or nil.
@MainActor @Observable
public final class PeopleStore {
    public private(set) var people: People?
    /// Only while there is no list to show.
    public private(set) var problem: ManagementProblem?
    public private(set) var isBusy = false

    @ObservationIgnored private let service: any AlarmManagement
    @ObservationIgnored private let confirmView: () async -> Bool
    @ObservationIgnored private var changes = 0

    /// - Parameter confirmView: asks for Face ID before a PIN is shown.
    public init(service: any AlarmManagement, confirmView: @escaping () async -> Bool = { true }) {
        self.service = service
        self.confirmView = confirmView
    }

    public func load() async {
        let before = changes
        do {
            let new = try await service.people()
            // An answer from before a change would undo it on the screen.
            guard before == changes else { return }
            (people, problem) = (new, nil)
        } catch {
            if people == nil, !Task.isCancelled { problem = ManagementProblem(error) }
        }
    }

    public func save(_ draft: PersonDraft) async -> ManagementProblem? {
        guard let change = draft.change else { return nil }
        return await perform { try await $0.change(draft.person, change) }
    }

    public func removePIN(of person: Person) async -> ManagementProblem? {
        await perform { try await $0.removePIN(of: person) }
    }

    public func connect(_ other: People.Other, to person: Person) async -> ManagementProblem? {
        await perform { try await $0.connect(other, to: person) }
    }

    public func remove(_ other: People.Other) async -> ManagementProblem? {
        await perform { try await $0.remove(other) }
    }

    /// Who can be connected to a user of the Guard: only someone without a PIN, and the Guard's
    /// owner only to Home Assistant's.
    public func candidates(for other: People.Other) -> [Person] {
        people?.people.filter { $0.pin == nil && (!other.guardOwner || $0.owner) } ?? []
    }

    /// The PIN, to be shown and not kept. Nil if the user did not confirm.
    public func viewPIN(of person: Person) async throws(ManagementProblem) -> String? {
        guard await confirmView() else { return nil }
        do { return try await service.viewPIN(of: person) } catch { throw ManagementProblem(error) }
    }

    public func suggestPIN() async throws(ManagementProblem) -> String {
        do { return try await service.suggestPIN() } catch { throw ManagementProblem(error) }
    }

    public func retryDelivery() async -> ManagementProblem? {
        do { try await service.retryDelivery() } catch { return ManagementProblem(error) }
        return nil
    }

    private func perform(_ body: (any AlarmManagement) async throws -> People) async -> ManagementProblem? {
        guard !isBusy else { return .refused(.busy) }
        isBusy = true
        defer { isBusy = false }
        changes += 1
        do {
            people = try await body(service)
            changes += 1
            return nil
        } catch {
            changes += 1
            let problem = ManagementProblem(error)
            if problem.isOutOfDate { await load() }
            return problem
        }
    }
}

/// A person being edited. Nothing is sent before it is saved.
public struct PersonDraft: Equatable, Sendable {
    public let person: Person
    /// Empty: the PIN stays as it is.
    public var pin = ""
    public var enabled: Bool
    public var isLimited: Bool
    public var schedule: Schedule
    public var disarm: Right?

    public init(_ person: Person) {
        self.person = person
        enabled = person.pin?.enabled ?? true
        isLimited = person.pin?.schedule != nil
        schedule = person.pin?.schedule ?? Schedule(days: Array(1...7), startMinute: 540, endMinute: 1020)
        disarm = person.disarm
    }

    /// The Guard's owner always has a PIN that works. Nobody else's can be limited before there is one.
    public var canLimit: Bool { person.pin.map { !$0.guardOwner } ?? !pin.isEmpty }

    public var isPINValid: Bool { pin.isEmpty || (4...8).contains(pin.count) && pin.allSatisfy { $0.isASCII && $0.isNumber } }

    public var isScheduleValid: Bool {
        guard canLimit, isLimited else { return true }
        // As text, days in this form sort by date.
        let inOrder = schedule.startDate.flatMap { first in schedule.endDate.map { first <= $0 } } ?? true
        return !schedule.days.isEmpty && schedule.startMinute != schedule.endMinute && inOrder
    }

    /// Nil: nothing to save, or something is not right yet.
    public var change: PersonChange? {
        guard isPINValid, isScheduleValid else { return nil }
        var change = PersonChange()
        if !pin.isEmpty { change.pin = pin }
        if disarm != person.disarm, disarm != .unknown { change.disarm = disarm }
        if canLimit {
            if enabled != person.pin?.enabled ?? true { change.enabled = enabled }
            let wanted = isLimited ? schedule : nil
            if wanted != person.pin?.schedule { change.times = wanted.map { .only($0) } ?? .always }
        }
        return change.isEmpty ? nil : change
    }
}

/// The Guard's options. Each change is saved at once.
@MainActor @Observable
public final class OptionsStore {
    public private(set) var options: Options?
    /// Only while there is nothing to show.
    public private(set) var problem: ManagementProblem?
    /// On its way to Home Assistant, and shown as if it were saved.
    private var saving: [String: OptionValue] = [:]

    @ObservationIgnored private let service: any AlarmManagement

    public init(service: any AlarmManagement) { self.service = service }

    public var isBusy: Bool { !saving.isEmpty }

    public func load() async {
        guard !isBusy else { return }
        await read()
    }

    private func read() async {
        do {
            let before = options
            let new = try await service.options()
            guard before == options else { return }  // saved in the meantime
            (options, problem) = (new, nil)
        } catch {
            if options == nil, !Task.isCancelled { problem = ManagementProblem(error) }
        }
    }

    public func value(_ name: String) -> OptionValue? { saving[name] ?? options?.values[name] }

    /// Whether it can be on at all, for example breaking glass without the microphone.
    public func isAvailable(_ name: String) -> Bool {
        guard let needed = options?.fields[name]?.requires else { return true }
        return value(needed) == .flag(true)
    }

    /// Why it was not saved, or nil.
    public func set(_ name: String, _ value: OptionValue) async -> ManagementProblem? {
        guard let options, !isBusy, value != options.values[name] else { return nil }
        var values = [name: value]
        if value == .flag(false) {
            for (other, field) in options.fields where field.requires == name && options.values[other] == .flag(true) {
                values[other] = .flag(false)
            }
        }
        saving = values
        defer { saving = [:] }
        do {
            self.options = try await service.setOptions(values, revision: options.revision)
            return nil
        } catch {
            let problem = ManagementProblem(error)
            if problem.isOutOfDate { await read() }
            return problem
        }
    }

    public func retryDelivery() async -> ManagementProblem? {
        do { try await service.retryDelivery() } catch { return ManagementProblem(error) }
        return nil
    }
}

/// Which room the Guard and the Detects are in. Each change is saved at once.
@MainActor @Observable
public final class RoomsStore {
    public private(set) var rooms: Rooms?
    /// Only while there is nothing to show.
    public private(set) var problem: ManagementProblem?
    /// On its way to Home Assistant, and shown as if it were saved.
    private var saving: Rooms.Device?

    @ObservationIgnored private let service: any AlarmManagement

    public init(service: any AlarmManagement) { self.service = service }

    public var isBusy: Bool { saving != nil }

    public func load() async {
        guard !isBusy else { return }
        await read()
    }

    private func read() async {
        do {
            let before = rooms
            let new = try await service.rooms()
            guard before == rooms else { return }  // saved in the meantime
            (rooms, problem) = (new, nil)
        } catch {
            if rooms == nil, !Task.isCancelled { problem = ManagementProblem(error) }
        }
    }

    public func area(of device: Rooms.Device) -> Rooms.Area? {
        let id = saving?.id == device.id ? saving?.area : device.area
        return rooms?.areas.first { $0.id == id }
    }

    /// Why it was not saved, or nil.
    public func set(_ area: Rooms.Area.ID?, of device: Rooms.Device) async -> ManagementProblem? {
        guard !isBusy, area != device.area else { return nil }
        saving = Rooms.Device(id: device.id, name: device.name, area: area)
        defer { saving = nil }
        do {
            rooms = try await service.setArea(area, of: device.id)
            return nil
        } catch {
            let problem = ManagementProblem(error)
            if problem.isOutOfDate { await read() }
            return problem
        }
    }

    public func retryDelivery() async -> ManagementProblem? {
        do { try await service.retryDelivery() } catch { return ManagementProblem(error) }
        return nil
    }
}
