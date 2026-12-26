import SwiftUI

@main
struct SecureAlarmCompanionApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            if let home = model.home {
                HomeScreen(home: home, signOut: { await model.signOut() })
                    .id(ObjectIdentifier(home))
            } else {
                SignInScreen(model: model)
            }
        }
    }
}
