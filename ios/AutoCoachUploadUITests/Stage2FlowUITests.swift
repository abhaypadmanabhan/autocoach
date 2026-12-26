import XCTest

@MainActor
final class Stage2FlowUITests: XCTestCase {
    func testConsentBeforeFirstUploadAndPrivacyLink() {
        let app = launch(consent: true)
        XCTAssertTrue(app.staticTexts["Before you upload"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["Upload sample PDF"].exists)
        capture("consent", app)
        app.buttons["Read the privacy policy"].tap()
        XCTAssertTrue(app.navigationBars["Privacy Policy"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "OpenRouter")).firstMatch.exists)
        app.buttons["Done"].tap()
        app.buttons["Agree and continue"].tap()
        XCTAssertTrue(app.buttons["Choose a PDF or PPTX file"].waitForExistence(timeout: 5))
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["Uploading"].firstMatch.waitForExistence(timeout: 5))
        capture("consent-agreed-uploading", app)
        app.terminate()
    }

    func testServerConsentRefusalReturnsToConsent() {
        let app = launch(result: "consent-required")
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.staticTexts["Before you upload"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["Before your first upload, confirm that AutoCoach may send this file to outside AI companies. They may not train on it."].exists)
        capture("consent-required-again", app)
        app.buttons["Agree and continue"].tap()
        app.buttons["Upload sample PDF"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["Uploading"].firstMatch.waitForExistence(timeout: 5))
        XCTAssertTrue(app.descendants(matching: .any)["Registering"].firstMatch.waitForExistence(timeout: 15))
        app.terminate()
    }

    func testRegister503OffersTryAgainAndFinishesTheExistingUpload() {
        let app = launch(result: "register-503")
        app.buttons["Upload sample PDF"].tap()
        let retry = app.buttons["Try again"]
        XCTAssertTrue(retry.waitForExistence(timeout: 20), app.debugDescription)
        XCTAssertFalse(app.buttons["Open Library"].exists)
        capture("register-503-try-again", app)
        retry.tap()
        XCTAssertTrue(app.descendants(matching: .any)["Registering"].firstMatch.waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["Done"].waitForExistence(timeout: 30), app.debugDescription)
        capture("register-503-ready", app)
        app.terminate()
    }

    func testUnfinishedResultsOnlyShowsFirstRowsKey() {
        let app = launch(screen: "results")
        let first = app.descendants(matching: .any)["results-question-1"].firstMatch
        let pending = app.descendants(matching: .any)["results-question-2"].firstMatch
        let unanswered = app.descendants(matching: .any)["results-question-3"].firstMatch
        XCTAssertTrue(first.waitForExistence(timeout: 10))
        XCTAssertTrue(first.label.contains("Answer"), first.label)
        XCTAssertTrue(first.label.contains("Mitochondria carry out"), first.label)
        XCTAssertTrue(pending.label.contains("Not graded yet"), pending.label)
        XCTAssertFalse(pending.label.contains("Answer"), pending.label)
        XCTAssertTrue(unanswered.label.contains("Not answered"), unanswered.label)
        XCTAssertFalse(unanswered.label.contains("Answer"), unanswered.label)
        for row in [pending, unanswered] {
            XCTAssertFalse(row.label.contains("UNGRaded KEY"), row.label)
            XCTAssertFalse(row.label.contains("UNGRaded EXPLANATION"), row.label)
        }
        capture("unfinished-results-graded", app)
        app.swipeUp()
        capture("unfinished-results-pending", app)
        app.terminate()
    }

    func testDeleteConfirmationEnablesOnlyForTypedDELETEAndReturnsToWelcome() {
        let app = launch(screen: "settings")
        openDelete(app)
        let confirm = app.buttons["Delete my account"]
        XCTAssertFalse(confirm.isEnabled)
        capture("delete-confirmation", app)
        typeDELETE(app)
        XCTAssertTrue(confirm.isEnabled)
        capture("delete-enabled", app)
        confirm.tap()
        XCTAssertTrue(app.staticTexts["Your account is deleted."].waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["Continue with email"].exists)
        capture("deleted-welcome", app)
        app.terminate()
    }

    func testPendingDeleteShowsTheServerSentenceOnWelcome() {
        let app = launch(screen: "settings", result: "delete-pending")
        openDelete(app)
        typeDELETE(app)
        app.buttons["Delete my account"].tap()
        XCTAssertTrue(app.staticTexts["Your account is closed and sign-in is off. We are still removing some stored files and will keep retrying."].waitForExistence(timeout: 10))
        capture("delete-pending-welcome", app)
        app.terminate()
    }

    func testFailedDeleteKeepsConfirmationAndSession() {
        let app = launch(screen: "settings", result: "delete-failed")
        openDelete(app)
        typeDELETE(app)
        app.buttons["Delete my account"].tap()
        XCTAssertTrue(app.staticTexts["We could not delete your account. Nothing was removed. You are still signed in. Please try again."].waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["Delete my account"].isEnabled)
        capture("delete-failed-signed-in", app)
        app.buttons["Cancel"].tap()
        XCTAssertTrue(app.buttons["Delete account"].exists)
        app.terminate()
    }

    func testDeletionWithNoAnswerKeepsSessionAndAllowsRetry() {
        let app = launch(screen: "settings", result: "delete-unknown")
        openDelete(app)
        typeDELETE(app)
        app.buttons["Delete my account"].tap()
        XCTAssertTrue(app.staticTexts["We got no answer, so we can't tell whether your account was deleted."].waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["Delete my account"].isEnabled)
        capture("delete-no-answer", app)
        app.buttons["Cancel"].tap()
        XCTAssertTrue(app.buttons["Delete account"].exists)
        app.terminate()
    }

    func testUnauthorizedDeletionReturnsToWelcomeWithUnknownOutcome() {
        let app = launch(screen: "settings", result: "delete-unauthorized")
        openDelete(app)
        typeDELETE(app)
        app.buttons["Delete my account"].tap()
        XCTAssertTrue(app.staticTexts["We got no answer, so we can't tell whether your account was deleted."].waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["Continue with email"].exists)
        capture("delete-unauthorized-welcome", app)
        app.terminate()
    }

    func testExportOffersTheJSONFileAndRemovesItWhenShareCloses() {
        let app = launch(screen: "export-cleanup")
        reveal(app.buttons["Export my data"], in: app)
        app.buttons["Export my data"].tap()
        let file = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", "autocoach-export")).firstMatch
        XCTAssertTrue(file.waitForExistence(timeout: 15), app.debugDescription)
        capture("export-share-sheet", app)
        app.buttons["Close"].tap()
        if !file.waitForNonExistence(timeout: 5), app.buttons["Close"].isHittable {
            app.buttons["Close"].tap()
        }
        XCTAssertTrue(file.waitForNonExistence(timeout: 10), "The share sheet must finish dismissing before checking its file")
        let check = app.buttons["Check export cleanup"]
        XCTAssertTrue(check.waitForExistence(timeout: 5))
        reveal(check, in: app)
        XCTAssertTrue(check.isHittable, app.debugDescription)
        let deadline = Date().addingTimeInterval(5)
        repeat {
            check.tap()
            if app.staticTexts["Export folder is empty"].waitForExistence(timeout: 0.2) { break }
        } while Date() < deadline
        XCTAssertTrue(app.staticTexts["Export folder is empty"].exists, app.debugDescription)
        capture("export-removed-after-share", app)
        app.terminate()
    }

    func testAppLaunchPurgesAnExportLeftByAnInterruptedShare() {
        let app = launch(screen: "export-cleanup")
        reveal(app.buttons["Export my data"], in: app)
        app.buttons["Export my data"].tap()
        let file = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", "autocoach-export")).firstMatch
        XCTAssertTrue(file.waitForExistence(timeout: 15))
        // A process stop cannot deliver Settings' onDismiss callback.
        app.terminate()
        app.launch()
        let check = app.buttons["Check export cleanup"]
        XCTAssertTrue(check.waitForExistence(timeout: 10))
        reveal(check, in: app)
        check.tap()
        XCTAssertTrue(app.staticTexts["Export folder is empty"].waitForExistence(timeout: 5), app.debugDescription)
        app.terminate()
    }

    func testSignupRequiresAgeConfirmation() {
        let app = launch(screen: "signup")
        let button = app.buttons["Create account"]
        XCTAssertTrue(button.waitForExistence(timeout: 10))
        XCTAssertFalse(button.isEnabled)
        let email = app.textFields["you@example.com"]
        email.tap()
        email.typeText("student@example.com")
        let password = app.secureTextFields["At least 8 characters"]
        password.tap()
        dismissStrongPasswordOffer(app)
        password.typeText("p")
        dismissStrongPasswordOffer(app)
        password.typeText("assword123")
        app.keyboards.buttons["Go"].tap()
        XCTAssertFalse(button.isEnabled)
        let toggle = app.switches["signup-age"]
        reveal(toggle, in: app)
        toggle.tap()
        XCTAssertTrue(button.isEnabled)
        capture("signup-adult-confirmed", app)
        app.terminate()
    }

    func testAppleAgeGateRequiresConfirmationBeforeUse() {
        let app = launch(screen: "apple-age")
        XCTAssertTrue(app.staticTexts["Confirm your age"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["Continue"].isEnabled)
        app.switches["I am 18 or older"].tap()
        XCTAssertTrue(app.buttons["Continue"].isEnabled)
        capture("apple-adult-confirmation", app)
        app.terminate()
    }

    func testWelcomeTermsAndPrivacyOpenInApp() {
        let app = launch(screen: "welcome")
        let terms = app.buttons["Terms of service"]
        reveal(terms, in: app)
        terms.tap()
        XCTAssertTrue(app.navigationBars["Terms of Service"].waitForExistence(timeout: 5))
        app.navigationBars.buttons.firstMatch.tap()
        let privacy = app.buttons["Privacy policy"]
        reveal(privacy, in: app)
        privacy.tap()
        XCTAssertTrue(app.navigationBars["Privacy Policy"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Moonshot")).firstMatch.exists)
        capture("privacy-recipients", app)
        app.terminate()
    }

    private func launch(screen: String? = nil, result: String = "ready", consent: Bool = false) -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-uploadHarness"]
        if let screen { app.launchEnvironment["STAGE2_SCREEN"] = screen }
        app.launchEnvironment["UPLOAD_FIXTURE_RESULT"] = result
        if consent { app.launchEnvironment["UPLOAD_FIXTURE_CONSENT"] = "required" }
        app.launch()
        return app
    }

    private func dismissStrongPasswordOffer(_ app: XCUIApplication) {
        if app.buttons["Fill Strong Password"].waitForExistence(timeout: 2) {
            app.buttons["Close"].tap()
        }
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<8 {
            if element.exists && element.isHittable { return }
            app.swipeUp()
        }
        XCTAssertTrue(element.isHittable, app.debugDescription)
    }

    private func openDelete(_ app: XCUIApplication) {
        reveal(app.buttons["Delete account"], in: app)
        app.buttons["Delete account"].tap()
        XCTAssertTrue(app.textFields["Type DELETE"].waitForExistence(timeout: 5))
    }

    private func typeDELETE(_ app: XCUIApplication) {
        let field = app.textFields["Type DELETE"]
        field.tap()
        field.typeText("DELETE")
        app.keyboards.buttons["Done"].tap()
    }

    private func capture(_ name: String, _ app: XCUIApplication) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
