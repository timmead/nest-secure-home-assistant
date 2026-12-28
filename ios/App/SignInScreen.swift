import AuthenticationServices
import HAClient
import SwiftUI

struct SignInScreen: View {
    let model: AppModel

    @Environment(\.webAuthenticationSession) private var webSignIn
    @State private var discovery = Discovery()
    @State private var typed = ""
    @State private var busy: InstanceAddress?
    /// The sign-in page of an address without HTTPS.
    @State private var local: LocalSignIn?
    @State private var problem: LocalizedStringResource?

    var body: some View {
        NavigationStack {
            List {
                Section {
                    VStack(spacing: 12) {
                        Image(systemName: "shield.fill")
                            .font(.system(size: 40))
                            .foregroundStyle(.tint)
                            .frame(width: 112, height: 112)
                            .background(Theme.surface(radius: 56), in: .circle)
                            .overlay { LightRing(color: Theme.armed, left: 1, pulses: false) }
                            .shadow(color: Theme.armed.opacity(0.4), radius: 10)
                            .accessibilityHidden(true)
                        Text("Your alarm, through your own Home Assistant")
                            .font(.title2.bold())
                            .multilineTextAlignment(.center)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 12)
                }
                .listRowBackground(Color.clear)

                Section {
                    ForEach(discovery.instances) { instance in
                        Button { signIn(instance.address, id: instance.id) } label: {
                            HStack {
                                VStack(alignment: .leading) {
                                    Text(verbatim: instance.name).foregroundStyle(Color.primary)
                                    Text(verbatim: instance.address.origin).font(.footnote).foregroundStyle(.secondary)
                                }
                                Spacer()
                                if busy == instance.address { ProgressView() }
                            }
                        }
                    }
                    if discovery.instances.isEmpty {
                        if discovery.isDenied {
                            Text("Allow Local Network for this app in Settings, under Privacy & Security.")
                        } else {
                            HStack(spacing: 10) {
                                ProgressView()
                                Text("Looking for Home Assistant…").foregroundStyle(.secondary)
                            }
                        }
                    }
                } header: { Text("On your network") }

                Section {
                    TextField("homeassistant.local", text: $typed)
                        .keyboardType(.URL)
                        .textContentType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.go)
                        .onSubmit(signInTyped)
                        .accessibilityLabel("Address of Home Assistant")
                    Button("Sign in", action: signInTyped)
                        .disabled(typed.isEmpty)
                } header: { Text("Or enter its address") }

                Section {
                    Button("Try the demo") { model.startDemo() }
                } footer: { Text("Shows the app with a made-up alarm. Its PIN is 1234.") }
            }
            .disabled(busy != nil)
            .navigationTitle("Sign in")
            .navigationBarTitleDisplayMode(.inline)
        }
        .task { await discovery.run() }
        .sheet(item: $local) { page in LocalSignInSheet(signIn: page).onDisappear { page.close() } }
        .alert("Could not sign in", isPresented: Binding { problem != nil } set: { if !$0 { problem = nil } }) {
            Button("OK") {}
        } message: {
            if let problem { Text(problem) }
        }
    }

    private func signInTyped() {
        guard let address = InstanceAddress(typed) else {
            problem = "That is not an address. Try homeassistant.local, or what you use in the browser."
            return
        }
        signIn(address, id: discovery.instances.first { $0.address == address }?.id)
    }

    /// Nil: the user closed the page.
    private func callback(_ attempt: SignIn) async throws -> URL? {
        if attempt.address.isSecure {
            return try await webSignIn.authenticate(
                using: attempt.page, callbackURLScheme: SignIn.scheme, preferredBrowserSession: .ephemeral)
        }
        let page = LocalSignIn(attempt)
        local = page
        defer { local = nil }
        return try await page.callback()
    }

    private func signIn(_ address: InstanceAddress, id: String?) {
        guard busy == nil else { return }
        busy = address
        Task {
            defer { busy = nil }
            let http = URLSessionHTTP()
            do {
                try await SignIn.check(address, http: http)
                let attempt = SignIn(address: address)
                guard let callback = try await callback(attempt) else { return }
                var session = try await attempt.finish(callback, http: http)
                session.instanceID = id
                try model.start(session)
            } catch let error as SignInError {
                problem = Wording.problem(error)
            } catch is LocalSignIn.Failure {
                problem = Wording.problem(SignInError.interrupted(.unreachable))
            } catch let error as ASWebAuthenticationSessionError where error.code == .canceledLogin {
                // The user closed the page, and knows it.
            } catch {
                problem = "Something went wrong on this iPhone. Try again."
            }
        }
    }
}
