import XCTest

/// The Review tab end to end against the DEBUG in-process fixture
/// (`-uploadHarness` + `UPLOAD_FIXTURE_LIBRARY=1` mounts the real tab shell).
/// No request leaves the app.
final class ReviewTabUITests: XCTestCase {
    /// Set `TEST_RUNNER_REVIEW_UI_PAUSE=1` on xcodebuild to slow the steps down
    /// for a screen recording. Off in normal runs.
    private let paused = ProcessInfo.processInfo.environment["REVIEW_UI_PAUSE"] != nil

    private func beat() { if paused { sleep(2) } }

    private func launch(reviewFixture: String? = nil) -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-uploadHarness"]
        app.launchEnvironment["UPLOAD_FIXTURE_LIBRARY"] = "1"
        if let reviewFixture { app.launchEnvironment["REVIEW_FIXTURE"] = reviewFixture }
        app.launch()
        beat()
        app.tabBars.buttons["Review"].tap()
        return app
    }

    private func row(_ app: XCUIApplication, _ name: String) -> XCUIElement {
        app.descendants(matching: .any)[name]
    }

    private let question = "Consistent hashing remaps only a fraction of keys when a node joins."

    private func closeQuiz(_ app: XCUIApplication) {
        let close = app.buttons["Close quiz"]
        close.tap()
        XCTAssertTrue(close.waitForNonExistence(timeout: 5), "the quiz did not close")
    }

    private func countLabel(_ count: Int) -> String {
        count == 1 ? "1 concept due today" : "\(count) concepts due today"
    }

    /// The count on screen once the queue has loaded. The fixture drops one
    /// concept per fetch and Today fetches the same queue, so tests read it.
    private func shownCount(_ app: XCUIApplication, timeout: TimeInterval) -> Int {
        let label = app.staticTexts.matching(NSPredicate(format: "label ENDSWITH 'concepts due today'")).firstMatch
        XCTAssertTrue(label.waitForExistence(timeout: timeout), app.debugDescription)
        return Int(label.label.prefix { $0.isNumber }) ?? -1
    }

    /// Every fetch changes the fixture's queue (one fewer before a review, one
    /// left after it), so each count below appears only if that reload landed.
    func testReviewTabListsDueConceptsRefreshesAndStartsAReview() {
        let app = launch()

        let before = shownCount(app, timeout: 10)
        XCTAssertGreaterThanOrEqual(before, 4)
        for name in ["Vector clocks", "Consistent hashing", "Write-ahead logging"] {
            XCTAssertTrue(row(app, name).exists, "missing row \(name)")
        }
        XCTAssertTrue(app.staticTexts["Review sessions don’t use credits"].exists)
        beat()

        app.buttons["Refresh"].tap()
        XCTAssertTrue(app.staticTexts[countLabel(before - 1)].waitForExistence(timeout: 10), app.debugDescription)
        beat()

        app.buttons["Start review"].tap()
        XCTAssertTrue(app.staticTexts[question].waitForExistence(timeout: 10), app.debugDescription)
        beat()
        closeQuiz(app)

        XCTAssertTrue(app.staticTexts[countLabel(1)].waitForExistence(timeout: 10), app.debugDescription)
        XCTAssertTrue(row(app, "Quorum reads").exists)
        XCTAssertFalse(row(app, "Consistent hashing").exists)
        beat()
    }

    /// A refresh sent before the review answers (6 s) after the post-quiz
    /// reload. Its older queue must not come back on screen.
    func testARefreshThatLandsAfterThePostQuizReloadIsIgnored() {
        let app = launch(reviewFixture: "race")

        let before = shownCount(app, timeout: 20)
        beat()
        app.buttons["Refresh"].tap()
        app.buttons["Start review"].tap()
        // Wait for the question, not just the button: a tap while the cover is
        // still sliding in is dropped.
        XCTAssertTrue(app.staticTexts[question].waitForExistence(timeout: 10), app.debugDescription)
        beat()
        closeQuiz(app)
        XCTAssertTrue(app.staticTexts[countLabel(1)].waitForExistence(timeout: 10), app.debugDescription)
        beat()

        // Outlast the slow refresh, then check nothing stale replaced the queue.
        let stale = app.staticTexts[countLabel(before - 1)]
        XCTAssertFalse(stale.waitForExistence(timeout: 8), "a stale refresh overwrote the post-quiz queue")
        XCTAssertTrue(app.staticTexts[countLabel(1)].exists)
        XCTAssertFalse(row(app, "Consistent hashing").exists)
    }

    func testNothingDueOffersOneNextAction() {
        let app = launch(reviewFixture: "empty")

        XCTAssertTrue(app.staticTexts["0 concepts due today"].waitForExistence(timeout: 10), app.debugDescription)
        XCTAssertFalse(app.buttons["Start review"].exists)
        beat()
        app.buttons["Open library"].tap()
        XCTAssertTrue(app.tabBars.buttons["Library"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.tabBars.buttons["Library"].isSelected)
        beat()
    }
}
