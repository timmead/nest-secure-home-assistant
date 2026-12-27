import CompanionAPI
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

public enum SignInError: Error, Equatable, Sendable {
    case interrupted(Interruption)
    /// The answer does not belong to this sign-in.
    case wrongAnswer
    /// Home Assistant did not accept it, for example because it took too long.
    case refused
}

/// One attempt to sign in with Home Assistant's own page.
///
/// The return page is served by our integration on the same origin as the client ID, which is the
/// only kind of return address Home Assistant accepts without a public website. It passes the code
/// on to this app's own scheme.
public struct SignIn: Sendable {
    public static let scheme = "secure-alarm-companion"
    static let returnPath = "/api/\(domain)/sign_in"

    public let address: InstanceAddress
    let state: String
    let verifier: String

    public init(address: InstanceAddress) {
        self.init(address: address, state: Self.random(), verifier: Self.random())
    }

    init(address: InstanceAddress, state: String, verifier: String) {
        self.address = address
        self.state = state
        self.verifier = verifier
    }

    var clientID: String { address.origin + "/" }

    /// Look for the integration first. Otherwise the user signs in and ends on an error page.
    public static func check(_ address: InstanceAddress, http: any HTTP) async throws(SignInError) {
        let answer: HTTPAnswer
        do { answer = try await http.get(address.url(returnPath)) } catch { throw .interrupted(.unreachable) }
        switch answer.status {
        case 200: break
        case 404: throw .interrupted(.integrationMissing)
        default: throw .interrupted(.unreachable)
        }
        guard let found = try? JSONDecoder().decode(SignInCheck.self, from: answer.body) else {
            throw .interrupted(.integrationMissing)
        }
        switch found.contract.fit {
        case .fits: return
        case .integrationTooOld: throw .interrupted(.integrationTooOld)
        case .thisAppTooOld: throw .interrupted(.thisAppTooOld)
        }
    }

    /// Home Assistant's sign-in page.
    public var page: URL {
        let query = formEncoded([
            ("response_type", "code"), ("client_id", clientID), ("redirect_uri", address.origin + Self.returnPath),
            ("state", state), ("code_challenge", Self.challenge(verifier)), ("code_challenge_method", "S256"),
        ])
        return address.url("/auth/authorize?" + String(decoding: query, as: UTF8.self))
    }

    /// Whether a page wants to go back to this app.
    public static func isReturn(_ url: URL) -> Bool { url.scheme?.lowercased() == scheme }

    /// Exchange what the sheet returned for a session.
    public func finish(_ callback: URL, http: any HTTP) async throws(SignInError) -> Session {
        guard let parts = URLComponents(url: callback, resolvingAgainstBaseURL: false),
              parts.scheme == Self.scheme else { throw .wrongAnswer }
        let values = Dictionary((parts.queryItems ?? []).map { ($0.name, $0.value ?? "") }, uniquingKeysWith: { a, _ in a })
        guard values["state"] == state, let code = values["code"], !code.isEmpty else { throw .wrongAnswer }
        let answer: HTTPAnswer
        do {
            answer = try await http.post(address.url("/auth/token"), form: [
                ("grant_type", "authorization_code"), ("code", code), ("client_id", clientID),
                ("code_verifier", verifier),
            ])
        } catch { throw .interrupted(.unreachable) }
        struct Tokens: Decodable { var refresh_token: String }
        guard answer.status == 200, let tokens = try? JSONDecoder().decode(Tokens.self, from: answer.body) else {
            throw .refused
        }
        return Session(address: address, clientID: clientID, refreshToken: tokens.refresh_token)
    }

    static func challenge(_ verifier: String) -> String { base64URL(Data(SHA256.hash(data: Data(verifier.utf8)))) }

    private static func random() -> String {
        var generator = SystemRandomNumberGenerator()
        return base64URL(Data((0..<32).map { _ in UInt8.random(in: .min ... .max, using: &generator) }))
    }

    private static func base64URL(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
}
