import Foundation
import LocalAuthentication

enum Preference {
    static let confirmDisarm = "confirmDisarm"
}

/// Face ID, Touch ID or the iPhone's passcode, unless switched off.
///
/// An iPhone without a passcode cannot ask, and then it does not stand in the way: whoever holds
/// it can use every app on it, and Home Assistant still decides whether this user may disarm.
@MainActor
func confirmDisarm() async -> Bool {
    // Not `object(forKey:) as? Bool`: a value from the launch arguments is text, and would count as unset.
    let preferences = UserDefaults.standard
    guard preferences.object(forKey: Preference.confirmDisarm) == nil
            || preferences.bool(forKey: Preference.confirmDisarm) else { return true }
    return await confirm(String(localized: "Disarm the alarm"))
}

/// Cannot be switched off: a PIN that was seen keeps working.
@MainActor
func confirmShowingPIN() async -> Bool { await confirm(String(localized: "Show the PIN")) }

@MainActor
private func confirm(_ reason: String) async -> Bool {
    let context = LAContext()
    var problem: NSError?
    guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &problem) else {
        return (problem as? LAError)?.code == .passcodeNotSet
    }
    return (try? await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason)) ?? false
}
