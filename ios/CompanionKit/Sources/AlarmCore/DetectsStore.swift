import CompanionAPI
import Foundation
import Observation

/// The 6 letters and digits on the back of a Detect.
public struct EntryKey: Equatable, Sendable {
    public static let length = 6
    public let text: String

    public init?(_ typed: String) {
        let text = typed.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard text.count == Self.length, text.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber) }) else { return nil }
        self.text = text
    }

    /// From a code on the label: the key alone, or OpenWeave's list of fields, `1V:…$S:…$C:<key>$`.
    /// Anything else gives nothing, so that no other text is taken for a key.
    public init?(scanned: String) {
        if let key = EntryKey(scanned) { self = key; return }
        let fields = scanned.split(separator: "$").filter { $0.hasPrefix("C:") }
        guard scanned.contains("V:"), fields.count == 1, let key = EntryKey(String(fields[0].dropFirst(2))) else { return nil }
        self = key
    }
}

/// The Detects, their settings and the pairing of a new one. Each change is saved at once.
@MainActor @Observable
public final class DetectsStore {
    public private(set) var detects: Detects?
    /// Only while there is nothing to show.
    public private(set) var problem: ManagementProblem?
    /// The pairing that is running, or that has ended and has not been put away.
    public private(set) var pairing: Job?
    public private(set) var isBusy = false
    /// On its way to Home Assistant, and shown as if it were saved.
    private var saving: (id: Detects.Item.ID, values: [String: OptionValue])?

    @ObservationIgnored private let service: any AlarmManagement
    @ObservationIgnored private let askEvery: Duration
    @ObservationIgnored private var changes = 0

    public init(service: any AlarmManagement, askEvery: Duration = .seconds(1)) {
        self.service = service
        self.askEvery = askEvery
    }

    public func load() async {
        let before = changes
        do {
            let new = try await service.detects()
            // An answer from before a change would undo it on the screen.
            guard before == changes else { return }
            (detects, problem) = (new, nil)
            if pairing == nil { pairing = new.pairing }
        } catch {
            if detects == nil, !Task.isCancelled { problem = ManagementProblem(error) }
        }
    }

    public func item(_ id: Detects.Item.ID) -> Detects.Item? { detects?.detects.first { $0.id == id } }

    public func value(_ name: String, of item: Detects.Item) -> OptionValue? {
        (saving?.id == item.id ? saving?.values[name] : nil) ?? item.values[name]
    }

    /// Whether the setting has an effect where the Detect is mounted.
    public func applies(_ name: String, to item: Detects.Item) -> Bool {
        guard let field = detects?.fields[name] else { return false }
        return field.placements?.contains(item.placement) ?? true
    }

    /// Why it was not saved, or nil.
    public func set(_ name: String, _ value: OptionValue, of item: Detects.Item) async -> ManagementProblem? {
        guard value != item.values[name] else { return nil }
        guard !isBusy else { return .refused(.busy) }
        saving = (item.id, [name: value])
        defer { saving = nil }
        return await perform { try await $0.setDetect(item.id, [name: value], revision: item.revision) }
    }

    public func remove(_ item: Detects.Item) async -> ManagementProblem? {
        await perform { try await $0.removeDetect(item.id) }
    }

    private func perform(_ body: (any AlarmManagement) async throws -> Detects) async -> ManagementProblem? {
        guard !isBusy else { return .refused(.busy) }
        isBusy = true
        defer { isBusy = false }
        changes += 1
        do {
            detects = try await body(service)
            changes += 1
            return nil
        } catch {
            changes += 1
            let problem = ManagementProblem(error)
            if problem.isOutOfDate { await load() }
            return problem
        }
    }

    // MARK: Pairing

    /// Why it was not started, or nil.
    public func pair(_ new: NewDetect) async -> ManagementProblem? {
        guard !isBusy, pairing?.state != .running else { return .refused(.busy) }
        isBusy = true
        defer { isBusy = false }
        do {
            pairing = try await service.pair(new)
            return nil
        } catch {
            let problem = ManagementProblem(error)
            pairing = nil
            // It may have been started all the same.
            if problem == .noAnswer { await load() }
            return pairing == nil ? problem : nil
        }
    }

    /// Follows the pairing until it has ended. Without an answer it asks again: the Guard goes on.
    public func followPairing() async {
        while let job = pairing, job.state == .running {
            guard (try? await Task.sleep(for: askEvery)) != nil else { return }
            do {
                var now = try await service.job(job.id)
                now.attached = job.attached
                pairing = now
            } catch let error as CommandError where error.code == .notFound {
                pairing = nil  // too long ago
            } catch {}
        }
        await load()
    }

    /// Its result has been seen.
    public func endPairing() {
        if pairing?.state != .running { pairing = nil }
    }
}
