import XCTest

/// Signs in over plain HTTP, as at home.
final class SignInTests: XCTestCase {
    @MainActor private func open(_ address: String) -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-signedOut", "YES"]
        app.launch()
        let field = app.textFields["Address of Home Assistant"]
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        for _ in 0..<4 where !field.isHittable { app.swipeUp() }
        field.tap()
        field.typeText("\(address)\n")
        XCTAssertTrue(app.webViews.buttons["Log in"].waitForExistence(timeout: 20))
        return app
    }

    @MainActor func testSigningInAndOut() async throws {
        let server = try FakeHomeAssistant()
        let port = await server.start()
        defer { server.stop() }
        let app = open("localhost:\(port)")
        app.webViews.buttons["Log in"].tap()
        // Signed in. This Home Assistant has no websocket, so there is no alarm.
        let leave = app.buttons["Use another Home Assistant"]
        XCTAssertTrue(leave.waitForExistence(timeout: 20), "\(server.requests)")
        XCTAssertTrue(server.requests.contains("POST /auth/token"))
        leave.tap()
        XCTAssertTrue(app.textFields["Address of Home Assistant"].waitForExistence(timeout: 10))
    }

    @MainActor func testClosingThePageIsNoError() async throws {
        let server = try FakeHomeAssistant()
        let port = await server.start()
        defer { server.stop() }
        // iOS has its own rules for plain HTTP to a bare IP address, which many homes use.
        let ip = try XCTUnwrap(FakeHomeAssistant.networkAddress)
        let app = open("\(ip):\(port)")
        let picture = XCTAttachment(screenshot: app.screenshot())
        picture.name = "sign-in"
        picture.lifetime = .keepAlways
        add(picture)
        app.buttons["Cancel"].tap()
        XCTAssertTrue(app.textFields["Address of Home Assistant"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.alerts.firstMatch.waitForExistence(timeout: 2))
        XCTAssertFalse(server.requests.contains("POST /auth/token"))
    }
}
