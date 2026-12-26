import Foundation

/// Sends bytes once to the backend's signed address. Progress never determines
/// whether a request succeeded or can be sent again.
struct StorageProgressUploader {
    static let maxBytes = 20 * 1024 * 1024

    private let configuration: URLSessionConfiguration

    init(configuration: URLSessionConfiguration = .default) {
        self.configuration = configuration
    }

    func upload(
        grant: UploadGrant,
        data: Data,
        onProgress: @MainActor @escaping (Double) -> Void
    ) async throws {
        guard grant.method == "PUT", grant.bucket == "documents",
              grant.signed_url.scheme == "https", grant.signed_url.host != nil else {
            throw APIError.decoding("The upload link was not valid. Choose the file again.")
        }
        var request = URLRequest(url: grant.signed_url)
        request.httpMethod = "PUT"
        for (name, value) in grant.headers { request.setValue(value, forHTTPHeaderField: name) }
        request.timeoutInterval = 120

        let delegate = UploadProgressDelegate(onProgress: onProgress)
        let urlSession = URLSession(
            configuration: configuration,
            delegate: delegate,
            delegateQueue: nil
        )
        defer { urlSession.finishTasksAndInvalidate() }

        let (responseData, response): (Data, URLResponse)
        do {
            (responseData, response) = try await urlSession.upload(for: request, from: data)
        } catch {
            // Invalidate immediately on failure so the delegate is released.
            urlSession.invalidateAndCancel()
            throw error
        }

        guard let http = response as? HTTPURLResponse else {
            throw APIError.network("Storage returned a non-HTTP response.")
        }
        guard (200..<300).contains(http.statusCode) else {
            let detail = String(data: responseData, encoding: .utf8) ?? ""
            if http.statusCode == 413 || detail.localizedCaseInsensitiveContains("payload") {
                throw APIError.http(status: 413, detail: "File too large")
            }
            throw APIError.http(status: http.statusCode, detail: "Upload failed.")
        }
        await onProgress(1)
    }
}

/// Bridges URLSession byte callbacks into a MainActor progress closure.
private final class UploadProgressDelegate: NSObject, URLSessionTaskDelegate, Sendable {
    private let onProgress: @MainActor (Double) -> Void

    init(onProgress: @MainActor @escaping (Double) -> Void) {
        self.onProgress = onProgress
    }

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        didSendBodyData bytesSent: Int64,
        totalBytesSent: Int64,
        totalBytesExpectedToSend: Int64
    ) {
        let expected = max(totalBytesExpectedToSend, 1)
        let fraction = min(1, max(0, Double(totalBytesSent) / Double(expected)))
        Task { @MainActor in
            onProgress(fraction)
        }
    }
}
