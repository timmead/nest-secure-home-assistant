import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public struct HTTPAnswer: Sendable {
    public var status: Int
    public var body: Data
    public init(status: Int, body: Data) {
        self.status = status
        self.body = body
    }
}

public protocol HTTP: Sendable {
    func get(_ url: URL) async throws -> HTTPAnswer
    func post(_ url: URL, form: [(String, String)]) async throws -> HTTPAnswer
}

func formEncoded(_ form: [(String, String)]) -> Data {
    let plain = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    func escape(_ text: String) -> String { text.addingPercentEncoding(withAllowedCharacters: plain)! }
    return Data(form.map { "\(escape($0))=\(escape($1))" }.joined(separator: "&").utf8)
}

/// Nothing is cached and no cookie kept: answers can hold tokens.
public struct URLSessionHTTP: HTTP {
    private let session: URLSession

    public init() {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 10
        configuration.httpShouldSetCookies = false
        configuration.urlCache = nil
        session = URLSession(configuration: configuration, delegate: NoRedirects(), delegateQueue: nil)
    }

    public func get(_ url: URL) async throws -> HTTPAnswer { try await send(URLRequest(url: url)) }

    public func post(_ url: URL, form: [(String, String)]) async throws -> HTTPAnswer {
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        request.httpBody = formEncoded(form)
        return try await send(request)
    }

    private func send(_ request: URLRequest) async throws -> HTTPAnswer {
        let (body, response) = try await session.data(for: request)
        return HTTPAnswer(status: (response as? HTTPURLResponse)?.statusCode ?? 0, body: body)
    }

    /// A redirect could take a token to another server.
    private final class NoRedirects: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask,
                        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                        completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }
}
