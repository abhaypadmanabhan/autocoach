import XCTest

@MainActor
final class UploadFlowUITests: XCTestCase {
    func testImporterAndReadyFlow() {
        let app = launch()
        app.buttons["Choose a PDF or PPTX file"].tap()
        let cancel = app.buttons["Cancel"]
        XCTAssertTrue(cancel.waitForExistence(timeout: 15))
        capture("importer", app: app)
        cancel.tap()

        let sample = app.buttons["Upload sample PDF"]
        XCTAssertTrue(sample.waitForExistence(timeout: 10))
        sample.tap()
        XCTAssertTrue(app.descendants(matching: .any)["Uploading"].firstMatch.waitForExistence(timeout: 5))
        capture("uploading", app: app)
        XCTAssertTrue(app.descendants(matching: .any)["Processing"].firstMatch.waitForExistence(timeout: 20))
        capture("processing", app: app)
        XCTAssertTrue(app.descendants(matching: .any)["Ready"].firstMatch.waitForExistence(timeout: 30))
        capture("ready", app: app)
        app.terminate()
    }

    func testProcessingFailureAndRetry() {
        let app = launch(result: "failed")
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.staticTexts["Processing failed"].waitForExistence(timeout: 40))
        XCTAssertTrue(app.staticTexts["We could not read that document. Try a different file."].exists)
        capture("error", app: app)
        app.buttons["Try again"].tap()
        XCTAssertTrue(app.buttons["Choose a PDF or PPTX file"].exists)
        app.terminate()
    }

    private func launch(result: String = "ready") -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-uploadHarness"]
        app.launchEnvironment["UPLOAD_FIXTURE_RESULT"] = result
        app.launch()
        XCTAssertTrue(app.buttons["Choose a PDF or PPTX file"].waitForExistence(timeout: 10))
        return app
    }

    private func capture(_ state: String, app: XCUIApplication) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = state
        attachment.lifetime = .keepAlways
        add(attachment)
        // scripts/verify takes a simctl still while this exact UI state is held.
        FileHandle.standardOutput.write(Data("UPLOAD_PROOF:\(state)\n".utf8))
        Thread.sleep(forTimeInterval: 5)
    }
}
