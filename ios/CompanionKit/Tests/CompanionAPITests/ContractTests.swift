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
private let notReadYet = ["SetupAndJob"]

@Test func everyRecordedAnswerCanBeRead() throws {
    let names = try FileManager.default.contentsOfDirectory(atPath: examples.path).filter { $0.hasSuffix(".json") }
    #expect(names.count > 10)
    for name in names {
        let kind = try JSONDecoder().decode(Kind.self, from: Data(contentsOf: examples.appending(path: name))).schema
        switch kind {
        case "Info": _ = try example(name, as: Info.self)
        case "Event": _ = try example(name, as: Event.self)
        case "Activity": _ = try example(name, as: Activity.self)
        case "People": _ = try example(name, as: People.self)
        case "Options": _ = try example(name, as: Options.self)
        case "Rooms": _ = try example(name, as: Rooms.self)
        case "Detects": _ = try example(name, as: Detects.self)
        case "Tags": _ = try example(name, as: Tags.self)
        case "Job", "StartedJob": _ = try example(name, as: Job.self)
        case "Settings": _ = try example(name, as: Delivery.self)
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
    #expect(house.detects == [Detect(id: "18b4300000000002", name: "Door Sensor", room: nil, placement: .door,
                                     open: true, lastMotion: "2027-01-15T08:00:00Z")])
}

@Test func theActivityIsReadCompletely() throws {
    let activity: Activity = try example("activity.json")
    #expect(activity.entries.map(\.kind) == [.disarmed, .armedAway])
    #expect(activity.entries.first == ActivityEntry(id: activity.entries[0].id, at: 1_800_000_000_000, kind: .disarmed,
                                                    who: "Owner", how: .app))
}

@Test func peopleAreReadCompletely() throws {
    let people: People = try example("people.json")
    #expect(people.known && people.others.isEmpty && people.removing.isEmpty)
    #expect(people.people.map(\.name) == ["Mock User", "Jo"])
    #expect(people.people[0].owner && people.people[0].disarm == .yes)
    #expect(people.people[0].pin == .init(state: .active, guardOwner: true))
    #expect(people.people[1].pin?.schedule == Schedule(days: [1, 3], startMinute: 540, endMinute: 1020,
                                                       startDate: "2099-01-01"))
}

@Test func optionsAreReadCompletely() throws {
    let options: Options = try example("options.json")
    #expect(options.values["exit_allowance_sec"] == .number(60))
    #expect(options.values["microphone_enabled"] == .flag(true))
    #expect(options.fields["exit_allowance_sec"]?.choices?.prefix(2) == [.number(0), .number(10)])
    #expect(options.fields["home_glass_break_enabled"]?.requires == "microphone_enabled")
    #expect(try decode(#"{"a": null}"#, as: [String: OptionValue].self) == ["a": .notChosen])
    #expect(try decode(#"{"a": "text", "b": [1]}"#, as: [String: OptionValue].self) == ["a": .text("text"), "b": .other])
}

@Test func roomsAreReadCompletely() throws {
    let rooms: Rooms = try example("rooms.json")
    #expect(rooms.known && rooms.devices.map(\.name) == ["Guard", "Door Sensor"])
    #expect(rooms.devices.map(\.area) == [nil, nil])
    #expect(rooms.areas.map(\.spoken) == ["Bathroom", nil])
}

@Test func detectsAreReadCompletely() throws {
    let detects: Detects = try example("detects.json")
    #expect(detects.detects.map(\.name) == ["Door Sensor", "Pantry window"])
    #expect(detects.detects.map(\.placement) == [.door, .window])
    #expect(detects.detects[1].settings == .delivered && detects.quietOpen && detects.pairing == nil)
    #expect(detects.fields["chime"] == .init(choices: [.text("off"), .text("single"), .text("double")],
                                             placements: [.door, .window]))
    let failed: Job = try example("job_detect_not_found.json")
    #expect(failed.state == .failed && failed.error?.code == "detect_not_found")
    #expect(failed.steps.map(\.state) == [.done, .failed, .pending, .pending, .pending])
    let sent = try JSONEncoder().encode(NewDetect(entryKey: "AB12CD", placement: .wall, name: "Hall"))
    #expect(try JSONDecoder().decode([String: String].self, from: sent)
            == ["entry_key": "AB12CD", "placement": "wall", "name": "Hall"])
}

@Test func tagsAreReadCompletely() throws {
    let tags: Tags = try example("tags.json")
    #expect(tags.tags.map(\.name) == ["Keys", "Spare"] && tags.max == 10)
    #expect(tags.tags.map(\.enabled) == [true, false] && tags.tags.map(\.active) == [true, false])
    #expect(tags.people.map(\.id) == [tags.tags[0].person] && tags.people.map(\.name) == [tags.tags[0].personName])
    #expect(tags.tags[0].serial == "SIMTAG0000000001")
    func sent(_ value: some Encodable) throws -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        return String(decoding: try encoder.encode(value), as: UTF8.self)
    }
    #expect(try sent(TagChange(name: "A")) == #"{"name":"A"}"#)
    #expect(try sent(TagChange(enabled: false)) == #"{"enabled":false}"#)
    #expect(try sent(NewTag(id: "1", publicKey: "2", challenge: "3", signature: "4", serial: "5", person: "6", name: "7"))
        == #"{"challenge":"3","id":"1","name":"7","person":"6","public_key":"2","serial":"5","signature":"4"}"#)
}

@Test func onlyWhatChangesIsSent() throws {
    func sent(_ change: PersonChange) throws -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        return String(decoding: try encoder.encode(change), as: UTF8.self)
    }
    #expect(try sent(PersonChange(disarm: .pin)) == #"{"disarm":"pin"}"#)
    // "Always" is said with null. Leaving it out would keep the old times.
    #expect(try sent(PersonChange(enabled: true, times: .always)) == #"{"enabled":true,"schedule":null}"#)
    #expect(try sent(PersonChange(pin: "0123", times: .only(Schedule(days: [1], startMinute: 0, endMinute: 1440))))
            == #"{"pin":"0123","schedule":{"days":[1],"end_min":1440,"start_min":0}}"#)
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

@Test func theGuardsRoomIsRead() throws {
    func room(_ json: String) throws -> String? {
        let house: Guard = try decode(#"{"id": "1", "name": "Guard", \#(json) "online": true, "stale": false, "pin_to_arm": false, "tampered": false, "power": {"mains": true}, "problems": [], "detects": []}"#)
        return house.room
    }
    #expect(try room(#""room": "Ensuite","#) == "Ensuite")
    #expect(try room("") == nil)  // before integration 0.4.0
}
