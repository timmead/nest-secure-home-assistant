import XCTest

/// Walks through the app with the demo alarm.
final class DemoTests: XCTestCase {
    @MainActor private func launch(_ scene: String, right: String = "yes") -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-demo", scene, "-demoRight", right, "-confirmDisarm", "NO"]
        app.launch()
        return app
    }

    @MainActor private func expect(_ app: XCUIApplication, dial text: String) {
        let dial = app.descendants(matching: .any)["dial"]
        let shows = NSPredicate(format: "label CONTAINS %@", text)
        wait(for: [expectation(for: shows, evaluatedWith: dial)], timeout: 10)
    }

    @MainActor func testArmingAndDisarming() {
        let app = launch("disarmed")
        expect(app, dial: "Off")
        app.buttons["mode.away"].tap()
        expect(app, dial: "Arming")
        XCTAssertFalse(app.buttons["mode.home"].isEnabled)
        app.buttons["mode.disarmed"].tap()
        expect(app, dial: "Off")
    }

    @MainActor func testAWrongPINAndTheRightOne() {
        let app = launch("home", right: "pin")
        app.buttons["mode.disarmed"].tap()
        for (pin, isRight) in [("0000", false), ("1234", true)] {
            XCTAssertTrue(app.descendants(matching: .any)["pin"].waitForExistence(timeout: 5))
            for digit in pin { app.buttons[String(digit)].tap() }
            app.buttons["enter"].tap()
            if !isRight { XCTAssertTrue(app.staticTexts["That PIN is not right."].waitForExistence(timeout: 5)) }
        }
        expect(app, dial: "Off")
    }

    @MainActor func testAnOldStateOffersNothing() {
        let app = launch("lost")
        expect(app, dial: "Home")
        for mode in ["disarmed", "home", "away"] { XCTAssertFalse(app.buttons["mode.\(mode)"].isEnabled) }
    }

    @MainActor func testTheAlarmCanBeSoundedWithoutScrolling() {
        let app = launch("away")
        let button = app.buttons["Sound the alarm"]
        XCTAssertTrue(button.waitForExistence(timeout: 5))
        XCTAssertTrue(button.isHittable)
    }

    /// A simulator has no Bluetooth, and the screen must say so.
    @MainActor func testTheGuardTestSaysWhyItFindsNothing() {
        let app = launch("disarmed")
        app.buttons["Settings"].tap()
        let row = app.buttons["Guard test"]
        for _ in 0..<4 where !row.isHittable { app.swipeUp() }
        row.tap()
        XCTAssertTrue(app.secureTextFields["Entry Key of the Guard"].waitForExistence(timeout: 5))
        let reason = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'bluetooth('")).firstMatch
        let found = reason.waitForExistence(timeout: 10)
        let picture = XCTAttachment(screenshot: app.screenshot())
        picture.name = "guard-test"
        picture.lifetime = .keepAlways
        add(picture)
        XCTAssertTrue(found)
    }

    @MainActor func testTheActivityFollowsWhatIsDone() throws {
        let app = launch("disarmed")
        app.buttons["mode.home"].tap()
        expect(app, dial: "Arming")
        let all = app.buttons["activity.all"]
        for _ in 0..<4 where !all.isHittable { app.swipeUp() }
        all.tap()
        let entry = app.descendants(matching: .any).matching(identifier: "activity.armed_home").firstMatch
        XCTAssertTrue(entry.waitForExistence(timeout: 5))
        XCTAssertTrue(entry.label.contains("Ann"), entry.label)
        let picture = XCTAttachment(screenshot: app.screenshot())
        picture.name = "activity"
        picture.lifetime = .keepAlways
        add(picture)
        try app.performAccessibilityAudit(for: [.dynamicType, .elementDetection, .hitRegion, .sufficientElementDescription, .trait])
    }

    @MainActor func testTheAccessibilityOfTheMainScreens() throws {
        for scene in ["disarmed", "entry_delay", "alarm", "lost"] {
            let app = launch(scene)
            _ = app.descendants(matching: .any)["dial"].waitForExistence(timeout: 5)
            try app.performAccessibilityAudit(for: [.dynamicType, .elementDetection, .hitRegion, .sufficientElementDescription, .trait])
        }
    }

    @MainActor func testTheAccessibilityOfTheKeypad() throws {
        let app = launch("home", right: "pin")
        app.buttons["mode.disarmed"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["pin"].waitForExistence(timeout: 5))
        for digit in ["1", "2", "3"] { app.buttons[digit].tap() }
        XCTAssertFalse(app.buttons["enter"].isEnabled)
        let picture = XCTAttachment(screenshot: app.screenshot())
        picture.name = "keypad"
        picture.lifetime = .keepAlways
        add(picture)
        try app.performAccessibilityAudit(for: [.dynamicType, .elementDetection, .hitRegion, .sufficientElementDescription, .trait])
        app.buttons["Clear"].tap()
        app.buttons["Cancel"].tap()
        expect(app, dial: "Home")
    }
}
