import Foundation

/// The contract version this app speaks. See contract/companion/README.md.
public let contractVersion = 1
public let domain = "secure_alarm_companion"

/// An enum of the contract. Values may be added without a new version, so an unknown one is not
/// an error. It becomes `unknown`, which must never be shown as one of the known values.
public protocol ContractEnum: RawRepresentable, Decodable, Sendable, Equatable where RawValue == String {
    static var unknown: Self { get }
}

extension ContractEnum {
    public init(from decoder: any Decoder) throws {
        self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
    }
}

public struct ContractRange: Decodable, Equatable, Sendable {
    public var version: Int
    public var oldest: Int

    public init(version: Int, oldest: Int) {
        self.version = version
        self.oldest = oldest
    }

    public enum Fit: Equatable, Sendable { case fits, integrationTooOld, thisAppTooOld }

    public var fit: Fit {
        if version < contractVersion { return .integrationTooOld }
        return oldest > contractVersion ? .thisAppTooOld : .fits
    }
}

/// The answer of the sign-in return page without a code.
public struct SignInCheck: Decodable, Equatable, Sendable {
    public var contract: ContractRange
}

/// An error a command answered with. Act on `code`. The message is for logs and in English only.
public struct CommandError: Error, Decodable, Equatable, Sendable {
    public struct Code: RawRepresentable, Decodable, Hashable, Sendable {
        public var rawValue: String
        public init(rawValue: String) { self.rawValue = rawValue }
        public init(from decoder: any Decoder) throws {
            rawValue = try decoder.singleValueContainer().decode(String.self)
        }

        public static let notConfigured = Code(rawValue: "not_configured")
        public static let notReady = Code(rawValue: "not_ready")
        public static let appUnreachable = Code(rawValue: "app_unreachable")
        public static let appTooOld = Code(rawValue: "app_too_old")
        public static let busy = Code(rawValue: "busy")
        public static let armed = Code(rawValue: "armed")
        public static let refused = Code(rawValue: "refused")
        public static let guardOffline = Code(rawValue: "guard_offline")
        public static let pinInvalid = Code(rawValue: "pin_invalid")
        public static let pinLockedOut = Code(rawValue: "pin_locked_out")
        public static let pinDisabled = Code(rawValue: "pin_disabled")
        public static let outsideSchedule = Code(rawValue: "outside_schedule")
        public static let notAllowed = Code(rawValue: "not_allowed")
        public static let pinRequired = Code(rawValue: "pin_required")
        public static let alreadyDone = Code(rawValue: "already_done")
        public static let conflict = Code(rawValue: "conflict")
        public static let notFound = Code(rawValue: "not_found")
        public static let pinNotUnique = Code(rawValue: "pin_not_unique")
        public static let unauthorized = Code(rawValue: "unauthorized")
        public static let unknownCommand = Code(rawValue: "unknown_command")
    }

    public var code: Code
    public var message: String
    public var field: String?
    public var job: String?

    public init(code: Code, message: String = "", field: String? = nil, job: String? = nil) {
        self.code = code
        self.message = message
        self.field = field
        self.job = job
    }
}
