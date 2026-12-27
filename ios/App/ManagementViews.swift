import AlarmCore
import SwiftUI

/// Instead of a list that has not been loaded.
struct ManagementPlaceholder: View {
    let problem: ManagementProblem?
    let retry: () async -> Void

    var body: some View {
        if let problem {
            ContentUnavailableView {
                Label("Not available", systemImage: "exclamationmark.triangle")
            } description: {
                Text(Wording.problem(problem, loading: true))
            } actions: {
                Button("Try again") { Task { await retry() } }.buttonStyle(.borderedProminent)
            }
        } else {
            ProgressView()
        }
    }
}

/// A saved change that has not reached the Guard, and needs attention.
struct ConcernSection: View {
    let concern: DeliveryConcern
    let text: LocalizedStringResource
    let retry: () async -> ManagementProblem?

    @State private var problem: ManagementProblem?

    var body: some View {
        Section {
            Label { Text(text) } icon: { Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
            if concern == .refused || concern == .late {
                Button("Try again") { Task { problem = await retry() } }
            }
        }
        .alert(for: $problem)
    }
}

extension View {
    func alert(for problem: Binding<ManagementProblem?>, after: @escaping (ManagementProblem) -> Void = { _ in }) -> some View {
        alert("Not saved", isPresented: Binding { problem.wrappedValue != nil } set: { if !$0 { problem.wrappedValue = nil } },
              presenting: problem.wrappedValue) { shown in
            Button("OK") { after(shown) }
        } message: { Text(Wording.problem($0)) }
    }
}
