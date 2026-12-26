import Foundation
import Testing
@testable import CompanionAPI

private let examples = URL(filePath: #filePath).deletingLastPathComponent()
    .appending(path: "../../../../contract/companion/examples").standardizedFileURL

private struct Example<Value: Decodable>: Decodable { var value: Value }
private struct Kind: Decodable { var schema: String }

private func example<Value: Decodable>(_ name: String, as: Value.Type = Value.self) throws -> Value {
    try JSONDecoder().decode(Example<Value>.self, from: Data(contentsOf: examples.appending(path: name))).value
}

private func decode<Value: Decodable>(_ json: String, as: Value.Type = Value.self) throws -> Value {
    try JSONDecoder().decode(Value.self, from: Data(json.utf8))
}

/// Not needed by the screens there are so far. A schema that is in neither list fails the test.
private let notReadYet = ["Job", "StartedJob", "Options", "People", "Settings", "SetupAndJob"]

@Test func everyRecordedAnswerCanBeRead() throws {
    let names = try FileManager.default.contentsOfDirectory(atPath: examples.path).filter { $0.hasSuffix(".json") }
    #expect(names.count > 10)
    for name in names {
        let kind = try JSONDecoder().decode(Kind.self, from: Data(contentsOf: examples.appending(path: name))).schema
        switch kind {
        case "Info": _ = try example(name, as: Info.self)
        case "Event": _ = try example(name, as: Event.self)
        case "Activity": _ = try example(name, as: Activity.self)
        case "Outcome": _ = try example(name, as: Outcome.self)
        case "Error": _ = try example(name, as: CommandError.self)
        default: #expect(notReadYet.contains(kind), "\(name) has the new schema \(kind)")
        }
    }
}

@Test func theGuardIsReadCompletely() throws {
    let event: Event = try example("event_guard.json")
    guard case .set(let found) = event.guardian, let house = found else { Issue.record("no guard"); return }
    #expect(house.mode == .away)
    #expect(house.phase == .armed)
    #expect(house.power.batteryPercent == 100)
    #expect(house.detects == [Detect(id: "18b4300000000002", name: "Door Sensor", room: "Entryway", placement: .door,
                                     open: true, lastMotion: "2027-01-15T08:00:00Z")])
}

@Test func theActivityIsReadCompletely() throws {
    let activity: Activity = try example("activity.json")
    #expect(activity.entries.map(\.kind) == [.disarmed, .armedAway])
    #expect(activity.entries.first == ActivityEntry(id: activity.entries[0].id, at: 1_800_000_000_000, kind: .disarmed,
                                                    who: "Owner", how: .app))
}

@Test func aMissingSectionIsNotAnEmptyOne() throws {
    let nothing: Event = try decode(#"{"server_time": 1, "sections": {}}"#)
    #expect(nothing.guardian == .none)
    let gone: Event = try decode(#"{"server_time": 1, "sections": {"guard": null, "job": null}}"#)
    #expect(gone.guardian == .set(nil))
    #expect(gone.app == .none)
}

@Test func whatIsNewIsIgnoredAndNeverTakenForSomethingElse() throws {
    let state: AppState = try decode(#"{"reachable": true, "too_old": false, "state": "new", "setup_step": "new", "x": 1}"#)
    #expect(state.setupStep == .unknown)
    #expect(try decode(#"["vacation"]"#, as: [Mode].self) == [.unknown])
    #expect(try decode(#"{"result": "queued"}"#, as: Outcome.self).result == .unknown)
    #expect(try decode(#"{"code": "too_cold", "message": ""}"#, as: CommandError.self).code.rawValue == "too_cold")
}

@Test func theContractVersionsMustMeet() {
    #expect(ContractRange(version: 1, oldest: 1).fit == .fits)
    #expect(ContractRange(version: 3, oldest: 1).fit == .fits)
    #expect(ContractRange(version: 3, oldest: 2).fit == .thisAppTooOld)
    #expect(ContractRange(version: 0, oldest: 0).fit == .integrationTooOld)
}
