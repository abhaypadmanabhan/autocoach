import Foundation
import SwiftUI
import Supabase
import UniformTypeIdentifiers

/// Local register body — kept in Upload/ because Networking/ is owned by another lane.
struct RegisterDocumentRequest: Codable, Sendable {
    let filename: String
    let file_path: String
    let file_type: String
    let file_size: Int
}

/// Upload flow phases (PRD §5.7).
enum UploadPhase: Equatable, Sendable {
    case picking
    case uploading
    case registering
    case processing
    case ready
    case failed
}

/// Designed failure surfaces — never a raw FastAPI `detail` string.
enum UploadFailure: Equatable, Sendable {
    case oversized(bytes: Int)
    case documentQuota
    case registerRejected(kind: RegisterRejectKind)
    case processingFailed
    case processingTimedOut
    case fileUnavailable
    case interrupted
    case generic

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
        case .documentQuota: return "Document credits"
        case .registerRejected: return "Could not register"
        case .processingFailed: return "Processing failed"
        case .processingTimedOut: return "Still processing"
        case .fileUnavailable: return "Could not open file"
        case .interrupted: return "Upload interrupted"
        case .generic: return "Upload failed"
        }
    }

    var message: String {
        switch self {
        case .oversized:
            return "That file is over 20 MB."
        case .documentQuota:
            return "You can keep 2 documents. Delete one to add another."
        case .registerRejected(let kind):
            switch kind {
            case .invalidType: return "That file type is not supported. Choose a PDF or PPTX."
            case .invalidPath: return "The storage path was rejected. Choose another file."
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
        case .generic:
            return "Something went wrong. Choose a file to start a new upload."
        }
    }
}

/// `@MainActor` state machine for the Files → Storage → register → poll path.
@MainActor
@Observable
final class DocumentUploadController {
    private(set) var phase: UploadPhase = .picking
    private(set) var uploadProgress: Double = 0
    private(set) var failure: UploadFailure?
    private(set) var existingDocuments: [Document] = []
    private(set) var readyDocumentID: String?
    private(set) var pickedFilename: String?
    private(set) var oversizedDisplayBytes: Int?

    /// True while a delete-from-quota-list request is in flight.
    private(set) var isDeleting = false

    private let api: APIClient
    private let supabase: SupabaseClient
    private let uploader: StorageProgressUploader
    private let timing: Timing
    private var flowTask: Task<Void, Never>?
    private var flowID = UUID()
    private var registeredDocumentID: String?
    private var wasBackgroundedDuringTransfer = false

    struct Timing: Sendable {
        var pollInterval: Duration = .seconds(2)
        var processingTimeout: Duration = .seconds(120)
        var retryDelay: Duration = .seconds(1)
        var registerRetryLimit = 3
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
        uploader: StorageProgressUploader = .init(),
        timing: Timing = .init()
    ) {
        self.api = api
        self.supabase = supabase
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
        phase = .picking
        uploadProgress = 0
        failure = nil
        existingDocuments = []
        readyDocumentID = nil
        pickedFilename = nil
        oversizedDisplayBytes = nil
        registeredDocumentID = nil
        wasBackgroundedDuringTransfer = false
        isDeleting = false
    }

    func retry() {
        if failure == .processingTimedOut, let documentID = registeredDocumentID {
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

    /// Start the full pipeline for a security-scoped file URL from `.fileImporter`.
    func start(with url: URL) {
        resetToPicking()
        let id = flowID
        flowTask = Task { [weak self] in
            await self?.run(url: url, runID: id)
        }
    }

    func deleteDocument(id: String) async {
        guard !isDeleting else { return }
        isDeleting = true
        defer { isDeleting = false }
        do {
            try await api.delete("/documents/\(id)")
            existingDocuments.removeAll { $0.id == id }
        } catch {
            // Keep quota UI up; surface a soft failure without raw detail.
            failure = .documentQuota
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

            let userId = try await currentUserID()
            try checkCurrentRun(runID)
            let documentFolderID = UUID().uuidString.lowercased()
            let objectPath = "\(userId)/\(documentFolderID)/\(Self.storageFilename(filename))"

            phase = .uploading
            uploadProgress = 0
            try await uploader.upload(
                supabase: supabase,
                objectPath: objectPath,
                data: data,
                contentType: fileType.contentType,
                onProgress: { [weak self] fraction in
                    guard let self, self.flowID == runID, self.phase == .uploading else { return }
                    self.uploadProgress = fraction
                }
            )
            try checkCurrentRun(runID)

            phase = .registering
            let registered = try await registerWithRetry(
                RegisterDocumentRequest(
                    filename: filename,
                    file_path: objectPath,
                    file_type: fileType.apiValue,
                    file_size: data.count
                )
            )
            try checkCurrentRun(runID)
            registeredDocumentID = registered.id
            await finishProcessing(documentID: registered.id, runID: runID)
        } catch {
            await fail(error, runID: runID)
        }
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
        phase = .failed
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
        case .rateLimited(let detail):
            if Self.isDocumentQuota(detail) {
                failure = .documentQuota
                await refreshDocumentsForQuota(runID: runID)
            } else {
                // The bounded per-minute retries have been exhausted.
                failure = .generic
            }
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

    private func registerWithRetry(_ body: RegisterDocumentRequest) async throws -> Document {
        var backoff = timing.retryDelay
        var retries = 0
        while true {
            try Task.checkCancellation()
            do {
                let doc: Document = try await api.post("/documents/register", body: body)
                return doc
            } catch let err as APIError {
                if case .rateLimited(let detail) = err, !Self.isDocumentQuota(detail),
                   retries < timing.registerRetryLimit {
                    // Per-minute limiter — silent backoff, no user-facing error.
                    try await Task.sleep(for: backoff)
                    backoff = min(backoff * 2, .seconds(8))
                    retries += 1
                    continue
                }
                throw err
            }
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

    private func refreshDocumentsForQuota(runID: UUID) async {
        do {
            let list: DocumentListResponse = try await api.get("/documents/")
            try checkCurrentRun(runID)
            existingDocuments = list.documents
        } catch {
            if flowID == runID { existingDocuments = [] }
        }
    }

    private func currentUserID() async throws -> String {
        let session = try await supabase.auth.session
        return session.user.id.uuidString.lowercased()
    }

    // MARK: - Helpers

    private struct FileKind {
        let apiValue: String
        let contentType: String
    }

    // Keep this component rule aligned with the web hook and its test vectors.
    // The extension is validated; exclude slashes and URL query/fragment/escape markers.
    private static func storageFilename(_ filename: String) -> String {
        guard let dot = filename.lastIndex(of: ".") else { return "document" }
        let stem = String(filename[..<dot]).decomposedStringWithCanonicalMapping
            .replacingOccurrences(of: "[\u{0300}-\u{036f}]", with: "", options: .regularExpression)
            .replacingOccurrences(of: #"[^A-Za-z0-9!.*'() &$=@;:+,-]+"#, with: "-", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: ". -"))
        return "\(stem.isEmpty ? "document" : stem)\(filename[dot...])"
    }

    private static func fileType(for filename: String) -> FileKind? {
        guard let dot = filename.lastIndex(of: ".") else { return nil }
        let ext = filename[filename.index(after: dot)...].lowercased()
        switch ext {
        case "pdf": return FileKind(apiValue: "pdf", contentType: "application/pdf")
        case "pptx":
            return FileKind(
                apiValue: "pptx",
                contentType: "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            )
        default: return nil
        }
    }

    private static func isDocumentQuota(_ detail: String) -> Bool {
        let lower = detail.lowercased()
        return lower.contains("document limit") || lower.contains("delete a document")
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
