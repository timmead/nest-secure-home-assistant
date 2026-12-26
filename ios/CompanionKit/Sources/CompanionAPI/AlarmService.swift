import Foundation

/// Why there is no live connection.
public enum Interruption: Error, Equatable, Sendable {
    /// No answer from Home Assistant at its address.
    case unreachable
    /// The session was ended there, or the user deleted. Only a new sign-in helps.
    case signedOut
    /// This user may not see the alarm.
    case noAccess
    /// The integration is not installed, or not added.
    case integrationMissing
    case integrationTooOld
    case thisAppTooOld
}

public enum ServiceUpdate: Equatable, Sendable {
    case connecting
    /// Nil: Home Assistant could not say yet. Events may still arrive.
    case connected(Info?)
    case event(Event)
    /// The service goes on trying by itself, except after `signedOut`.
    case interrupted(Interruption)
}

/// How a command can end without the Guard's answer.
public enum Undelivered: Error, Equatable, Sendable {
    /// It never left the phone, so it has no effect.
    case notSent
    /// It was sent, and no answer came. It may have taken effect.
    case noAnswer
}

/// The alarm, by way of Home Assistant. Commands throw `CommandError` or `Undelivered`.
public protocol AlarmService: Sendable {
    /// Connects, and keeps connecting until the stream is no longer read. For one reader.
    func updates() async -> AsyncStream<ServiceUpdate>
    /// Do not wait for the next try. For when the app returns to the front.
    func retryNow() async
    func info() async throws -> Info
    func activity(limit: Int) async throws -> Activity
    func arm(_ mode: Mode, pin: String?) async throws -> Outcome
    func disarm(pin: String?) async throws -> Outcome
    func panic() async throws -> Outcome
}
