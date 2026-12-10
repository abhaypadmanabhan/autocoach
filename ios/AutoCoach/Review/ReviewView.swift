import SwiftUI

/// The Review tab: every concept due today from `GET /review/today`, and one
/// primary action that starts a quota-free **review** session.
///
/// Today shows the due *count* and the three weakest concepts; this tab is the
/// whole queue, so a user can see what the review will cover before starting it.
///
/// Mounted by the app shell as `ReviewView(api:onOpenLibrary:)`.
struct ReviewView: View {
    let api: APIClient
    /// Switches the shell to the Library tab (the empty state's next action).
    let onOpenLibrary: () -> Void

    @State private var model: ReviewModel?

    var body: some View {
        Group {
            if let model {
                ReviewContent(model: model, onOpenLibrary: onOpenLibrary)
            } else {
                ReviewLoadingPanel()
                    .padding(.horizontal, 20)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                    .background(GroundBackground())
            }
        }
        .task {
            if model == nil { model = ReviewModel(api: api, reachability: NetworkReachability()) }
            await model?.load()
        }
    }
}

private struct ReviewContent: View {
    @Bindable var model: ReviewModel
    let onOpenLibrary: () -> Void

    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                header

                switch model.phase {
                case .loading:
                    ReviewLoadingPanel()
                case .failed(let message):
                    ReviewStatePanel(
                        title: "Couldn't load your review",
                        message: message,
                        isError: true
                    ) { Task { await model.load() } }
                case .offline:
                    ReviewStatePanel(
                        title: "Offline",
                        message: "No connection. Reconnect and try again to load what's due.",
                        isError: false
                    ) { Task { await model.load() } }
                case .ready:
                    readyBlocks
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 12)
            .padding(.bottom, 40)
        }
        .scrollContentBackground(.hidden)
        .background(GroundBackground())
        // The one action is pinned last on screen and always in reach; the
        // queue scrolls above it, weakest first.
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if model.phase == .ready, !model.concepts.isEmpty { startBar }
        }
        .toolbar(.hidden, for: .navigationBar)
        .refreshable { await model.load() }
        .acxToast($model.toast)
        .fullScreenCover(isPresented: $model.showQuiz) {
            if let engine = model.presentedEngine {
                QuizSessionView(
                    engine: engine,
                    api: model.api,
                    documentTitle: "Review",
                    onClose: { model.quizDismissed() }
                )
            }
        }
        .onChange(of: model.showQuiz) { _, presented in
            if !presented {
                model.quizDismissed()
                Task { await model.load() }
            }
        }
        .onChange(of: scenePhase) { _, phase in
            guard phase == .active else { return }
            Task { await model.load() }
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                ScreenTitle("Review", subtitle: subtitle)
                Spacer(minLength: 12)
                // A visible refresh control alongside pull-to-refresh, so the
                // reload is reachable without a drag gesture (VoiceOver, Switch
                // Control). Only over a loaded queue: the error and offline
                // panels carry their own Retry, and one action gets one control.
                if model.phase == .ready { refreshButton }
            }
            Hairline()
        }
    }

    private var refreshButton: some View {
        Button {
            Task { await model.load() }
        } label: {
            Image(systemName: "arrow.clockwise")
                .font(.system(size: 17, weight: .semibold))
                .foregroundStyle(ACXColor.ink)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Refresh")
    }

    private var subtitle: String? {
        guard model.phase == .ready else { return nil }
        let count = model.dueCount
        return count == 1 ? "1 concept due today" : "\(count) concepts due today"
    }

    @ViewBuilder
    private var readyBlocks: some View {
        if model.concepts.isEmpty {
            EmptyState(
                kicker: "Nothing due",
                message: "You're ahead. Concepts come back here as they start to fade. Study a document now to add to the queue.",
                actionLabel: "Open library",
                action: onOpenLibrary
            )
        } else {
            DueConceptList(concepts: model.concepts)
        }
    }

    private var startBar: some View {
        VStack(alignment: .leading, spacing: 10) {
            Button {
                Task { await model.startReview() }
            } label: {
                Text(model.isStarting ? "Starting…" : "Start review")
            }
            .buttonStyle(PrimaryButtonStyle())
            .disabled(model.isStarting)
            // The hard shadow renders 4pt beyond the button.
            .padding(.trailing, 4)
            .padding(.bottom, 4)

            Text("Review sessions don’t use credits")
                .font(ACXFont.body(15))
                .foregroundStyle(ACXColor.muted)
        }
        .padding(.horizontal, 20)
        .padding(.top, 16)
        .padding(.bottom, 12)
        .background(GroundBackground())
        .overlay(alignment: .top) { Hairline() }
    }
}

/// The due queue, lowest mastery first. Rows are information, not buttons: the
/// one action on this screen is the pinned Start review.
struct DueConceptList: View {
    let concepts: [DueConcept]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Hairline()
            ForEach(concepts) { concept in
                VStack(alignment: .leading, spacing: 8) {
                    Text(concept.name)
                        .font(ACXFont.body(16))
                        .foregroundStyle(ACXColor.ink)
                        .fixedSize(horizontal: false, vertical: true)
                    MasteryBar(percent: concept.mastery_percent, label: "Mastery")
                }
                .padding(.vertical, 14)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(concept.name)
                .accessibilityValue("Mastery \(concept.mastery_percent) percent")
                Hairline()
            }
        }
    }
}

private struct ReviewLoadingPanel: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            SectionLabel("Loading your review")
            ProgressHairline()
            Text("Checking what's due.")
                .font(ACXFont.body(15))
                .foregroundStyle(ACXColor.muted)
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(Rectangle().stroke(ACXColor.ink, lineWidth: 2))
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.updatesFrequently)
    }
}

/// Offline and error share one panel; only the error is coloured.
private struct ReviewStatePanel: View {
    let title: String
    let message: String
    let isError: Bool
    let onRetry: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                StatusMark(isError ? .failed : .pending)
                Text(title)
                    .font(ACXFont.bodySemibold(15))
                    .foregroundStyle(isError ? ACXColor.error : ACXColor.ink)
            }
            Text(message)
                .font(ACXFont.body(15))
                .foregroundStyle(isError ? ACXColor.ink : ACXColor.muted)
                .fixedSize(horizontal: false, vertical: true)
            Button("Retry", action: onRetry)
                .buttonStyle(GhostButtonStyle())
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(Rectangle().stroke(ACXColor.ink, lineWidth: 2))
        .accessibilityElement(children: .contain)
    }
}

#Preview("Review — due") {
    ScrollView {
        DueConceptList(concepts: [
            DueConcept(id: "c1", name: "Consistent hashing", document_id: "d1", mastery_score: 0.18, mastery_percent: 18),
            DueConcept(id: "c2", name: "Write-ahead logging", document_id: "d1", mastery_score: 0.41, mastery_percent: 41),
        ])
        .padding(20)
    }
    .background(GroundBackground())
}
