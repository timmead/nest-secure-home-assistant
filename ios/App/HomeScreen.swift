import AlarmCore
import CompanionAPI
import HAClient
import SwiftUI

struct HomeScreen: View {
    let home: AppModel.Home
    let signOut: () async -> Void

    @Environment(\.scenePhase) private var scenePhase
    @State private var showsSettings = false

    private var store: AlarmStore { home.store }

    var body: some View {
        NavigationStack {
            content
                .background(Color(.systemGroupedBackground))
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("Settings", systemImage: "gearshape") { showsSettings = true }
                    }
                }
        }
        .task(id: scenePhase == .background) {
            if scenePhase != .background { await store.run() }
        }
        .task(id: store.connection) { await findAgain() }
        .sheet(isPresented: $showsSettings) { SettingsScreen(home: home, signOut: signOut) }
        .sheet(item: Bindable(store).pinRequest) { PINSheet(store: store, request: $0) }
    }

    @ViewBuilder private var content: some View {
        switch (store.screen, store.connection) {
        case (.alarm(let guardian), _): AlarmView(store: store, guardian: guardian)
        case (_, .interrupted(let reason)): Trouble(reason: reason, retry: store.retryNow, signOut: signOut)
        case (.setup, _): SetupNeeded()
        case (.waiting, _):
            ProgressView("Connecting to Home Assistant…").frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    /// The router may have given Home Assistant another address. Its own ID tells whether what is
    /// found on the network is the same one.
    private func findAgain() async {
        guard store.connection == .interrupted(.unreachable), let alarm = home.alarm,
              let id = await alarm.session.instanceID else { return }
        let discovery = Discovery()
        let search = Task { await discovery.run() }
        defer { search.cancel() }
        while !Task.isCancelled {
            if let found = discovery.instances.first(where: { $0.id == id }) { await alarm.move(to: found.address) }
            try? await Task.sleep(for: .seconds(2))
        }
    }
}

/// There is no alarm to show, and this is why.
private struct Trouble: View {
    let reason: Interruption
    let retry: () async -> Void
    let signOut: () async -> Void

    var body: some View {
        ContentUnavailableView {
            Label(reason == .signedOut ? "Signed out" : "No connection to the alarm", systemImage: "exclamationmark.shield")
        } description: {
            Text(Wording.problem(reason))
        } actions: {
            if reason == .signedOut {
                Button("Sign in again") { Task { await signOut() } }.buttonStyle(.borderedProminent)
            } else {
                Button("Try again") { Task { await retry() } }.buttonStyle(.borderedProminent)
                Button("Use another Home Assistant") { Task { await signOut() } }
            }
        }
    }
}

private struct SetupNeeded: View {
    var body: some View {
        ContentUnavailableView {
            Label("The Guard is not set up yet", systemImage: "shield.slash")
        } description: {
            Text("Finish the setup in the Secure Alarm Companion app in Home Assistant. This screen then shows your alarm.")
        }
    }
}
