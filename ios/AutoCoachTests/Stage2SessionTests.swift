import Foundation
import XCTest
@testable import AutoCoach

@MainActor
final class Stage2SessionTests: XCTestCase {
    func testTodayKeepsTheResumeCardForAnUnfinishedSessionWithoutKeys() async throws {
        let data = try Stage2ContractTests.fixture("session.unfinished")
        let session = try JSONDecoder().decode(SessionStatus.self, from: data)
        let document = Document(id: session.document_id, filename: "Lecture 3 – Cells.pdf", file_type: "pdf",
                                file_size: 1048576, status: "ready", ai_title: "Cell structure", session_id: session.session_id,
                                concept_count: 1, created_at: session.started_at)
        let documents = try JSONEncoder().encode(DocumentListResponse(documents: [document]))
        UploadURLProtocol.state.withLock { state in
            state = .init()
            state.respond = { request in
                switch request.url!.path {
                case "/documents", "/documents/": return .init(body: documents)
                case "/review/today": return .init(body: Data(#"{"count":0,"due_concepts":[],"rules":{}}"#.utf8))
                case "/documents/progress/summary": return .init(body: Data(#"{"documents":[]}"#.utf8))
                default: return .init(body: data)
                }
            }
        }
        let (_, api, _) = try TestNetwork.clients()
        let store = AppGroupStore(groupIdentifier: "group.autocoach.stage2-session-test")
        let model = TodayModel(api: api, credits: CreditsStore(store: store), store: store)
        await model.load()
        let resume = try XCTUnwrap(model.resumable)
        XCTAssertEqual(resume.sessionId, session.session_id)
        XCTAssertEqual(resume.title, "Cell structure")
        XCTAssertEqual(resume.answered, 2)
        XCTAssertEqual(resume.total, 3)
        XCTAssertFalse(model.hasNoDocuments)
        XCTAssertTrue(UploadURLProtocol.state.withLock { $0.requests.contains { $0.url!.path == "/quiz/sessions/\(session.session_id)" } })
    }
}
