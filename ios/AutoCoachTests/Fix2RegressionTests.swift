import Foundation
import Network
import os
import Supabase
import XCTest
@testable import AutoCoach

/// A real loopback connection exercises URLSession's resource timeout and cache.
final class AccountLoopbackServer: Sendable {
    let listener: NWListener
    init(slowRequest: String = "DELETE /me ") throws {
        listener = try NWListener(using: .tcp, on: .any)
        listener.newConnectionHandler = { connection in
            connection.start(queue: .global())
            connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { data, _, _, _ in
                guard let data else { connection.cancel(); return }
                let deleting = String(decoding: data, as: UTF8.self).hasPrefix("DELETE /me ")
                let slow = String(decoding: data, as: UTF8.self).hasPrefix(slowRequest)
                let body = deleting ? #"{"status":"deleted"}"# : #"{"private":"student answer"}"#
                let reply = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nCache-Control: public, max-age=3600\r\nContent-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n\(body)"
                DispatchQueue.global().asyncAfter(deadline: .now() + (slow ? 22 : 0)) {
                    connection.send(content: Data(reply.utf8), completion: .contentProcessed { _ in connection.cancel() })
                }
            }
        }
        listener.start(queue: DispatchQueue(label: "account-loopback-test"))
    }
}

/// Uses only pre-round-2 app interfaces so the old-code proof reaches assertions.
@MainActor
final class Fix2RegressionTests: XCTestCase {
    private var folders: [URL] = []
    private var controllers: [DocumentUploadController] = []
    override func setUp() async throws { UploadURLProtocol.state.withLock { $0 = .init() } }
    override func tearDown() async throws {
        controllers.forEach { $0.cancelInFlight() }
        for folder in folders { try? FileManager.default.removeItem(at: folder) }
    }

    private func upload(_ reply: @escaping @Sendable (Int) -> UploadURLProtocol.Reply) async throws -> DocumentUploadController {
        let grant = try Stage2ContractTests.fixture("upload-url.response")
        let attempts = OSAllocatedUnfairLock(initialState: 0)
        UploadURLProtocol.state.withLock { state in
            state.respond = { request in
                switch request.url!.path {
                case "/documents/upload-url": return .init(body: grant)
                case "/documents/register": return reply(attempts.withLock { $0 += 1; return $0 })
                default: return .init(body: TestNetwork.document(status: "ready"))
                }
            }
        }
        let (supabase, api, config) = try TestNetwork.clients()
        let model = DocumentUploadController(api: api, supabase: supabase, consent: TestNetwork.consent(),
            uploader: .init(configuration: config), timing: .init(pollInterval: .milliseconds(10), retryDelay: .milliseconds(10)))
        controllers.append(model)
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        folders.append(folder)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appendingPathComponent("study.pdf")
        try Data("%PDF fixture".utf8).write(to: file)
        model.start(with: file)
        try await TestNetwork.wait { model.phase == .failed }
        return model
    }

    func testExplicit503WaitsForTapThenRegistersTheSameUploadWithoutAnotherPUT() async throws {
        let model = try await upload { $0 == 1 ? .init(status: 503) : .init(body: TestNetwork.document(status: "pending")) }
        XCTAssertFalse(model.failure?.message.contains("Library") == true)
        XCTAssertEqual(registerRequests.count, 1, "503 must wait for an explicit tap")
        model.retry()
        try await TestNetwork.wait { model.phase == .ready }
        let requests = UploadURLProtocol.state.withLock { $0.requests }
        XCTAssertEqual(requests.filter { $0.httpMethod == "PUT" }.count, 1)
        XCTAssertEqual(requests.filter { $0.url!.path == "/documents/upload-url" }.count, 1)
        XCTAssertEqual(registerRequests.count, 2)
        try assertSameRegistration()
    }

    func testExplicit503HasOnlyThreeTotalAttemptsIncludingRateLimitRetries() async throws {
        let model = try await upload { $0 == 1
            ? .init(status: 429, body: Data(#"{"detail":"Rate limit exceeded. Please slow down and try again."}"#.utf8))
            : .init(status: 503, body: Data(#"{"error":"spend_cap_reached"}"#.utf8)) }
        XCTAssertEqual(registerRequests.count, 2)
        model.retry()
        try await TestNetwork.wait { model.phase == .failed }
        XCTAssertEqual(registerRequests.count, 3)
        model.retry()
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertEqual(registerRequests.count, 3)
        try assertSameRegistration()
    }

    private func assertSameRegistration() throws {
        let bodies = try registerRequests.map { try JSONDecoder().decode([String: JSONValue].self, from: XCTUnwrap($0.httpBody)) }
        let first = try XCTUnwrap(bodies.first)
        XCTAssertEqual(first["upload_id"], .string("44444444-4444-4444-8444-444444444444"))
        for body in bodies { XCTAssertEqual(body, first) }
    }

    private var registerRequests: [URLRequest] {
        UploadURLProtocol.state.withLock { $0.requests.filter { $0.url!.path == "/documents/register" } }
    }

    func testDeletionWaitsPastNormalSessionsTwentySecondResourceLimitAndGETDoesNotCache() async throws {
        let server = try AccountLoopbackServer()
        defer { server.listener.cancel() }
        try await TestNetwork.wait { (server.listener.port?.rawValue ?? 0) > 0 }
        let port = try XCTUnwrap(server.listener.port).rawValue
        let (supabase, _, _) = try TestNetwork.clients()
        let api = APIClient(supabase: supabase, baseURL: URL(string: "http://127.0.0.1:\(port)")!)
        let _: [String: String] = try await api.get("/quiz/sessions/cache-probe")
        let request = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/quiz/sessions/cache-probe")!)
        try await Task.sleep(for: .milliseconds(200))
        XCTAssertNil(URLCache.shared.cachedResponse(for: request), "Student answers must never be written to URLCache")
        let started = ContinuousClock.now
        let response: DeleteAccountResponse = try await api.delete("/me", body: DeleteAccountRequest(confirm: "DELETE"))
        XCTAssertEqual(response.status, .deleted)
        XCTAssertGreaterThanOrEqual(ContinuousClock.now - started, .seconds(21))
    }
}
