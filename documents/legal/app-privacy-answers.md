# App Store Connect — App Privacy answer sheet

Read this straight into the App Privacy questionnaire in App Store Connect
(App → App Privacy → Get Started). Every answer below is derived from a codebase audit,
not a guess; the "evidence" column says where it comes from so you can re-verify.

Keep in sync with `frontend/ios/ios/PrivacyInfo.xcprivacy` — the manifest and this
questionnaire must agree, and Apple compares them.

**Status: complete for the current build**, including IAP — StoreKit shipped and
**Purchases → Purchase History** is now the tenth data type (added 2026-08-14; §6's trigger
had fired but was never applied, so this sheet and the manifest both understated collection
by one type for a week).

---

## 1. First question: "Do you or your third-party partners collect data from this app?"

**Yes.**

## 2. Second question: "Do you use data for tracking?"

**No.**

Evidence: no `IDFA` / `ASIdentifierManager` / `AppTrackingTransparency` anywhere, and no
advertising or attribution SDK. `Package.resolved` has **nine** pins — sentry-cocoa plus the
GoogleSignIn dependency tree (googlesignin-ios, appauth-ios, gtmappauth, gtm-session-fetcher,
googleutilities, app-check, promises, interop-ios-for-google-sdks). None of the nine is an
ad or attribution SDK and all ship their own manifests, so the answer is unchanged.
*(This line used to read "exactly one pin (sentry-cocoa)" — stale since the Google SDK
landed. The conclusion was right; the stated reason was not. Re-count before trusting it.)*
No data is shared with data brokers, and nothing is linked with third-party data for
advertising. So there is **no** ATT prompt and `NSPrivacyTracking` is `false`.

---

## 3. Data types to select

For each type Apple asks three things: **Linked to the user?**, **Used for tracking?**,
and **Purposes**. Answer *Used for tracking = No* for every row.

| Select this data type | Linked | Purposes | Evidence |
|---|---|---|---|
| Contact Info → **Email Address** | Yes | App Functionality | Sign-up/sign-in; `public.users.email` |
| Contact Info → **Name** | Yes | App Functionality | Optional profile display name; `public.users.display_name` |
| Identifiers → **User ID** | Yes | App Functionality | Account UUID. Since 2026-10-17 a signed-in Help Us Improve report also carries it (`Account ID: <uuid>` in the email body), so a confirmed report can be credited to that account — see the note below |
| Identifiers → **Device ID** | Yes | App Functionality | Random per-install UUID in the Keychain, sent as `X-Guest-Id` (`GuestIdentity.swift`). Rate limiting + pre-sign-in learning progress |
| Financial Info → **Other Financial Info** | Yes | App Functionality | Self-entered share counts / position values for the diversification score (`portfolio_items.shares`, `market_value`). Since 2026-12-10 (built, switched OFF until counsel approves: `PORTFOLIO_CHAT_ENABLED` / `PORTFOLIO_DIGEST_ENABLED`): a Cay AI chat about one portfolio, or that portfolio's weekly summary (Pro/Max; since 2026-12-13 written automatically while Portfolio Insights is on — the Saturday-morning job and the app on first view of a week with none — never on a tap), sends the AI provider (a service provider, Privacy Policy §3/§4) that portfolio's tickers and the percentage weights derived from these figures, figures Caydex computes from them (concentration, the diversification score), and market data (the weekly summary adds each holding's move that week, plus news headlines and short summaries about the holdings that moved most) and Caydex ratings about them — never the amounts, the share counts or the portfolio's name — and only for a user who accepted AI consent v4 (`X-AI-Consent-Version` ≥ 4; the weekly summary needs v5 since 2026-12-13, `PORTFOLIO_DIGEST_MIN_CONSENT_VERSION`). A portfolio chat never runs a web search; its answers are stored with the conversation like any chat (Other User Content). A weekly summary, with the figures sent for it, is stored server-side with its portfolio and deleted with the portfolio or the account. Since 2026-12-13 the server also keeps one row per account (`portfolio_digest_schedule`, migration 220: Insights on, the accepted consent version, two timestamps) so the Saturday job can run; deleted on Insights off, on withdrawal, or with the account (FK cascade) — a setting, declared under Product Interaction. No new data type: derived from the Other Financial Info already declared (Linked, App Functionality, no tracking) |
| User Content → **Other User Content** | Yes | App Functionality | Chat messages, report ratings and written feedback. Since 2026-10-02, when Cay AI runs a web search, a short query the AI writes from that message (company, ticker, topic, a time period; amounts and percentages in digits or words, links and email addresses removed by `sanitize_web_query`; no identity sent with it) goes to Brave Search, a service provider (Privacy Policy §3/§4). In a report chat, when the user asks (app ≥ 1.1). As of 2026-11-15, production also searches in any chat (checked in the running container after the 18:43 UTC deploy: `CHAT_WEB_SEARCH_ALL_CHATS_ENABLED` is true and `CHAT_AUTO_WEB_SEARCH_MODE` is on; owner decision 2026-11-14: "On now, every chat (Recommended)"; the code defaults stay off), when asked or automatically when Caydex's data cannot answer (never automatically in a Learn chat or a deep dive), and only for a user who has accepted AI consent v3 (`X-AI-Consent-Version` ≥ 3, the 1.01 permission screen); never for prices or other market data. No new data type: the query is derived from User Content already declared |
| User Content → **Photos or Videos** | Yes | App Functionality | Optional screenshot the user attaches to a Help Us Improve bug report, emailed to support@. Out-of-process `PhotosPicker`, one image at a time, visible in the composer before it sends |
| Usage Data → **Product Interaction** | Yes | App Functionality | Watchlist contents, lesson/book completion, bookmarks, followed entities, and the optional learning preferences (experience level, explanation style, answer length, topics of interest) in `user_investor_profile`. Since 2026-12-13 also the Portfolio Insights weekly-summary record (`portfolio_digest_schedule`: Insights on + the accepted AI consent version; Privacy Policy §1/§3) |
| Purchases → **Purchase History** | Yes | App Functionality | StoreKit 2 subscriptions + the four consumable credit packs. Every verified transaction is written to `credit_purchases` with a **NOT NULL `user_id`** alongside `transaction_id` / `product_id` / `price_cents`; subscriptions also set `users.tier`. Linked, therefore — see the note below |
| Diagnostics → **Crash Data** | **No** | App Functionality | Sentry. `sendDefaultPii = false` and `SentrySDK.setUser` is never called, so crash reports carry no identity |
| Search History → **Search History** | **No** | App Functionality | A tap on a search RESULT row feeds the "Trending searches" chips. The server keeps only an anonymous daily count per ticker (`search_pick_daily`, migration 179) — no user, device, IP or timestamp column exists. De-duplicated before the write, on the device and in server memory (a keyed digest never persisted). Typed queries are sent only to the search call itself (they can appear in server/Sentry logs like any request line) |

Notes on the non-obvious ones:

- **Learning preferences do NOT add a data type.** They are self-described *content*
  preferences — reading level, explanation style, answer length, subjects of interest — which
  is the same class as the watchlist and lesson progress already covered by Product
  Interaction. They are deliberately **not** Financial Info: the profile collects no finances,
  risk tolerance, time horizon, tax situation or investment objectives, and a test
  (`test_no_suitability_field_ever_creeps_in`) fails the build if anyone adds one. So the
  existing selection stands; only this evidence line changes.


- **Photos or Videos** — selected as of the Help Us Improve screen. It is optional and
  user-initiated: nothing is read unless the user picks an image, and they see it in the
  mail composer before sending. `PhotosPicker` is out-of-process, so there is no
  permission prompt and no `NSPhotoLibraryUsageDescription` — but the image still
  reaches us by email, which is why it is declared.

- **Help Us Improve reports now carry the User ID and a report code — no new data type**
  (2026-10-17, "Report an issue · earn free credits"). A signed-in user's report adds
  `Account ID: <uuid>` to the diagnostics block, and every report adds `Report: R-XXXXXX` to the
  body and the subject. Both are visible, and editable, in the mail composer before it sends.
  They exist so the owner can credit a report after confirming it by hand
  (`backend/scripts/grant_feedback_reward.py`, manual only; the sender address is often a Hide My
  Email relay that matches no account). The account UUID is the **User ID** already declared
  above (Linked, App Functionality — Apple lists customer support under App Functionality), so
  nothing new is collected. The report code is a random six-character reference made on the
  device for each report (`AppInfo.newReportCode()`) and replaced every time a report leaves the
  screen (the mail composer or the share sheet closing). It is derived
  from neither the device nor the account, so it is a reference number, not a Device ID. Privacy
  Policy §1 discloses both, and §6 says support emails are not deleted with the account.

### Do NOT select these — verified absent

Payment Info · Credit Info · Precise Location · Coarse Location · Physical Address ·
Phone Number · Other Contact Info · Health · Fitness · Sensitive Info · Contacts ·
Audio Data · Gameplay Content · Customer Support *(your decision pending — see the note
below)* · Emails or Text Messages · Browsing History · Advertising Data · Performance Data ·
Other Diagnostic Data

Notes on the non-obvious ones:

- **Customer Support — your decision (open since 2026-10-17).** Help Us Improve reports are
  emails to support@ that, when the user is signed in, now name their account (the User ID note
  above), and a confirmed one can earn reward credits. Decide whether to also select
  **User Content → Customer Support** (Linked: Yes, App Functionality, not tracking). For not
  selecting it: each report is infrequent, optional and user-initiated, and the user reads and
  sends every field themselves from their own mail app — close to the feedback-form case Apple's
  optional-disclosure criteria describe (re-read those criteria against the composer before
  relying on them). For selecting it: the reports now name an account and outlive account
  deletion, and the label would then say so plainly instead of leaning on an exemption. Until you
  decide, leave it under "Do NOT select" here and leave `PrivacyInfo.xcprivacy` unchanged. If you
  select it, change both on the same day: move it out of this list into the §3 table, and add
  `NSPrivacyCollectedDataTypeCustomerSupport` (linked, App Functionality, not tracking) to the
  manifest. Apple compares the two.

- **Payment Info** — still absent, and it is NOT the same as Purchase History. Apple handles
  payment; the app receives only Apple's signed transaction. No card number, no billing
  address, no bank detail ever reaches us. Declare Purchase History, never Payment Info.
- **Performance Data** — Sentry runs with `tracesSampleRate = 0.0`, so none is transmitted.
  If you ever raise that value, add Performance Data here *and* to the manifest.
- **Search History** — MOVED to "select" on 2026-09-26 with the search-screen chips (§3
  table), as **not linked**. It is still not stored per user: only anonymous per-ticker daily
  counts. Declared anyway, because a tap on a result now leaves the device and is kept (as a
  count) beyond the request — Apple's test for "collected". `PrivacyInfo.xcprivacy` carries
  the same entry; `tests/test_ios_search_trending_guards.py` fails the build if the two drift.
- **Browsing History** — no `WKWebView` and no URL history collection. Report chat's web
  source pills (2026-10-02) open in `SFSafariViewController`, which runs out of process: the app
  never sees the pages visited, and no tap on a pill is recorded or sent anywhere.

- **Report chat's web search adds NO data type** (2026-10-02). The query is derived from a chat
  message — already declared as Other User Content (linked, App Functionality) — and Brave
  Search processes it as our service provider, not for its own purposes or for tracking. No
  `PrivacyInfo.xcprivacy` change. With `CHAT_WEB_SOURCES_PERSIST` on (the default since
  2026-10-09; on in production since 2026-10-03) the answer text, a `web_searched` flag and the
  source list (each source's title, publisher, date and link, in `rich_content.sources`) are
  stored with the conversation like any chat turn, come back when it is reopened, and are deleted
  with the conversation or the account — still Other User Content, so still no new data type
  (owner decision 2026-10-09: no written storage confirmation from the provider is needed). The
  search results themselves are not kept beyond a few-minute per-user in-memory cache. With the
  switch off, the source list is shown live and not stored.

---

## 4. Privacy Policy URL

`https://caydexinvest.com/privacy` (host `documents/legal/privacy.html` there).

The policy already covers what Apple 5.1.1(i) requires: what is collected and how, every
third party that receives it **by name**, the retention and deletion policy, and how to
withdraw consent. Cross-check it against the table above before submitting — they must
tell the same story.

---

## 5. Account deletion (Apple 5.1.1(v))

In-app deletion exists: **Profile → Settings → Delete Account**, calling
`DELETE /api/v1/users/me`.

It removes the account row, every FK-linked table, the **ten** tables that have no FK to
cascade from, and the user's generated report PDFs in Storage.

Nine keyed on `user_id` (`_UNLINKED_USER_TABLES`, `api/v1/endpoints/users.py`):
`user_learn_progress` · `chat_usage_budget` · `credit_transactions` · `watchlist_items` ·
`portfolios` · `push_send_log` · `research_reports` · `chat_sessions` ·
`user_investor_profile`. One keyed on `identity_key` (`_UNLINKED_IDENTITY_TABLES`):
`analytics_events`. `chat_messages` needs no entry — it cascades from `chat_sessions(id)`.

⚠️ This list grows every time a table is made guest-writable, because migrations 108/110/111/131
each **dropped** a `user_id` FK so signed-out callers can be partitioned per install — and that
FK *was* the deletion path. A new guest-writable table without an entry here means a deleted
account's rows survive, which the privacy policy says they do not.

*(Corrected 2026-08-14: this said "the four tables" and named `user_book_progress`, which
migration 116 dropped. It had missed six tables added since.)*

If a reviewer asks what survives: error-monitoring records at Sentry, for that provider's
retention period, containing diagnostic data and a pseudonymous account identifier — no name
or email. And emails the user sent to support@, including Help Us Improve reports, which since
2026-10-17 carry the account ID: they stay in the support mailbox until the user asks for them to
be deleted (Privacy Policy §6 says so). The database never holds the email: a reward's
`credit_transactions` row keeps only the report code, and goes with the account like the rest of
the credit history.

---

## 6. Revisit when

- ~~**IAP ships (plan Phase 8)** → add **Purchases → Purchase History**~~ — **DONE
  2026-08-14.** Declared in §3 and in `PrivacyInfo.xcprivacy`. Left here as a record of how
  it went wrong: the trigger fired when StoreKit shipped, nothing re-read this section, and
  both surfaces stayed stale for a week. A "revisit when" line is only as good as the thing
  that re-reads it — prefer a test.
- **A new consumable or subscription product** → no new data type; `credit_purchases` already
  covers it. But the product id must exist in App Store Connect *and* in `credit_packs`
  (migration 117), or the purchase verifies and then fails to map.
- **Push delivery ships (plan Phase 9)** → no new data type; the device token is already
  covered by Device ID. Notification *content* is generated server-side.
- **Any new SDK** → check whether it ships its own privacy manifest and whether it adds a
  data type. Update `Package.resolved`, the manifest, `AcknowledgementsView`, and this file.
- **`tracesSampleRate` raised above 0** → add Performance Data (see §3).
- **The web search provider changes, or `CHAT_WEB_SOURCES_PERSIST` is turned off** → Privacy
  Policy §3 (the "saved with the answer, so it appears again when you reopen the conversation"
  sentence) and §4 (the provider) in all three copies (served HTML,
  `documents/legal/privacy.html`, `PrivacyPolicyView.swift`), the consent row in
  `AIDataConsentView.swift`, and this file. `tests/test_legal_pages.py` fails the build unless
  every copy's "saved" sentence and the switch's shipped default agree (the sentence ⇔ default
  True). Turning it off on Railway alone also makes that sentence false for new turns — flip the
  code default and §3 together, never the variable by itself.
- **Review notes, §7 below** — "no unrestricted web access" is still true (web search is one
  bounded tool call per question with daily caps, never a browser: on an explicit ask in a
  report chat, and — after consent v3, with the backend switches on, as they are in production as of 2026-11-15 — on an ask or
  automatically in any chat; a source link opens one publisher page in
  `SFSafariViewController`, as the Updates screen already did), and the 18+ rating is
  unaffected. If that sentence is ever reworded, edit `backend/scripts/asc_review_resubmit.py`,
  not this copy.

---

## 7. Related review-notes text (not part of the questionnaire)

Paste into **App Review Information → Notes** — it heads off the most likely rejection
for an app in this category. This is the text `backend/scripts/asc_review_resubmit.py`
writes; applied to App Store Connect on 2026-09-24 and read back unchanged (the 1.0 (9) rejection under 2.5.4 was
answered by the "Background audio" paragraph; `remote-notification` was removed from the
build). Edit the script, not this copy, and re-run it; ASC caps the field at 4,000 chars.

**Portfolio AI (built 2026-12-10, switched off).** The text below keeps the approved sentence
"All portfolio figures are self-entered by the user for an educational diversification score."
When portfolio AI is on in production for the whole review window (`PORTFOLIO_CHAT_ENABLED` and/or
`PORTFOLIO_DIGEST_ENABLED`) and the build under review ships AI consent v4 (v5 for the weekly summary, 2026-12-13), re-run
`backend/scripts/asc_review_resubmit.py --apply --portfolio-ai-is-on` (add
`--all-chats-web-search-is-on` while that is live). It replaces that sentence with "Self-entered
portfolios: when asked, Cay AI describes one and is told not to recommend trades."
(`PORTFOLIO_SENTENCE_AI`), and it refuses to
run until `config.py` declares a portfolio switch, the consent gate
(`PORTFOLIO_AI_MIN_CONSENT_VERSION`) is at least 4 and the app's AI consent version reaches it.
Then update the text below to match.

> Caydex is an information and education tool for researching publicly traded companies. It
> is not a broker-dealer, investment adviser, or financial institution; it holds no client
> funds, connects to no brokerage, executes no trades, and does not accept or move money.
> All portfolio figures are self-entered by the user for an educational diversification
> score.
>
> AI-generated content. Company analysis, the written research reports, and the in-app chat
> are generated by a large language model and labelled as AI-generated throughout. The app
> also displays several of its own computed indicators on named securities — a technical
> Buy/Sell meter, an estimated fair value, and a 0-100 company score. These are
> deterministic outputs of published formulas over public financial data, presented as
> information for the user's own research, not as a recommendation or personalised advice.
> Every one of these surfaces carries a "not financial advice" disclaimer, and the app
> requires a first-run acknowledgement before any analysis is shown. See Profile → About &
> Legal → Disclaimers.
>
> Educational library. The Wiser tab contains original study guides written by us that
> summarise the ideas of ten well-known investing books, plus original lessons and articles.
> No book text is reproduced; all narration audio is of our own writing.
>
> Demo account — please use this to review. Caydex requires an account. Our market-data
> licence (the signed Order Form is attached) grants End-User Display Rights only, which
> permit the data to be displayed solely through the licensee's authenticated platform, so
> we cannot serve it to a signed-out caller. The app also contains significant account-based
> features — credits, paid AI reports, subscriptions, watchlists and portfolios — and
> provides Sign in with Apple and in-app account deletion (tap the profile picture at the
> top right of Home > General Settings > Delete Account, under Danger Zone). Credentials are
> in the App Review sign-in fields. The account is on the Max plan and pre-loaded with
> credits, so every feature, including narration, works without a purchase. Every in-app
> purchase can still be bought in sandbox from this account: Profile > Plans for the Pro and
> Max subscriptions, and Profile > Add Credits for the four credit packs.
>
> In-app purchases. Two auto-renewable subscriptions (Pro, Max) and four consumable credit
> packs. Credits are consumed only inside the app for AI generation; they are not a
> currency, cannot be transferred or cashed out. Purchased credit packs do not expire
> (Guideline 3.1.1); the monthly subscription allowance resets separately each month.
>
> Background audio (UIBackgroundModes: audio). Caydex narrates its education library, and
> the narration keeps playing after the user leaves the app or locks the screen, with play,
> pause, skip 15 s and scrubbing on the Lock Screen and in Control Center. Narration is a
> Pro/Max feature; the demo account is on Max, so it plays with no purchase. To hear it:
> sign in, tap the Wiser tab (last tab), tap the first Money Moves article, then tap Listen
> Now. Books work the same way (Wiser > AI-Enabled Books > any book > Listen Now). Then go
> to the Home Screen or lock the device: the narration continues. A screen recording of this
> on a physical iPhone is attached to App Review Information. The app declares no other
> background mode.
>
> Age rating 18+. Our Terms require users to be 18 or the age of majority. The app contains
> no gambling, no unrestricted web access and no user-generated content visible to other
> users.
