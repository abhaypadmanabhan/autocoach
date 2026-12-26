import Foundation
import Supabase

/// Networking actor (research §2 attach pattern + §3 services layer).
///
/// - Attaches `Authorization: Bearer <jwt>` on every call, sourced from
///   `supabase.auth.session` (the SDK refreshes if expired — single source of
///   truth, never a cached stale token).
/// - On a backend **401**: force `refreshSession()` once and retry once; if the
///   retry is still 401, call `signOut()` (clears Keychain) and throw
///   `.unauthorized` — the `authStateChanges` stream then routes to login.
/// - Decodes the dual-shape `{"detail": string|object}` envelope via
///   ``APIErrorDecoder``.
/// - `timeoutIntervalForRequest = 15s` so a 10s server long-poll never trips the
///   client timeout (research §4).
actor APIClient {
    private let supabase: SupabaseClient
    private let baseURL: URL
    private let session: URLSession
    private let accountDeletionSession: URLSession
    private let quizStartSession: URLSession
    private let auth: AuthStore?

    init(supabase: SupabaseClient, baseURL: URL, session: URLSession? = nil, auth: AuthStore? = nil) {
        self.supabase = supabase
        self.baseURL = baseURL
        self.auth = auth
        let config = URLSessionConfiguration.default
        config.urlCache = nil
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 20
        config.waitsForConnectivity = true
        self.session = session ?? URLSession(configuration: config)
        let deletionConfig = URLSessionConfiguration.default
        deletionConfig.urlCache = nil
        deletionConfig.timeoutIntervalForRequest = 30
        deletionConfig.timeoutIntervalForResource = 30
        self.accountDeletionSession = session ?? URLSession(configuration: deletionConfig)
        let quizStartConfig = URLSessionConfiguration.default
        quizStartConfig.urlCache = nil
        quizStartConfig.timeoutIntervalForRequest = 90
        quizStartConfig.timeoutIntervalForResource = 90
        self.quizStartSession = session ?? URLSession(configuration: quizStartConfig)
    }

    // MARK: - Typed helpers

    /// `GET` a decodable response.
    func get<T: Decodable & Sendable>(
        _ path: String,
        query: [URLQueryItem] = []
    ) async throws -> T {
        try await send(path: path, method: "GET", query: query, body: nil)
    }

    /// `POST` an encodable body, decode the response.
    func post<Req: Encodable & Sendable, T: Decodable & Sendable>(
        _ path: String,
        body: Req,
        query: [URLQueryItem] = []
    ) async throws -> T {
        let data = try JSONEncoder().encode(body)
        return try await send(path: path, method: "POST", query: query, body: data)
    }

    /// `DELETE` a resource.
    ///
    /// `DELETE /documents/{id}` answers **204 No Content** — the only non-JSON success
    /// in the API. Without this entry point callers were hand-rolling a second
    /// URLSession path just to tolerate an empty body, which duplicated the bearer
    /// attach and the 401-refresh-retry and would have drifted from them.
    func delete(_ path: String, query: [URLQueryItem] = []) async throws {
        _ = try await validated(path: path, method: "DELETE", query: query, body: nil)
    }

    /// JSON-body deletion for account removal. It is deliberately never retried:
    /// a lost response cannot tell us whether removal was accepted.
    func delete<Req: Encodable & Sendable, T: Decodable & Sendable>(
        _ path: String, body: Req
    ) async throws -> T {
        try await send(path: path, method: "DELETE", query: [], body: JSONEncoder().encode(body), retryUnauthorized: false)
    }

    struct Download: Sendable {
        let data: Data
        let filename: String
    }

    func download(_ path: String) async throws -> Download {
        let (data, response) = try await validated(path: path, method: "GET", query: [], body: nil)
        let header = response.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        let supplied = header.components(separatedBy: "filename=").dropFirst().first?
            .trimmingCharacters(in: CharacterSet(charactersIn: "\" "))
        // Never let a server-supplied filename select a directory.
        let filename = supplied.map { URL(fileURLWithPath: $0).lastPathComponent } ?? "autocoach-export.json"
        return Download(data: data, filename: filename.isEmpty ? "autocoach-export.json" : filename)
    }

    // MARK: - Core

    /// One request, with a single 401 → refresh → retry cycle baked in.
    private func send<T: Decodable & Sendable>(
        path: String,
        method: String,
        query: [URLQueryItem],
        body: Data?,
        retryUnauthorized: Bool = true
    ) async throws -> T {
        let (data, _) = try await validated(path: path, method: method, query: query, body: body, retryUnauthorized: retryUnauthorized)
        if data.isEmpty {
            throw APIError.decoding("Empty response body")
        }
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw APIError.decoding("Could not decode response: \(error.localizedDescription)")
        }
    }

    /// Performs the request and validates the status, returning the raw body without
    /// decoding it. Shared by `send` (which decodes) and `delete` (which must not,
    /// because a 204 carries no body at all).
    private func validated(
        path: String,
        method: String,
        query: [URLQueryItem],
        body: Data?,
        retryUnauthorized: Bool = true
    ) async throws -> (Data, HTTPURLResponse) {
        var refreshed = false
        var requestUserID: String?
        while true {
            let (data, response, userID): (Data, URLResponse, String?)
            do {
                (data, response, userID) = try await perform(path: path, method: method, query: query, body: body)
            } catch let err as APIError {
                // `perform` raises typed errors of its own (e.g. `.configMissing`
                // for an unbuildable URL). Blanket-wrapping them in `.network`
                // told the user "check your connection" for a config bug.
                throw err
            } catch let err as URLError {
                throw APIError.network(err.localizedDescription)
            } catch {
                throw APIError.network(error.localizedDescription)
            }
            requestUserID = requestUserID ?? userID

            // A non-HTTP `URLResponse` is reachable (custom URL protocols, some
            // proxy failures). Force-casting crashed the app; report it instead.
            guard let http = response as? HTTPURLResponse else {
                throw APIError.network("Server returned a non-HTTP response.")
            }

            if http.statusCode == 401 {
                // A reply for A must never refresh or close B's newer sign-in.
                let currentUserID = supabase.auth.currentUser?.id.uuidString.lowercased()
                if currentUserID != nil, currentUserID != requestUserID { throw APIError.unauthorized }
                if retryUnauthorized, !refreshed {
                    refreshed = true
                    // Defense in depth: the SDK refreshes automatically, but a
                    // backend 401 means our JWT was rejected — force one refresh
                    // and retry the *same* request once.
                    _ = try? await supabase.auth.refreshSession()
                    if let current = supabase.auth.currentUser?.id.uuidString.lowercased(), current != requestUserID {
                        throw APIError.unauthorized
                    }
                    continue
                }
                // Still 401 after refresh — give up and route to login.
                if retryUnauthorized {
                    let closed: Bool
                    if let requestUserID, let auth { closed = await auth.accountRequestRefused(userID: requestUserID) }
                    else { closed = false }
                    let current = supabase.auth.currentUser?.id.uuidString.lowercased()
                    if !closed, current == nil || current == requestUserID { try? await supabase.auth.signOut() }
                }
                throw APIError.unauthorized
            }

            guard (200..<300).contains(http.statusCode) else {
                throw APIErrorDecoder.decode(status: http.statusCode, body: data)
            }

            if let userID { await auth?.accountRequestSucceeded(userID: userID) }

            return (data, http)
        }
    }

    /// Build + fire one URLRequest with the bearer attached.
    private func perform(
        path: String,
        method: String,
        query: [URLQueryItem],
        body: Data?
    ) async throws -> (Data, URLResponse, String?) {
        var components = URLComponents()
        components.scheme = baseURL.scheme
        components.host = baseURL.host
        components.port = baseURL.port
        // baseURL may carry a path (e.g. trailing component); join safely.
        let base = baseURL.path.hasSuffix("/") ? String(baseURL.path.dropLast()) : baseURL.path
        components.path = base + path
        if !query.isEmpty { components.queryItems = query }

        guard let url = components.url else {
            throw APIError.configMissing("Invalid backend URL")
        }

        var request = URLRequest(url: url)
        request.httpMethod = method
        let isAccountDeletion = method == "DELETE" && path == "/me"
        let isQuizStart = method == "POST" && path == "/quiz/sessions/"
        request.timeoutInterval = isAccountDeletion ? 30 : (isQuizStart ? 90 : 15)
        if body != nil {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = body
        }

        // Attach bearer from the live session (SDK refreshes if expired).
        let userID: String?
        if let session = try? await supabase.auth.session {
            request.setValue("Bearer \(session.accessToken)", forHTTPHeaderField: "Authorization")
            userID = session.user.id.uuidString.lowercased()
        } else { userID = nil }

        let networkSession = isAccountDeletion ? accountDeletionSession : (isQuizStart ? quizStartSession : session)
        let (data, response) = try await networkSession.data(for: request)
        return (data, response, userID)
    }
}
