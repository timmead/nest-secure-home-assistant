import CompanionAPI
import Foundation

/// A signed-in Home Assistant. This goes in the Keychain, and nowhere else.
public struct Session: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    /// The address in use. It can change; the client ID cannot.
    public var address: InstanceAddress
    /// Home Assistant's address from outside. Kept for remote access later, and not used yet.
    public var externalAddress: InstanceAddress?
    /// Home Assistant's own ID, to find it again on the network after its address has changed.
    public var instanceID: String?
    /// Saved by Home Assistant with the token. A refresh with another one fails.
    public let clientID: String
    let refreshToken: String

    public init(address: InstanceAddress, clientID: String, refreshToken: String) {
        self.address = address
        self.clientID = clientID
        self.refreshToken = refreshToken
    }

    /// Without the token, so that printing a session cannot leak it.
    public var description: String { "Session(\(address.origin))" }
    public var debugDescription: String { description }
}

/// Gets access tokens, which Home Assistant ends after half an hour. They stay in memory.
actor AccessTokens {
    private let http: any HTTP
    private let now: @Sendable () -> Date
    private var current: (token: String, until: Date)?
    private var refresh: Task<String, any Error>?

    init(http: any HTTP, now: @escaping @Sendable () -> Date = { Date() }) {
        self.http = http
        self.now = now
    }

    func token(for session: Session) async throws -> String {
        if let current, current.until > now() { return current.token }
        if let refresh { return try await refresh.value }
        let task = Task { try await fetch(session) }
        refresh = task
        defer { refresh = nil }
        return try await task.value
    }

    /// Home Assistant refused it, so do not offer it again.
    func forget() { current = nil }

    private func fetch(_ session: Session) async throws -> String {
        let answer: HTTPAnswer
        do {
            answer = try await http.post(session.address.url("/auth/token"), form: [
                ("grant_type", "refresh_token"), ("refresh_token", session.refreshToken),
                ("client_id", session.clientID),
            ])
        } catch { throw Interruption.unreachable }
        struct Tokens: Decodable { var access_token: String; var expires_in: Double }
        struct Refusal: Decodable { var error: String }
        if answer.status == 200, let tokens = try? JSONDecoder().decode(Tokens.self, from: answer.body) {
            current = (tokens.access_token, now().addingTimeInterval(max(0, tokens.expires_in - 60)))
            return tokens.access_token
        }
        // Only Home Assistant's own words end the session. A proxy can answer 400 or 403 as well.
        let refusal = (try? JSONDecoder().decode(Refusal.self, from: answer.body))?.error
        if answer.status == 400 || answer.status == 403,
           ["invalid_grant", "invalid_request", "access_denied"].contains(refusal) {
            throw Interruption.signedOut
        }
        throw Interruption.unreachable
    }
}

/// End the session at Home Assistant. It answers the same whether or not it knew the token.
public func revoke(_ session: Session, http: any HTTP) async {
    _ = try? await http.post(session.address.url("/auth/revoke"), form: [("token", session.refreshToken)])
}
