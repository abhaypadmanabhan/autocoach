import XCTest
import UIKit

@MainActor
final class UploadFlowUITests: XCTestCase {
    func testAccentedUploadAppearsInLibraryWithOriginalName() {
        let filename = "Résumé – Week 2 [final] #3.pdf"
        let app = launch(library: true, filename: filename)
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.staticTexts[filename].waitForExistence(timeout: 5))
        capture("accented-uploading", app: app)
        assertLibraryRow(filename, status: "ready", app: app, timeout: 50)
        XCTAssertFalse(app.buttons["Close upload"].exists)
        app.swipeUp()
        capture("accented-library", app: app)
        app.terminate()
    }

    func testReadyLibraryRowOffersQuizEntryForItsDocument() {
        let filename = "Study notes.pdf"
        let app = launch(library: true, filename: filename)
        app.buttons["Upload sample PDF"].tap()
        let row = app.buttons["library-document-22222222-2222-2222-2222-222222222222"]
        XCTAssertTrue(row.waitForExistence(timeout: 50))
        app.swipeUp()
        XCTAssertTrue(row.label.contains("Pick concepts and start"), "Ready must name the document entry step")
        capture("library-ready-next-step", app: app)
        row.tap()
        XCTAssertTrue(app.staticTexts["Retrieval practice"].waitForExistence(timeout: 15))
        XCTAssertTrue(app.staticTexts[filename].exists)
        XCTAssertTrue(app.buttons["Start quiz"].exists)
        XCTAssertTrue(app.buttons["Start quiz"].isEnabled)
        capture("library-quiz-entry", app: app)
        app.terminate()
    }

    func testPickerRestoresFilesFramingAndExplanation() {
        let app = launch()
        XCTAssertTrue(app.staticTexts["From files"].exists)
        XCTAssertTrue(app.staticTexts["Choose a PDF or PPTX from your device. AutoCoach will extract the concepts and make them quizzable."].exists)
        XCTAssertTrue(app.staticTexts["PDF · PPTX · max 20 MB"].exists)
        capture("picker-framing", app: app)
        app.terminate()
    }

    func testClosingTimedOutSheetRefreshesLibrary() {
        let app = launch(result: "timeout", library: true)
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.staticTexts["Still processing"].waitForExistence(timeout: 40))
        capture("library-timeout", app: app)
        app.buttons["Close upload"].tap()
        XCTAssertTrue(app.buttons["Add a document"].waitForExistence(timeout: 5))
        app.swipeUp()
        assertLibraryRow("Study notes.pdf", status: "processing", app: app)
        capture("timeout-library", app: app)
        app.terminate()
    }

    private func assertLibraryRow(_ filename: String, status: String, app: XCUIApplication, timeout: TimeInterval = 10) {
        let row = app.buttons["library-document-22222222-2222-2222-2222-222222222222"]
        guard row.waitForExistence(timeout: timeout) else {
            XCTFail("The registered document must appear without a pull to refresh. \(app.debugDescription)")
            return
        }
        let expected = "\(filename), \(status)" + (status == "ready" ? ", 0 percent mastery, Pick concepts and start" : "")
        let actual = row.label
        let expectedScalars = expected.unicodeScalars.map { String($0.value, radix: 16) }.joined(separator: " ")
        let actualScalars = actual.unicodeScalars.map { String($0.value, radix: 16) }.joined(separator: " ")
        FileHandle.standardOutput.write(Data("UPLOAD_EXPECTED_LABEL:\(expected)\nUPLOAD_EXPECTED_SCALARS:\(expectedScalars)\nUPLOAD_ACTUAL_LABEL:\(actual)\nUPLOAD_ACTUAL_SCALARS:\(actualScalars)\n".utf8))
        XCTAssertEqual(actual.precomposedStringWithCanonicalMapping, expected.precomposedStringWithCanonicalMapping)
    }

    func testImporterAndReadyFlow() {
        let app = launch()
        capture("picker", app: app)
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
        let cancel = app.buttons["Cancel upload"]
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
        XCTAssertFalse(app.buttons["Cancel upload"].exists)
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

    func testReducedMotionBarIsMuted() throws {
        XCTAssertTrue(UIAccessibility.isReduceMotionEnabled,
                      "The verifier must enable Reduce Motion and reboot before running this test")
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
        // Muted.colorset is sRGB #95928F; a uniform surface track must fail too.
        let muted = [0x95, 0x92, 0x8F]
        XCTAssertTrue(colors.allSatisfy { sample in
            zip(sample, muted).allSatisfy { abs(Int($0.0) - $0.1) <= 3 }
        }, "Every sampled pixel must be the full-width muted bar, got \(colors)")
        capture("reduce-motion-uploading", app: app)
        app.terminate()
    }

    func testChangedFailureMessagesOfferFileSelection() {
        let cases = [
            ("register-invalid-path", "Choose a file to start a new upload."),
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

    private func launch(result: String = "ready", library: Bool = false, filename: String? = nil) -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-uploadHarness"]
        app.launchEnvironment["UPLOAD_FIXTURE_RESULT"] = result
        if library { app.launchEnvironment["UPLOAD_FIXTURE_LIBRARY"] = "1" }
        if let filename { app.launchEnvironment["UPLOAD_FIXTURE_FILENAME"] = filename }
        app.launch()
        if library {
            app.tabBars.buttons["Library"].tap()
            // The activation checklist can push the empty-state row offscreen.
            app.swipeUp()
            XCTAssertTrue(app.staticTexts["No documents yet"].waitForExistence(timeout: 10), app.debugDescription)
            app.buttons["Add a document"].tap()
        }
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
