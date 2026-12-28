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
        app.buttons["BackButton"].tap()
        app.buttons["Done"].tap()
        let row = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Front door, Ensuite'")).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 5))
    }

    @MainActor func testPairingADetect() throws {
        let app = open("Detects")
        let add = app.buttons["Add a Detect"]
        XCTAssertTrue(add.waitForExistence(timeout: 5))
        keepPicture(app, "detects")
        try audit(app)
        add.tap()
        let pair = app.buttons["Pair"], key = app.textFields["entryKey"], name = app.textFields["newName"]
        XCTAssertTrue(key.waitForExistence(timeout: 5))
        XCTAssertFalse(pair.isEnabled)
        key.tap()
        key.typeText("BADKEY")
        name.tap()
        name.typeText("Pantry window\n")
        app.buttons["newPlacement"].tap()
        app.buttons["Window"].tap()
        keepPicture(app, "pair")
        try audit(app)
        pair.tap()
        let failed = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'The Detect was not found'")).firstMatch
        XCTAssertTrue(failed.waitForExistence(timeout: 15))
        keepPicture(app, "pair-failed")

        for _ in 0..<4 where !(key.exists && key.isHittable) { app.swipeUp(velocity: .slow) }
        XCTAssertEqual(key.value as? String, "BADKEY")
        key.tap()
        key.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 6) + "AB12CD")
        pair.tap()
        XCTAssertTrue(app.staticTexts["Reach the Guard"].waitForExistence(timeout: 5))
        keepPicture(app, "pairing")
        let done = app.buttons["Done"].firstMatch
        XCTAssertTrue(app.staticTexts["The Detect is paired"].waitForExistence(timeout: 15))
        keepPicture(app, "paired")
        done.tap()
        XCTAssertTrue(app.buttons["detect.Pantry window"].waitForExistence(timeout: 5))
    }

    @MainActor func testADetectsSettings() throws {
        let app = open("Detects")
        let door = app.buttons["detect.Front door"]
        XCTAssertTrue(door.waitForExistence(timeout: 5))
        door.tap()
        let name = app.textFields["detectName"], light = app.buttons["setting.pathlight"]
        XCTAssertTrue(name.waitForExistence(timeout: 5))
        keepPicture(app, "detect")
        try audit(app)
        XCTAssertTrue(light.exists)
        app.buttons["setting.placement"].tap()
        app.buttons["Window"].tap()
        XCTAssertTrue(light.waitForNonExistence(timeout: 5))
        name.tap()
        name.typeText(" two\n")
        XCTAssertTrue(app.navigationBars["Front door two"].waitForExistence(timeout: 5))
        let remove = app.buttons["Remove this Detect"]
        for _ in 0..<4 where !(remove.exists && remove.isHittable) { app.swipeUp() }
        keepPicture(app, "detect-end")
        remove.tap()
        app.buttons["Remove"].firstMatch.tap()
        XCTAssertTrue(app.buttons["Add a Detect"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["detect.Front door two"].exists)
    }

    @MainActor func testAddingATag() throws {
        let app = open("Tags")
        let add = app.buttons["Add a Tag"]
        XCTAssertTrue(add.waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["tag.Ann's keys"].exists)
        keepPicture(app, "tags")
        try audit(app)
        add.tap()
        let name = app.textFields["newTagName"], save = app.buttons["Add"]
        XCTAssertTrue(name.waitForExistence(timeout: 5))
        name.tap()
        name.typeText("School bag\n")
        XCTAssertFalse(save.isEnabled)  // whose is it?
        app.buttons["newTagPerson"].tap()
        XCTAssertFalse(app.buttons["Hall tablet"].exists)  // has no PIN
        app.buttons["Jo"].tap()
        keepPicture(app, "tag-new")
        try audit(app)
        save.tap()
        XCTAssertTrue(app.buttons["tag.School bag"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["tag.School bag"].label.contains("Jo"))
        // the same one again
        add.tap()
        XCTAssertTrue(app.alerts["Already added"].waitForExistence(timeout: 5))
        keepPicture(app, "tag-known")
        app.alerts.buttons["OK"].tap()
    }

    @MainActor func testChangingATag() throws {
        let app = open("Tags")
        let keys = app.buttons["tag.Ann's keys"]
        XCTAssertTrue(keys.waitForExistence(timeout: 5))
        keys.tap()
        let name = app.textFields["tagName"]
        XCTAssertTrue(name.waitForExistence(timeout: 5))
        name.tap()
        name.typeText(" two\n")
        XCTAssertTrue(app.navigationBars["Ann's keys two"].waitForExistence(timeout: 5))
        app.buttons["tagPerson"].tap()
        app.buttons["Cleaner"].tap()
        let why = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'It does not work now'")).firstMatch
        XCTAssertTrue(why.waitForExistence(timeout: 5))
        keepPicture(app, "tag")
        try audit(app)
        name.tap()
        name.typeText("!")  // not confirmed: the switch saves it too
        app.switches["tagEnabled"].switches.firstMatch.tap()
        XCTAssertTrue(why.waitForNonExistence(timeout: 5))
        XCTAssertFalse(name.isEnabled)
        XCTAssertFalse(app.buttons["tagPerson"].isEnabled)
        XCTAssertTrue(app.buttons["Remove this Tag"].isEnabled)
        keepPicture(app, "tag-disabled")
        app.navigationBars["Ann's keys two!"].buttons.firstMatch.tap()
        let renamed = app.buttons["tag.Ann's keys two!"]
        XCTAssertTrue(renamed.waitForExistence(timeout: 5))
        XCTAssertTrue(renamed.label.contains("Disabled"), renamed.label)
        renamed.tap()
        app.buttons["Remove this Tag"].tap()
        app.buttons["Remove"].firstMatch.tap()
        XCTAssertTrue(app.buttons["Add a Tag"].waitForExistence(timeout: 5))
        XCTAssertFalse(renamed.exists)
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
        app = open("Detects", textSize: size)
        let door = app.buttons["detect.Front door"]
        XCTAssertTrue(door.waitForExistence(timeout: 5))
        keepPicture(app, "large-detects")
        door.tap()
        XCTAssertTrue(app.textFields["detectName"].waitForExistence(timeout: 5))
        keepPicture(app, "large-detect")
        app = open("Tags", textSize: size)
        let keys = app.buttons["tag.Ann's keys"]
        XCTAssertTrue(keys.waitForExistence(timeout: 5))
        keepPicture(app, "large-tags")
        keys.tap()
        XCTAssertTrue(app.textFields["tagName"].waitForExistence(timeout: 5))
        keepPicture(app, "large-tag")
    }
}
