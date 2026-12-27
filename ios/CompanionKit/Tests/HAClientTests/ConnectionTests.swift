import CompanionAPI
import Foundation
import Synchronization
import Testing
@testable import HAClient

private func alarm(_ connector: FakeConnector, http: FakeHTTP = goodTokens,
                   onChange: @escaping @Sendable (Session) -> Void = { _ in }) -> HomeAssistantAlarm {
    HomeAssistantAlarm(session: signedIn, http: http, connector: connector, onChange: onChange,
                       pause: { _ in .milliseconds(1) })
}

/// Reads until `last` has come, and returns everything up to it.
private func read(_ alarm: HomeAssistantAlarm, until last: (ServiceUpdate) -> Bool) async -> [ServiceUpdate] {
    var all: [ServiceUpdate] = []
    for await update in await alarm.updates() {
        all.append(update)
        if last(update) { break }
    }
    return all
}

private func isEvent(_ update: ServiceUpdate) -> Bool { if case .event = update { true } else { false } }

@Test(.timeLimit(.minutes(1))) func itConnectsAndReports() async throws {
    let connector = FakeConnector { _ in FakeChannel(working()) }
    let updates = await read(alarm(connector), until: isEvent)
    #expect(updates.first == .connecting)
    #expect(updates.contains { if case .connected(let info) = $0 { info?.disarm == .pin } else { false } })
    #expect(connector.channels[0].types.prefix(3) == ["auth", "secure_alarm_companion/info", "secure_alarm_companion/subscribe"])
}

@Test(.timeLimit(.minutes(1))) func itComesBackAfterALostConnection() async {
    let connector = FakeConnector { count in
        FakeChannel(working { channel, type, _ in
            if count == 0, type.hasSuffix("subscribe") { channel.close(); return true }
            return false
        })
    }
    let updates = await read(alarm(connector), until: isEvent)
    #expect(updates.contains(.interrupted(.unreachable)))
    #expect(connector.channels.count == 2)
}

@Test(.timeLimit(.minutes(1))) func aRefusedTokenIsRenewedOnceBeforeSigningInAgain() async {
    let refused: @Sendable (FakeChannel, String, Int) -> Bool = { channel, type, _ in
        if type == "auth" { channel.say(#"{"type": "auth_invalid", "message": ""}"#); return true }
        return false
    }
    let once = FakeConnector { count in FakeChannel(count == 0 ? working(refused) : working()) }
    #expect(await read(alarm(once), until: isEvent).allSatisfy { $0 != .interrupted(.signedOut) })

    let always = FakeConnector { _ in FakeChannel(working(refused)) }
    #expect(await read(alarm(always), until: { _ in false }).last == .interrupted(.signedOut))
    #expect(always.channels.count == 2)
}

@Test(.timeLimit(.minutes(1)), arguments: [
    ("unknown_command", Interruption.integrationMissing), ("not_configured", .integrationMissing),
    ("unauthorized", .noAccess),
])
func itSaysWhyThereIsNoAlarm(code: String, reason: Interruption) async {
    let connector = FakeConnector { _ in
        FakeChannel(working { channel, type, id in
            guard type.hasSuffix("/info") else { return false }
            refuse(channel, id, code)
            return true
        })
    }
    let updates = await read(alarm(connector), until: { if case .interrupted = $0 { true } else { false } })
    #expect(updates.last == .interrupted(reason))
}

@Test(.timeLimit(.minutes(1))) func anUnreachableAppStillGivesEvents() async {
    let connector = FakeConnector { _ in
        FakeChannel(working { channel, type, id in
            guard type.hasSuffix("/info") else { return false }
            refuse(channel, id, "app_unreachable")
            return true
        })
    }
    #expect(await read(alarm(connector), until: isEvent).contains(.connected(nil)))
}

@Test(.timeLimit(.minutes(1))) func theExternalAddressIsRemembered() async {
    let kept = Mutex<Session?>(nil)
    let alarm = alarm(FakeConnector { _ in FakeChannel(working()) }, onChange: { new in kept.withLock { $0 = new } })
    let reading = Task { for await _ in await alarm.updates() {} }
    defer { reading.cancel() }
    let deadline = ContinuousClock.now + .seconds(5)
    while kept.withLock({ $0 }) == nil, .now < deadline { try? await Task.sleep(for: .milliseconds(5)) }
    #expect(kept.withLock { $0 }?.externalAddress?.origin == "https://ha.example.com")
}

@Test(arguments: [nil, "found-on-the-network"])
func homeAssistantsOwnIDIsKept(before: String?) async {
    let answer = infoAnswer.replacingOccurrences(of: #"{"contract""#, with: #"{"instance_id": "own-id", "contract""#)
    let connector = FakeConnector { _ in
        FakeChannel(working { channel, type, id in
            guard type == "secure_alarm_companion/info" else { return false }
            channel.say(#"{"id": \#(id), "type": "result", "success": true, "result": \#(answer)}"#)
            return true
        })
    }
    var session = signedIn
    session.instanceID = before
    let kept = Mutex<Session?>(nil)
    let open = HomeAssistantAlarm(session: session, http: goodTokens, connector: connector,
                                  onChange: { new in kept.withLock { $0 = new } })
    let updates = Task { for await _ in await open.updates() {} }
    defer { updates.cancel() }
    let deadline = ContinuousClock.now + .seconds(5)
    while kept.withLock({ $0 }) == nil, .now < deadline { try? await Task.sleep(for: .milliseconds(5)) }
    #expect(kept.withLock { $0 }?.instanceID == "own-id")
}

@Test func aProtectedAddressIsNeverReplaced() async {
    let connector = FakeConnector { _ in FakeChannel(working()) }
    let open = alarm(connector)
    await open.move(to: InstanceAddress("http://192.0.2.7:8123")!)
    #expect(await open.session.address.origin == "http://192.0.2.7:8123")
    #expect(await open.session.clientID == signedIn.clientID)

    let secure = HomeAssistantAlarm(session: Session(address: InstanceAddress("https://ha.example.com")!, clientID: "c",
                                                     refreshToken: "r"), http: goodTokens, connector: connector)
    await secure.move(to: InstanceAddress("http://192.0.2.7:8123")!)
    #expect(await secure.session.address.isSecure)
}

@Test(.timeLimit(.minutes(1))) func aCommandWithoutAnAnswerMayHaveWorked() async throws {
    let socket = HASocket(FakeChannel(working { channel, type, _ in
        if type == "arm" { channel.close(); return true }
        return type == "silent"
    }), patience: .milliseconds(50))
    try await socket.authenticate(token: "t")
    let reading = Task { await socket.read() }
    await #expect(throws: Undelivered.noAnswer) {
        try await socket.call("silent", params: nil as Never?, as: Outcome.self)
    }
    await #expect(throws: Undelivered.noAnswer) {
        try await socket.call("arm", params: nil as Never?, as: Outcome.self)
    }
    await reading.value
    await #expect(throws: Undelivered.notSent) {
        try await socket.call("arm", params: nil as Never?, as: Outcome.self)
    }
}

@Test(.timeLimit(.minutes(1))) func aDeadConnectionIsNoticed() async throws {
    let socket = HASocket(FakeChannel(working { _, type, _ in type == "ping" }))
    try await socket.authenticate(token: "t")
    let reading = Task { await socket.read() }
    await socket.keepAlive(every: .milliseconds(5), patience: .milliseconds(20))
    await reading.value
    await #expect(throws: Undelivered.notSent) {
        try await socket.call("arm", params: nil as Never?, as: Outcome.self)
    }
}

@Test(.timeLimit(.minutes(1))) func commandsWithoutAConnectionAreNotSent() async {
    let alarm = alarm(FakeConnector { _ in FakeChannel(working()) })
    await #expect(throws: Undelivered.notSent) { try await alarm.arm(.home, pin: nil) }
}
