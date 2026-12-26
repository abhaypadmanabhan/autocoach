import Foundation
import Supabase
import XCTest
@testable import AutoCoach

/// A signed-in upload can be reset before its deferred task begins.
@MainActor
final class CancellationRegressionTests: XCTestCase {
    func testResetBeforeTaskStartsCannotPublishFailure() async throws {
        let (supabase, api, _) = try TestNetwork.clients()
        let controller = DocumentUploadController(api: api, supabase: supabase, consent: TestNetwork.consent())
        controller.start(with: URL(fileURLWithPath: "/tmp/cancelled-upload.docx"))
        controller.resetToPicking()
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(controller.phase, .picking)
        XCTAssertNil(controller.failure)
        XCTAssertNil(controller.pickedFilename)
    }
}
