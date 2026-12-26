import SwiftUI
import Supabase
import UniformTypeIdentifiers

/// Files-path upload sheet (PRD §5.7). Camera scan is Phase 3 — not here.
///
/// Present as `.sheet`. Requires the authenticated ``SupabaseClient`` (same
/// instance as ``AuthStore``); the API client authorises each upload grant.
struct UploadSheet: View {
    let onDocumentReady: (String) -> Void

    @State private var controller: DocumentUploadController
    @State private var showImporter = false
    @State private var showPrivacy = false
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase

    init(
        api: APIClient,
        supabase: SupabaseClient,
        onDocumentReady: @escaping (String) -> Void
    ) {
        self.init(controller: DocumentUploadController(api: api, supabase: supabase),
                  onDocumentReady: onDocumentReady)
    }

    init(controller: DocumentUploadController, onDocumentReady: @escaping (String) -> Void) {
        self.onDocumentReady = onDocumentReady
        _controller = State(initialValue: controller)
    }

    var body: some View {
        ZStack {
            GroundBackground()

            VStack(alignment: .leading, spacing: 0) {
                header
                Hairline()
                ScrollView {
                    content.frame(maxWidth: .infinity, alignment: .topLeading)
                }
            }

        }
        .sheet(isPresented: $showPrivacy) {
            NavigationStack {
                PrivacyView()
                    .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { showPrivacy = false } } }
            }
        }
        .fileImporter(
            isPresented: $showImporter,
            allowedContentTypes: DocumentUploadController.allowedContentTypes,
            allowsMultipleSelection: false
        ) { result in
            switch result {
            case .success(let urls):
                guard let url = urls.first else { return }
                controller.start(with: url)
            case .failure(let error):
                if (error as NSError).code != NSUserCancelledError {
                    controller.fileImportFailed()
                }
            }
        }
        .onChange(of: scenePhase) { _, newPhase in
            controller.noteScenePhase(newPhase)
        }
        .onChange(of: controller.phase) { _, newPhase in
            if newPhase == .ready, let id = controller.readyDocumentID {
                onDocumentReady(id)
            }
        }
        .onDisappear {
            // Leaving the sheet cancels in-flight work cleanly (no corrupt ready).
            if controller.phase != .ready {
                controller.cancelInFlight()
            }
        }
    }

    // MARK: - Sections

    private var isUploading: Bool {
        controller.phase == .uploading
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline) {
            Text("Add a document")
                .font(.title2.weight(.semibold))
                .foregroundStyle(ACXColor.ink)
            Spacer(minLength: 12)
            Button {
                if isUploading {
                    controller.resetToPicking()
                } else {
                    dismiss()
                }
            } label: {
                Text(isUploading ? "Cancel upload" : "Close")
                    .font(.body.weight(.semibold))
                    .foregroundStyle(ACXColor.ink)
                    .frame(minWidth: 44, minHeight: 44)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(isUploading ? "Cancel upload" : "Close upload")
        }
        .padding(.horizontal, 20)
        .padding(.top, 20)
        .padding(.bottom, 14)
    }

    @ViewBuilder
    private var content: some View {
        switch controller.phase {
        case .consent:
            consentBody
        case .picking:
            pickingBody
        case .uploading:
            progressBody(
                status: StatusPill("Uploading", state: .processing),
                caption: controller.pickedFilename ?? "Uploading…"
            )
        case .registering:
            progressBody(
                status: StatusPill("Registering", state: .processing),
                caption: "Registering with AutoCoach…"
            )
        case .processing:
            progressBody(
                status: StatusPill("Processing", state: .processing),
                caption: "Reading your document. This takes about a minute."
            )
        case .ready:
            readyBody
        case .failed:
            failedBody
        }
    }

    private var consentBody: some View {
        VStack(alignment: .leading, spacing: 20) {
            Text("Before you upload")
                .font(.title2.weight(.semibold))
                .foregroundStyle(ACXColor.ink)
            Text(controller.failure?.message ?? "AutoCoach sends your file to outside AI companies to make questions. They may not train on it.")
                .font(.body)
                .foregroundStyle(ACXColor.ink)
                .fixedSize(horizontal: false, vertical: true)
            Button("Read the privacy policy") { showPrivacy = true }
                .font(.body)
                .frame(minHeight: 44)
            Button("Agree and continue") { controller.agreeToUpload() }
                .buttonStyle(PrimaryButtonStyle())
            Button("Go back") { dismiss() }
                .buttonStyle(GhostButtonStyle())
        }
        .padding(20)
    }

    private var pickingBody: some View {
        VStack(alignment: .leading, spacing: 20) {
            EmptyState(
                kicker: "From files",
                message: "Choose a PDF or PPTX from your device. AutoCoach will extract the concepts and make them quizzable.",
                messageColor: ACXColor.ink,
                showsCrosshair: true
            )

            Button("Choose file") {
                showImporter = true
            }
            .buttonStyle(PrimaryButtonStyle())
            .accessibilityLabel("Choose a PDF or PPTX file")

            Text("PDF · PPTX · max 20 MB")
                .font(.callout)
                .foregroundStyle(ACXColor.muted)
        }
        .padding(20)
    }

    private func progressBody(
        status: StatusPill,
        caption: String
    ) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            status
            Text(caption)
                .font(.body)
                .foregroundStyle(ACXColor.ink)
                .fixedSize(horizontal: false, vertical: true)

            ProgressHairline()
        }
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
    }

    private var readyBody: some View {
        VStack(alignment: .leading, spacing: 16) {
            StatusPill("Ready", state: .ready)
            Text(controller.pickedFilename ?? "Document ready")
                .font(.body)
                .foregroundStyle(ACXColor.ink)

            Button("Done") {
                dismiss()
            }
            .buttonStyle(PrimaryButtonStyle())
            .accessibilityLabel("Done")
        }
        .padding(20)
    }

    @ViewBuilder
    private var failedBody: some View {
        let failure = controller.failure ?? .generic
        VStack(alignment: .leading, spacing: 16) {
            Label(failure.title, systemImage: failure == .processingTimedOut ? "clock" : "exclamationmark.triangle")
                .font(.headline)
                .foregroundStyle(failure == .processingTimedOut ? ACXColor.ink : ACXColor.error)
            Text(failure.message)
                .font(.body)
                .foregroundStyle(ACXColor.ink)
                .fixedSize(horizontal: false, vertical: true)

            if case .oversized = failure, let bytes = controller.oversizedDisplayBytes {
                Text(Self.formatBytes(bytes))
                    .font(.callout)
                    .foregroundStyle(ACXColor.ink)
                    .monospacedDigit()
                    .accessibilityLabel("File size \(Self.formatBytes(bytes))")
            }

            if failure == .registrationUncertain {
                Button("Open Library") { dismiss() }
                    .buttonStyle(PrimaryButtonStyle())
            } else {
                Button(failure == .registrationRetryable ? "Try again" : failure == .processingTimedOut ? "Check status" : "Choose another file") {
                    controller.retry()
                }
                .buttonStyle(PrimaryButtonStyle())
            }
        }
        .padding(20)
    }

    private static func formatBytes(_ bytes: Int) -> String {
        let mb = Double(bytes) / (1024.0 * 1024.0)
        return String(format: "%.1f MB", mb)
    }
}

#Preview("UploadSheet") {
    // Preview shell — real wiring passes the live APIClient + SupabaseClient.
    Text("UploadSheet requires live APIClient + SupabaseClient")
        .font(ACXFont.mono(12))
        .padding(24)
        .background(GroundBackground())
}
