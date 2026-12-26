import Foundation
import Supabase
import XCTest
@testable import AutoCoach

/// These three regressions compile and reach assertions on the original app.
final class Stage2RegressionTests: XCTestCase {
    fileprivate static func fixture(_ name: String) throws -> Data {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: name, withExtension: "json"))
        return try Data(contentsOf: url)
    }

    func testUnfinishedSessionDecodesWithoutAnswerKeys() throws {
        let session = try JSONDecoder().decode(SessionStatus.self, from: Self.fixture("session.unfinished"))
        XCTAssertEqual(session.questions.count, 3)
        XCTAssertEqual(session.questions[0].correct_answer, "B")
        XCTAssertNil(session.questions[1].correct_answer)
        XCTAssertNil(session.questions[2].correct_answer)
    }

    func testSpendStopHasItsOwnSentence() throws {
        let fixture = try JSONDecoder().decode(RegressionErrorFixture.self, from: Self.fixture("error.spend-stopped"))
        let error = APIErrorDecoder.decode(status: fixture.status, body: try JSONEncoder().encode(fixture.body))
        XCTAssertEqual(error.errorDescription, "We can't write new questions right now. Please try again later.")
    }

    func testDocumentLimitDoesNotAskStudentToDelete() throws {
        let fixture = try JSONDecoder().decode(RegressionErrorFixture.self, from: Self.fixture("error.document-limit"))
        let error = APIErrorDecoder.decode(status: fixture.status, body: try JSONEncoder().encode(fixture.body))
        XCTAssertFalse(try XCTUnwrap(error.errorDescription).localizedCaseInsensitiveContains("delete a document"))
    }
}

private struct RegressionErrorFixture: Decodable {
    let status: Int
    let body: JSONValue
}

@MainActor
final class Stage2UploadBoundaryRegressionTests: XCTestCase {
    /// Uses initializers present on the original app, so the old code reaches
    /// the request-order assertions rather than failing to compile.
    func testFailedUploadUsesAnAuthorisedPUTAndNeverDirectBucketWrite() async throws {
        let defaults = UserDefaults.standard
        let previous = defaults.object(forKey: "aiUploadConsent")
        defaults.set(true, forKey: "aiUploadConsent")
        defer {
            if let previous { defaults.set(previous, forKey: "aiUploadConsent") }
            else { defaults.removeObject(forKey: "aiUploadConsent") }
        }
        let grant = try Stage2RegressionTests.fixture("upload-url.response")
        UploadURLProtocol.state.withLock { state in
            state = .init()
            state.respond = { request in
                request.url!.path == "/documents/upload-url" ? .init(body: grant) : .init(status: 500)
            }
        }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UploadURLProtocol.self]
        let user = User(id: UUID(), appMetadata: [:], userMetadata: [:], aud: "authenticated", createdAt: Date(), updatedAt: Date())
        let session = Session(accessToken: "fixture-access", tokenType: "bearer", expiresIn: 3600,
                              expiresAt: Date().timeIntervalSince1970 + 3600, refreshToken: "fixture-refresh", user: user)
        let supabase = SupabaseClient(
            supabaseURL: URL(string: "https://storage.autocoach.test")!, supabaseKey: "fixture-publishable",
            options: .init(auth: .init(storage: UploadSessionStorage(data: try JSONEncoder().encode(session)),
                                      storageKey: "fixture-session", autoRefreshToken: false, emitLocalSessionAsInitialSession: true),
                           global: .init(session: URLSession(configuration: configuration)))
        )
        let api = APIClient(supabase: supabase, baseURL: URL(string: "https://backend.autocoach.test")!,
                            session: URLSession(configuration: configuration))
        let controller = DocumentUploadController(api: api, supabase: supabase, uploader: .init(configuration: configuration))
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let file = directory.appendingPathComponent("study.pdf")
        try Data("%PDF-1.4 fixture".utf8).write(to: file)
        defer { controller.cancelInFlight(); try? FileManager.default.removeItem(at: directory) }
        controller.start(with: file)
        let deadline = ContinuousClock.now + .seconds(3)
        while controller.phase != .failed, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(controller.phase, .failed)
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        XCTAssertEqual(requests.map { $0.httpMethod }, ["POST", "PUT"])
        XCTAssertEqual(requests.first?.url?.path, "/documents/upload-url")
        XCTAssertFalse(requests.contains { $0.url!.path.hasPrefix("/storage/v1/object/documents/") })
        XCTAssertFalse(requests.contains { $0.url!.path == "/documents/register" })
    }
}
