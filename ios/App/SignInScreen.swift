import AuthenticationServices
import HAClient
import SwiftUI

struct SignInScreen: View {
    let model: AppModel

    @Environment(\.webAuthenticationSession) private var webSignIn
    @State private var discovery = Discovery()
    @State private var typed = ""
    @State private var busy: InstanceAddress?
    @State private var problem: LocalizedStringResource?

    var body: some View {
        NavigationStack {
            List {
                Section {
                    VStack(spacing: 12) {
                        Image(systemName: "shield.lefthalf.filled")
                            .font(.system(size: 56))
                            .foregroundStyle(.tint)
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

    private func signIn(_ address: InstanceAddress, id: String?) {
        guard busy == nil else { return }
        busy = address
        Task {
            defer { busy = nil }
            let http = URLSessionHTTP()
            do {
                try await SignIn.check(address, http: http)
                let attempt = SignIn(address: address)
                let callback = try await webSignIn.authenticate(
                    using: attempt.page, callbackURLScheme: SignIn.scheme, preferredBrowserSession: .ephemeral)
                var session = try await attempt.finish(callback, http: http)
                session.instanceID = id
                try model.start(session)
            } catch let error as SignInError {
                problem = Wording.problem(error)
            } catch let error as ASWebAuthenticationSessionError where error.code == .canceledLogin {
                // The user closed the page, and knows it.
            } catch {
                problem = "Something went wrong on this iPhone. Try again."
            }
        }
    }
}
