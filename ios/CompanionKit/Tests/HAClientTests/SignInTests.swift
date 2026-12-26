import CompanionAPI
import Foundation
import Synchronization
import Testing
@testable import HAClient

@Test(arguments: [
    ("homeassistant.local", "http://homeassistant.local:8123"),
    (" 192.0.2.10 ", "http://192.0.2.10:8123"),
    ("ha.local:9000", "http://ha.local:9000"),
    ("HTTPS://Example.com/lovelace?x=1", "https://example.com"),
    ("http://ha.local:8123/", "http://ha.local:8123"),
    ("http://[fd00::1]:8123", "http://[fd00::1]:8123"),
])
func whatPeopleTypeBecomesAnAddress(typed: String, origin: String) {
    #expect(InstanceAddress(typed)?.origin == origin)
}

@Test(arguments: ["", "   ", "ftp://ha.local", "https://user:secret@ha.local", "http://"])
func thisIsNoAddress(typed: String) {
    #expect(InstanceAddress(typed) == nil)
}

@Test func theWebsocketIsAsSecureAsThePage() {
    #expect(address.websocket.absoluteString == "ws://ha.local:8123/api/websocket")
    #expect(InstanceAddress("https://ha.example.com")!.websocket.absoluteString == "wss://ha.example.com/api/websocket")
}

private let attempt = SignIn(address: address, state: "the-state", verifier: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")

@Test func thePageCarriesEverythingHomeAssistantNeeds() {
    let items = URLComponents(url: attempt.page, resolvingAgainstBaseURL: false)!.queryItems!
    #expect(Dictionary(uniqueKeysWithValues: items.map { ($0.name, $0.value) }) == [
        "response_type": "code", "client_id": "http://ha.local:8123/", "state": "the-state",
        "redirect_uri": "http://ha.local:8123/api/secure_alarm_companion/sign_in",
        "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",  // RFC 7636, appendix B
        "code_challenge_method": "S256",
    ])
}

@Test func theCodeBecomesASession() async throws {
    let http = FakeHTTP { _, _ in json(200, #"{"access_token": "a", "refresh_token": "r", "expires_in": 1800}"#) }
    let session = try await attempt.finish(
        URL(string: "secure-alarm-companion://sign-in?code=c0de&state=the-state")!, http: http)
    #expect(session.refreshToken == "r")
    #expect(session.clientID == "http://ha.local:8123/")
    #expect(http.requests[0].form["code"] == "c0de")
    #expect(http.requests[0].form["code_verifier"] == attempt.verifier)
    #expect(!"\(session) \(String(reflecting: session))".contains("\"r\""))
}

@Test(arguments: ["secure-alarm-companion://sign-in?code=c&state=other", "secure-alarm-companion://sign-in?code=c",
                  "secure-alarm-companion://sign-in?state=the-state", "https://sign-in?code=c&state=the-state"])
func anAnswerToAnotherQuestionIsRefused(callback: String) async {
    let http = FakeHTTP { _, _ in json(200, "{}") }
    await #expect(throws: SignInError.wrongAnswer) { try await attempt.finish(URL(string: callback)!, http: http) }
    #expect(http.requests.isEmpty)
}

@Test func twoAttemptsShareNothing() {
    let (a, b) = (SignIn(address: address), SignIn(address: address))
    #expect(a.state != b.state && a.verifier != b.verifier && a.verifier.count == 43)
}

@Test(arguments: [
    (json(404, "404: Not Found"), SignInError.interrupted(.integrationMissing)),
    (json(200, "<html>"), .interrupted(.integrationMissing)),
    (json(502, ""), .interrupted(.unreachable)),
    (json(200, #"{"contract": {"version": 9, "oldest": 5}}"#), .interrupted(.thisAppTooOld)),
])
func theCheckSaysWhatIsWrong(answer: HTTPAnswer, error: SignInError) async {
    await #expect(throws: error) { try await SignIn.check(address, http: FakeHTTP { _, _ in answer }) }
}

@Test func theCheckPasses() async throws {
    try await SignIn.check(address, http: FakeHTTP { _, _ in json(200, #"{"contract": {"version": 1, "oldest": 1}}"#) })
}

@Test func accessTokensAreUsedUntilTheyEnd() async throws {
    let now = Mutex(Date(timeIntervalSince1970: 0))
    let http = FakeHTTP { _, count in json(200, #"{"access_token": "t\#(count)", "expires_in": 1800}"#) }
    let tokens = AccessTokens(http: http, now: { now.withLock { $0 } })
    #expect(try await tokens.token(for: signedIn) == "t0")
    #expect(try await tokens.token(for: signedIn) == "t0")
    now.withLock { $0 = Date(timeIntervalSince1970: 1750) }  // a minute early, so it cannot end on the way
    #expect(try await tokens.token(for: signedIn) == "t1")
}

@Test(arguments: [
    (json(400, #"{"error": "invalid_grant"}"#), Interruption.signedOut),
    (json(403, #"{"error": "access_denied"}"#), .signedOut),
    (json(403, "<html>a proxy"), .unreachable),
    (json(500, ""), .unreachable),
])
func onlyHomeAssistantCanEndTheSession(answer: HTTPAnswer, reason: Interruption) async {
    let tokens = AccessTokens(http: FakeHTTP { _, _ in answer })
    await #expect(throws: reason) { try await tokens.token(for: signedIn) }
}
