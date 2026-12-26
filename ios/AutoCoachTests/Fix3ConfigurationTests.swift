import XCTest
@testable import AutoCoach

@MainActor
final class Fix3ConfigurationTests: XCTestCase {
    func testSignInLibraryClientOptionsDisableNetworkCaching() {
        let options = AppRoot.signInClientOptions
        XCTAssertNil(options.global.session.configuration.urlCache)
    }

    func testSpeechRequestRequiresOnDeviceRecognitionOnlyWhereSupported() {
        let local = SpeechRecognizer.recognitionRequest(supportsOnDeviceRecognition: true)
        XCTAssertTrue(local.requiresOnDeviceRecognition)
        XCTAssertTrue(local.shouldReportPartialResults)
        let remote = SpeechRecognizer.recognitionRequest(supportsOnDeviceRecognition: false)
        XCTAssertFalse(remote.requiresOnDeviceRecognition)
        XCTAssertTrue(remote.shouldReportPartialResults)
    }
}
