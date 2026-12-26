import Foundation
import Supabase
import XCTest
@testable import AutoCoach

private struct EmptyUploadSessionStorage: AuthLocalStorage {
    func store(key: String, value: Data) throws {}
    func retrieve(key: String) throws -> Data? { nil }
    func remove(key: String) throws {}
}

/// Uses the original public initializer, so this exact test also runs against
/// the old controller. No file, network, login or new fixture API is needed.
@MainActor
final class CancellationRegressionTests: XCTestCase {
    func testResetBeforeTaskStartsCannotPublishFailure() async throws {
        let supabase = SupabaseClient(
            supabaseURL: URL(string: "https://upload-fixture.invalid")!,
            supabaseKey: "fixture-publishable",
            options: .init(auth: .init(storage: EmptyUploadSessionStorage(),
                                      autoRefreshToken: false, emitLocalSessionAsInitialSession: true))
        )
        let api = APIClient(supabase: supabase, baseURL: URL(string: "https://upload-fixture.invalid")!)
        let controller = DocumentUploadController(api: api, supabase: supabase, consent: TestNetwork.consent())
        controller.start(with: URL(fileURLWithPath: "/tmp/cancelled-upload.docx"))
        controller.resetToPicking()
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(controller.phase, .picking)
        XCTAssertNil(controller.failure)
        XCTAssertNil(controller.pickedFilename)
    }
}
