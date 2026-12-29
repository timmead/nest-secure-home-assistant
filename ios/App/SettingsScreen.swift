import AlarmCore
import SwiftUI

struct SettingsScreen: View {
    let home: AppModel.Home
    let signOut: () async -> Void

    @Environment(\.dismiss) private var dismiss
    @AppStorage(Preference.confirmDisarm) private var confirms = true
    @State private var asksToSignOut = false

    private var version: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "" }

    var body: some View {
        NavigationStack {
            Form {
                let managesPeople = home.store.canManage("people"), managesOptions = home.store.canManage("options")
                let managesRooms = home.store.canManage("rooms"), managesDetects = home.store.canManage("detects")
                let managesTags = home.store.canManage("tags")
                if managesPeople || managesOptions || managesRooms || managesDetects || managesTags {
                    Section("Alarm") {
                        if managesPeople {
                            NavigationLink("People and PINs") { PeopleScreen(alarm: home.store, store: home.people) }
                        }
                        if managesDetects {
                            NavigationLink("Detects") {
                                DetectsScreen(alarm: home.store, store: home.detects, rooms: home.rooms)
                            }
                        }
                        if managesTags {
                            NavigationLink("Tags") { TagsScreen(alarm: home.store, store: home.tags, read: home.readTag) }
                        }
                        if managesRooms {
                            NavigationLink("Rooms") { RoomsScreen(alarm: home.store, store: home.rooms) }
                        }
                        if managesOptions {
                            NavigationLink("Alarm options") { OptionsScreen(alarm: home.store, store: home.options) }
                        }
                    }
                }
                Section {
                    Toggle("Ask for Face ID to disarm", isOn: $confirms)
                } footer: {
                    Text("Protects the alarm if someone else has your unlocked iPhone. Without Face ID, it asks for the iPhone's passcode.")
                }
                Section("Alerts") {
                    Text("This app cannot wake your iPhone when the alarm sounds. Let the Home Assistant app do that, with an automation there.")
                        .font(.subheadline)
                }
                Section("Home Assistant") {
                    if let address = home.address {
                        LabeledContent("Address") { Text(verbatim: address) }
                    } else {
                        Text("This is a demo. No alarm is connected.")
                    }
                    if let versions = home.store.info?.versions, home.address != nil {
                        LabeledContent("Integration") { Text(verbatim: versions.integration) }
                        if let app = versions.app { LabeledContent("Home Assistant app") { Text(verbatim: app) } }
                    }
                    Button(home.address == nil ? "Leave the demo" : "Sign out", role: .destructive) { asksToSignOut = true }
                        .confirmationDialog("Sign out?", isPresented: $asksToSignOut) {
                            Button(home.address == nil ? "Leave the demo" : "Sign out", role: .destructive) {
                                dismiss()
                                Task { await signOut() }
                            }
                        } message: { Text("The alarm itself does not change.") }
                }
                #if DEBUG
                if home.address != nil {
                    Section { NavigationLink { GuardTestScreen() } label: { Text(verbatim: "Guard test") } }
                }
                #endif
                Section {
                    LabeledContent("Version") { Text(verbatim: version) }
                } footer: {
                    Text("An independent app. Not affiliated with or endorsed by Google.")
                }
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
    }
}
