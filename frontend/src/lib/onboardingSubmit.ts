export const ONBOARDING_SAVE_ERROR = "We couldn't save your answers. Try again.";

export async function submitOnboarding(deps: {
  save: () => Promise<unknown>;
  setError: (message: string | null) => void;
  afterSave: () => Promise<void> | void;
  navigate: () => void;
}) {
  deps.setError(null);
  try {
    await deps.save();
  } catch (err) {
    deps.setError(ONBOARDING_SAVE_ERROR);
    console.error("Failed to save onboarding:", err);
    return;
  }

  try {
    await deps.afterSave();
  } catch (err) {
    console.error("Failed to track onboarding completion:", err);
  }
  deps.navigate();
}
