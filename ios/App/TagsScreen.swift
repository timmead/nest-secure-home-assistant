import AlarmCore
import CompanionAPI
import SwiftUI

/// Reads one Tag. Nil: iOS has already told why there is none, or it was cancelled.
typealias ReadTag = @MainActor () async throws -> TagIdentity?

/// The Tags, and the way to a new one.
struct TagsScreen: View {
    let alarm: AlarmStore
    let store: TagsStore
    /// Nil: this device cannot read Tags.
    let read: ReadTag?

    /// Changes when the list should be read again.
    private struct Trigger: Equatable { var isLive: Bool; var delivery: Delivery? }

    @State private var isReading = false
    @State private var new: Found?
    @State private var known: Tags.Item?
    @State private var readingFailed = false

    var body: some View {
        List {
            if let concern = alarm.delivery?.tagsConcern {
                ConcernSection(concern: concern, text: Wording.tags(concern), retry: store.retryDelivery)
            }
            if let tags = store.tags {
                if !tags.tags.isEmpty {
                    Section {
                        ForEach(tags.tags) { item in
                            NavigationLink { TagScreen(store: store, id: item.id) } label: { TagRow(item: item) }
                                .accessibilityIdentifier("tag.\(item.name)")
                        }
                    }
                }
                Section {
                    Button("Add a Tag", systemImage: "plus") { Task { await add() } }
                        .disabled(isReading || read == nil || store.obstacle != nil)
                } footer: { footer }
            }
        }
        .overlay {
            if store.tags == nil { ManagementPlaceholder(problem: store.problem, retry: store.load) }
        }
        .navigationTitle("Tags")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: Trigger(isLive: alarm.connection == .live, delivery: alarm.delivery)) { await store.load() }
        .refreshable { await store.load() }
        .sheet(item: $new) { NewTagScreen(store: store, tag: $0.tag) }
        .alert("Already added", isPresented: Binding { known != nil } set: { if !$0 { known = nil } }, presenting: known) { _ in
            Button("OK") {}
        } message: { Text("This is “\($0.name)”. Choose it in the list to change it.") }
        .alert("The Tag could not be read", isPresented: $readingFailed) {
            Button("OK") {}
        } message: { Text("Try again. Hold the Tag to the top of the iPhone's back, and keep it there.") }
    }

    @ViewBuilder private var footer: some View {
        switch store.obstacle {
        case _ where read == nil: Text("This device cannot read Tags. Use an iPhone.")
        case .nobodyHasAPIN: Text("A Tag belongs to somebody with a PIN. Give somebody a PIN first, under People and PINs.")
        case .full(let most): Text("There can be up to \(most) Tags. Remove one to add another.")
        case nil: Text("A Tag turns the alarm off when it is held to the Guard.")
        }
    }

    private func add() async {
        guard let read else { return }
        isReading = true
        defer { isReading = false }
        do {
            guard let tag = try await read() else { return }
            if let item = store.item(tag.id) { known = item } else { new = Found(tag: tag) }
        } catch {
            readingFailed = true
        }
    }

    private struct Found: Identifiable {
        let tag: TagIdentity
        var id: String { tag.id }
    }
}

private struct TagRow: View {
    let item: Tags.Item

    private var note: LocalizedStringResource? {
        if !item.enabled { return "Disabled" }
        return item.active ? nil : "Off, because the PIN is"
    }

    var body: some View {
        Label {
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: item.name)
                Text(verbatim: [item.personName, note.map { String(localized: $0) }].compactMap { $0 }.joined(separator: " · "))
                    .font(.subheadline).foregroundStyle(.secondary)
            }
        } icon: {
            Image(systemName: "key.radiowaves.forward").foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
    }
}

/// Whose the Tag that was just read is.
private struct NewTagScreen: View {
    let store: TagsStore
    let tag: TagIdentity

    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var person: Person.ID?
    @State private var problem: ManagementProblem?

    private var trimmed: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Picker("Belongs to", selection: $person) {
                        Text("Choose").tag(Person.ID?.none)
                        ForEach(store.tags?.people ?? []) { Text(verbatim: $0.name).tag(Optional($0.id)) }
                    }
                    .accessibilityIdentifier("newTagPerson")
                    TextField("Name, for example Keys", text: $name)
                        .submitLabel(.done)
                        .onChange(of: name) { name = String(name.prefix(TagsStore.longestName)) }
                        .accessibilityIdentifier("newTagName")
                } footer: {
                    Text("Only people with a PIN can have a Tag. It works at the same times as their PIN, and the Guard records who used it.")
                }
                Section { LabeledContent("Serial number") { Text(verbatim: tag.serial) } }
            }
            .disabled(store.isBusy)
            .navigationTitle("New Tag")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if store.isBusy {
                        ProgressView()
                    } else {
                        Button("Add") { Task { await add() } }.disabled(person == nil || trimmed.isEmpty)
                    }
                }
            }
            .alert(for: $problem)
        }
        .interactiveDismissDisabled(store.isBusy)
    }

    private func add() async {
        guard let person else { return }
        problem = await store.add(tag, name: trimmed, person: person)
        if problem == nil { dismiss() }
    }
}

/// One Tag. Each change is saved at once.
private struct TagScreen: View {
    let store: TagsStore
    let id: Tags.Item.ID

    @Environment(\.dismiss) private var dismiss
    @FocusState private var editsName: Bool
    @State private var name = ""
    @State private var problem: ManagementProblem?
    @State private var asksToRemove = false

    var body: some View {
        Form {
            if let item = store.item(id) {
                Section {
                    Toggle("Enabled", isOn: Binding { item.enabled } set: { save(.init(name: newName(item), enabled: $0), item) })
                        .accessibilityIdentifier("tagEnabled")
                    TextField("Name", text: $name)
                        .foregroundStyle(item.enabled ? .primary : .secondary)
                        .disabled(!item.enabled)
                        .focused($editsName)
                        .submitLabel(.done)
                        .onChange(of: name) { name = String(name.prefix(TagsStore.longestName)) }
                        .onChange(of: editsName) { if !editsName { saveName(item) } }
                        .onChange(of: item.name, initial: true) { if !editsName { name = item.name } }
                        .accessibilityIdentifier("tagName")
                    Picker("Belongs to", selection: Binding { item.person } set: { person in
                        if let person, person != item.person { save(.init(person: person), item) }
                    }) {
                        // Somebody who is not in Home Assistant can keep it, but cannot be chosen.
                        if item.person == nil { Text(verbatim: item.personName).tag(Person.ID?.none) }
                        ForEach(store.tags?.people ?? []) { Text(verbatim: $0.name).tag(Optional($0.id)) }
                    }
                    .disabled(!item.enabled)
                    .accessibilityIdentifier("tagPerson")
                } footer: {
                    VStack(alignment: .leading, spacing: 4) {
                        if item.enabled, !item.active {
                            Text("It does not work now, because \(item.personName)'s PIN is off or outside its times.")
                        }
                        Text("A Tag works at the same times as its person's PIN. The Guard records who used it.")
                    }
                }
                if let serial = item.serial {
                    Section { LabeledContent("Serial number") { Text(verbatim: serial) } }
                }
                Section {
                    Button("Remove this Tag", role: .destructive) { asksToRemove = true }
                        .confirmationDialog("Remove this Tag?", isPresented: $asksToRemove, titleVisibility: .visible) {
                            Button("Remove", role: .destructive) {
                                Task {
                                    problem = await store.remove(item)
                                    if problem == nil { dismiss() }
                                }
                            }
                        } message: { Text("It can no longer turn the alarm off. You can add it again at any time.") }
                }
            }
        }
        .disabled(store.isBusy)
        .overlay {
            if store.item(id) == nil { ContentUnavailableView("This Tag has been removed", systemImage: "key.radiowaves.forward") }
        }
        .navigationTitle(Text(verbatim: store.item(id)?.name ?? ""))
        .navigationBarTitleDisplayMode(.inline)
        .alert(for: $problem)
    }

    private func saveName(_ item: Tags.Item) {
        guard !store.isBusy else { return }  // the switch took the focus, and saves the name too
        guard let new = newName(item) else { name = item.name; return }
        save(.init(name: new), item)
    }

    /// Nil: there is nothing to save.
    private func newName(_ item: Tags.Item) -> String? {
        let new = name.trimmingCharacters(in: .whitespacesAndNewlines)
        return new.isEmpty || new == item.name ? nil : new
    }

    private func save(_ change: TagChange, _ item: Tags.Item) {
        Task {
            problem = await store.change(item, change)
            name = store.item(id)?.name ?? name
        }
    }
}
