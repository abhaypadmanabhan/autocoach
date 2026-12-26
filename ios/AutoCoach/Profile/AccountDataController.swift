import Foundation

struct DeleteAccountRequest: Codable, Sendable {
    let confirm: String
}

struct DeleteAccountResponse: Codable, Sendable {
    enum Status: String, Codable, Sendable { case deleted, pending }
    let status: Status
    let message: String?

    var notice: String {
        switch status {
        case .deleted: return "Your account is deleted."
        case .pending: return message ?? "Your account is closed and sign-in is off. We are still removing some stored files and will keep retrying."
        }
    }
}

/// Export data is kept intact when shared; the envelope checks for a real export.
struct AccountExport: Codable, Sendable {
    let format: String
    let exported_at: String
    let user: [String: JSONValue]
    let onboarding: JSONValue
    let documents: [JSONValue]
    let sessions: [JSONValue]
    let daily_usage: [JSONValue]
}

@MainActor
@Observable
final class AccountDataController {
    private let api: APIClient
    private let auth: AuthStore
    private(set) var busy = false
    private(set) var errorMessage: String?
    private(set) var exportURL: URL?
    var confirmation = ""

    init(api: APIClient, auth: AuthStore) {
        self.api = api
        self.auth = auth
    }

    var canDelete: Bool { confirmation == "DELETE" && !busy }

    func exportData() async {
        guard !busy else { return }
        busy = true
        errorMessage = nil
        clearExport()
        defer { busy = false }
        do {
            let download = try await api.download("/me/export")
            try Task.checkCancellation()
            let export = try JSONDecoder().decode(AccountExport.self, from: download.data)
            guard export.format == "autocoach-export-v1" else {
                throw APIError.decoding("The export could not be read. Please try again.")
            }
            clearExport()
            let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            let url = directory.appendingPathComponent(download.filename)
            try download.data.write(to: url, options: .atomic)
            exportURL = url
        } catch {
            errorMessage = (error as? APIError)?.errorDescription ?? "Your data could not be exported. Please try again."
        }
    }

    func deleteAccount() async {
        guard canDelete else { return }
        busy = true
        errorMessage = nil
        defer { busy = false }
        do {
            let response: DeleteAccountResponse = try await api.delete("/me", body: DeleteAccountRequest(confirm: confirmation))
            clearExport()
            await auth.accountDeleted(notice: response.notice)
        } catch {
            errorMessage = "We could not delete your account. Nothing was removed. You are still signed in. Please try again."
        }
    }

    func clearExport() {
        if let url = exportURL { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
        exportURL = nil
    }
}
