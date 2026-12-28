import CompanionAPI
import Foundation

/// The alarm in a real Home Assistant. Connects again by itself.
public actor HomeAssistantAlarm: AlarmService {
    private(set) public var session: Session
    private let http: any HTTP
    private let connector: any WebSocketConnector
    private let tokens: AccessTokens
    private let pause: @Sendable (Int) -> Duration
    private let onChange: @Sendable (Session) -> Void
    private var socket: HASocket?
    private var waiting: Task<Void, Never>?

    /// - Parameter onChange: called when something to keep about the session has changed.
    public init(session: Session, http: any HTTP = URLSessionHTTP(),
                connector: any WebSocketConnector = URLSessionConnector(),
                onChange: @escaping @Sendable (Session) -> Void = { _ in }) {
        self.init(session: session, http: http, connector: connector, onChange: onChange, pause: Self.pause)
    }

    init(session: Session, http: any HTTP, connector: any WebSocketConnector,
         onChange: @escaping @Sendable (Session) -> Void, pause: @escaping @Sendable (Int) -> Duration) {
        self.session = session
        self.http = http
        self.connector = connector
        self.onChange = onChange
        self.pause = pause
        tokens = AccessTokens(http: http)
    }

    /// 1, 2, 4 … 30 seconds. After a restart, Home Assistant takes a while to answer.
    static func pause(after failures: Int) -> Duration { .seconds(min(30, 1 << min(failures, 5))) }

    /// Home Assistant was found at another address. Only from plain HTTP to plain HTTP: an address
    /// that was protected must not be replaced by what anyone on the network can announce.
    public func move(to address: InstanceAddress) async {
        guard address != session.address, !address.isSecure, !session.address.isSecure else { return }
        session.address = address
        onChange(session)
        await socket?.close()
        retryNow()
    }

    public func retryNow() { waiting?.cancel() }

    public func updates() -> AsyncStream<ServiceUpdate> {
        AsyncStream { stream in
            let task = Task {
                await run(stream)
                stream.finish()
            }
            stream.onTermination = { _ in task.cancel() }
        }
    }

    private func run(_ stream: AsyncStream<ServiceUpdate>.Continuation) async {
        var failures = 0
        while !Task.isCancelled {
            stream.yield(.connecting)
            var reached = false
            let reason = await connection(stream) { reached = true }
            if Task.isCancelled { return }
            stream.yield(.interrupted(reason))
            if reason == .signedOut { return }
            failures = reached ? 0 : failures + 1
            let length = pause(failures)
            let sleep = Task { _ = try? await Task.sleep(for: length) }
            waiting = sleep
            await withTaskCancellationHandler { await sleep.value } onCancel: { sleep.cancel() }
            waiting = nil
        }
    }

    /// One connection, from its start to its end.
    private func connection(_ stream: AsyncStream<ServiceUpdate>.Continuation,
                            reached: () -> Void) async -> Interruption {
        do {
            let socket = try await open()
            self.socket = socket
            // The next one may have started already, after the app was in the background.
            defer { if self.socket === socket { self.socket = nil } }
            return try await withTaskCancellationHandler {
                async let reading: Void = socket.read()
                do {
                    let info = try await firstInfo(socket)
                    if let id = info?.instanceID { keep { $0.instanceID = id } }
                    stream.yield(.connected(info))
                    try await socket.subscribe("\(domain)/subscribe", as: Event.self) { stream.yield(.event($0)) }
                } catch {
                    await socket.close()
                    await reading
                    throw error
                }
                reached()
                async let alive: Void = socket.keepAlive()
                await remember(socket)
                await reading
                await alive
                return .unreachable
            } onCancel: { Task { await socket.close() } }
        } catch let error as Interruption {
            return error
        } catch let error as CommandError {
            return Self.interruption(error)
        } catch {
            return .unreachable
        }
    }

    /// An access token can end early, for example when Home Assistant restores a backup. So one
    /// refusal is answered with a new token, and only then with a new sign-in.
    private func open() async throws -> HASocket {
        for attempt in 0...1 {
            let socket = HASocket(connector.open(session.address.websocket))
            let token: String
            do { token = try await tokens.token(for: session) } catch {
                await socket.close()
                throw error
            }
            do {
                try await socket.authenticate(token: token)
                return socket
            } catch Interruption.signedOut where attempt == 0 {
                await tokens.forget()
            }
        }
        throw Interruption.signedOut
    }

    private func firstInfo(_ socket: HASocket) async throws -> Info? {
        do {
            let info = try await Self.info(socket)
            switch info.contract.fit {
            case .fits: return info
            case .integrationTooOld: throw Interruption.integrationTooOld
            case .thisAppTooOld: throw Interruption.thisAppTooOld
            }
        } catch let error as CommandError where error.code == .appUnreachable {
            return nil  // the integration is there, and says more in its events
        }
    }

    private static func interruption(_ error: CommandError) -> Interruption {
        switch error.code {
        case .unknownCommand, .notConfigured: .integrationMissing
        case .unauthorized: .noAccess
        default: .unreachable
        }
    }

    /// Keep what helps to find this Home Assistant again. Failing to is no reason to disconnect.
    private func remember(_ socket: HASocket) async {
        struct Config: Decodable, Sendable { var external_url: String? }
        guard let config = try? await socket.call("get_config", params: nil as Never?, as: Config.self) else { return }
        let external = config.external_url.flatMap { InstanceAddress($0) }
        keep { $0.externalAddress = external }
    }

    private func keep(_ change: (inout Session) -> Void) {
        let before = session
        change(&session)
        if session != before { onChange(session) }
    }

    private static func info(_ socket: HASocket) async throws -> Info {
        try await socket.call("\(domain)/info", params: nil as Never?, as: Info.self)
    }

    private func connected() throws -> HASocket {
        guard let socket else { throw Undelivered.notSent }
        return socket
    }

    public func info() async throws -> Info { try await Self.info(connected()) }

    public func activity(limit: Int) async throws -> Activity {
        try await connected().call("\(domain)/activity", params: ["limit": limit], as: Activity.self)
    }

    public func arm(_ mode: Mode, pin: String?) async throws -> Outcome {
        struct Params: Encodable { var mode: String; var pin: String? }
        return try await connected().call("\(domain)/arm", params: Params(mode: mode.rawValue, pin: pin),
                                          as: Outcome.self)
    }

    public func disarm(pin: String?) async throws -> Outcome {
        struct Params: Encodable { var pin: String? }
        return try await connected().call("\(domain)/disarm", params: Params(pin: pin), as: Outcome.self)
    }

    public func panic() async throws -> Outcome {
        try await connected().call("\(domain)/panic", params: nil as Never?, as: Outcome.self)
    }
}

extension HomeAssistantAlarm: AlarmManagement {
    private struct ID: Encodable { var id: String }

    private func manage<Answer: Decodable & Sendable>(_ command: String, _ params: (some Encodable & Sendable)?,
                                                      as: Answer.Type = Answer.self) async throws -> Answer {
        try await connected().call("\(domain)/\(command)", params: params, as: Answer.self)
    }

    private struct PIN: Decodable { var pin: String }

    public func people() async throws -> People { try await manage("people/list", nil as Never?) }

    public func change(_ person: Person, _ change: PersonChange) async throws -> People {
        struct Params: Encodable { var id: String; var revision: String; var values: PersonChange }
        return try await manage("people/set", Params(id: person.id, revision: person.revision, values: change))
    }

    public func removePIN(of person: Person) async throws -> People { try await manage("people/clear", ID(id: person.id)) }

    public func viewPIN(of person: Person) async throws -> String {
        try await manage("people/view_pin", ID(id: person.id), as: PIN.self).pin
    }

    public func suggestPIN() async throws -> String {
        try await manage("people/suggest_pin", nil as Never?, as: PIN.self).pin
    }

    public func connect(_ other: People.Other, to person: Person) async throws -> People {
        try await manage("people/connect", ["id": person.id, "guard_user": other.id])
    }

    public func remove(_ other: People.Other) async throws -> People {
        try await manage("people/remove_other", ["guard_user": other.id])
    }

    public func options() async throws -> Options { try await manage("options/get", nil as Never?) }

    public func setOptions(_ values: [String: OptionValue], revision: String) async throws -> Options {
        struct Params: Encodable { var revision: String; var values: [String: OptionValue] }
        return try await manage("options/set", Params(revision: revision, values: values))
    }

    public func rooms() async throws -> Rooms { try await manage("rooms/list", nil as Never?) }

    public func setArea(_ area: Rooms.Area.ID?, of device: Rooms.Device.ID) async throws -> Rooms {
        try await manage("rooms/set", ["device": device, "area": area ?? ""])
    }

    public func detects() async throws -> Detects { try await manage("detects/list", nil as Never?) }

    public func setDetect(_ id: Detects.Item.ID, _ values: [String: OptionValue], revision: String) async throws -> Detects {
        struct Params: Encodable { var id: String; var revision: String; var values: [String: OptionValue] }
        return try await manage("detects/set", Params(id: id, revision: revision, values: values))
    }

    public func removeDetect(_ id: Detects.Item.ID) async throws -> Detects { try await manage("detects/remove", ID(id: id)) }

    public func pair(_ new: NewDetect) async throws -> Job { try await manage("detects/pair", new) }

    public func job(_ id: Job.ID) async throws -> Job { try await manage("jobs/get", ID(id: id)) }

    public func tags() async throws -> Tags { try await manage("tags/list", nil as Never?) }

    public func add(_ new: NewTag) async throws -> Tags { try await manage("tags/add", new) }

    public func setTag(_ id: Tags.Item.ID, _ change: TagChange, revision: String) async throws -> Tags {
        struct Params: Encodable { var id: String; var revision: String; var values: TagChange }
        return try await manage("tags/set", Params(id: id, revision: revision, values: change))
    }

    public func removeTag(_ id: Tags.Item.ID) async throws -> Tags { try await manage("tags/remove", ID(id: id)) }

    public func retryDelivery() async throws {
        _ = try await manage("settings/retry", nil as Never?, as: Delivery.self)
    }
}
