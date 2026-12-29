// Runs the app's own client against a real Home Assistant, driven by tests/ios. Reads one command
// a line from standard input and writes one line of JSON for each thing that happens.
import AlarmCore
import CompanionAPI
import Foundation
import HAClient

func say(_ what: String, _ values: [String: String] = [:]) {
    let line = try! JSONEncoder().encode(values.merging(["what": what]) { $1 })
    FileHandle.standardOutput.write(line + Data("\n".utf8))
}

let http = URLSessionHTTP()
guard let address = InstanceAddress(CommandLine.arguments.dropFirst().first ?? "") else {
    say("usage: companion-probe <address>")
    exit(2)
}

let session: Session
do {
    try await SignIn.check(address, http: http)
    let signIn = SignIn(address: address)
    say("page", ["url": signIn.page.absoluteString])
    guard let callback = readLine().flatMap({ URL(string: $0) }) else { exit(2) }
    session = try await signIn.finish(callback, http: http)
    say("signed_in")
} catch {
    say("sign_in_failed", ["error": "\(error)"])
    exit(1)
}

/// Prints the state whenever it differs from the last one printed.
@MainActor
final class Reporter {
    let store: AlarmStore
    var last: [String: String] = [:]
    init(store: AlarmStore) { self.store = store }

    func watch() async {
        while !Task.isCancelled {
            var state = ["connection": "\(store.connection)", "current": "\(store.isCurrent)",
                         "disarm": store.rights?.disarm?.rawValue ?? "nil"]
            if case .setup(let step) = store.screen { state["screen"] = "setup(\(step))" }
            state["mode"] = store.guardian?.mode?.rawValue
            state["phase"] = store.guardian?.phase?.rawValue
            state["rooms"] = store.guardian.map { "\($0.room ?? "-"), \($0.detects.map { $0.room ?? "-" })" }
            state["notice"] = store.notice.map { "\($0)" }
            state["pin"] = store.pinRequest.map { $0.problem?.rawValue ?? "asked" }
            state["pending"] = store.pending.map { "\($0)" }
            if state != last {
                last = state
                say("state", state)
            }
            try? await Task.sleep(for: .milliseconds(20))
        }
    }
}

func bytes(_ hex: String) -> Data {
    let digits = hex.compactMap(\.hexDigitValue)
    return Data(stride(from: 0, to: digits.count - 1, by: 2).map { UInt8(digits[$0] * 16 + digits[$0 + 1]) })
}

let alarm = HomeAssistantAlarm(session: session, http: http)
let store = AlarmStore(service: alarm)
let people = PeopleStore(service: alarm)
let options = OptionsStore(service: alarm)
let rooms = RoomsStore(service: alarm)
let detects = DetectsStore(service: alarm)
let tags = TagsStore(service: alarm)
let reporter = Reporter(store: store)
Task { await store.run() }
Task { await reporter.watch() }

let commands = AsyncStream<String> { stream in
    Thread.detachNewThread {
        while let line = readLine() { stream.yield(line) }
        stream.finish()
    }
}
for await line in commands {
    let words = line.split(separator: " ").map(String.init)
    switch words.first {
    case "home": await store.arm(.home)
    case "away": await store.arm(.away)
    case "disarm": await store.disarm()
    case "panic": await store.panic()
    case "pin": await store.enter(pin: words.last ?? "")
    case "activity":
        await store.loadActivity()
        say("activity", ["entries": (store.activity ?? []).map { "\($0.kind.rawValue) \($0.who ?? "-") \($0.how?.rawValue ?? "-")" }
            .joined(separator: ", ")])
    case "people":
        await people.load()
        say("people", Dictionary(uniqueKeysWithValues: (people.people?.people ?? []).map {
            ($0.name, "\($0.pin?.state.rawValue ?? "none") \($0.disarm?.rawValue ?? "-") \($0.pin?.schedule?.days ?? [])")
        }))
    case "edit":  // edit <name> <PIN or -> <right> [days]
        guard let person = people.people?.people.first(where: { $0.name == words[1] }) else { break }
        var draft = PersonDraft(person)
        if words[2] != "-" { draft.pin = words[2] }
        draft.disarm = Right(rawValue: words[3])
        draft.isLimited = words.count > 4
        if draft.isLimited { draft.schedule.days = words[4].compactMap(\.wholeNumberValue) }
        say("edited", ["problem": await people.save(draft).map { "\($0)" } ?? "none"])
    case "view":
        guard let person = people.people?.people.first(where: { $0.name == words[1] }) else { break }
        say("pin", ["pin": (try? await people.viewPIN(of: person)) ?? "none"])
    case "clear":
        guard let person = people.people?.people.first(where: { $0.name == words[1] }) else { break }
        say("cleared", ["problem": await people.removePIN(of: person).map { "\($0)" } ?? "none"])
    case "option":  // option <name> <seconds>
        await options.load()
        let problem = await options.set(words[1], .number(Int(words[2])!))
        say("option", ["problem": problem.map { "\($0)" } ?? "none", "value": "\(options.value(words[1])!)"])
    case "room":  // room <number of the device> <area or ->
        await rooms.load()
        guard let device = rooms.rooms?.devices[Int(words[1])!] else { break }
        let problem = await rooms.set(words[2] == "-" ? nil : words[2], of: device)
        say("room", ["problem": problem.map { "\($0)" } ?? "none",
                     "spoken": rooms.rooms.flatMap { rooms.area(of: $0.devices[Int(words[1])!])?.spoken } ?? "none"])
    case "pair":  // pair <Entry Key> <name>
        let problem = await detects.pair(NewDetect(entryKey: words[1], placement: .window, name: words[2]))
        await detects.followPairing()
        say("paired", ["problem": problem.map { "\($0)" } ?? "none", "state": detects.pairing?.state.rawValue ?? "none",
                       "error": detects.pairing?.error?.code ?? "none",
                       "detects": (detects.detects?.detects ?? []).map(\.name).joined(separator: ", ")])
        detects.endPairing()
    case "detect":  // detect <name> <setting> <value>, or detect <name> remove
        await detects.load()
        guard let item = detects.detects?.detects.first(where: { $0.name == words[1] }) else { break }
        let problem = words[2] == "remove" ? await detects.remove(item)
            : await detects.set(words[2], ["true", "false"].contains(words[3]) ? .flag(words[3] == "true") : .text(words[3]), of: item)
        say("detect", ["problem": problem.map { "\($0)" } ?? "none",
                       "values": detects.item(item.id).map { $0.values[words[2]].map { "\($0)" } ?? "none" } ?? "gone"])
    case "tag":  // tag <name> name|enabled <value>, or tag <name> remove, or tag <name> add <id> <key> <challenge> <signature> <serial>
        await tags.load()
        let problem: ManagementProblem?
        if words[2] == "add" {
            let read = TagIdentity(id: words[3], serial: words[7], publicKey: bytes(words[4]), challenge: bytes(words[5]),
                                   signature: bytes(words[6]))
            problem = await tags.add(read, name: words[1], person: tags.tags?.people.first?.id ?? "")
        } else if let item = tags.tags?.tags.first(where: { $0.name == words[1] }) {
            switch words[2] {
            case "remove": problem = await tags.remove(item)
            case "enabled": problem = await tags.change(item, .init(enabled: words[3] == "true"))
            default: problem = await tags.change(item, .init(name: words[3]))
            }
        } else { break }
        say("tag", ["problem": problem.map { "\($0)" } ?? "none",
                    "tags": (tags.tags?.tags ?? []).map { "\($0.name) \($0.enabled)" }.joined(separator: ", ")])
    case "revoke": await revoke(session, http: http)
    default: say("unknown_command")
    }
    say("done", ["command": words.first ?? ""])
}
exit(0)
