import Foundation
import XCTest
@testable import AutoCoach

@MainActor
final class Fix3TimeoutTests: XCTestCase {
    func testQuizStartAcceptsATwentyTwoSecondAnswer() async throws {
        let server = try AccountLoopbackServer(slowRequest: "POST /quiz/sessions/ ")
        defer { server.listener.cancel() }
        try await TestNetwork.wait { (server.listener.port?.rawValue ?? 0) > 0 }
        let port = try XCTUnwrap(server.listener.port).rawValue
        let (supabase, _, _) = try TestNetwork.clients()
        let api = APIClient(supabase: supabase, baseURL: URL(string: "http://127.0.0.1:\(port)")!)
        let started = ContinuousClock.now
        let response: [String: String] = try await api.post("/quiz/sessions/", body: ["document_id": "fixture"])
        XCTAssertEqual(response["private"], "student answer")
        XCTAssertGreaterThanOrEqual(ContinuousClock.now - started, .seconds(21))
    }

    func testOnlyQuizStartsGetNinetySecondsAndAccountDeletionKeepsThirty() async throws {
        UploadURLProtocol.state.withLock { $0 = .init(); $0.respond = { _ in .init() } }
        let (_, api, _) = try TestNetwork.clients()
        let _: [String: String] = try await api.post("/quiz/sessions/", body: ["document_id": "fixture"])
        let _: [String: String] = try await api.get("/quiz/sessions/")
        let _: [String: String] = try await api.post("/quiz/sessions/fixture/answer", body: ["answer": "A"])
        let _: [String: String] = try await api.delete("/me", body: DeleteAccountRequest(confirm: "DELETE"))
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        XCTAssertEqual(requests.map(\.timeoutInterval), [90, 15, 15, 30])
    }
}
