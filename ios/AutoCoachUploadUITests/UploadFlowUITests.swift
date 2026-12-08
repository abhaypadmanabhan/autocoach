import XCTest
import UIKit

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

    func testProcessingFailureChoosesAnotherFile() {
        let app = launch(result: "failed")
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.staticTexts["Processing failed"].waitForExistence(timeout: 40))
        XCTAssertTrue(app.staticTexts["We could not read that document. Try a different file."].exists)
        XCTAssertTrue(app.buttons["Close upload"].exists)
        XCTAssertFalse(app.buttons["Close"].exists, "The header already provides a way to close")
        capture("error", app: app)
        let chooseAnother = app.buttons["Choose another file"]
        XCTAssertTrue(chooseAnother.exists)
        chooseAnother.tap()
        XCTAssertTrue(app.buttons["Choose a PDF or PPTX file"].exists)
        app.terminate()
    }

    func testUploadingProgressIsIndeterminate() {
        let app = launch()
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["Uploading"].firstMatch.waitForExistence(timeout: 5))
        let progress = app.descendants(matching: .any)["Progress"].firstMatch
        XCTAssertTrue(progress.exists)
        XCTAssertEqual(progress.value as? String, "In progress")
        XCTAssertFalse(app.staticTexts["Upload progress 0 percent"].exists)
        capture("indeterminate-uploading", app: app)
        app.terminate()
    }

    func testCancelUploadReturnsToPicker() {
        let app = launch(result: "slow-upload")
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["Uploading"].firstMatch.waitForExistence(timeout: 5))
        let cancel = app.buttons["Cancel"]
        XCTAssertTrue(cancel.exists)
        capture("cancel-uploading", app: app)
        cancel.tap()
        XCTAssertTrue(app.buttons["Choose a PDF or PPTX file"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.descendants(matching: .any)["Uploading"].firstMatch.exists)
        capture("cancelled-picker", app: app)
        app.terminate()
    }

    func testRegisteringOffersCloseInsteadOfCancel() {
        let app = launch(result: "slow-register")
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["Registering"].firstMatch.waitForExistence(timeout: 20))
        XCTAssertTrue(app.buttons["Close upload"].exists)
        XCTAssertFalse(app.buttons["Cancel"].exists)
        capture("registering-close", app: app)
        app.terminate()
    }

    func testUploadingBarRespectsMotionSetting() throws {
        let app = launch(result: "slow-upload")
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["Uploading"].firstMatch.waitForExistence(timeout: 5))
        let progress = app.descendants(matching: .any)["Progress"].firstMatch
        XCTAssertTrue(progress.exists)
        XCTAssertEqual(progress.value as? String, "In progress")
        let image = try XCTUnwrap(progress.screenshot().image.cgImage)
        XCTAssertGreaterThan(image.width, 200)
        let colors = try stride(from: 0.05, through: 0.95, by: 0.05).map {
            try color(in: image, at: CGFloat($0))
        }
        if UIAccessibility.isReduceMotionEnabled {
            XCTAssertTrue(colors.allSatisfy { $0 == colors[0] }, "A static bar must span its entire track, not look partially complete")
            capture("reduce-motion-uploading", app: app)
        } else {
            XCTAssertTrue(colors.contains { $0 != colors[0] }, "Default motion keeps the sweeping segment")
            capture("animated-uploading", app: app)
        }
        app.terminate()
    }

    func testChangedFailureMessagesOfferFileSelection() {
        let cases = [
            ("register-invalid-path", "The storage path was rejected. Choose another file."),
            ("register-mismatch", "The file type did not match the extension. Choose a PDF or PPTX with the correct extension."),
            ("register-missing-file", "The file was not found in storage. Choose the file again to upload it."),
            ("register-rejected", "Registration failed. Choose a file to start a new upload."),
            ("interrupted", "The connection was interrupted. Choose a file to start a new upload."),
            ("storage-failed", "Something went wrong. Choose a file to start a new upload.")
        ]
        for (result, message) in cases {
            let app = launch(result: result)
            app.buttons["Upload sample PDF"].tap()
            if result == "interrupted" {
                XCTAssertTrue(app.descendants(matching: .any)["Uploading"].firstMatch.waitForExistence(timeout: 5))
                XCUIDevice.shared.press(.home)
                app.activate()
            }
            XCTAssertTrue(app.staticTexts[message].waitForExistence(timeout: 25), result)
            XCTAssertTrue(app.buttons["Close upload"].exists)
            XCTAssertFalse(app.buttons["Close"].exists)
            let chooseAnother = app.buttons["Choose another file"]
            XCTAssertTrue(chooseAnother.exists)
            capture(result, app: app)
            chooseAnother.tap()
            XCTAssertTrue(app.buttons["Choose a PDF or PPTX file"].waitForExistence(timeout: 5))
            app.terminate()
        }
    }

    func testStalledStatusShowsTimeoutAndChecksStatus() {
        let app = launch(result: "timeout")
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.staticTexts["Still processing"].waitForExistence(timeout: 40))
        XCTAssertTrue(app.staticTexts["Your document is still in Library. Check its status again in a moment."].exists)
        XCTAssertFalse(app.buttons["Choose another file"].exists)
        capture("timeout", app: app)
        app.buttons["Check status"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["Processing"].firstMatch.waitForExistence(timeout: 5))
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

    private func color(in image: CGImage, at fraction: CGFloat) throws -> [UInt8] {
        let x = Int(CGFloat(image.width - 1) * fraction)
        let pixelImage = try XCTUnwrap(image.cropping(to: CGRect(x: x, y: image.height / 2, width: 1, height: 1)))
        var pixel = [UInt8](repeating: 0, count: 4)
        let rendered = pixel.withUnsafeMutableBytes { buffer -> Bool in
            guard let context = CGContext(data: buffer.baseAddress, width: 1, height: 1,
                                          bitsPerComponent: 8, bytesPerRow: 4,
                                          space: CGColorSpaceCreateDeviceRGB(),
                                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            context.draw(pixelImage, in: CGRect(x: 0, y: 0, width: 1, height: 1))
            return true
        }
        XCTAssertTrue(rendered)
        return Array(pixel.prefix(3))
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
