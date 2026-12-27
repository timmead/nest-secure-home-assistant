import HAClient
import SwiftUI
import WebKit

/// Home Assistant's own sign-in page over plain HTTP, which most have at home.
///
/// The system's sign-in sheet warns that it will stop opening such pages. HTTPS addresses still use
/// that sheet, because there the app cannot see what is typed.
@MainActor
final class LocalSignIn: Identifiable {
    enum Failure: Error { case notLoaded }

    let address: InstanceAddress
    let page: WebPage
    private let start: URL
    private let result: AsyncThrowingStream<URL, any Error>
    private let answer: AsyncThrowingStream<URL, any Error>.Continuation

    init(_ attempt: SignIn) {
        address = attempt.address
        start = attempt.page
        let (result, answer) = AsyncThrowingStream.makeStream(of: URL.self)
        (self.result, self.answer) = (result, answer)
        var configuration = WebPage.Configuration()
        // Nothing stays behind, so signing out here also ends what the page knows.
        configuration.websiteDataStore = .nonPersistent()
        page = WebPage(configuration: configuration, navigationDecider: Decider { url in
            answer.yield(url)
            answer.finish()
        })
    }

    /// The address the page returned to. Nil: the user closed it.
    func callback() async throws -> URL? {
        let loading = Task {
            do { for try await _ in page.load(start) {} } catch { answer.finish(throwing: Failure.notLoaded) }
        }
        defer { loading.cancel() }
        for try await url in result { return url }
        return nil
    }

    func close() { answer.finish() }

    private struct Decider: WebPage.NavigationDeciding {
        let onReturn: @MainActor (URL) -> Void

        func decidePolicy(for action: WebPage.NavigationAction,
                          preferences: inout WebPage.NavigationPreferences) async -> WKNavigationActionPolicy {
            guard let url = action.request.url else { return .cancel }
            if SignIn.isReturn(url) {
                onReturn(url)
                return .cancel
            }
            // Any other scheme would open another app.
            return ["http", "https", "about"].contains(url.scheme?.lowercased()) ? .allow : .cancel
        }
    }
}

struct LocalSignInSheet: View {
    let signIn: LocalSignIn
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            WebView(signIn.page)
                .navigationTitle(Text(verbatim: signIn.address.origin))
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Cancel", role: .cancel) { dismiss() } }
                }
        }
    }
}
