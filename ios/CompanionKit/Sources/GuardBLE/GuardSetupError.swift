import Foundation

public enum GuardSetupError: Error, Equatable, Sendable {
    public enum Bluetooth: Equatable, Sendable { case off, notAllowed, notSupported }
    public enum WiFi: Equatable, Sendable {
        /// Longer than 32 bytes, or empty.
        case name
        /// Not 8 to 63 bytes.
        case password
        /// The Guard tried and did not get in. It does not say whether the name or the password is wrong.
        case notJoined
        case noRouter
    }

    case bluetooth(Bluetooth)
    /// Not 6 letters and digits.
    case invalidKey
    case wrongKey
    /// Somebody has set it up before. Nothing was changed.
    case alreadySetUp
    case wifi(WiFi)
    case disconnected
    case timedOut(step: String)
    /// The Guard's own code: `profile` says whose list it is from.
    case refused(step: String, profile: UInt32, code: UInt16)
    /// An answer that makes no sense. Holds no data of the Guard.
    case unexpected(String)
}
