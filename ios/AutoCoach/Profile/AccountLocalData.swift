import Foundation

/// One boundary for the device data that must go with a closed account.
@MainActor
struct AccountLocalData {
    var store: AppGroupStore = .shared
    var balances: UserDefaults = ProfileAppGroup.defaults
    var preferences: UserDefaults = .standard
    var consent: UploadConsent = .init()
    var cancelReminders: @MainActor () async -> Void = { await StudyReminderScheduler.cancelAll() }

    func clearCaches(userID: String?) {
        consent.requireAgain(for: userID)
        store.remove(TodayModel.snapshotFileName)
        store.remove(StreakStore.fileName)
        store.remove(CreditsStore.fileName)
        ProfileBalanceCache.clear(in: balances)
        ProfileSettingsStore.disableReminder(in: preferences)
    }
}
