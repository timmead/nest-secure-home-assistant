import CompanionAPI
import Foundation
import Observation

extension Data {
    fileprivate var hex: String { map { ($0 < 16 ? "0" : "") + String($0, radix: 16) }.joined() }
}

/// The Tags and whose they are. Each change is saved at once.
@MainActor @Observable
public final class TagsStore {
    public nonisolated static let longestName = 32

    public private(set) var tags: Tags?
    /// Only while there is nothing to show.
    public private(set) var problem: ManagementProblem?
    public private(set) var isBusy = false

    @ObservationIgnored private let service: any AlarmManagement
    @ObservationIgnored private var changes = 0

    public init(service: any AlarmManagement) { self.service = service }

    public func load() async {
        let before = changes
        do {
            let new = try await service.tags()
            // An answer from before a change would undo it on the screen.
            guard before == changes else { return }
            (tags, problem) = (new, nil)
        } catch {
            if tags == nil, !Task.isCancelled { problem = ManagementProblem(error) }
        }
    }

    public func item(_ id: Tags.Item.ID) -> Tags.Item? { tags?.tags.first { $0.id == id } }

    /// Why there cannot be another one.
    public enum Obstacle: Equatable, Sendable { case nobodyHasAPIN, full(Int) }
    public var obstacle: Obstacle? {
        guard let tags else { return nil }
        if tags.tags.count >= tags.max { return .full(tags.max) }
        return tags.people.isEmpty ? .nobodyHasAPIN : nil
    }

    /// Why it was not saved, or nil.
    public func add(_ tag: TagIdentity, name: String, person: Person.ID) async -> ManagementProblem? {
        let new = NewTag(id: tag.id, publicKey: tag.publicKey.hex, challenge: tag.challenge.hex, signature: tag.signature.hex,
                         serial: tag.serial, person: person, name: name)
        let problem = await save { try await $0.add(new) }
        // An answer was lost, now or at the attempt before, and it was saved all the same.
        if [.noAnswer, .refused(.alreadyDone)].contains(problem), let saved = item(tag.id),
           saved.name == name, saved.person == person { return nil }
        return problem
    }

    public func change(_ item: Tags.Item, _ change: TagChange) async -> ManagementProblem? {
        await save { try await $0.setTag(item.id, change, revision: item.revision) }
    }

    public func remove(_ item: Tags.Item) async -> ManagementProblem? {
        let problem = await save { try await $0.removeTag(item.id) }
        return problem == .refused(.notFound) ? nil : problem  // that is what was asked for
    }

    private func save(_ change: (any AlarmManagement) async throws -> Tags) async -> ManagementProblem? {
        guard !isBusy else { return .refused(.busy) }
        isBusy = true
        defer { isBusy = false }
        do {
            let new = try await change(service)
            changes += 1
            tags = new
            return nil
        } catch {
            let problem = ManagementProblem(error)
            if problem.isOutOfDate || problem == .refused(.alreadyDone) { await load() }
            return problem
        }
    }

    public func retryDelivery() async -> ManagementProblem? {
        do { try await service.retryDelivery() } catch { return ManagementProblem(error) }
        return nil
    }
}
