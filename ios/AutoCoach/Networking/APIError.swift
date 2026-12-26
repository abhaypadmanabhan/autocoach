import Foundation

/// FastAPI errors have a string or object `detail`, or a top-level spend stop.
enum APIError: Error, Sendable, LocalizedError, Equatable {
    case unauthorized
    case rateLimited(String)
    case dailyQuota(limit: Int, message: String)
    case reviewLimit(String)
    case uploadLimit(limit: Int, message: String)
    case searchLimit(limit: Int, message: String)
    case consentRequired(String)
    case storageFull(scope: StorageScope, message: String)
    case uploadNotAuthorised(String)
    case documentLimit
    case spendStopped
    case http(status: Int, detail: String)
    case decoding(String)
    case network(String)
    case configMissing(String)

    enum StorageScope: String, Sendable { case user, service }

    var errorDescription: String? {
        switch self {
        case .unauthorized: return "Session expired. Please sign in again."
        case .rateLimited(let m), .reviewLimit(let m), .consentRequired(let m),
             .uploadNotAuthorised(let m), .http(_, let m), .network(let m),
             .configMissing(let m), .decoding(let m): return m
        case .dailyQuota(_, let m), .uploadLimit(_, let m), .searchLimit(_, let m),
             .storageFull(_, let m): return m
        case .documentLimit: return "Your document limit has been reached. Everything you already added still works; new uploads are paused."
        case .spendStopped: return "We can't write new questions right now. Please try again later."
        }
    }

    var isTransient: Bool {
        switch self {
        case .rateLimited, .network: return true
        case .http(let status, _): return status >= 500
        default: return false
        }
    }
}

private struct ErrorEnvelope: Decodable {
    let detail: DetailPayload?
    let error: String?
}

private enum DetailPayload: Decodable {
    case string(String)
    case object(ErrorDetail)
    case unknown

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let s = try? c.decode(String.self) { self = .string(s); return }
        if let o = try? c.decode(ErrorDetail.self) { self = .object(o); return }
        self = .unknown
    }
}

private struct ErrorDetail: Decodable {
    let error: String?
    let type: String?
    let scope: String?
    let limit: Int?
    let message: String?
}

enum APIErrorDecoder {
    static func decode(status: Int, body: Data) -> APIError {
        if status == 401 { return .unauthorized }
        guard let envelope = try? JSONDecoder().decode(ErrorEnvelope.self, from: body) else {
            return .http(status: status, detail: fallbackMessage(for: status))
        }
        if status == 503, envelope.error == "spend_cap_reached" { return .spendStopped }
        switch envelope.detail {
        case .string(let s):
            if status == 429 {
                if s.localizedCaseInsensitiveContains("document limit") { return .documentLimit }
                return .rateLimited(s)
            }
            return .http(status: status, detail: s)
        case .object(let o):
            let message = o.message ?? fallbackMessage(for: status)
            if status == 403 {
                switch o.error {
                case "consent_required": return .consentRequired(message)
                case "upload_not_authorised": return .uploadNotAuthorised(message)
                case "storage_full":
                    if let scope = o.scope.flatMap(APIError.StorageScope.init(rawValue:)) {
                        return .storageFull(scope: scope, message: message)
                    }
                default: break
                }
            }
            if status == 429, o.error == "daily_limit_reached" {
                switch o.type {
                case "review": return .reviewLimit(message)
                case "upload": return .uploadLimit(limit: o.limit ?? 0, message: message)
                case "search": return .searchLimit(limit: o.limit ?? 0, message: message)
                case "quiz", nil: return .dailyQuota(limit: o.limit ?? 0, message: message)
                default: break
                }
            }
            return .http(status: status, detail: message)
        case .unknown, nil:
            return .http(status: status, detail: fallbackMessage(for: status))
        }
    }

    private static func fallbackMessage(for status: Int) -> String {
        switch status {
        case 403: return "Forbidden"
        case 404: return "Not found"
        case 429: return "Rate limit exceeded. Please slow down and try again."
        case 500...599: return "The server had a problem. Please try again."
        default: return "HTTP \(status) error"
        }
    }
}
