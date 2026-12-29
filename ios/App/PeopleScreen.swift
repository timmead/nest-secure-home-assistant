import AlarmCore
import CompanionAPI
import SwiftUI

/// Everyone in Home Assistant, and whether they have a PIN.
struct PeopleScreen: View {
    let alarm: AlarmStore
    let store: PeopleStore

    /// Changes when the list should be read again.
    private struct Trigger: Equatable { var isLive: Bool; var delivery: Delivery? }

    @State private var editing: Person?
    @State private var problem: ManagementProblem?

    var body: some View {
        List {
            if let concern = alarm.delivery?.peopleConcern {
                ConcernSection(concern: concern, text: Wording.people(concern), retry: store.retryDelivery)
            }
            if let people = store.people { sections(people) }
        }
        .overlay {
            if store.people == nil { ManagementPlaceholder(problem: store.problem, retry: store.load) }
        }
        .navigationTitle("People and PINs")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: Trigger(isLive: alarm.connection == .live, delivery: alarm.delivery)) { await store.load() }
        .refreshable { await store.load() }
        .sheet(item: $editing) { PersonScreen(store: store, person: $0) }
        .alert(for: $problem)
    }

    @ViewBuilder private func sections(_ people: People) -> some View {
        if !people.removing.isEmpty {
            Section {
                ForEach(Array(people.removing.enumerated()), id: \.offset) { _, removed in
                    PersonRow(name: removed.name, notes: [], warning: "Removed, but the PIN may still work on the Guard")
                }
            }
        }
        Section {
            if people.known {
                ForEach(people.people) { person in
                    Button { editing = person } label: {
                        HStack {
                            PersonRow(name: person.name, notes: Wording.notes(person), warning: Wording.warning(person.pin?.state))
                            Spacer()
                            Image(systemName: "chevron.forward").font(.footnote.weight(.semibold))
                                .foregroundStyle(.tertiary).accessibilityHidden(true)
                        }
                        .contentShape(.rect)
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("person.\(person.name)")
                }
            } else {
                Text("Waiting for the list from Home Assistant.")
            }
        } footer: {
            Text("Add, rename or remove people in Home Assistant, under Settings, People. Removing someone there also removes their PIN.")
        }
        if !people.others.isEmpty {
            Section {
                ForEach(people.others) { other in
                    OtherRow(other: other, candidates: store.candidates(for: other), isBusy: store.isBusy,
                             connect: { person in Task { problem = await store.connect(other, to: person) } },
                             remove: { Task { problem = await store.remove(other) } })
                }
            } header: {
                Text("Not in Home Assistant")
            } footer: {
                Text("These PINs work on the Guard, but belong to nobody in Home Assistant. Connect each to its person, or remove it.")
            }
        }
    }
}

private struct PersonRow: View {
    let name: String
    let notes: [String]
    let warning: LocalizedStringResource?

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(verbatim: name)
            if !notes.isEmpty {
                Text(verbatim: notes.joined(separator: " · ")).font(.subheadline).foregroundStyle(.secondary)
            }
            if let warning {
                Label { Text(warning) } icon: { Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
                    .font(.subheadline)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

private struct OtherRow: View {
    let other: People.Other
    let candidates: [Person]
    let isBusy: Bool
    let connect: (Person) -> Void
    let remove: () -> Void

    @State private var asksToRemove = false

    var body: some View {
        HStack {
            PersonRow(name: other.name, notes: [], warning: Wording.warning(other.state))
            Spacer()
            Menu("Choose") {
                if !candidates.isEmpty {
                    Menu("Connect to") {
                        ForEach(candidates) { person in Button { connect(person) } label: { Text(verbatim: person.name) } }
                    }
                }
                if !other.guardOwner { Button("Remove the PIN", role: .destructive) { asksToRemove = true } }
            }
            .frame(minHeight: 44)
            .disabled(isBusy || candidates.isEmpty && other.guardOwner)
            .accessibilityLabel("Choose what to do with \(other.name)")
        }
        .confirmationDialog("Remove this PIN?", isPresented: $asksToRemove, titleVisibility: .visible) {
            Button("Remove the PIN", role: .destructive, action: remove)
        } message: { Text("It cannot be brought back. This person's Tags are removed too.") }
    }
}

/// One person's PIN, and when and where it counts.
private struct PersonScreen: View {
    let store: PeopleStore

    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    @State private var draft: PersonDraft
    @State private var shownPIN: String?
    @State private var problem: ManagementProblem?
    @State private var asksToRemove = false

    init(store: PeopleStore, person: Person) {
        self.store = store
        _draft = State(initialValue: PersonDraft(person))
    }

    private var person: Person { draft.person }

    var body: some View {
        NavigationStack {
            Form {
                pinSection
                if person.disarm != nil { rightSection }
                if draft.canLimit { limitSections }
                if let pin = person.pin, !pin.guardOwner {
                    Section {
                        Button("Remove the PIN", role: .destructive) { asksToRemove = true }
                            .confirmationDialog("Remove this PIN?", isPresented: $asksToRemove, titleVisibility: .visible) {
                                Button("Remove the PIN", role: .destructive) {
                                    Task { finish(await store.removePIN(of: person)) }
                                }
                            } message: { Text("It cannot be brought back. This person's Tags are removed too.") }
                    }
                }
            }
            .disabled(store.isBusy)
            .navigationTitle(Text(verbatim: person.name))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if store.isBusy {
                        ProgressView()
                    } else {
                        Button("Save") { Task { finish(await store.save(draft)) } }.disabled(draft.change == nil)
                    }
                }
            }
            .alert(for: $problem) { if $0.isOutOfDate { dismiss() } }
        }
        .interactiveDismissDisabled(draft != PersonDraft(person) || store.isBusy)
        .onChange(of: scenePhase) { if scenePhase != .active { shownPIN = nil } }
        .task(id: shownPIN) {
            guard shownPIN != nil, (try? await Task.sleep(for: .seconds(30))) != nil else { return }
            shownPIN = nil
        }
    }

    private func finish(_ problem: ManagementProblem?) {
        self.problem = problem
        if problem == nil { dismiss() }
    }

    private var pinSection: some View {
        Section {
            if person.pin != nil {
                if let shownPIN {
                    LabeledContent("PIN") { Text(verbatim: shownPIN).font(.title3.monospacedDigit()) }
                        .accessibilityIdentifier("shownPIN")
                } else {
                    Button("Show the PIN") {
                        Task {
                            do throws(ManagementProblem) { shownPIN = try await store.viewPIN(of: person) } catch { problem = error }
                        }
                    }
                }
            }
            TextField(person.pin == nil ? "PIN, 4 to 8 digits" : "New PIN, 4 to 8 digits", text: $draft.pin)
                .keyboardType(.numberPad)
                .textContentType(.none)
                .monospacedDigit()
                // iOS takes a picture of the app when it leaves the screen.
                .opacity(scenePhase == .active ? 1 : 0)
                .onChange(of: draft.pin) { draft.pin = String(draft.pin.filter { $0.isASCII && $0.isNumber }.prefix(8)) }
                .accessibilityIdentifier("newPIN")
            Button("Suggest a PIN") {
                Task {
                    do throws(ManagementProblem) { draft.pin = try await store.suggestPIN() } catch { problem = error }
                }
            }
        } header: {
            Text("PIN for the keypad")
        } footer: {
            // Empty, it would still take up room, and VoiceOver would stop at it.
            if !pinRemarks.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(pinRemarks, id: \.self) { Text(verbatim: $0) }
                }
            }
        }
    }

    private var pinRemarks: [String] {
        guard let pin = person.pin else { return [] }
        var remarks: [LocalizedStringResource] = []
        if let warning = Wording.warning(pin.state) { remarks.append(warning) }
        if !person.active { remarks.append("This person is deactivated in Home Assistant, so the PIN is off.") }
        if let viewed = pin.viewed, let at = try? Date(viewed.at, strategy: .iso8601) {
            let time = at.formatted(date: .abbreviated, time: .shortened)
            remarks.append(viewed.by.map { "Last shown \(time) to \($0)." } ?? "Last shown \(time).")
        }
        return remarks.map { String(localized: $0) }
    }

    private var rightSection: some View {
        Section {
            Picker("May disarm", selection: $draft.disarm) {
                Text("No").tag(Right?.some(.no))
                Text("With a PIN").tag(Right?.some(.pin))
                Text("Yes, without a PIN").tag(Right?.some(.yes))
            }
            .accessibilityIdentifier("right")
        } header: {
            Text("In this app and Home Assistant")
        } footer: {
            Text("A PIN always disarms at the keypad, whatever is chosen here.")
        }
    }

    @ViewBuilder private var limitSections: some View {
        Section {
            Toggle("PIN works", isOn: $draft.enabled)
            Toggle("Only at certain times", isOn: $draft.isLimited)
            if draft.isLimited {
                NavigationLink {
                    DaysScreen(days: $draft.schedule.days)
                } label: {
                    LabeledContent("Days") { Text(verbatim: Wording.days(draft.schedule.days)) }
                }
                DatePicker("From", selection: $draft.schedule.startMinute.asTime(), displayedComponents: .hourAndMinute)
                DatePicker("Until", selection: $draft.schedule.endMinute.asTime(isEnd: true), displayedComponents: .hourAndMinute)
                DayRow(title: "First day", day: $draft.schedule.startDate)
                DayRow(title: "Last day", day: $draft.schedule.endDate)
            }
        } footer: {
            if draft.isLimited {
                VStack(alignment: .leading, spacing: 4) {
                    if !draft.isScheduleValid {
                        Text("Choose at least one day, and an end that differs from the start. The last day cannot be before the first.")
                            .foregroundStyle(.red)
                    }
                    Text("By Home Assistant's clock. If Home Assistant is off when the time ends, the PIN keeps working until it is back.")
                }
            }
        }
        // The times are Home Assistant's, so this iPhone's time zone must not shift them.
        .environment(\.timeZone, .gmt)
        .environment(\.calendar, .home)
    }
}

/// A day that may be left open.
private struct DayRow: View {
    let title: LocalizedStringKey
    @Binding var day: String?

    var body: some View {
        Toggle(title, isOn: Binding { day != nil } set: { day = $0 ? Calendar.today : nil })
        if day != nil {
            DatePicker(title, selection: $day.asDate(), displayedComponents: .date).labelsHidden()
        }
    }
}

private struct DaysScreen: View {
    @Binding var days: [Int]

    var body: some View {
        List(Wording.week, id: \.self) { day in
            let isOn = days.contains(day)
            Button {
                days = isOn ? days.filter { $0 != day } : (days + [day]).sorted()
            } label: {
                HStack {
                    Text(verbatim: Calendar.current.weekdaySymbols[day % 7])
                    Spacer()
                    if isOn { Image(systemName: "checkmark").foregroundStyle(.tint) }
                }
                .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(isOn ? .isSelected : [])
        }
        .navigationTitle("Days")
        .navigationBarTitleDisplayMode(.inline)
    }
}

extension Calendar {
    /// For times and days without a time zone.
    static let home: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        return calendar
    }()

    static let homeDay = Date.ISO8601FormatStyle(timeZone: .gmt).year().month().day()

    /// Today by this iPhone's clock.
    static var today: String { Date.now.formatted(Date.ISO8601FormatStyle(timeZone: .current).year().month().day()) }
}

extension Binding where Value == Int {
    /// Minutes after midnight, as a date picker wants them. Midnight as an end is the end of the day.
    fileprivate func asTime(isEnd: Bool = false) -> Binding<Date> {
        Binding<Date> {
            Date(timeIntervalSinceReferenceDate: Double(wrappedValue % 1440) * 60)
        } set: { date in
            let parts = Calendar.home.dateComponents([.hour, .minute], from: date)
            let minute = (parts.hour ?? 0) * 60 + (parts.minute ?? 0)
            wrappedValue = isEnd && minute == 0 ? 1440 : minute
        }
    }
}

extension Binding where Value == String? {
    fileprivate func asDate() -> Binding<Date> {
        Binding<Date> {
            wrappedValue.flatMap { try? Date($0, strategy: Calendar.homeDay) } ?? .now
        } set: { wrappedValue = $0.formatted(Calendar.homeDay) }
    }
}
