import Foundation
import SwiftUI
import Supabase
import UniformTypeIdentifiers

struct UploadURLRequest: Codable, Sendable {
    let filename: String
    let file_type: String
    let file_size: Int
    let consent: Bool
}

struct UploadGrant: Codable, Sendable {
    let upload_id: String
    let bucket: String
    let file_path: String
    let signed_url: URL
    let token: String
    let method: String
    let headers: [String: String]
    let expires_in: Int
}

struct RegisterDocumentRequest: Codable, Sendable {
    let upload_id: String
    let filename: String
    let file_path: String
    let file_type: String
    let file_size: Int
}

/// An agreement belongs to one account on this device.
@MainActor
final class UploadConsent {
    private let defaults: UserDefaults
    private let prefix = "aiUploadConsent."
    init(defaults: UserDefaults = .standard) { self.defaults = defaults }
    func accepted(for userID: String?) -> Bool {
        guard let userID else { return false }
        return defaults.bool(forKey: prefix + userID.lowercased())
    }
    func agree(for userID: String?) {
        guard let userID else { return }
        defaults.set(true, forKey: prefix + userID.lowercased())
    }
    func requireAgain(for userID: String?) {
        guard let userID else { return }
        defaults.removeObject(forKey: prefix + userID.lowercased())
    }
}

/// Upload flow phases (PRD §5.7).
enum UploadPhase: Equatable, Sendable {
    case consent
    case picking
    case uploading
    case registering
    case processing
    case ready
    case failed
}

/// Local recovery states plus safe, typed refusal messages from the backend.
enum UploadFailure: Equatable, Sendable {
    case oversized(bytes: Int)
    case documentQuota
    case registerRejected(kind: RegisterRejectKind)
    case processingFailed
    case processingTimedOut
    case fileUnavailable
    case interrupted
    case registrationUncertain
    case registrationRetryable
    case generic
    case server(String)

    enum RegisterRejectKind: Equatable, Sendable {
        case invalidType
        case invalidPath
        case mismatch
        case notFoundInStorage
        case other
    }

    var title: String {
        switch self {
        case .oversized: return "File too large"
        case .documentQuota: return "Document limit reached"
        case .registerRejected: return "Could not register"
        case .processingFailed: return "Processing failed"
        case .processingTimedOut: return "Still processing"
        case .fileUnavailable: return "Could not open file"
        case .interrupted: return "Upload interrupted"
        case .registrationUncertain: return "Check Library"
        case .registrationRetryable: return "Registration paused"
        case .generic: return "Upload failed"
        case .server: return "Upload paused"
        }
    }

    var message: String {
        switch self {
        case .oversized:
            return "That file is over 20 MB."
        case .documentQuota:
            return APIError.documentLimit.errorDescription!
        case .registerRejected(let kind):
            switch kind {
            case .invalidType: return "That file type is not supported. Choose a PDF or PPTX."
            case .invalidPath: return "Choose a file to start a new upload."
            case .mismatch: return "The file type did not match the extension. Choose a PDF or PPTX with the correct extension."
            case .notFoundInStorage: return "The file was not found in storage. Choose the file again to upload it."
            case .other: return "Registration failed. Choose a file to start a new upload."
            }
        case .processingFailed:
            return "We could not read that document. Try a different file."
        case .processingTimedOut:
            return "Your document is still in Library. Check its status again in a moment."
        case .fileUnavailable:
            return "Download the file to your device, then choose it again."
        case .interrupted:
            return "The connection was interrupted. Choose a file to start a new upload."
        case .registrationUncertain:
            return "We got no answer about registration. Your document may already be in Library. Check there before uploading again."
        case .registrationRetryable:
            return "Registration is unavailable right now. Try again to register the file you already uploaded."
        case .generic:
            return "Something went wrong. Choose a file to start a new upload."
        case .server(let message): return message
        }
    }
}

/// Files → upload grant → signed PUT → register → poll, on the main actor.
@MainActor
@Observable
final class DocumentUploadController {
    private(set) var phase: UploadPhase
    private(set) var uploadProgress: Double = 0
    private(set) var failure: UploadFailure?
    private(set) var readyDocumentID: String?
    private(set) var pickedFilename: String?
    private(set) var oversizedDisplayBytes: Int?

    private let api: APIClient
    private let supabase: SupabaseClient
    private var userID: String? { supabase.auth.currentUser?.id.uuidString.lowercased() }
    private let consent: UploadConsent
    private let uploader: StorageProgressUploader
    private let timing: Timing
    private var flowTask: Task<Void, Never>?
    private var flowID = UUID()
    private var registeredDocumentID: String?
    private var registration: RegisterDocumentRequest?
    private var registrationUserID: String?
    private var registrationAttempts = 0
    private var wasBackgroundedDuringTransfer = false

    struct Timing: Sendable {
        var pollInterval: Duration = .seconds(2)
        var processingTimeout: Duration = .seconds(120)
        var retryDelay: Duration = .seconds(1)
    }

    private enum PipelineError: Error { case processingTimedOut }

    static let allowedContentTypes: [UTType] = {
        var types: [UTType] = [.pdf]
        if let pptx = UTType(filenameExtension: "pptx") {
            types.append(pptx)
        } else {
            // `importedAs:` is non-optional — it declares the type if the system
            // does not already know it — so this branch cannot use `if let`.
            types.append(UTType(importedAs: "org.openxmlformats.presentationml.presentation"))
        }
        return types
    }()

    init(
        api: APIClient,
        supabase: SupabaseClient,
        consent: UploadConsent = .init(),
        uploader: StorageProgressUploader = .init(),
        timing: Timing = .init()
    ) {
        self.api = api
        self.supabase = supabase
        self.consent = consent
        self.phase = consent.accepted(for: supabase.auth.currentUser?.id.uuidString) ? .picking : .consent
        self.uploader = uploader
        self.timing = timing
    }

    func cancelInFlight() {
        // Invalidate before cancelling: an older task or queued progress callback
        // cannot change the picking state or the next upload's state.
        flowID = UUID()
        flowTask?.cancel()
        flowTask = nil
    }

    /// Scene-phase hook — backgrounding mid-transfer marks the run so a
    /// cancelled URLSession surfaces as a clean retry rather than a corrupt ready.
    func noteScenePhase(_ phase: ScenePhase) {
        switch phase {
        case .background, .inactive:
            if self.phase == .uploading || self.phase == .registering {
                wasBackgroundedDuringTransfer = true
            }
        case .active:
            break
        @unknown default:
            break
        }
    }

    func resetToPicking() {
        cancelInFlight()
        phase = consent.accepted(for: supabase.auth.currentUser?.id.uuidString) ? .picking : .consent
        uploadProgress = 0
        failure = nil
        readyDocumentID = nil
        pickedFilename = nil
        oversizedDisplayBytes = nil
        registeredDocumentID = nil
        registration = nil
        registrationUserID = nil
        registrationAttempts = 0
        wasBackgroundedDuringTransfer = false
    }

    func retry() {
        if failure == .registrationRetryable, let registration, registrationAttempts < 3 {
            guard userID == registrationUserID else { resetToPicking(); return }
            cancelInFlight()
            let id = flowID
            failure = nil
            phase = .registering
            flowTask = Task { [weak self] in
                guard let self else { return }
                do {
                    let document = try await self.register(registration)
                    try self.checkCurrentRun(id)
                    self.registeredDocumentID = document.id
                    await self.finishProcessing(documentID: document.id, runID: id)
                } catch { await self.fail(error, runID: id) }
            }
        } else if failure == .processingTimedOut, let documentID = registeredDocumentID {
            cancelInFlight()
            let id = flowID
            failure = nil
            phase = .processing
            flowTask = Task { [weak self] in
                await self?.finishProcessing(documentID: documentID, runID: id)
            }
        } else {
            resetToPicking()
        }
    }

    func fileImportFailed() {
        resetToPicking()
        phase = .failed
        failure = .fileUnavailable
    }

    func agreeToUpload() {
        consent.agree(for: userID)
        resetToPicking()
    }

    /// Start the full pipeline for a security-scoped file URL from `.fileImporter`.
    func start(with url: URL) {
        resetToPicking()
        guard consent.accepted(for: userID) else { return }
        let id = flowID
        flowTask = Task { [weak self] in
            await self?.run(url: url, runID: id)
        }
    }

    // MARK: - Pipeline

    private func run(url: URL, runID: UUID) async {
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }

        do {
            try checkCurrentRun(runID)
            let filename = url.lastPathComponent
            pickedFilename = filename

            guard let fileType = Self.fileType(for: filename) else {
                // Picker should already filter; belt-and-suspenders.
                phase = .failed
                failure = .registerRejected(kind: .invalidType)
                return
            }

            let values = try url.resourceValues(forKeys: [.fileSizeKey])
            let size = values.fileSize ?? 0
            if size > StorageProgressUploader.maxBytes {
                phase = .failed
                failure = .oversized(bytes: size)
                oversizedDisplayBytes = size
                return
            }

            let data = try Data(contentsOf: url)
            if data.count > StorageProgressUploader.maxBytes {
                phase = .failed
                failure = .oversized(bytes: data.count)
                oversizedDisplayBytes = data.count
                return
            }

            guard consent.accepted(for: userID) else { phase = .consent; return }
            phase = .uploading
            uploadProgress = 0
            let grant: UploadGrant = try await api.post("/documents/upload-url", body: UploadURLRequest(
                filename: filename, file_type: fileType, file_size: data.count, consent: consent.accepted(for: userID)
            ))
            try checkCurrentRun(runID)
            try await uploader.upload(
                grant: grant,
                data: data,
                onProgress: { [weak self] fraction in
                    guard let self, self.flowID == runID, self.phase == .uploading else { return }
                    self.uploadProgress = fraction
                }
            )
            try checkCurrentRun(runID)

            phase = .registering
            let body = RegisterDocumentRequest(
                    upload_id: grant.upload_id,
                    filename: filename,
                    file_path: grant.file_path,
                    file_type: fileType,
                    file_size: data.count
            )
            registration = body
            registrationUserID = userID
            let registered = try await register(body)
            try checkCurrentRun(runID)
            registeredDocumentID = registered.id
            await finishProcessing(documentID: registered.id, runID: runID)
        } catch {
            await fail(error, runID: runID)
        }
    }

    /// Per-minute refusals retry automatically; a 503 waits for the student's tap.
    /// All attempts share the same body and the same three-request budget.
    private func register(_ body: RegisterDocumentRequest) async throws -> Document {
        var backoff = timing.retryDelay
        while registrationAttempts < 3 {
            registrationAttempts += 1
            do { return try await api.post("/documents/register", body: body) }
            catch let error as APIError {
                guard case .rateLimited = error, registrationAttempts < 3 else { throw error }
                try await Task.sleep(for: backoff)
                backoff *= 2
            }
        }
        preconditionFailure("All registration attempts return or throw")
    }

    private func checkCurrentRun(_ id: UUID) throws {
        try Task.checkCancellation()
        guard flowID == id else { throw CancellationError() }
    }

    private func finishProcessing(documentID: String, runID: UUID) async {
        do {
            try checkCurrentRun(runID)
            phase = .processing
            let document = try await pollUntilTerminal(documentID: documentID)
            try checkCurrentRun(runID)
            if document.status == "failed" {
                phase = .failed
                failure = .processingFailed
            } else {
                readyDocumentID = document.id
                phase = .ready
            }
        } catch {
            await fail(error, runID: runID)
        }
    }

    private func fail(_ error: Error, runID: UUID) async {
        guard flowID == runID, !Task.isCancelled else { return }
        let wasRegistering = phase == .registering
        phase = .failed
        if wasRegistering, let apiError = error as? APIError {
            switch apiError {
            case .http(503, _), .spendStopped:
                failure = registrationAttempts < 3 ? .registrationRetryable
                    : .server("Registration is still unavailable. Please try uploading later.")
                return
            case .network, .decoding:
                failure = .registrationUncertain
                return
            case .http(let status, _) where status >= 500:
                failure = .registrationUncertain
                return
            default: break
            }
        }
        if error is PipelineError {
            failure = .processingTimedOut
            return
        }
        guard let apiError = error as? APIError else {
            failure = wasBackgroundedDuringTransfer ? .interrupted : .generic
            return
        }
        switch apiError {
        case .http(let status, let detail) where status == 413:
            let bytes = oversizedDisplayBytes ?? StorageProgressUploader.maxBytes + 1
            failure = .oversized(bytes: bytes)
            oversizedDisplayBytes = bytes
            _ = detail // never surface raw detail
        case .consentRequired:
            consent.requireAgain(for: userID)
            phase = .consent
            failure = .server(apiError.errorDescription ?? "Please confirm before uploading.")
        case .documentLimit:
            failure = .documentQuota
        case .rateLimited, .dailyQuota, .reviewLimit, .uploadLimit, .searchLimit,
             .storageFull, .uploadNotAuthorised, .spendStopped:
            failure = .server(apiError.errorDescription ?? "Uploads are paused.")
        case .http(let status, let detail) where status == 400:
            failure = .registerRejected(kind: Self.classifyRegister400(detail))
        case .unauthorized:
            failure = .generic
        case .network where wasBackgroundedDuringTransfer:
            failure = .interrupted
        default:
            failure = .generic
        }
    }

    private func pollUntilTerminal(documentID: String) async throws -> Document {
        // The timer cancels even a stalled GET; it covers transient-error retries
        // as well as pending/processing responses.
        try await withThrowingTaskGroup(of: Document.self) { group in
            group.addTask { try await self.poll(documentID: documentID) }
            group.addTask { [timing] in
                try await Task.sleep(for: timing.processingTimeout)
                throw PipelineError.processingTimedOut
            }
            defer { group.cancelAll() }
            return try await group.next()!
        }
    }

    private func poll(documentID: String) async throws -> Document {
        var backoff = timing.retryDelay
        while true {
            try Task.checkCancellation()
            do {
                let doc: Document = try await api.get("/documents/\(documentID)")
                switch doc.status {
                case "ready", "failed":
                    return doc
                default:
                    backoff = timing.retryDelay
                    try await Task.sleep(for: timing.pollInterval)
                }
            } catch let err as APIError {
                if err.isTransient {
                    try Task.checkCancellation()
                    try await Task.sleep(for: backoff)
                    backoff = min(backoff * 2, .seconds(8))
                    continue
                }
                throw err
            }
        }
    }

    // MARK: - Helpers

    private static func fileType(for filename: String) -> String? {
        guard let dot = filename.lastIndex(of: ".") else { return nil }
        let ext = filename[filename.index(after: dot)...].lowercased()
        return ["pdf", "pptx"].contains(ext) ? ext : nil
    }

    private static func classifyRegister400(_ detail: String) -> UploadFailure.RegisterRejectKind {
        let lower = detail.lowercased()
        if lower.contains("invalid file type") { return .invalidType }
        if lower.contains("invalid file path") { return .invalidPath }
        if lower.contains("mismatch") { return .mismatch }
        if lower.contains("not found in storage") { return .notFoundInStorage }
        return .other
    }
}
