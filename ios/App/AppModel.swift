import AlarmCore
import CompanionAPI
import Foundation
import HAClient
import Observation

/// Which Home Assistant the app is signed in to, if any.
@MainActor @Observable
final class AppModel {
    /// The alarm that is open: a real one, or the demo.
    @MainActor
    final class Home {
        let store: AlarmStore
        let people: PeopleStore
        let options: OptionsStore
        let rooms: RoomsStore
        let detects: DetectsStore
        let tags: TagsStore
        /// Nil: this device cannot read Tags.
        let readTag: ReadTag?
        /// Nil in the demo.
        let alarm: HomeAssistantAlarm?
        let address: String?

        init(service: some AlarmService & AlarmManagement, alarm: HomeAssistantAlarm? = nil, address: String? = nil,
             confirmView: @escaping () async -> Bool = confirmShowingPIN, readTag: ReadTag?) {
            store = AlarmStore(service: service, confirmDisarm: confirmDisarm)
            people = PeopleStore(service: service, confirmView: confirmView)
            options = OptionsStore(service: service)
            rooms = RoomsStore(service: service)
            detects = DetectsStore(service: service)
            tags = TagsStore(service: service)
            self.readTag = readTag
            self.alarm = alarm
            self.address = address
        }
    }

    private(set) var home: Home?
    @ObservationIgnored private let sessions = KeychainSessionStore(service: "io.github.timmead.SecureAlarmCompanion")

    init() {
        #if DEBUG
        // For screenshots and tests: -demo entry_delay -demoRight pin
        if let name = UserDefaults.standard.string(forKey: "demo"), let scene = DemoAlarm.Scene(rawValue: name) {
            startDemo(scene, right: UserDefaults.standard.string(forKey: "demoRight").flatMap(Right.init) ?? .yes)
            return
        }
        if UserDefaults.standard.bool(forKey: "signedOut") { return }
        #endif
        if let session = sessions.load() { open(session) }
    }

    func startDemo(_ scene: DemoAlarm.Scene = .disarmed, right: Right = .yes) {
        // Its PINs and its Tag are made up.
        home = Home(service: DemoAlarm(scene: scene, right: right), confirmView: { true }, readTag: { DemoAlarm.tagToRead })
    }

    func start(_ session: Session) throws {
        try sessions.save(session)
        open(session)
    }

    private func open(_ session: Session) {
        let sessions = sessions
        // The session changes when Home Assistant's address does. The app works on without saving it.
        let alarm = HomeAssistantAlarm(session: session, onChange: { try? sessions.save($0) })
        home = Home(service: alarm, alarm: alarm, address: session.address.origin, readTag: TagSession.reader)
    }

    func signOut() async {
        let alarm = home?.alarm
        home = nil
        guard let alarm else { return }
        try? sessions.save(nil)
        await revoke(alarm.session, http: URLSessionHTTP())
    }
}
