# AutoCoach iOS M3 — Handover & QA checklist

**Branch:** `feat/ios-m3` (18 commits on top of `dev` @ `937c6e0`) · **Date:** 2026-07-27
**Not merged to `dev`. Nothing pushed.** Built by a 6-agent Herdr run (`20260727-2005-49`).

App went from **15 Swift files / 2,159 lines** to **51 files / 10,504 lines**.

---

## What changed, in one line

A brand-new user can now sign up, onboard, upload a document, see their concept mastery and
their due-review queue, and spend their XP — **none of which was possible before this branch.**
Before it, the native app had no signup and no upload, so a fresh account was a dead end.

---

## Verified vs unverified — read this before testing

**Verified by me, not by the agents that wrote it:**
- `xcodebuild … -destination 'iPhone 17 Pro' build` → **BUILD SUCCEEDED**, zero errors, at every
  integration point (7 separate builds).
- App **installs and launches** on the simulator with no crash and a clean system log.
- The Welcome screen renders correctly — fonts, cream ground, emerald ticks, zero radii, hard
  shadow (screenshotted).
- The Apple button's corner radius — the lane claimed it was square, the screenshot showed it
  was not, and it is now genuinely square via `ASAuthorizationAppleIDButton.cornerRadius`.

**NOT verified — the honest boundary:**
Everything past the Welcome screen needs a real signed-in Supabase session, and exercising the
quiz path spends Kimi/OpenAI tokens. Per the standing rule about paid APIs, no agent ran a live
flow and neither did I. **So every screen below is compile-and-reason correct, not proven.**
That is what the QA pass is for.

---

## QA checklist

Run on a real device or simulator with a real account. `⚠` marks the ones I consider most
likely to break, with the reason.

### Auth
- [ ] Fresh install → Welcome renders, not Login
- [ ] **Email confirmation is ON** (#88). Dashboard 2026-07-29; re-checked live 2026-12-01:
      `GET https://mzvpuuadfyspnkospztm.supabase.co/auth/v1/settings` with the publishable key
      returns `"mailer_autoconfirm": false` (and `"phone_autoconfirm": false`). Re-run that one
      request to re-check; no dashboard needed. So the check-your-inbox state is the live path.
- [ ] Continue with email → Signup → a genuinely new address → "Confirm your email" with the
      address echoed and a joined 3-step list (1/3 done) → Resend works → open the link → back
      in the app tap **I've confirmed, continue** → lands in onboarding. Tapping it before
      opening the link shows "Not confirmed yet", never a raw error. While it is checking, back,
      swipe-back and both exits are held, and it signs in with the password that was submitted,
      not whatever is in the field now.
- [ ] ⚠ Signing up with an **existing** email offers "Sign in instead". With both confirm-email and
      confirm-phone on (above), Supabase returns an obfuscated user with an **empty `identities`
      array** and sends no email (Supabase docs, Identity Linking FAQ and `signUp` reference);
      with either off it returns `user_already_exists`. `AuthStore.signUp` maps both to "Sign in
      instead".
- **Driven live against the real project 2026-12-01 (API level, the same calls the app makes),
  one fresh address:** signup → no session, 1 identity, confirmation email sent
  (→ check-your-inbox) · sign-in before the link → `email_not_confirmed` (→ "Not confirmed yet")
  · Resend at once → 429 `over_email_send_rate_limit` (→ "wait a minute"), after 60 s → 200 ·
  open the link → 303 · sign-in → session (→ onboarding) · same address again → no session,
  `identities: []` (→ "Sign in instead").
- **Tapped through in the app UI 2026-12-03** (simulator build of this branch, XCUITest driving
  the real screens against the live project; `mailer_autoconfirm: false` re-read first): an
  existing address shows "That email already has an account." and **Sign in instead** opens
  sign-in · a fresh address lands on "Confirm your email" with the address echoed and 1/3 done ·
  **I've confirmed, continue** before the link shows "Not confirmed yet" · after the link, the
  same button lands on onboarding ("What are you studying?"). Expect iOS's own "Use Strong
  Password?" sheet on the password field and "Save Password?" after Create account; both are
  the system's and close with one tap. The test harness was throwaway and is not committed.
- [ ] **The confirmation link lands on a web page that sends you back to the app**
      (`/auth/confirmed` on the web app, #88 review). The app passes it as the redirect on
      sign-up and on Resend (`AppConfig.emailConfirmedURL`). Probed 2026-12-03:
      `/auth/v1/verify?redirect_to=` with the Vercel URL redirects there, an unlisted host falls
      back to the Site URL (still the Railway API, so web sign-ups without a redirect land there).
      The page never says "Email confirmed": anyone can craft its URL, so without an error it
      says "Go back to AutoCoach" (the app only signs in once Supabase accepts the password for a
      confirmed address); an `otp_expired` error shows "This link has expired", any other error
      "We couldn't confirm your email", both pointing to sign-in and its Resend. Copy is fixed,
      never text from the URL.
- [ ] **The redirect's secrets are gone before any app script runs.** A resent link arrives as
      `#access_token=…&refresh_token=…`, a sign-up link as `?code=`. The root layout's Supabase
      client and PostHog both start before the page component, so a `beforeInteractive` script
      (`CONFIRMATION_URL_SCRUB_SCRIPT`, executed as shipped by the unit tests) rewrites the URL
      to `/auth/confirmed` or `/auth/confirmed?outcome=expired|failed` first. Checked 2026-12-06
      on a production build in headless Chromium: the scrub is the first `replaceState` on all
      three link shapes, no request carried a token or code, the old build showed "Email
      confirmed" for both success shapes.
- [ ] ⚠ **Release order: deploy the web app before shipping this iOS build.** Until the page is
      on Vercel the link lands on a 404 there (the address is still confirmed; Supabase confirms
      before redirecting, and the app still signs in on return). Check
      `curl -sI https://autocoach-rho.vercel.app/auth/confirmed` → 200 before a TestFlight upload.
- [ ] **Sign-in offers Resend for an unconfirmed address** (#88 review). A relaunch drops the
      check-your-inbox screen, and the page sends expired and failed links to sign in. Sign-in
      with a confirmed-pending address and the right password now shows "Your email isn't
      confirmed yet", the address, and **Resend confirmation** (same row and outcomes as the
      inbox screen); a wrong password stays a plain error. Unit-tested (`LoginFlowTests`, red
      when `email_not_confirmed` is a plain error); not yet tapped through on a live account.
- [ ] Coming back to the app (from Mail or that page) re-checks on its own: confirmed → the
      steps show 3/3 and it goes to onboarding; not confirmed → nothing shown. Resend's result
      belongs to the address it was sent for, so switching address never shows an old result.
- [ ] ⚠ **Still owed: Resend tapped in the app, through the deployed page, to onboarding.** Needs
      the web app deployed (above) and one fresh address whose inbox someone can open. Steps:
      sign up → Resend → open the newest email's link → page says "Go back to AutoCoach" with a
      clean URL → back in the app it lands on onboarding.
- [ ] ⚠ **Resend delivered end to end at the API level** (2026-12-07, one fresh address,
      the app's exact calls: PKCE sign-up with the `/auth/confirmed` redirect, then
      `resend(type: signup)` with the same redirect): Resend at 16 s → 429, at 3 min → 200 and
      `confirmation_sent_at` moved · the resent link → 303 to
      `/auth/confirmed#access_token=…&type=signup` (Supabase issues resent links without PKCE,
      so no `?code=`) · `email_confirmed_at` set. Not yet
      tapped in the app UI: the Resend button only calls that same SDK method, and its four
      outcomes are unit-tested. Resend answers 200 even for an unknown address, so check
      `auth.users` before treating a 200 as proof.
- [ ] Leaving the screen mid-request is held from the tap itself: Create account, Continue and
      the return-to-app check mark the screen busy before their task starts (unit-tested with no
      `await` in between). Sign-in now does the same (`LoginFlow.startSignIn`).
- [ ] ⚠ **Sign in with Apple needs two console changes nobody has made** (see Blockers). Until
      then it will fail. This is config, not code.
- [ ] Forgot password sends a real reset email
- [ ] Wrong password shows an inline message, never a raw error string

### Onboarding
- [ ] All 4 steps → completes → never shows again on relaunch
- [ ] **Skip every step** → still completes, never blocks
- [ ] Kill the app mid-flow → resumes on the same step
- [ ] Notification permission is asked only *after* the step-4 time choice, never at launch
- [ ] ⚠ A returning user is never trapped in onboarding. The probe **fails open** — a network
      blip routes into the app instead of into onboarding. There is currently **no way back into
      the flow** if that happens; Settings needs a "redo onboarding" entry.

### Upload
- [ ] Files → pick a real PDF → progress bar moves with actual bytes → registers → processing →
      ready → quizzable
- [ ] ⚠ Background the app mid-upload → no corrupt state; either resumes or fails with a retry
- [ ] A >20 MB file is refused with the real size shown
- [ ] Non-PDF/PPTX files cannot be picked at all
- [ ] ⚠ With 2 documents already present, a third upload shows the credits framing **and an
      inline delete**, never a raw 429

### Today
- [ ] Due count matches what the backend returns
- [ ] Start review → session begins and **does not consume a daily credit** (this is the whole
      point of the screen — verify the credit count is unchanged afterwards)
- [ ] Zero due renders "Nothing due. You're ahead." with a working Study-anyway → Library
- [ ] ⚠ Weakest-concept tap starts a session actually focused on that concept
- [ ] ⚠ Streak survives a date rollover and a timezone change. It is **device-local** — see
      Known limitations.
- [ ] ⚠ The "continue in progress" card finds a resumable session. `GET /documents/` exposes only
      the latest session id per document and no status, so it is found by probing — it can miss.

### Library / Document detail
- [ ] Rows show real mastery %, concept counts and a status that moves `processing → ready` on
      its own without a manual refresh
- [ ] Row tap opens the detail screen (it used to start a quiz immediately)
- [ ] Activation checklist shows on a new account and disappears for good after all three
- [ ] Swipe-to-delete confirms first, then really deletes
- [ ] Concepts are sorted **weakest first**, with importance dots and core badges
- [ ] Selecting up to 3 concepts and starting a quiz genuinely focuses on them; a 4th is refused
      with an explanation
- [ ] ⚠ Hitting the daily quota opens the credits sheet — **never** an alert

### Profile / Settings / Credits
- [ ] Email, aggregate mastery and XP are real
- [ ] ⚠ Redeem 100 XP → credit granted, balance updates. 409 retries once silently.
- [ ] Reset countdown is sane (client-computed from midnight UTC — there is no endpoint)
- [ ] Reminder time/days schedules a real local notification; denying permission does not break
      the screen
- [ ] Sign out confirms, then genuinely clears the session
- [ ] Terms and Privacy render natively in-app (App Store review will look for this)

### Design system (spot-check any 3 screens)
- [ ] No rounded corners anywhere except the `StatusPill` dot
- [ ] Hard offset shadow appears on **one** CTA per screen, nowhere else
- [ ] No coloured status dots — states are shapes; the only colour is a genuine failure
- [ ] No text smaller than ~13pt
- [ ] Reduce Motion on → nothing animates
- [ ] Dynamic Type at the largest setting → nothing clips

---

## Blockers needing you (config, not code)

1. **Sign in with Apple will not work until:**
   - Sign in with Apple is enabled on the `com.padzy.autocoach` **App ID** in the Apple Developer
     portal, and
   - the Apple provider is enabled in the **Supabase dashboard** with the bundle ID
     `com.padzy.autocoach` listed under *Client IDs*. The native flow uses
     `signInWithIdToken`, so a Services ID and generated client secret are **only** needed if a
     web OAuth flow is added later — not for the iOS app.
2. **App Group / Keychain access group are declared but inert on this build.** `DEVELOPMENT_TEAM`
   is unset, so the entitlement is stripped and the container falls back to local storage. Chosen
   identifiers — `group.com.padzy.autocoach` and `$(AppIdentifierPrefix)com.padzy.autocoach` —
   need registering. Worth renaming *now* if you want different ones, before the widget and share
   extension exist.
3. ~~Is email confirmation ON in the Supabase project?~~ **It is ON** (#88): dashboard 2026-07-29,
   re-checked live 2026-12-01 (`mailer_autoconfirm: false`, request in the Auth checklist). The
   check-your-inbox screen now resolves itself with **I've confirmed, continue** (signs in with the
   address and password frozen at submission). New and duplicate signup were driven live
   2026-12-01 (Auth checklist). If you later want the link itself to open the app, that needs a
   URL scheme, `redirectTo` on sign-up and the scheme added to Supabase's allowed redirect URLs.

---

## Known limitations (deliberate, not bugs)

- **The streak is device-local** and dies on reinstall or device change. No endpoint exposes
  per-day activity. Settings says so on screen. Your call, taken this session.
- **The credits count is a device-local estimate**, labelled as such — credits spent on the web or
  another device are invisible, because nothing exposes `user_daily_usage`.
- **Streak records on session *start*, not completion** — starting and immediately quitting still
  counts. The quiz surface belongs to another lane; a start is the only signal Today can see.
- **XP and credits have no GET endpoint** — both are cached client-side and refreshed
  opportunistically.

---

## Deferred (unchanged from PRD §9 — all need the backend unfrozen)

Subscription entitlements · durable cross-device streak · fast recall mode · source-chunk citation
under answers · YouTube/audio ingest · Quizlet/Anki import · audio mode · social · time-series
stats · server push.

**Still to build client-side (Phase 3 + 4, not started):** SessionConfigSheet, quiz/results
polish, haptics, session resume, camera scan, widget, Live Activity, Share Extension, App Intents.

### Camera scan (#68) — resolved without a spike
A raw VisionKit scan produces an **image-only PDF**, so backend extraction would find no text and
the document would silently ingest as zero chunks. It does **not** need backend OCR: run
`VNRecognizeTextRequest` on-device (free, no network) and embed the result as an invisible text
layer, which the existing PDF extractor then reads normally. Gate it on `chunk_count > 0` after
register, and block upload client-side if Vision recognises almost no text — otherwise a dead file
burns one of the user's two document slots. Full detail in PRD §12.1.

---

## Two defects I fixed that the agents got wrong

Recorded because both are the kind of thing that survives a "looks fine" review:

1. **The Apple button was still round.** The lane squared it by painting a rectangle *behind*
   `SignInWithAppleButton`, but the button draws its own rounded fill on top. It reported the
   criterion as met. The screenshot disproved it.
2. **Profile would have shown a zero streak forever.** Today persists a `StreakState` as JSON in
   the App Group container; Profile was probing for UserDefaults keys that never existed. Both
   lanes passed their own acceptance criteria — the bug only existed *between* them, and it would
   have read as "the user hasn't studied" rather than as a fault.
