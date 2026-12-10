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

    func testReviewTabListsDueConceptsAndStartsAReview() {
        let app = launch()

        XCTAssertTrue(app.staticTexts["5 concepts due today"].waitForExistence(timeout: 10), app.debugDescription)
        for name in ["Vector clocks", "Consistent hashing", "Write-ahead logging", "Quorum reads", "Leader election"] {
            XCTAssertTrue(app.descendants(matching: .any)[name].exists, "missing row \(name)")
        }
        XCTAssertTrue(app.staticTexts["Review sessions don’t use credits"].exists)
        beat()

        app.buttons["Refresh"].tap()
        XCTAssertTrue(app.staticTexts["5 concepts due today"].waitForExistence(timeout: 10))
        beat()

        app.buttons["Start review"].tap()
        XCTAssertTrue(
            app.staticTexts["Consistent hashing remaps only a fraction of keys when a node joins."]
                .waitForExistence(timeout: 10),
            app.debugDescription
        )
        beat()
        app.terminate()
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
        app.terminate()
    }
}
