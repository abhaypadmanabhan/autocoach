import type { SignupFormData } from "./validation/auth";

interface SignUpClient {
  auth: {
    signUp: (input: {
      email: string;
      password: string;
      options: { data: Record<string, unknown> };
    }) => Promise<{
      data: { user: { identities?: unknown[] } | null };
      error: { code?: string; message: string } | null;
    }>;
  };
}

type SignUpResult = { kind: "created" } | { kind: "exists" } | { kind: "failed"; message: string };

/** Create the account. The form only validates once the age box is ticked, so the age is confirmed now. */
export async function createAccount(client: SignUpClient, form: SignupFormData): Promise<SignUpResult> {
  const { data, error } = await client.auth.signUp({
    email: form.email,
    password: form.password,
    options: {
      data: {
        full_name: form.name,
        age_confirmed_18: true,
        age_confirmed_at: new Date().toISOString(),
      },
    },
  });
  // With email confirmation on, Supabase reports an address that already has an account
  // as a user with no identities and no error. With it off, as an error.
  if (error?.code === "user_already_exists" || (!error && data.user?.identities?.length === 0)) {
    return { kind: "exists" };
  }
  return error ? { kind: "failed", message: error.message } : { kind: "created" };
}
