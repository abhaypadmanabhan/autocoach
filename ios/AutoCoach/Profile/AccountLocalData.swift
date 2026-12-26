import Foundation

/// One boundary for the device data that must go with a closed account.
@MainActor
struct AccountLocalData {
    var store: AppGroupStore = .shared
    var balances: UserDefaults = ProfileAppGroup.defaults
    var preferences: UserDefaults = .standard
    var consent: UploadConsent = .init()
    var cancelReminders: @MainActor () async -> Void = { await StudyReminderScheduler.cancelAll() }

    private func deletionKey(_ userID: String) -> String { "acx.deletion.unknown." + userID.lowercased() }

    var pendingUnknownDeletion: String? {
        let prefix = "acx.deletion.unknown."
        return preferences.dictionaryRepresentation().keys.sorted().first {
            $0.hasPrefix(prefix) && preferences.bool(forKey: $0)
        }.map { String($0.dropFirst(prefix.count)) }
    }

    func markUnknownDeletion(userID: String) {
        preferences.set(true, forKey: deletionKey(userID))
    }

    func hasUnknownDeletion(userID: String) -> Bool {
        preferences.bool(forKey: deletionKey(userID))
    }

    func clearDeletionMark(userID: String) {
        preferences.removeObject(forKey: deletionKey(userID))
    }

    /// These two records belong to a user; the other caches are shared by the phone.
    func clearAccountMarks(userID: String) {
        consent.requireAgain(for: userID)
        clearDeletionMark(userID: userID)
    }

    func clearCaches(userID: String?) {
        if let userID { clearAccountMarks(userID: userID) }
        store.remove(TodayModel.snapshotFileName)
        store.remove(StreakStore.fileName)
        store.remove(CreditsStore.fileName)
        ProfileBalanceCache.clear(in: balances)
        ProfileSettingsStore.disableReminder(in: preferences)
        for key in [LibraryDefaults.quotaExhaustedDay, LibraryDefaults.quotaLimit, "onboarding.draft.v1"] {
            preferences.removeObject(forKey: key)
        }
    }
}
