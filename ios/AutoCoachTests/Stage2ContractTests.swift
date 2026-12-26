import Foundation
import XCTest
@testable import AutoCoach

final class Stage2ContractTests: XCTestCase {
    static func fixture(_ name: String) throws -> Data {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: name, withExtension: "json"))
        return try Data(contentsOf: url)
    }

    private func error(_ name: String) throws -> APIError {
        let fixture = try JSONDecoder().decode(ErrorFixture.self, from: Self.fixture(name))
        return APIErrorDecoder.decode(status: fixture.status, body: try JSONEncoder().encode(fixture.body))
    }

    func testConsentRequired() throws {
        XCTAssertEqual(try error("error.consent-required"), .consentRequired("Before your first upload, confirm that AutoCoach may send this file to outside AI companies. They may not train on it."))
    }
    func testUserStorageFull() throws {
        XCTAssertEqual(try error("error.storage-full.user"), .storageFull(scope: .user, message: "Your storage is full. Everything you already added still works; new uploads are paused."))
    }
    func testServiceStorageFull() throws {
        XCTAssertEqual(try error("error.storage-full.service"), .storageFull(scope: .service, message: "AutoCoach is not taking new uploads right now. Everything you already added still works."))
    }
    func testUploadNotAuthorised() throws {
        XCTAssertEqual(try error("error.upload-not-authorised"), .uploadNotAuthorised("This upload was not started from the app. Please upload the file again."))
    }
    func testDailyQuiz() throws {
        XCTAssertEqual(try error("error.daily-limit.quiz"), .dailyQuota(limit: 5, message: "You've reached your daily quiz limit of 5."))
    }
    func testDailyReview() throws {
        XCTAssertEqual(try error("error.daily-limit.review"), .reviewLimit("You've reached your daily review limit of 5."))
    }
    func testDailyUpload() throws {
        XCTAssertEqual(try error("error.daily-limit.upload"), .uploadLimit(limit: 5, message: "You've reached today's upload limit of 5. It resets at midnight UTC."))
    }
    func testDailySearch() throws {
        XCTAssertEqual(try error("error.daily-limit.search"), .searchLimit(limit: 50, message: "You've reached today's search limit of 50. It resets at midnight UTC."))
    }
    func testDocumentLimitTyped() throws { XCTAssertEqual(try error("error.document-limit"), .documentLimit) }
    func testRateLimit() throws { XCTAssertEqual(try error("error.rate-limit"), .rateLimited("Rate limit exceeded. Please slow down and try again.")) }
    func testSpendStopTypedAndNonTransient() throws {
        let error = try error("error.spend-stopped")
        XCTAssertEqual(error, .spendStopped)
        XCTAssertFalse(error.isTransient)
    }

    func testAllRequestAndResponseExamplesHaveAppTypes() throws {
        let decoder = JSONDecoder()
        let ask = try decoder.decode(UploadURLRequest.self, from: Self.fixture("upload-url.request"))
        XCTAssertTrue(ask.consent)
        let grant = try decoder.decode(UploadGrant.self, from: Self.fixture("upload-url.response"))
        let registration = try decoder.decode(RegisterDocumentRequest.self, from: Self.fixture("register.request"))
        XCTAssertEqual(grant.upload_id, registration.upload_id)
        XCTAssertEqual(grant.file_path, registration.file_path)
        let delete = try decoder.decode(DeleteAccountRequest.self, from: Self.fixture("me-delete.request"))
        XCTAssertEqual(delete.confirm, "DELETE")
        XCTAssertEqual(try decoder.decode(DeleteAccountResponse.self, from: Self.fixture("me-delete.response")).status, .deleted)
        XCTAssertEqual(try decoder.decode(DeleteAccountResponse.self, from: Self.fixture("me-delete.pending.response")).status, .pending)
        let export = try decoder.decode(AccountExport.self, from: Self.fixture("me-export.response"))
        XCTAssertEqual(export.format, "autocoach-export-v1")
        XCTAssertEqual(export.documents.count, 1)
        XCTAssertEqual(export.sessions.count, 1)
        XCTAssertEqual(export.user["email"], .string("student@example.com"))
    }

    func testUngradedRowsNeverExposeEvenAnOlderServersKey() throws {
        let row = SessionQuestionDetail(question_id: "id", question_number: 1, question_type: "text_free", question_text: "Why?",
                                        user_answer: "Maybe", is_correct: nil, correct_answer: "hidden", explanation: "hidden")
        XCTAssertNil(row.gradedAnswer)
        XCTAssertNil(row.gradedExplanation)
        XCTAssertEqual(row.pendingLabel, "Not graded yet")
        let session = try JSONDecoder().decode(SessionStatus.self, from: Self.fixture("session.unfinished"))
        XCTAssertEqual(session.questions[0].gradedAnswer, "B")
        XCTAssertEqual(session.questions[2].pendingLabel, "Not answered")
    }

    func testPrivacyNamesActualRecipientsAndInAppControls() {
        let text = PrivacyCopy.sections.flatMap { $0.blocks }.flatMap { block -> [String] in
            switch block { case .paragraph(let text): return [text]; case .bullets(let items): return items }
        }.joined(separator: " ")
        for recipient in ["Supabase", "Qdrant Cloud", "OpenRouter", "Langfuse", "Sentry", "Vercel", "Railway", "Apple"] {
            XCTAssertTrue(text.contains(recipient), recipient)
        }
        for removed in ["Moonshot", "OpenAI", "PostHog", "under 13"] { XCTAssertFalse(text.contains(removed), removed) }
        XCTAssertTrue(text.contains("Settings"))
        XCTAssertTrue(text.contains("18 and older"))
        XCTAssertTrue(text.contains("when you confirmed you are 18 or older"))
        XCTAssertTrue(text.contains("when you agreed to AI processing"))
        XCTAssertTrue(text.contains("search indexing"))
        XCTAssertTrue(text.contains("Error reports already sent to Sentry and records of AI calls already sent to Langfuse are not removed"))
        XCTAssertTrue(text.contains("voice answers"))
        XCTAssertTrue(text.contains("on-device speech recognition"))
        XCTAssertTrue(text.contains("On other phones or in other languages, audio is sent to Apple"))
        XCTAssertTrue(text.contains("account id and the time of deletion"))
        XCTAssertTrue(text.contains("old sign-ins stay refused"))
    }

}

struct ErrorFixture: Decodable {
    let status: Int
    let body: JSONValue
}
