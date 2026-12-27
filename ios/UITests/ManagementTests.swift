import XCTest

/// Manages people and options with the demo alarm.
final class ManagementTests: XCTestCase {
    @MainActor private func open(_ screen: String, textSize: String? = nil) -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-demo", "disarmed", "-confirmDisarm", "NO"]
        if let textSize { app.launchArguments += ["-UIPreferredContentSizeCategoryName", textSize] }
        app.launch()
        app.buttons["Settings"].tap()
        let link = app.buttons[screen]
        XCTAssertTrue(link.waitForExistence(timeout: 5))
        link.tap()
        return app
    }

    /// Names everything that is wrong, and not only the first. Leaves out the text size: these
    /// screens scroll, and what growing text pushes off the screen would count as not growing.
    /// `testTheLargestText` shows that instead.
    @MainActor private func audit(_ app: XCUIApplication) throws {
        var found: [String] = []
        try app.performAccessibilityAudit(for: [.elementDetection, .hitRegion, .sufficientElementDescription, .trait]) {
            let element = $0.element.map { "\($0.elementType.rawValue) \($0.identifier) \($0.label) \($0.frame)" }
            found.append("\($0.compactDescription): \(element ?? "?")")
            return true
        }
        XCTAssertEqual(found, [])
    }

    @MainActor private func keepPicture(_ app: XCUIApplication, _ name: String) {
        let picture = XCTAttachment(screenshot: app.screenshot())
        picture.name = name
        picture.lifetime = .keepAlways
        add(picture)
    }

    @MainActor func testGivingSomeoneAPIN() throws {
        let app = open("People and PINs")
        let tablet = app.buttons["person.Hall tablet"]
        XCTAssertTrue(tablet.waitForExistence(timeout: 5))
        XCTAssertTrue(tablet.label.contains("No PIN"), tablet.label)
        keepPicture(app, "people")
        try audit(app)

        tablet.tap()
        let save = app.buttons["Save"], field = app.textFields["newPIN"]
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertFalse(save.isEnabled)
        field.tap()
        field.typeText("5678")
        save.tap()
        // Jo has it already.
        XCTAssertTrue(app.staticTexts["This PIN cannot be used. Choose another one."].waitForExistence(timeout: 5))
        app.buttons["OK"].tap()
        app.buttons["Suggest a PIN"].tap()
        let changed = NSPredicate(format: "value MATCHES '[0-9]{6}'")
        wait(for: [expectation(for: changed, evaluatedWith: field)], timeout: 5)
        save.tap()
        let given = NSPredicate(format: "NOT label CONTAINS 'No PIN'")
        wait(for: [expectation(for: given, evaluatedWith: tablet)], timeout: 5)
    }

    @MainActor func testLimitingAndShowingAPIN() throws {
        let app = open("People and PINs")
        let cleaner = app.buttons["person.Cleaner"]
        XCTAssertTrue(cleaner.waitForExistence(timeout: 5))
        XCTAssertTrue(cleaner.label.contains("9:00"), cleaner.label)
        cleaner.tap()
        app.buttons["Show the PIN"].tap()
        let shown = app.descendants(matching: .any).matching(identifier: "shownPIN").firstMatch
        XCTAssertTrue(shown.waitForExistence(timeout: 5))
        XCTAssertTrue(shown.label.contains("24680"), shown.label)
        keepPicture(app, "person")
        try audit(app)
        app.switches["Only at certain times"].switches.firstMatch.tap()
        app.buttons["Save"].tap()
        let always = NSPredicate(format: "NOT label CONTAINS '9:00'")
        wait(for: [expectation(for: always, evaluatedWith: cleaner)], timeout: 5)
    }

    @MainActor func testChangingARoom() throws {
        let app = open("Rooms")
        let door = app.buttons["room.Front door"]
        XCTAssertTrue(door.waitForExistence(timeout: 5))
        XCTAssertTrue(door.label.contains("Hallway") || "\(door.value ?? "")".contains("Hallway"), door.debugDescription)
        try audit(app)
        door.tap()
        app.buttons["Ensuite"].tap()
        let changed = NSPredicate(format: "label CONTAINS 'Bathroom'")
        wait(for: [expectation(for: changed, evaluatedWith: door)], timeout: 5)
        keepPicture(app, "rooms")
        app.navigationBars.buttons.element(boundBy: 0).tap()
        app.buttons["Done"].tap()
        XCTAssertTrue(app.staticTexts["Ensuite"].waitForExistence(timeout: 5) || app.otherElements.matching(
            NSPredicate(format: "label CONTAINS 'Ensuite'")).firstMatch.exists)
    }

    @MainActor func testChangingAnOption() throws {
        let app = open("Alarm options")
        let glass = app.switches["option.away_glass_break_enabled"]
        for _ in 0..<4 where !(glass.exists && glass.isHittable) { app.swipeUp() }
        keepPicture(app, "options")
        try audit(app)
        XCTAssertTrue(glass.isEnabled)
        app.switches["option.microphone_enabled"].switches.firstMatch.tap()
        let off = NSPredicate(format: "isEnabled == false AND value == '0'")
        wait(for: [expectation(for: off, evaluatedWith: glass)], timeout: 5)
    }

    /// For looking at: does everything still fit?
    @MainActor func testTheLargestText() {
        let size = "UICTContentSizeCategoryAccessibilityXXXL"
        var app = open("People and PINs", textSize: size)
        let cleaner = app.buttons["person.Cleaner"]
        XCTAssertTrue(cleaner.waitForExistence(timeout: 5))
        keepPicture(app, "large-people")
        app.swipeUp()
        app.swipeUp()
        keepPicture(app, "large-others")
        for _ in 0..<4 where !cleaner.isHittable { app.swipeDown(velocity: .slow) }
        cleaner.tap()
        XCTAssertTrue(app.textFields["newPIN"].waitForExistence(timeout: 5))
        app.swipeUp()
        keepPicture(app, "large-person")
        app = open("Alarm options", textSize: size)
        XCTAssertTrue(app.buttons["option.exit_allowance_sec"].waitForExistence(timeout: 5))
        keepPicture(app, "large-options")
        app = open("Rooms", textSize: size)
        XCTAssertTrue(app.buttons["room.Front door"].waitForExistence(timeout: 5))
        keepPicture(app, "large-rooms")
    }
}
