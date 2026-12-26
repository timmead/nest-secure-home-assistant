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
    guard UserDefaults.standard.object(forKey: Preference.confirmDisarm) as? Bool ?? true else { return true }
    let context = LAContext()
    var problem: NSError?
    guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &problem) else {
        return (problem as? LAError)?.code == .passcodeNotSet
    }
    return (try? await context.evaluatePolicy(.deviceOwnerAuthentication,
                                              localizedReason: String(localized: "Disarm the alarm"))) ?? false
}
