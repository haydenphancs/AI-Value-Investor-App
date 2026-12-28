//
//  APIEndpoint.swift
//  ios
//
//  Type-Safe API Endpoint Definitions
//
//  Each endpoint defines:
//  - HTTP method
//  - Path
//  - Query parameters
//  - Request body
//  - Auth requirements
//  - Timeout
//

import Foundation

// MARK: - HTTP Method

enum HTTPMethod: String, Sendable {
    case GET
    case POST
    case PUT
    case PATCH
    case DELETE

    /// May `APIClient` silently re-send this request after a bare 5xx?
    ///
    /// ONLY `GET`. A 5xx says nothing about whether the origin committed — a Railway
    /// or Cloudflare edge that drops the response *after* the handler ran looks
    /// identical to one that never reached it. Re-sending a write in that state
    /// repeats its side effects.
    ///
    /// This is a MONEY rule, not a style preference. `POST /research/generate`
    /// precharges 20 credits, inserts a `research_reports` row and spawns a worker
    /// before it returns; with `retryCount = 2` a single dropped response billed the
    /// user 60 credits for one tap — the entire monthly allocation of a free account,
    /// which is seeded 50. The agent-run dedup collapses the three pipelines into one
    /// Gemini run, so the COMPUTE was deduplicated and only the BILLING multiplied,
    /// which is exactly why nothing upstream noticed.
    ///
    /// `PUT`/`PATCH`/`DELETE` are idempotent in HTTP's own terms, but that is a
    /// property of each handler rather than of the verb, so they are excluded too:
    /// a surfaced transient error is always recoverable, a silent duplicate write is
    /// not. Pinned by `tests/test_ios_paid_path_guards.py`.
    /// `nonisolated` because the callers are not on the main actor. This target builds with
    /// `SWIFT_DEFAULT_ACTOR_ISOLATION = MainActor`, so a bare computed property here is
    /// main-actor-isolated — while `APIClient` is a plain `actor`. Reading it from there is a
    /// warning today and **an error in the Swift 6 language mode**, which would break the
    /// retry AND failover money guards at exactly the moment the language mode is raised.
    /// Safe to expose: a pure comparison on a `Sendable` enum, touching no shared state.
    nonisolated var isSafeToRetryAfterServerError: Bool { self == .GET }
}

// MARK: - Auth Policy

/// What an endpoint needs from the caller's identity — the client-side mirror of which
/// FastAPI dependency the route hangs off.
///
/// There are exactly three answers, and every endpoint must pick one (see
/// `APIEndpoint.authPolicy`, whose switch is exhaustive on purpose).
/// `nonisolated`: this is a pure, `Sendable` value type describing a ROUTE, not UI state.
/// Without it the enum inherits `@MainActor` from `SWIFT_DEFAULT_ACTOR_ISOLATION`, which
/// makes even its synthesised `==` main-actor-bound — so `requiresAuth` (nonisolated) and
/// `isUsableWithoutCredential` (read inside the `APIClient` actor) both warned.
/// The `switch` over it must stay exhaustive — see .claude/rules/auth.md §1.
nonisolated enum AuthPolicy: Sendable, Equatable {
    /// The backend reads no identity. Fine to call with or without a token.
    case `public`

    /// Per-identity, but a signed-out caller is a first-class user: the backend resolves them
    /// to a per-INSTALL guest partition off the `X-Guest-Id` header. Never gate these on a
    /// token — doing so removes a working feature from every guest.
    case guestAllowed

    /// The backend uses strict `get_current_user` / `get_current_user_id`. A tokenless call is
    /// refused, so the client asks for sign-in instead of making it.
    case signInRequired

    /// True when the request is still meaningful without a credential — i.e. everything except
    /// `.signInRequired`.
    ///
    /// Load-bearing for the self-heal path: when a token is rejected and the refresh fails,
    /// `APIClient` clears the credential and retries **tokenless** for these, so a dead session
    /// degrades a guest-capable screen to guest content instead of to an error. It covers
    /// `.public` as well as `.guestAllowed` because a public route can still 401 on a bad
    /// token — several attach a rate limiter that resolves identity.
    var isUsableWithoutCredential: Bool { self != .signInRequired }
}

// MARK: - API Endpoint

/// Type-safe endpoint definitions.
/// Add new endpoints here as the app grows.
enum APIEndpoint: Sendable {

    // MARK: - Analytics
    /// Batched product-analytics events. Fire-and-forget; the backend always
    /// returns 200 (see backend/app/api/v1/endpoints/analytics.py).
    case trackEvents(AnalyticsBatchRequest)

    // MARK: - Auth
    case signIn(email: String, password: String)
    case signUp(email: String, password: String, displayName: String)
    /// `POST /auth/refresh`. `widgetHoldingsGrant` asks the server to mint this device's Holdings
    /// widget grant inside the rotation (migration 216): the ONLY place one is ever minted, so a
    /// stolen access token alone can never become a 30-day credential. Encoded only when true —
    /// a backend that predates the grant ignores the field, and so does every older build.
    case refreshToken(refreshToken: String, widgetHoldingsGrant: Bool = false)
    /// `POST /auth/logout`. Carries the device's REFRESH token (migration 214) so the server can
    /// end exactly this session; nil sends no body (the server then uses the bearer's `sid`).
    case signOut(refreshToken: String?)
    /// "Sign out of all devices" (`POST /auth/sign-out-all`) — every session of the account,
    /// THIS device's included. The caller then runs the local sign-out.
    case signOutAllDevices
    /// Re-enter a credential before deleting the account (`POST /auth/reauthenticate`): returns
    /// a five-minute proof for `.deleteAccount(reauthToken:)`. Never replaces the session.
    case reauthenticate(ReauthenticateRequestBody)
    /// Start a password reset — sends a one-time code to the address.
    case forgotPassword(email: String)
    /// Finish a password reset with the emailed code.
    case resetPassword(email: String, code: String, newPassword: String)
    /// Change the password of a signed-in user (requires the current one).
    case changePassword(currentPassword: String, newPassword: String)
    /// Create a FIRST password for a signed-in account that has none (Apple/Google sign-in).
    /// The emailed recovery code is the proof — the session alone is deliberately not enough.
    case setPassword(code: String, newPassword: String)
    /// Start changing a signed-in account's email (`POST /auth/change-email`). Exactly one proof:
    /// the current password, or the recovery code `forgotPassword` mailed to the CURRENT address
    /// (an Apple/Google account has no password). Supabase then mails a code to each address.
    case changeEmail(newEmail: String, currentPassword: String?, code: String?)
    /// Finish it with the two codes (`POST /auth/change-email/confirm`). Both addresses come from
    /// the account on the server, never from this request.
    case confirmEmailChange(currentCode: String, newCode: String)
    /// Re-send the signup confirmation email.
    case resendConfirmation(email: String)
    /// Confirm a new account's address with the emailed code and sign in with the password
    /// (`POST /auth/confirm-email` → TokenResponse). Pre-session, so `.public`.
    case confirmEmail(email: String, code: String, password: String)
    /// Native social sign-in with a provider identity token (Sign in with Apple, native Google).
    /// `authorizationCode`: Apple's single-use code, exchanged server-side for a token account
    /// deletion can revoke (SOC-04); nil for Google, and omitted from the body when nil.
    case oauthSignIn(
        provider: String, idToken: String, nonce: String?, displayName: String?,
        authorizationCode: String?
    )
    /// Exchange a Supabase access token for app tokens (web OAuth flow, e.g. Google).
    case sessionExchange(supabaseAccessToken: String)

    // MARK: - User
    case getCurrentUser
    case getUserCredits
    /// The credit statement behind the balance: every spend, refund, grant and purchase.
    /// `before` is a KEYSET cursor (the `id` of the last row of the previous page).
    case listCreditHistory(limit: Int, before: String?)
    case updateProfile(displayName: String?)
    /// Set the profile picture. The JPEG travels base64-encoded in a JSON body because
    /// `APIClient.buildRequest` is a single JSON funnel; a 512x512 q0.8 photo is ~40-90 KB,
    /// so the +33% is comfortably inside the 1 MiB body cap.
    case updateAvatar(imageBase64: String)
    /// Clear the profile picture, reverting to the placeholder glyph.
    case deleteAvatar
    /// `DELETE /users/me`. `reauthToken` (from `.reauthenticate`) travels in `X-Caydex-Reauth`.
    case deleteAccount(reauthToken: String?)
    /// Move this install's guest watchlist + portfolios onto the account that just signed in.
    /// Migration 108 partitions guests per install, so without this call the guest-first funnel
    /// silently costs the user their work: they add tickers during onboarding, create an account,
    /// and land on an empty watchlist. The install id travels in the `X-Guest-Id` header that
    /// `APIClient` already attaches to every request — no parameters needed here.
    case claimGuestData

    // MARK: - Billing / Subscription / Settings / Devices
    case getPlanCatalog                                    // public tier catalog (guest-safe)
    case getCreditPackCatalog                              // public consumable catalog (guest-safe)
    case getMySubscription                                 // current user's entitlement
    case getMySettings                                     // synced preference blob
    case updateMySettings(preferences: [String: PreferenceValue])
    case getMyInvestorProfile                              // how this reader likes to LEARN
    case updateMyInvestorProfile(body: UpdateInvestorProfileBody)
    case registerDevice(token: String, platform: String, environment: String?)
    /// Record that the signed-in user accepted a Terms of Use version (migration 218). Posted by
    /// `TermsAcceptanceRecorder` after an explicit sign-in / sign-up / Apple / Google tap.
    case recordTermsAcceptance(termsVersion: String, surface: String)
    /// Detach this device's APNs token on sign-out. Without it the token stays bound to the
    /// account that registered it (`device_tokens.token` is UNIQUE and only a NEW registration
    /// re-binds it), so a signed-out phone keeps receiving the previous account's alerts.
    case unregisterDevice(token: String)
    /// Submit an Apple-signed StoreKit 2 transaction for server-side verification.
    /// The signed blob is the ONLY thing sent — the tier is derived server-side.
    case verifyPurchase(signedTransaction: String)

    // MARK: - Notifications / Price alerts
    /// Inbox page. `before` is a KEYSET cursor — the previous page's `nextCursor`, an
    /// opaque `<claimed_at>|<id>` echoed back verbatim — not an offset: rows arrive
    /// continuously at the head, so an offset page 2 would repeat or skip whenever a
    /// notification landed between requests. It travels as a query value, so
    /// `APIClient.buildRequest` must encode a literal `+` (see the note there).
    case listNotifications(limit: Int, before: String?)
    /// `dedupKeys` addresses rows by the other half of the backend's
    /// `(user_id, dedup_key)` unique key. It exists for the notification's own
    /// "Mark as Read" action: an APNs payload carries no `notification_events.id`, only
    /// the dedup key, so this is the sole way a lock-screen tap can reach the right row.
    /// `ids` wins server-side if both are sent.
    case markNotificationsRead(ids: [String], dedupKeys: [String], all: Bool)
    /// One notification by the `dedup_key` its push payload carried — what a PUSH TAP's
    /// detail screen swaps in for the payload copy, whose body APNs got cut to 180 chars.
    /// Travels as a query value, like the inbox cursor.
    case lookupNotification(dedupKey: String)
    case listPriceAlerts(ticker: String?)
    case createPriceAlert(ticker: String, kind: String, threshold: Double, assetType: String, repeatMode: String)
    case updatePriceAlert(id: String, threshold: Double?, isActive: Bool?, repeatMode: String?)
    case deletePriceAlert(id: String)

    // MARK: - Search chips
    /// "Trending searches" / "Most added" / "Well-known names" chips for every search screen's empty
    /// state. Impersonal, cached an hour server-side; fetched by `SearchTrendingStore`.
    case getSearchTrending
    /// A tap on a search RESULT row — never a chip or a recent-search row. Fire-and-forget;
    /// the server always answers 204 and keeps only an anonymous daily counter.
    case recordSearchPick(symbol: String, type: String)

    // MARK: - Stocks
    case searchStocks(query: String, limit: Int)
    case getStock(ticker: String)
    case getStockOverview(ticker: String, range: String, interval: String? = nil, extendedHours: Bool = false)
    case getStockOverviewCore(ticker: String, range: String, interval: String? = nil, extendedHours: Bool = false)
    case getStockQuote(ticker: String)
    case getStockFundamentals(ticker: String)
    /// `offset` pages the feed (the five detail news routes, 2026-12-21: `0...500`). It is sent
    /// only when > 0, so the first page's request line is byte-identical to the pre-paging one.
    case getStockNews(ticker: String, limit: Int, offset: Int = 0)
    case enrichStockNews(ticker: String, articleIds: [String])
    case getStockChart(ticker: String, range: String, interval: String? = nil, extendedHours: Bool = false)
    case getAnalystAnalysis(ticker: String)
    case getSentimentAnalysis(ticker: String)
    case getTechnicalAnalysis(ticker: String)
    case getTechnicalAnalysisDetail(ticker: String)
    case getChartEvents(ticker: String)
    case getEarnings(ticker: String)
    case getGrowth(ticker: String)
    case getProfitPower(ticker: String)
    case getRevenueBreakdown(ticker: String)
    case getHealthCheck(ticker: String)
    case getSignalOfConfidence(ticker: String)
    case getHoldersData(ticker: String)
    case getTickerReport(ticker: String, persona: String)
    /// The report's CACHED READ, a route of its own (`GET /stocks/{ticker}/report/cached`): 200
    /// with the report from the free cache paths only, shaped for the caller's plan, else 404
    /// REPORT_NOT_FOUND. It never charges, generates or joins a running generation. A PATH, not
    /// a flag on the paid route: a server from before it answers 404 (the report on screen
    /// stays), where it would ignore an unknown query parameter and charge. The plan-change
    /// re-read of a report with no saved row (`TickerReportViewModel.reloadAfterEntitlementChange`).
    case getCachedTickerReport(ticker: String, persona: String)
    /// Fire-and-forget: warm the report's persona-neutral ticker_data_cache when
    /// the user opens the detail view, so a later Generate Analysis skips the
    /// ~20-call FMP fan-out. Best-effort — the result is ignored.
    case prewarmReportCollection(ticker: String)

    // MARK: - Indices
    case getIndexDetail(symbol: String, range: String, interval: String? = nil)
    /// Light refresh slice. See `getETFQuote` — same reason, and here it also drops
    /// `snapshots_data`, a deep required object graph of AI-written stories that a
    /// 30-second refresh cannot change.
    case getIndexQuote(symbol: String, range: String?, interval: String?)
    /// FIRST-PAINT slice — the header line, plus the chart when the server already had
    /// it cached. Fired in PARALLEL with the full detail; whichever lands first paints.
    ///
    /// NOT the same thing as `getIndexQuote`: that one is a PROJECTION of the full build and
    /// is therefore exactly as slow on a cold cache. This is assembled from the cheap
    /// sections only. Measured cold: `^GSPC` full 5.63s vs core ~0.3s.
    case getIndexCore(symbol: String, range: String, interval: String? = nil)
    case getIndexNews(symbol: String, limit: Int, offset: Int = 0)
    case enrichIndexNews(symbol: String, articleIds: [String])

    // MARK: - Crypto
    case getCryptoDetail(symbol: String, range: String, interval: String? = nil)
    /// FIRST-PAINT slice — the header line, plus the chart when the server already had
    /// it cached. Fired in PARALLEL with the full detail; whichever lands first paints.
    ///
    /// NOT the same thing as `getCryptoDetail`: that one is a PROJECTION of the full build and
    /// is therefore exactly as slow on a cold cache. This is assembled from the cheap
    /// sections only. Measured cold: `^GSPC` full 5.63s vs core ~0.3s.
    case getCryptoCore(symbol: String, range: String, interval: String? = nil)
    case getCryptoNews(symbol: String, limit: Int, offset: Int = 0)
    case enrichCryptoNews(symbol: String, articleIds: [String])
    case getCryptoFearGreed
    case getCryptoSentiment(symbol: String)
    case getCryptoTechnicalAnalysis(symbol: String)
    case getCryptoTechnicalAnalysisDetail(symbol: String)
    /// Bars only — `{symbol, prices}`, the `StockChartResponse` shape. A range or interval
    /// switch needs nothing else, so it no longer re-sends the whole detail build. 2Y is
    /// allowed here (crypto is the one screen that offers it).
    case getCryptoChart(symbol: String, range: String, interval: String?)

    // MARK: - ETFs
    case getETFDetail(symbol: String, range: String, interval: String? = nil)
    case getETFDividends(symbol: String)
    case getETFHoldingsRisk(symbol: String)
    case getETFProfile(symbol: String)
    case getETFNews(symbol: String, limit: Int, offset: Int = 0)
    case enrichETFNews(symbol: String, articleIds: [String])
    /// Light refresh slice — price, market status, key stats, related, optional chart.
    /// `range` is optional on purpose: the 30s loop asks for bars only on an intraday
    /// chart, where omitting them cuts the payload to a fraction of the detail monolith.
    case getETFQuote(symbol: String, range: String?, interval: String?)
    /// FIRST-PAINT slice — the header line, plus the chart when the server already had
    /// it cached. Fired in PARALLEL with the full detail; whichever lands first paints.
    ///
    /// NOT the same thing as `getETFQuote`: that one is a PROJECTION of the full build and
    /// is therefore exactly as slow on a cold cache. This is assembled from the cheap
    /// sections only. Measured cold: `^GSPC` full 5.63s vs core ~0.3s.
    case getETFCore(symbol: String, range: String, interval: String? = nil)

    // MARK: - Commodities
    case getCommodityDetail(symbol: String, range: String, interval: String? = nil)
    /// Light refresh slice — price, market status, key stats, related, optional chart.
    /// `range` is optional on purpose: the 30s loop asks for bars only on an intraday
    /// chart, where omitting them cuts the payload from ~11.9 KB to ~1.2 KB.
    case getCommodityQuote(symbol: String, range: String?, interval: String?)
    /// FIRST-PAINT slice — the header line, plus the chart when the server already had
    /// it cached. Fired in PARALLEL with the full detail; whichever lands first paints.
    ///
    /// NOT the same thing as `getCommodityQuote`: that one is a PROJECTION of the full build and
    /// is therefore exactly as slow on a cold cache. This is assembled from the cheap
    /// sections only. Measured cold: `^GSPC` full 5.63s vs core ~0.3s.
    case getCommodityCore(symbol: String, range: String, interval: String? = nil)
    case getCommodityNews(symbol: String, limit: Int, offset: Int = 0)
    case enrichCommodityNews(symbol: String, articleIds: [String])

    // MARK: - Chart history (all five detail screens)
    /// One page of bars strictly OLDER than `before`, for the chart's pan-left scroll-back
    /// (`ChartHistoryLoader`). `before` is EXCLUSIVE: the oldest loaded bar's `date`, sent
    /// exactly as received. `limit` and `extendedHours` are sent only when set, and
    /// `extended_hours` only on the stocks route — the other four backends fetch the regular
    /// session only (`ChartAssetContext.supportsExtendedHours`).
    case getChartHistory(asset: ChartHistoryAsset, symbol: String, interval: String, before: String, limit: Int?, extendedHours: Bool)
    /// One range's bars alone — `{symbol, prices}`, the `StockChartResponse` shape — for the
    /// ETF, index and commodity screens (`.etfs` / `.indices` / `.commodities`). Their
    /// `/core` carries no 3M+ bars and their `/quote` is a projection of the full build, so
    /// a screen opening on a remembered 3M+ (or a pill tapped during the cold first load)
    /// waited 2-5 s for the whole detail to draw a chart this answers in ~0.1-0.7 s.
    case getAssetChart(asset: ChartHistoryAsset, symbol: String, range: String, interval: String?)
    /// The newest pre-market / after-hours print and the last session's after-hours bars,
    /// for the detail header's second line and the 1D chart's gray tail (2026-12-08):
    /// `GET /{stocks|etfs|indices|commodities}/{symbol}/extended-hours?interval=`. Never
    /// `.crypto` (a coin has no extended session; the backend would answer empty anyway).
    /// `interval` is the 1D chart's; every bar of the answer is that size (`bar_interval`;
    /// a 1-minute chart gets the backend's own 1-minute read since 2026-12-22).
    /// `overnight` also asks for the night session's bars (the 24-hour chart, stocks only).
    case getExtendedHours(asset: ChartHistoryAsset, symbol: String, interval: String, overnight: Bool)

    // MARK: - Watchlist
    case getWatchlist
    /// `assetType` disambiguates a bare coin ticker at the WRITE boundary.
    ///
    /// Search deliberately returns BOTH "BTC — Bitcoin" and "BTC — Grayscale Bitcoin
    /// Mini Trust ETF", and each of BTC/ETH/SOL/LTC/BCH/ATOM/XRP is also a real US
    /// listing — so a bare symbol alone cannot say which the user picked. The backend
    /// stores a declared crypto as the PAIR form ("BTCUSD"), leaving the bare form to
    /// mean the listed security. Deliberately NOT optional-with-a-default: every call
    /// site should have to state what it is adding.
    case addToWatchlist(stockId: String, assetType: String?)
    /// `onlyIfUnreferenced`: delete only when no group still holds the ticker, server-checked
    /// (the delete strips it from EVERY group). Sent by the "remove from this portfolio" paths.
    case removeFromWatchlist(stockId: String, assetType: String? = nil, onlyIfUnreferenced: Bool = false)

    // MARK: - Tracking
    case getTrackingAssets
    case bulkUpdateHoldings(items: [HoldingUpdateItem])
    case getPortfolioInsights
    /// One report's live results for the Alerts sheet (`EarningsLiveResponse`). `reportDate`
    /// ("YYYY-MM-DD") picks the report; nil lets the server choose today's / the previous
    /// trading day's / the next one. `history` false leaves out the year-ago quarter and the
    /// last four quarters, which the server then never builds (4 FMP calls on report day): the
    /// Tracking card's own ask, which draws neither (`TrackingViewModel.refreshLiveEarningsCards`).
    case getEarningsLive(ticker: String, reportDate: String?, history: Bool = true)

    // MARK: - Portfolios
    case getPortfolios
    case createPortfolio(name: String)
    case renamePortfolio(id: String, name: String)
    case deletePortfolio(id: String)
    case setPortfolioTickers(id: String, tickers: [String])
    case setPortfolioHoldings(id: String, items: [HoldingUpdateItem])
    case reorderPortfolios(ids: [String])
    /// Make this the user's active group — the one Home, Updates and Tracking follow.
    /// Server-side (migration 126) because the selection has to outlive the device: it
    /// used to be a local `UserDefaults` string, so the backend could not make the other
    /// two screens follow it and switching groups did not sync across devices.
    case activatePortfolio(id: String)
    /// Server-computed diversification health score for one portfolio.
    case getPortfolioInsightsForPortfolio(id: String)
    /// The portfolio Snapshots (`PortfolioQualityDTO`): the holdings' five Snapshot ratings —
    /// profitability, growth, price, financial health, insiders & ownership — averaged by
    /// value for the radar, plus the older three-band mix. Asked for only when the user opens it.
    case getPortfolioQuality(id: String)
    /// The weekly Cay AI summary of one portfolio (`PortfolioDigestResponseDTO`). READS the
    /// cache only — the server never generates on this route, so a screen open may send it.
    case getPortfolioDigest(id: String)
    /// Writes this week's summary of one portfolio. Sent ONLY by the summary card
    /// (`PortfolioDigestViewModel.generate`) — once per portfolio-week when no summary exists for
    /// the week (owner 2026-12-13: "Write their first one right away"), or right after the user
    /// allows Cay AI for it — never from a pre-warm, snapshot or widget path. The weekly ones are
    /// written by the server every Saturday morning.
    case generatePortfolioDigest(id: String)
    /// Whether this account gets the Saturday summary (`PortfolioDigestScheduleSync`): ON while
    /// Portfolio Insights is on with the current Cay AI permission, OFF when either goes away.
    case setPortfolioDigestSchedule(enabled: Bool)

    // MARK: - Research
    /// `askIfRepeat`: when the user already has the report this would buy, the server starts and
    /// charges nothing and names that report (`ResearchGenerationResponse.isRepeat`).
    case generateResearch(stockId: String, persona: String, askIfRepeat: Bool)
    case getResearchStatus(reportId: String)
    case getResearchReport(reportId: String)
    case getResearchReportPDF(reportId: String)
    case regenerateResearchReportPDF(reportId: String)
    /// Returns the full TickerReportResponse cached in `ticker_report_data`
    /// for a completed research report. Faster than /stocks/{ticker}/report
    /// and preserves the persona used at generation time.
    case getResearchTickerReport(reportId: String)
    /// `before` = `BackendReportListItem.listCursor` of the last row held: the page below it.
    case getMyReports(limit: Int, before: String? = nil)
    case rateReport(reportId: String, rating: Int, feedback: String?)
    /// `forRetry`: the delete is the first half of Retry (delete-then-generate). The backend
    /// then REFUSES to soft-delete a report that already completed (409
    /// `REPORT_ALREADY_COMPLETED`) instead of forfeiting it unrefunded — see
    /// `ResearchViewModel.retryReport`.
    case deleteReport(reportId: String, forRetry: Bool = false)

    // MARK: - Updates screen
    /// Filter pills for the Updates tab bar: "Market" + the user's watchlist,
    /// each with its session change %. Optional auth (guest-safe).
    case getUpdatesTabs
    /// One tab's content — news timeline AND the AI Insights card in a single
    /// round trip, so switching tabs costs one request, not two.
    case getUpdatesFeed(scope: String, limit: Int, offset: Int = 0)
    /// On-demand AI enrichment (bullets + sentiment) for specific articles.
    case enrichUpdatesNews(scope: String, articleIds: [String])
    /// Per-ET-day counts of the headlines Cay AI scored for one feed scope — the
    /// news-tone chart under the Insights card. Reads a label log (migration 180): no
    /// model call. `days` is 7, 30 or 90.
    case getSentimentTrend(scope: String, days: Int)

    // MARK: - Home-screen widget
    //
    // Two cases rather than one `mode:` parameter BECAUSE OF `authPolicy`. That switch
    // is exhaustive with one policy per case, and `test_ios_auth_policy_parity.py`
    // pairs each case with its backend dependency — a single case whose auth changed
    // with an argument could not be expressed in that model, and would have to be
    // special-cased in the very test that exists to stop auth drift.
    //
    /// The most unusual move among the tickers Caydex tracks. Market-wide, but no longer
    /// public — see `authPolicy`.
    case getWidgetMarketMover
    /// The caller's own biggest mover, plus the combined reason when holdings moved
    /// together. Needs an identity to know whose holdings.
    case getWidgetPortfolioMover
    /// Mints the market-scoped credential the `CaydexWidgets` extension authenticates with.
    /// The APP calls this; the extension only ever reads the result out of the App Group.
    case getWidgetToken
    /// `PUT /widget/push-token`: the WidgetKit push token (iOS 26+) of the device holding Holdings
    /// grant `grantId`, stored on that grant row so the sweeper can wake this tile. Uploaded by
    /// the APP with its session — never by the extension, which holds no session (auth.md §8a).
    /// A nil `token` clears it (the widget was removed, or WidgetKit has none).
    case registerWidgetPushToken(grantId: String, token: String?, environment: String)

    // MARK: - Chat
    /// Daily-rotating starter questions for the empty chat state and the detail AI bars.
    /// Fetched by `ChatStartersStore`, which decides when its copy is old; never per screen.
    case getChatStarters
    case listChatSessions(limit: Int, offset: Int)
    case createChatSession(stockId: String?, contextType: String? = nil, referenceId: String? = nil)
    case sendChatMessage(sessionId: String, message: String, context: String? = nil, contextType: String? = nil, referenceId: String? = nil)
    case streamChatMessage(sessionId: String, message: String, context: String? = nil, contextType: String? = nil, referenceId: String? = nil)
    case getChatHistory(sessionId: String)
    case updateChatSession(sessionId: String, title: String?, isSaved: Bool?)
    case deleteChatSession(sessionId: String)

    // MARK: - Whales
    case getWhaleList(category: String?)
    case getWhaleActivity
    case getWhaleProfile(whaleId: String)
    case getWhaleTradeGroups(whaleId: String)
    case getWhaleTradeGroupDetail(whaleId: String, groupId: String)
    case followWhale(whaleId: String)
    case unfollowWhale(whaleId: String)

    // MARK: - Home
    case getHomeDashboard
    case getSignalDetail(kind: String, ticker: String)
    case getThemeDetail(slug: String)
    /// One Trillion-Dollar Club company's stakes (13F holdings + hand-kept stakes). The
    /// server redacts the full holdings list and history for Free (`is_locked`).
    case getTrillionClubDetail(slug: String)

    // MARK: - Learn / Investor Journey
    case getJourney

    // MARK: - Learn / Money Moves
    case getMoneyMoves

    // MARK: - Learn / Book narration URLs (signed, expiring; Pro/Max only)
    case getBooksAudio

    // MARK: - Learn progress (unified completion log; contentType = book_core|journey_lesson|money_move)
    case getLearnProgress(contentType: String)
    case completeLearnItem(contentType: String, key: String)
    case uncompleteLearnItem(contentType: String, key: String)

    // MARK: - Learn / Book bookmarks (account-synced; key = book title)
    case getBookBookmarks
    case addBookBookmark(key: String)
    case removeBookBookmark(key: String)

    // MARK: - Learn / Money Move bookmark (account-synced; key = article slug)
    //
    // SINGLE-VALUED, unlike the book bookmarks above: at most one topic is saved, so `set`
    // REPLACES server-side (PUT) and there is no list to reconcile on the client.
    case getMoneyMoveBookmark
    case setMoneyMoveBookmark(slug: String)
    case removeMoneyMoveBookmark(slug: String)

    // MARK: - Personas
    case getPersonas

    // MARK: - Trending
    case getTrendingAnalyses

    // MARK: - Path

    nonisolated var path: String {
        switch self {
        // Analytics
        case .trackEvents:
            return "/api/v1/events"

        // Auth
        case .signIn:
            return "/api/v1/auth/login"
        case .signUp:
            return "/api/v1/auth/register"
        case .refreshToken:
            return "/api/v1/auth/refresh"
        case .signOut:
            return "/api/v1/auth/logout"
        case .signOutAllDevices:
            return "/api/v1/auth/sign-out-all"
        case .reauthenticate:
            return "/api/v1/auth/reauthenticate"
        case .forgotPassword:
            return "/api/v1/auth/forgot-password"
        case .resetPassword:
            return "/api/v1/auth/reset-password"
        case .changePassword:
            return "/api/v1/auth/change-password"
        case .setPassword:
            return "/api/v1/auth/set-password"
        case .changeEmail:
            return "/api/v1/auth/change-email"
        case .confirmEmailChange:
            return "/api/v1/auth/change-email/confirm"
        case .resendConfirmation:
            return "/api/v1/auth/resend-confirmation"
        case .confirmEmail:
            return "/api/v1/auth/confirm-email"
        case .oauthSignIn:
            return "/api/v1/auth/oauth"
        case .sessionExchange:
            return "/api/v1/auth/session-exchange"

        // User
        case .getCurrentUser:
            return "/api/v1/users/me"
        case .getUserCredits:
            return "/api/v1/users/me/credits"
        case .listCreditHistory:
            return "/api/v1/users/me/credits/history"
        case .updateProfile, .deleteAccount:
            return "/api/v1/users/me"
        case .updateAvatar, .deleteAvatar:
            return "/api/v1/users/me/avatar"
        case .claimGuestData:
            return "/api/v1/users/me/claim-guest-data"

        // Billing / Subscription / Settings / Devices
        case .getPlanCatalog:
            return "/api/v1/billing/plans"
        case .getCreditPackCatalog:
            return "/api/v1/billing/credit-packs"
        case .verifyPurchase:
            return "/api/v1/billing/verify"
        case .getMySubscription:
            return "/api/v1/users/me/subscription"
        case .getMySettings, .updateMySettings:
            return "/api/v1/users/me/settings"
        case .getMyInvestorProfile, .updateMyInvestorProfile:
            return "/api/v1/users/me/investor-profile"
        case .registerDevice, .unregisterDevice:
            return "/api/v1/users/me/devices"
        case .recordTermsAcceptance:
            return "/api/v1/users/me/terms-acceptance"

        // Notifications / price alerts
        case .listNotifications:
            return "/api/v1/users/me/notifications"
        case .markNotificationsRead:
            return "/api/v1/users/me/notifications/read"
        case .lookupNotification:
            return "/api/v1/users/me/notifications/lookup"
        case .listPriceAlerts, .createPriceAlert:
            return "/api/v1/alerts/price"
        case .updatePriceAlert(let id, _, _, _):
            return "/api/v1/alerts/price/\(id)"
        case .deletePriceAlert(let id):
            return "/api/v1/alerts/price/\(id)"

        // Search chips
        case .getSearchTrending:
            return "/api/v1/search/trending"
        case .recordSearchPick:
            return "/api/v1/search/picks"

        // Stocks
        case .searchStocks:
            return "/api/v1/stocks/search"
        case .getStock(let ticker):
            return "/api/v1/stocks/\(ticker)"
        case .getStockOverviewCore(let ticker, _, _, _):
            return "/api/v1/stocks/\(ticker)/overview/core"
        case .getStockOverview(let ticker, _, _, _):
            return "/api/v1/stocks/\(ticker)/overview"
        case .prewarmReportCollection(let ticker):
            return "/api/v1/stocks/\(ticker)/prewarm-report"
        case .getStockQuote(let ticker):
            return "/api/v1/stocks/\(ticker)/quote"
        case .getStockFundamentals(let ticker):
            return "/api/v1/stocks/\(ticker)/fundamentals"
        case .getStockNews(let ticker, _, _):
            return "/api/v1/stocks/\(ticker)/news"
        case .enrichStockNews(let ticker, _):
            return "/api/v1/stocks/\(ticker)/news/enrich"
        case .getStockChart(let ticker, _, _, _):
            return "/api/v1/stocks/\(ticker)/chart"
        case .getAnalystAnalysis(let ticker):
            return "/api/v1/stocks/\(ticker)/analyst-analysis"
        case .getSentimentAnalysis(let ticker):
            return "/api/v1/stocks/\(ticker)/sentiment"
        case .getTechnicalAnalysis(let ticker):
            return "/api/v1/stocks/\(ticker)/technical-analysis"
        case .getTechnicalAnalysisDetail(let ticker):
            return "/api/v1/stocks/\(ticker)/technical-analysis/detail"
        case .getChartEvents(let ticker):
            return "/api/v1/stocks/\(ticker)/chart-events"
        case .getEarnings(let ticker):
            return "/api/v1/stocks/\(ticker)/earnings"
        case .getGrowth(let ticker):
            return "/api/v1/stocks/\(ticker)/growth"
        case .getProfitPower(let ticker):
            return "/api/v1/stocks/\(ticker)/profit-power"
        case .getRevenueBreakdown(let ticker):
            return "/api/v1/stocks/\(ticker)/revenue-breakdown"
        case .getHealthCheck(let ticker):
            return "/api/v1/stocks/\(ticker)/health-check"
        case .getSignalOfConfidence(let ticker):
            return "/api/v1/stocks/\(ticker)/signal-of-confidence"
        case .getHoldersData(let ticker):
            return "/api/v1/stocks/\(ticker)/holders"
        case .getTickerReport(let ticker, _):
            return "/api/v1/stocks/\(ticker)/report"
        case .getCachedTickerReport(let ticker, _):
            return "/api/v1/stocks/\(ticker)/report/cached"

        // Crypto
        case .getCryptoDetail(let symbol, _, _):
            return "/api/v1/crypto/\(symbol)"
        case .getCryptoCore(let symbol, _, _):
            return "/api/v1/crypto/\(symbol)/core"
        case .getCryptoNews(let symbol, _, _):
            return "/api/v1/crypto/\(symbol)/news"
        case .enrichCryptoNews(let symbol, _):
            return "/api/v1/crypto/\(symbol)/news/enrich"
        case .getCryptoFearGreed:
            return "/api/v1/crypto/fear-greed"
        case .getCryptoSentiment(let symbol):
            return "/api/v1/crypto/\(symbol)/sentiment"
        case .getCryptoTechnicalAnalysis(let symbol):
            return "/api/v1/crypto/\(symbol)/technical-analysis"
        case .getCryptoTechnicalAnalysisDetail(let symbol):
            return "/api/v1/crypto/\(symbol)/technical-analysis/detail"
        case .getCryptoChart(let symbol, _, _):
            return "/api/v1/crypto/\(symbol)/chart"

        // Indices
        case .getIndexDetail(let symbol, _, _):
            return "/api/v1/indices/\(symbol)"
        case .getIndexQuote(let symbol, _, _):
            return "/api/v1/indices/\(symbol)/quote"
        case .getIndexCore(let symbol, _, _):
            return "/api/v1/indices/\(symbol)/core"
        case .getIndexNews(let symbol, _, _):
            return "/api/v1/indices/\(symbol)/news"
        case .enrichIndexNews(let symbol, _):
            return "/api/v1/indices/\(symbol)/news/enrich"

        // ETFs
        case .getETFDetail(let symbol, _, _):
            return "/api/v1/etfs/\(symbol)"
        case .getETFQuote(let symbol, _, _):
            return "/api/v1/etfs/\(symbol)/quote"
        case .getETFCore(let symbol, _, _):
            return "/api/v1/etfs/\(symbol)/core"
        case .getETFDividends(let symbol):
            return "/api/v1/etfs/\(symbol)/dividends"
        case .getETFHoldingsRisk(let symbol):
            return "/api/v1/etfs/\(symbol)/holdings-risk"
        case .getETFProfile(let symbol):
            return "/api/v1/etfs/\(symbol)/profile"
        case .getETFNews(let symbol, _, _):
            return "/api/v1/etfs/\(symbol)/news"
        case .enrichETFNews(let symbol, _):
            return "/api/v1/etfs/\(symbol)/news/enrich"

        // Commodities
        case .getCommodityDetail(let symbol, _, _):
            return "/api/v1/commodities/\(symbol)"
        case .getCommodityQuote(let symbol, _, _):
            return "/api/v1/commodities/\(symbol)/quote"
        case .getCommodityCore(let symbol, _, _):
            return "/api/v1/commodities/\(symbol)/core"
        case .getCommodityNews(let symbol, _, _):
            return "/api/v1/commodities/\(symbol)/news"
        case .enrichCommodityNews(let symbol, _):
            return "/api/v1/commodities/\(symbol)/news/enrich"

        // Chart history. The asset's raw value IS the router prefix; the symbol goes in raw,
        // like every detail path above (`URLComponents.path` percent-encodes `^GSPC`).
        case .getChartHistory(let asset, let symbol, _, _, _, _):
            return "/api/v1/\(asset.rawValue)/\(symbol)/chart/history"
        case .getAssetChart(let asset, let symbol, _, _):
            return "/api/v1/\(asset.rawValue)/\(symbol)/chart"
        case .getExtendedHours(let asset, let symbol, _, _):
            return "/api/v1/\(asset.rawValue)/\(symbol)/extended-hours"

        // Watchlist
        case .getWatchlist:
            return "/api/v1/watchlist"
        case .addToWatchlist, .removeFromWatchlist:
            return "/api/v1/watchlist"

        // Tracking
        case .getTrackingAssets:
            return "/api/v1/tracking/assets"
        case .bulkUpdateHoldings:
            return "/api/v1/tracking/assets/holdings"
        case .getPortfolioInsights:
            return "/api/v1/tracking/portfolio-insights"
        case .getEarningsLive(let ticker, _, _):
            return "/api/v1/tracking/earnings/\(ticker)/live"

        // Portfolios
        case .getPortfolios, .createPortfolio:
            return "/api/v1/portfolios"
        case .renamePortfolio(let id, _), .deletePortfolio(let id):
            return "/api/v1/portfolios/\(id)"
        case .setPortfolioTickers(let id, _):
            return "/api/v1/portfolios/\(id)/tickers"
        case .setPortfolioHoldings(let id, _):
            return "/api/v1/portfolios/\(id)/holdings"
        case .reorderPortfolios:
            return "/api/v1/portfolios/reorder"
        case .activatePortfolio(let id):
            return "/api/v1/portfolios/\(id)/activate"
        case .getPortfolioInsightsForPortfolio(let id):
            return "/api/v1/portfolios/\(id)/insights"
        case .getPortfolioQuality(let id):
            return "/api/v1/portfolios/\(id)/insights/quality"
        case .getPortfolioDigest(let id), .generatePortfolioDigest(let id):
            return "/api/v1/portfolios/\(id)/digest"
        case .setPortfolioDigestSchedule:
            return "/api/v1/portfolios/digest/schedule"

        // Research
        case .generateResearch:
            return "/api/v1/research/generate"
        case .getResearchStatus(let reportId):
            return "/api/v1/research/reports/\(reportId)/status"
        case .getResearchReport(let reportId):
            return "/api/v1/research/reports/\(reportId)"
        case .getResearchReportPDF(let reportId):
            return "/api/v1/research/reports/\(reportId)/pdf"
        case .regenerateResearchReportPDF(let reportId):
            return "/api/v1/research/reports/\(reportId)/pdf/regenerate"
        case .getResearchTickerReport(let reportId):
            return "/api/v1/research/reports/\(reportId)/ticker-report"
        case .getMyReports:
            return "/api/v1/research/reports"
        case .rateReport(let reportId, _, _):
            return "/api/v1/research/reports/\(reportId)/rate"
        case .deleteReport(let reportId, _):
            return "/api/v1/research/reports/\(reportId)"

        // Updates screen
        case .getUpdatesTabs:
            return "/api/v1/updates/tabs"
        case .getUpdatesFeed:
            return "/api/v1/updates/feed"
        case .getWidgetMarketMover:
            return "/api/v1/widget/market-mover"
        case .getWidgetPortfolioMover:
            return "/api/v1/widget/portfolio-mover"
        case .getWidgetToken:
            return "/api/v1/widget/token"
        case .registerWidgetPushToken:
            return "/api/v1/widget/push-token"
        case .enrichUpdatesNews:
            return "/api/v1/updates/news/enrich"
        case .getSentimentTrend:
            return "/api/v1/updates/sentiment-trend"

        // Chat
        case .getChatStarters:
            return "/api/v1/chat/starters"
        case .listChatSessions:
            return "/api/v1/chat/sessions"
        case .createChatSession:
            return "/api/v1/chat/sessions"
        case .sendChatMessage(let sessionId, _, _, _, _):
            return "/api/v1/chat/sessions/\(sessionId)/messages"
        case .streamChatMessage(let sessionId, _, _, _, _):
            return "/api/v1/chat/sessions/\(sessionId)/messages/stream"
        case .getChatHistory(let sessionId):
            return "/api/v1/chat/sessions/\(sessionId)"
        case .updateChatSession(let sessionId, _, _):
            return "/api/v1/chat/sessions/\(sessionId)"
        case .deleteChatSession(let sessionId):
            return "/api/v1/chat/sessions/\(sessionId)"

        // Whales
        case .getWhaleList:
            return "/api/v1/whales"
        case .getWhaleActivity:
            return "/api/v1/whales/activity"
        case .getWhaleProfile(let whaleId):
            return "/api/v1/whales/\(whaleId)/profile"
        case .getWhaleTradeGroups(let whaleId):
            return "/api/v1/whales/\(whaleId)/trade-groups"
        case .getWhaleTradeGroupDetail(let whaleId, let groupId):
            return "/api/v1/whales/\(whaleId)/trade-groups/\(groupId)"
        case .followWhale(let whaleId):
            return "/api/v1/whales/\(whaleId)/follow"
        case .unfollowWhale(let whaleId):
            return "/api/v1/whales/\(whaleId)/follow"

        // Home
        case .getHomeDashboard:
            return "/api/v1/home/dashboard"
        case .getSignalDetail(let kind, let ticker):
            return "/api/v1/home/signals/\(kind)/\(ticker)"
        case .getThemeDetail(let slug):
            return "/api/v1/home/themes/\(slug)"
        case .getTrillionClubDetail(let slug):
            return "/api/v1/home/trillion-club/\(slug)"

        // Learn / Investor Journey
        case .getJourney:
            return "/api/v1/learn/journey"

        // Learn / Money Moves
        case .getMoneyMoves:
            return "/api/v1/learn/money-moves"

        // Learn / Book narration URLs
        case .getBooksAudio:
            return "/api/v1/learn/books/audio"

        // Learn / Book Library progress
        case .getLearnProgress(let contentType):
            return "/api/v1/learn/progress/\(contentType)"
        case .completeLearnItem(let contentType, _):
            return "/api/v1/learn/progress/\(contentType)"
        case .uncompleteLearnItem(let contentType, _):
            return "/api/v1/learn/progress/\(contentType)"

        // Learn / Book bookmarks (key travels in the body, not the path)
        case .getBookBookmarks, .addBookBookmark, .removeBookBookmark:
            return "/api/v1/learn/bookmarks"

        // Learn / Money Move bookmark (slug travels in the body, not the path)
        case .getMoneyMoveBookmark, .setMoneyMoveBookmark, .removeMoneyMoveBookmark:
            return "/api/v1/learn/money-move-bookmark"

        // Personas
        case .getPersonas:
            return "/api/v1/research/personas"

        // Trending
        case .getTrendingAnalyses:
            return "/api/v1/research/trending"
        }
    }

    // MARK: - Billable reads

    /// A GET that SPENDS credits: `GET /stocks/{ticker}/report` precharges a report's credits
    /// on a cache miss (refunded only if the report is not delivered). `APIClient` must never
    /// re-send it on its own — not after a bare 5xx, not through the DEBUG failover — for the
    /// same reason it never re-sends a POST (see `HTTPMethod.isSafeToRetryAfterServerError`):
    /// a 5xx or a dropped connection says nothing about whether the server already charged,
    /// so a silent second send double-bills one tap. The user's own Retry is a decision; an
    /// automatic one is not.
    ///
    /// `nonisolated` for the same reason as `method`: `APIClient` is a plain `actor`.
    nonisolated var isBillableRead: Bool {
        if case .getTickerReport = self { return true }
        // The report's cached read never charges (its own path: a server from before it answers
        // 404), but it sits beside the paid door: never auto-resent either.
        if case .getCachedTickerReport = self { return true }
        return false
    }

    // MARK: - Method

    nonisolated var method: HTTPMethod {
        switch self {
        case .trackEvents,
             .signIn, .signUp, .refreshToken, .signOut, .signOutAllDevices, .reauthenticate,
             .forgotPassword, .resetPassword, .changePassword, .setPassword,
             .changeEmail, .confirmEmailChange,
             .resendConfirmation, .confirmEmail, .oauthSignIn, .sessionExchange, .verifyPurchase,
             .addToWatchlist, .generateResearch, .rateReport,
             .createChatSession, .sendChatMessage, .streamChatMessage,
             .completeLearnItem, .addBookBookmark,
             .followWhale, .enrichStockNews, .enrichCryptoNews, .enrichIndexNews, .enrichCommodityNews,
             .enrichETFNews,
             .enrichUpdatesNews,
             .updateAvatar,
             .createPortfolio, .regenerateResearchReportPDF,
             .prewarmReportCollection,
             .claimGuestData,
             .recordSearchPick,
             // POST, so `APIClient` never re-sends it after a 5xx or a dropped connection: each
             // send may claim one of the week's capped attempts. Its GET twin falls to `.GET`.
             .generatePortfolioDigest:
            return .POST

        case .updateProfile, .updateChatSession:
            return .PATCH

        case .bulkUpdateHoldings,
             .renamePortfolio, .setPortfolioTickers, .setPortfolioHoldings, .reorderPortfolios,
             .activatePortfolio,
             .updateMySettings, .updateMyInvestorProfile,
             // PUT, not POST: the saved topic is a single-valued resource and this REPLACES it.
             .setMoneyMoveBookmark,
             // PUT: the grant row holds ONE push token, and this replaces (or clears) it.
             .registerWidgetPushToken,
             // PUT: one record per account, replaced (ON) or deleted (OFF); safe to resend.
             .setPortfolioDigestSchedule:
            return .PUT

        case .registerDevice, .markNotificationsRead, .createPriceAlert, .recordTermsAcceptance:
            return .POST

        case .updatePriceAlert:
            return .PATCH

        case .removeFromWatchlist, .deleteReport, .deleteChatSession,
             .unfollowWhale, .deletePortfolio, .removeBookBookmark, .uncompleteLearnItem,
             .removeMoneyMoveBookmark,
             .deleteAccount, .unregisterDevice, .deletePriceAlert,
             .deleteAvatar:
            return .DELETE

        default:
            return .GET
        }
    }

    // MARK: - Query Parameters

    nonisolated var queryParameters: [String: String]? {
        switch self {
        case .searchStocks(let query, let limit):
            return ["q": query, "limit": String(limit)]

        case .listNotifications(let limit, let before):
            var q = ["limit": String(limit)]
            // Omitted on the first page so that request line stays byte-identical.
            if let before, !before.isEmpty { q["before"] = before }
            return q

        case .lookupNotification(let dedupKey):
            return ["dedup_key": dedupKey]

        case .getBooksAudio:
            // The core times compiled into this build describe these recordings and no others.
            return ["audio_rev": String(BookAudioInfo.libraryRevision)]

        case .getEarningsLive(_, let reportDate, let history):
            // Each omitted when it says nothing: no date lets the server pick the report, and
            // the sheet's ask (history on) keeps the request line it always had.
            var q: [String: String] = [:]
            if let reportDate, !reportDate.isEmpty { q["report_date"] = reportDate }
            if !history { q["history"] = "false" }
            return q.isEmpty ? nil : q

        case .listCreditHistory(let limit, let before):
            var q = ["limit": String(limit)]
            // Same first-page rule as the inbox above.
            if let before, !before.isEmpty { q["before"] = before }
            return q

        case .listPriceAlerts(let ticker):
            // No ticker = the whole list (the settings screen); a ticker = just that
            // symbol's rules, which is what the detail-screen bell needs.
            guard let ticker, !ticker.isEmpty else { return nil }
            return ["ticker": ticker.uppercased()]

        case .getStockNews(_, let limit, let offset),
             .getCryptoNews(_, let limit, let offset),
             .getIndexNews(_, let limit, let offset),
             .getCommodityNews(_, let limit, let offset),
             .getETFNews(_, let limit, let offset):
            // The five detail News tabs. `offset` only past the first page, exactly as
            // `getUpdatesFeed` does: page 0's request line stays byte-identical.
            var q = ["limit": String(limit)]
            if offset > 0 { q["offset"] = String(offset) }
            return q

        case .deleteReport(_, let forRetry):
            // Omitted on a plain delete so that request line stays byte-identical.
            return forRetry ? ["intent": "retry"] : nil

        case .getSentimentTrend(let scope, let days):
            return ["scope": scope, "days": String(days)]

        case .getUpdatesFeed(let scope, let limit, let offset):
            var q = ["scope": scope, "limit": String(limit)]
            // Omit offset on page 0 so the request line stays byte-identical to
            // the pre-pagination one — same URL, same CDN/cache key.
            if offset > 0 { q["offset"] = String(offset) }
            return q

        case .getStockOverview(_, let range, let interval, let extendedHours),
             .getStockOverviewCore(_, let range, let interval, let extendedHours):
            var params = ["range": range]
            if let interval = interval { params["interval"] = interval }
            if extendedHours { params["extended_hours"] = "true" }
            return params

        case .getStockChart(_, let range, let interval, let extendedHours):
            var params = ["range": range]
            if let interval = interval { params["interval"] = interval }
            if extendedHours { params["extended_hours"] = "true" }
            return params

        case .getTickerReport(_, let persona):
            return ["persona": persona]

        case .getCachedTickerReport(_, let persona):
            return ["persona": persona]

        case .getCryptoDetail(_, let range, let interval):
            var params = ["range": range]
            if let interval = interval { params["interval"] = interval }
            return params

        case .getCryptoChart(_, let range, let interval),
             .getAssetChart(_, _, let range, let interval):
            var params = ["range": range]
            if let interval = interval { params["interval"] = interval }
            return params

        case .getChartHistory(let asset, _, let interval, let before, let limit, let extendedHours):
            var params = ["interval": interval, "before": before]
            // Omitted when nil so the server's own page size applies.
            if let limit { params["limit"] = String(limit) }
            // Stocks only: the other four routes take no such parameter.
            if extendedHours, case .stocks = asset { params["extended_hours"] = "true" }
            return params

        case .getIndexDetail(_, let range, let interval):
            var params = ["range": range]
            if let interval = interval { params["interval"] = interval }
            return params

        case .getETFDetail(_, let range, let interval):
            var params = ["range": range]
            if let interval = interval { params["interval"] = interval }
            return params

        case .getCommodityDetail(_, let range, let interval):
            var params = ["range": range]
            if let interval = interval { params["interval"] = interval }
            return params

        case .getIndexCore(_, let range, let interval),
             .getETFCore(_, let range, let interval),
             .getCommodityCore(_, let range, let interval),
             .getCryptoCore(_, let range, let interval):
            var params = ["range": range]
            if let interval = interval { params["interval"] = interval }
            return params

        case .getExtendedHours(_, _, let interval, let overnight):
            return overnight ? ["interval": interval, "overnight": "true"] : ["interval": interval]

        case .getCommodityQuote(_, let range, let interval),
             .getETFQuote(_, let range, let interval),
             .getIndexQuote(_, let range, let interval):
            var params: [String: String] = [:]
            if let range = range { params["range"] = range }
            if let interval = interval { params["interval"] = interval }
            return params

        case .getMyReports(let limit, let before):
            var q = ["limit": String(limit)]
            if let before { q["before"] = before }
            return q

        case .listChatSessions(let limit, let offset):
            return ["limit": String(limit), "offset": String(offset)]

        case .getWhaleList(let category):
            if let category = category {
                return ["category": category]
            }
            return nil

        default:
            return nil
        }
    }

    // MARK: - Body

    nonisolated var body: (any Encodable & Sendable)? {
        switch self {
        case .trackEvents(let batch):
            return batch

        case .signIn(let email, let password):
            return SignInRequest(email: email, password: password)

        case .signUp(let email, let password, let displayName):
            return SignUpRequest(email: email, password: password, displayName: displayName)

        case .refreshToken(let refreshToken, let widgetHoldingsGrant):
            // nil, not false, when the widget does not ask: the field is then absent on the wire.
            return RefreshTokenRequest(
                refreshToken: refreshToken, widgetHoldingsGrant: widgetHoldingsGrant ? true : nil
            )

        case .signOut(let refreshToken):
            // No body at all when there is nothing to send: the server reads the bearer's `sid`.
            return refreshToken.map { LogoutRequest(refreshToken: $0) }

        case .reauthenticate(let body):
            return body

        case .forgotPassword(let email):
            return ForgotPasswordRequest(email: email)

        case .resetPassword(let email, let code, let newPassword):
            return ResetPasswordRequest(email: email, code: code, newPassword: newPassword)

        case .changePassword(let currentPassword, let newPassword):
            return ChangePasswordRequest(
                currentPassword: currentPassword, newPassword: newPassword
            )

        case .setPassword(let code, let newPassword):
            return SetPasswordRequest(code: code, newPassword: newPassword)

        case .changeEmail(let newEmail, let currentPassword, let code):
            return ChangeEmailRequest(newEmail: newEmail, currentPassword: currentPassword, code: code)

        case .confirmEmailChange(let currentCode, let newCode):
            return ConfirmEmailChangeRequest(currentCode: currentCode, newCode: newCode)

        case .resendConfirmation(let email):
            return ResendConfirmationRequest(email: email)

        case .confirmEmail(let email, let code, let password):
            return ConfirmEmailRequest(email: email, code: code, password: password)

        case .oauthSignIn(let provider, let idToken, let nonce, let displayName, let authorizationCode):
            return OAuthSignInRequest(
                provider: provider, idToken: idToken, nonce: nonce, displayName: displayName,
                authorizationCode: authorizationCode
            )

        case .sessionExchange(let supabaseAccessToken):
            return SessionExchangeRequest(supabaseAccessToken: supabaseAccessToken)

        case .verifyPurchase(let signedTransaction):
            return VerifyPurchaseRequestBody(signedTransaction: signedTransaction)

        case .updateProfile(let displayName):
            return UpdateProfileRequest(displayName: displayName)

        case .updateAvatar(let imageBase64):
            // `keyEncodingStrategy = .convertToSnakeCase` turns this into `image_base64`.
            return UpdateAvatarRequestBody(imageBase64: imageBase64)

        case .updateMySettings(let preferences):
            return UpdateUserSettingsRequestBody(preferences: preferences)

        case .updateMyInvestorProfile(let body):
            return body

        case .registerDevice(let token, let platform, let environment):
            return DeviceRegisterRequestBody(token: token, platform: platform, environment: environment)

        case .recordTermsAcceptance(let termsVersion, let surface):
            return TermsAcceptanceRequestBody(termsVersion: termsVersion, surface: surface)

        case .unregisterDevice(let token):
            // Same body shape; the backend reads only `token` and scopes the delete to the caller.
            return DeviceRegisterRequestBody(token: token, platform: "ios", environment: nil)

        case .registerWidgetPushToken(let grantId, let token, let environment):
            return WidgetPushTokenRequestBody(grantId: grantId, token: token, environment: environment)

        case .markNotificationsRead(let ids, let dedupKeys, let all):
            return MarkNotificationsReadRequestBody(ids: ids, dedupKeys: dedupKeys, all: all)

        case .createPriceAlert(let ticker, let kind, let threshold, let assetType, let repeatMode):
            return CreatePriceAlertRequestBody(
                ticker: ticker, kind: kind, threshold: threshold,
                assetType: assetType, repeatMode: repeatMode
            )

        case .updatePriceAlert(_, let threshold, let isActive, let repeatMode):
            return UpdatePriceAlertRequestBody(
                threshold: threshold, isActive: isActive, repeatMode: repeatMode
            )

        case .addToWatchlist(let stockId, let assetType):
            return AddToWatchlistRequest(stockId: stockId, assetType: assetType)

        case .completeLearnItem(_, let key), .uncompleteLearnItem(_, let key):
            return CompleteLearnItemRequest(key: key)

        case .addBookBookmark(let key), .removeBookBookmark(let key):
            return BookBookmarkRequest(bookKey: key)

        case .setMoneyMoveBookmark(let slug), .removeMoneyMoveBookmark(let slug):
            return MoneyMoveBookmarkRequest(slug: slug)

        case .removeFromWatchlist(let stockId, let assetType, let onlyIfUnreferenced):
            return RemoveFromWatchlistRequest(
                stockId: stockId, assetType: assetType,
                onlyIfUnreferenced: onlyIfUnreferenced ? true : nil
            )

        case .generateResearch(let stockId, let persona, let askIfRepeat):
            return GenerateResearchRequest(
                stockId: stockId, investorPersona: persona, askIfRepeat: askIfRepeat)

        case .rateReport(_, let rating, let feedback):
            return RateReportRequest(rating: rating, feedback: feedback)

        case .createChatSession(let stockId, let contextType, let referenceId):
            return CreateChatSessionRequest(stockId: stockId, contextType: contextType, referenceId: referenceId)

        case .sendChatMessage(_, let message, let context, let contextType, let referenceId):
            return SendChatMessageRequest(message: message, context: context, contextType: contextType, referenceId: referenceId)

        case .streamChatMessage(_, let message, let context, let contextType, let referenceId):
            return SendChatMessageRequest(message: message, context: context, contextType: contextType, referenceId: referenceId)

        case .updateChatSession(_, let title, let isSaved):
            return UpdateChatSessionRequestBody(title: title, isSaved: isSaved)

        case .bulkUpdateHoldings(let items):
            // FastAPI accepts a JSON array as the body when the route handler
            // declares its parameter as `List[BulkHoldingUpdateItem]`.
            return items

        case .enrichStockNews(_, let articleIds):
            return EnrichStockNewsRequest(articleIds: articleIds)

        case .enrichCryptoNews(_, let articleIds):
            return EnrichStockNewsRequest(articleIds: articleIds)

        case .enrichIndexNews(_, let articleIds):
            return EnrichStockNewsRequest(articleIds: articleIds)

        case .enrichETFNews(_, let articleIds):
            return EnrichStockNewsRequest(articleIds: articleIds)

        case .enrichCommodityNews(_, let articleIds):
            return EnrichStockNewsRequest(articleIds: articleIds)

        case .enrichUpdatesNews(let scope, let articleIds):
            return EnrichUpdatesNewsRequest(scope: scope, articleIds: articleIds)

        case .createPortfolio(let name):
            return CreatePortfolioRequestBody(name: name)

        case .renamePortfolio(_, let name):
            return RenamePortfolioRequestBody(name: name)

        case .setPortfolioTickers(_, let tickers):
            return SetPortfolioTickersRequestBody(tickers: tickers)

        case .setPortfolioHoldings(_, let items):
            return SetPortfolioHoldingsRequestBody(items: items)

        case .reorderPortfolios(let ids):
            return ReorderPortfoliosRequestBody(portfolioIds: ids)

        case .setPortfolioDigestSchedule(let enabled):
            return PortfolioDigestScheduleRequestBody(enabled: enabled)

        case .recordSearchPick(let symbol, let type):
            return SearchPickRequest(symbol: symbol, type: type)

        default:
            return nil
        }
    }

    // MARK: - Auth Endpoint

    /// The auth flow endpoints themselves. The APIClient's 401 → refresh → retry
    /// interceptor skips these so a failed login/refresh surfaces instead of looping.
    nonisolated var isAuthEndpoint: Bool {
        switch self {
        case .signIn, .signUp, .refreshToken, .signOut,
             .forgotPassword, .resetPassword,
             .resendConfirmation, .confirmEmail, .oauthSignIn, .sessionExchange:
            return true
        // .changePassword and .setPassword are deliberately NOT here: both are authenticated
        // requests, so they should still get the 401 -> refresh -> retry interceptor. Safe for
        // .setPassword despite its single-use OTP — a 401 comes from the auth dependency, which
        // runs BEFORE the handler body, so the replayed attempt is the first one to reach
        // `verify_otp` and the code has not been consumed.
        default:
            return false
        }
    }

    // MARK: - Auth Policy

    /// What a call to this endpoint needs from the caller's identity.
    ///
    /// This switch is **deliberately exhaustive — do NOT add a `default:` arm.** The predecessor
    /// (`requiresAuth: Bool`) ended in `default: return true`, and that single line was wrong for
    /// **27 of the 42 endpoints** it swept up: watchlist, tracking, every portfolio route, all nine
    /// research routes, `/users/me/credits` and analytics are all guest-capable on the backend
    /// (`get_watchlist_identity` / `get_research_identity` / `get_current_user_or_guest` /
    /// `get_identity_only_user`), and two more were fully public. Nothing enforced the flag, so the
    /// errors were invisible — the moment `APIClient` started honouring it, a `default: true` would
    /// have locked every signed-out user out of features that work today.
    ///
    /// Exhaustiveness makes that impossible: a new endpoint does not compile until someone decides
    /// which of the three answers applies. Pair any change here with the backend dependency on the
    /// matching route — `tests/test_ios_auth_policy_parity.py` asserts the two agree.
    /// The address a per-EMAIL rate limit applies to on this route, so `APIClient` can attach
    /// the install's lockout exemption (`X-Device-Token`, see `DeviceProofStore`). Exactly the
    /// three credential routes the backend limits per email; nil everywhere else.
    ///
    /// `.confirmEmail` is limited per email too, but deliberately WITHOUT the proof relaxation:
    /// its secret is an emailed code, and a proof would widen the guessing budget for it.
    /// The account-deletion re-authentication proof, sent as `X-Caydex-Reauth` (SEC-11). Only
    /// `.deleteAccount` carries one; nil everywhere else and when the caller has none.
    nonisolated var reauthProof: String? {
        if case .deleteAccount(let token) = self { return token }
        return nil
    }

    nonisolated var deviceProofEmail: String? {
        switch self {
        case .signIn(let email, _), .forgotPassword(let email), .resetPassword(let email, _, _):
            return email
        default:
            return nil
        }
    }

    nonisolated var authPolicy: AuthPolicy {
        switch self {

        // ── Public: reachable with no credential ────────────────────────────────────────
        //
        // ELEVEN cases, and the list is deliberately hard to grow. Everything else in the app is
        // `.signInRequired` — see the licence note under "Account-only" below.

        // Pre-session auth flows. Password recovery in particular must be reachable
        // WITHOUT a token — it exists for people who cannot sign in. Gating any of these is
        // an unbreakable loop: `APIClient.buildRequest` throws `APIError.authRequired` before
        // any network I/O, so you could never obtain the token that grants the token.
        // `.confirmEmail` (2026-11-26) is the ninth: confirming a new account's address is
        // what produces its FIRST session, so gating it would strand every new account.
        case .signIn, .signUp, .refreshToken,
             .forgotPassword, .resetPassword,
             .resendConfirmation, .confirmEmail, .oauthSignIn, .sessionExchange:
            return .public

        // The two price catalogues. They carry no FMP data and no user data, and
        // `PaywallSignInGate.swift` renders the plan list before an account exists.
        // Only BUYING is gated — `verifyPurchase` is `.signInRequired` below, because
        // consumables are not restorable by Apple, so credits must attach to a real account
        // or a reinstall loses money the user actually spent.
        case .getPlanCatalog, .getCreditPackCatalog:
            return .public

        // ── Guest-allowed: exactly one, and it is deliberate ────────────────────────────
        //
        // Analytics resolves through `get_identity_only_user`, the one backend dependency that
        // must NEVER raise (`.claude/rules/auth.md` §4): the module promises in its own
        // docstring that instrumentation cannot break the product, and the iOS `Analytics`
        // actor drops the whole batch on any error. Gating it would also delete the
        // pre-sign-up funnel — `app_open`, onboarding, signup conversion — which is the only
        // instrument that can measure what the sign-in wall costs in installs.
        case .trackEvents:
            return .guestAllowed

        // ── Account-only: everything else ───────────────────────────────────────────────
        //
        // 🔒 WHY, because this reverses a documented product decision. FMP's signed Order Form
        // grants **End-User Display Rights** — Exhibit A's *Access-Restricted External
        // Display* — which permits showing their data only "through the Licensee's
        // authenticated platform". Public External Display was priced, evaluated and DECLINED
        // on 2026-09-04. So a signed-out 200 on a market-data route is a licence breach, not a
        // product choice, and that is why ~100 cases moved here at once.
        //
        // The counter-argument that used to live here — App Store Guideline 5.1.1(v), "if your
        // app doesn't include significant account-based features, let people use it without a
        // login" — is answered by the second half of its own sentence: credits, paid AI
        // reports, watchlists, portfolios and subscriptions ARE significant account-based
        // features. Keep that reasoning to hand for App Review.
        //
        // A tokenless call is refused by `APIClient.buildRequest` before it goes out, and
        // surfaces through `AppActions.reportMutationFailure` → the sign-in wall.

        // Search chips. The item names are FMP-derived (auth.md §1a), and a pick needs an
        // account by product decision — an anonymous caller could mint picks at will.
        case .getSearchTrending, .recordSearchPick:
            return .signInRequired

        // Stock market data.
        case .searchStocks, .getStock, .getStockOverview, .getStockOverviewCore, .getStockQuote,
             .getStockFundamentals, .getStockNews, .enrichStockNews, .getStockChart,
             .getAnalystAnalysis, .getSentimentAnalysis, .getTechnicalAnalysis,
             .getTechnicalAnalysisDetail, .getChartEvents, .getEarnings, .getGrowth,
             .getProfitPower, .getRevenueBreakdown, .getHealthCheck, .getSignalOfConfidence,
             .getHoldersData:
            return .signInRequired

        // Index / crypto / ETF / commodity detail, including the fast-core first-paint slices.
        // Crypto prices come from CoinGecko rather than FMP, but crypto NEWS is FMP's Market
        // News package and the screens are indistinguishable to a user, so they move together.
        case .getIndexDetail, .getIndexNews, .enrichIndexNews,
             .getCryptoDetail, .getCryptoNews, .enrichCryptoNews, .getCryptoFearGreed,
             .getCryptoSentiment, .getCryptoTechnicalAnalysis, .getCryptoTechnicalAnalysisDetail,
             .getETFDetail, .getETFDividends, .getETFHoldingsRisk, .getETFProfile, .getETFNews,
             .enrichETFNews, .getETFQuote, .getIndexQuote,
             .getCommodityDetail, .getCommodityQuote, .getCommodityNews,
             .enrichCommodityNews,
             .getIndexCore, .getETFCore, .getCommodityCore, .getCryptoCore,
             .getCryptoChart:
            return .signInRequired

        // Older chart bars for all five detail screens. Every one of the five routers is
        // strict at the router level (`get_current_user_id`), and the bars are the same
        // licensed price data as the detail payloads they extend.
        case .getChartHistory, .getAssetChart:
            return .signInRequired

        // The detail header's after-hours line and the 1D gray tail (2026-12-08): licensed
        // FMP intraday bars behind the same router-level strict dependency — born gated.
        case .getExtendedHours:
            return .signInRequired

        // Home, Updates, themes, and the research meta lists.
        case .getUpdatesFeed, .enrichUpdatesNews, .getUpdatesTabs, .getSentimentTrend,
             .getHomeDashboard,
             .getThemeDetail,
             // FMP-sourced 13F data + market caps: End-User Display Rights are
             // authenticated-only (auth.md §1a), and the `/home` router requires a session.
             .getTrillionClubDetail,
             .getPersonas, .getTrendingAnalyses:
            return .signInRequired

        // The widget's two modes, plus the token mint. ⚠️ A widget extension is a separate
        // process that cannot reach `APIClient`'s token. `WidgetRefreshService` runs in the APP,
        // fetches both modes, and writes a snapshot to the App Group;
        // `AppState.discardDataForEndedSession()` clears it on sign-out, or FMP prices would sit
        // on the Home Screen after the session ended.
        //
        // ⚠️ `.signInRequired` here describes what **`APIClient`** must do, and it is still
        // exactly right: every call through this client needs a session. The extension bypasses
        // `APIClient` entirely and authenticates `/widget/market-mover` with a widget token
        // (`WidgetMarketFetcher`), which the backend accepts on that ONE route via
        // `get_widget_caller`. Do not weaken this to `.public` to "make the widget work" — the
        // widget does not come through here, and the route serves FMP data, which End-User
        // Display Rights forbid serving to an unauthenticated caller.
        //
        // `.registerWidgetPushToken` belongs here for the same reason: the APP uploads the
        // WidgetKit push token with its session (`PUT /widget/push-token` sits on the strict
        // router). The Holdings grant's two routes (`/widget/holdings-mover`,
        // `/widget/holdings-grant/revoke`) have NO case at all: the grant key authenticates them,
        // `WidgetHoldingsFetcher` sends them outside this client, and the public list stays at
        // eleven.
        case .getWidgetMarketMover, .getWidgetPortfolioMover, .getWidgetToken,
             .registerWidgetPushToken:
            return .signInRequired

        // The caller's own data. Was `.guestAllowed`, partitioned per install off `X-Guest-Id`
        // (migrations 108/110/111/131 dropped the FKs to make that possible). Those rows still
        // exist and are still claimable — `POST /users/me/claim-guest-data` deliberately
        // OUTLIVES the guest product, because it is the only thing that can reunite an
        // existing install's watchlist with the account that install is about to create.
        case .getUserCredits,
             .getWatchlist, .addToWatchlist, .removeFromWatchlist,
             .getTrackingAssets, .bulkUpdateHoldings, .getPortfolioInsights,
             // FMP data, displayed only on the authenticated app (the Order Form), like the feed.
             .getEarningsLive,
             .getPortfolios, .createPortfolio, .renamePortfolio, .deletePortfolio,
             .setPortfolioTickers, .setPortfolioHoldings, .reorderPortfolios,
             .activatePortfolio, .getPortfolioInsightsForPortfolio, .getPortfolioQuality,
             // The weekly AI summary (2026-12-10): FMP-derived weekly moves of the caller's own
             // holdings, written by Cay AI. Both routes are strict on the backend
             // (`get_watchlist_identity`, which requires an account), and Pro/Max-gated there.
             .getPortfolioDigest, .generatePortfolioDigest,
             // The Saturday summary's record (migration 220): the account's own setting, strict
             // on the backend (`get_watchlist_identity`).
             .setPortfolioDigestSchedule:
            return .signInRequired

        // Chat. The transcript is the caller's own, but the answers are built from FMP data
        // through `agents/fmp_tools.py`, so it is account-only on both counts.
        case .listChatSessions, .createChatSession, .sendChatMessage, .streamChatMessage,
             .getChatHistory, .updateChatSession, .deleteChatSession,
             // `getChatStarters` belongs here rather than with the catalogues: a few of its
             // chips name tickers that moved today, which is FMP-derived data and therefore
             // authenticated-platform-only under the Order Form (auth.md §1a).
             .getChatStarters:
            return .signInRequired

        // Learn. The content is our OWN — no FMP anywhere in `learn.py` — so the licence does
        // not force this one; the hard wall does. Recorded so a future reader knows Learn could
        // be re-opened without touching the FMP contract, if the wall is ever softened.
        case .getLearnProgress, .completeLearnItem, .uncompleteLearnItem,
             .getBookBookmarks, .addBookBookmark, .removeBookBookmark,
             .getMoneyMoveBookmark, .setMoneyMoveBookmark, .removeMoneyMoveBookmark,
             .getJourney, .getMoneyMoves, .getBooksAudio:
            return .signInRequired

        // Whales / 13F. FMP's Institutional Ownership package, plus congress disclosures.
        case .getWhaleList, .getWhaleProfile,
             .getWhaleTradeGroups, .getWhaleTradeGroupDetail,
             .getSignalDetail:
            return .signInRequired

        // ── Sign-in required: the backend uses strict `get_current_user(_id)` ────────────
        //
        // A tokenless call here is answered 401 AUTH_REQUIRED, so `APIClient` short-circuits it
        // into the Sign In Required affordance instead of spending a round trip to be refused.

        // Follows are account-scoped: `whale_follows.user_id` is FK-bound to `public.users`
        // (ON DELETE CASCADE), so a per-install guest id cannot be stored there without the
        // migration-108 treatment. Decision recorded: follow stays account-only.
        case .followWhale, .unfollowWhale, .getWhaleActivity:
            return .signInRequired

        // AI GENERATION IS ACCOUNT-ONLY. These were `.guestAllowed`, and that was the app's one
        // unbounded cost exposure: guest metering keys on `guest_user_id_for(X-Guest-Id)` — a
        // UUID5 of a header the CLIENT picks — so rotating it handed out a fresh
        // GUEST_REPORT_MONTHLY_LIMIT on every request. Each report is ~17 Gemini + ~20 FMP
        // calls, no per-IP limit backs it up, and guest credits don't meter (the sentinel is
        // seeded 100,000). Beyond the bill, saturating REPORT_GET_MAX_INFLIGHT (24) makes
        // PAYING users see 409 SYSTEM_BUSY.
        //
        // A free account is seeded 50 credits and a report costs 20, so signing up buys 2
        // reports/month against the guest's 1 — the taster gets bigger, and the signup ask moves
        // to the moment someone actually wants an analysis. Browsing, watchlist, portfolios,
        // Learn and general chat stay open (App Store 5.1.1(v)).
        //
        // BOTH generation paths must be listed or the gate leaks: `/research/generate` is the
        // deep path, `GET /stocks/{t}/report` the direct one, and they cost the same on a miss.
        case .generateResearch, .getResearchStatus, .getResearchReport, .getResearchReportPDF,
             .regenerateResearchReportPDF, .getResearchTickerReport, .getMyReports,
             .rateReport, .deleteReport:
            return .signInRequired

        // `prewarmReportCollection` fires ~20 FMP calls on detail view to warm the collection
        // cache — pure waste for a caller who can no longer generate.
        case .getTickerReport, .prewarmReportCollection:
            return .signInRequired

        // The report's cached read: account-only like `getTickerReport`, its free caches only.
        case .getCachedTickerReport:
            return .signInRequired

        case .getCurrentUser, .updateProfile, .deleteAccount, .claimGuestData,
             // Costs storage per use and is durable cross-device identity — account-only, per
             // auth.md §1a. A guest has no `public.users` row to own it.
             .updateAvatar, .deleteAvatar:
            return .signInRequired

        case .getMySubscription, .getMySettings, .updateMySettings,
             .registerDevice, .unregisterDevice, .verifyPurchase:
            return .signInRequired

        // An acceptance is bound to an ACCOUNT (strict `get_current_user_id`, migration 218's
        // FK to public.users): a guest has nothing to bind it to.
        case .recordTermsAcceptance:
            return .signInRequired

        // The investor profile is captured during FIRST-RUN onboarding, before an account
        // exists, so it MUST be guest-allowed — `get_profile_identity` resolves a signed-out
        // caller to a per-install identity and `user_investor_profile.user_id` has no FK
        // (migration 131) so that identity is a valid owner. Marking this `.signInRequired`
        // would make APIClient refuse the call before it left the device, and the onboarding
        // answers would be silently dropped for every user who has not signed up yet — i.e.
        // all of them, at the exact moment we ask. Saving is free on every tier; only
        // APPLYING the profile is gated, and that gate lives on the server.
        // Onboarding captures the investor profile, and it used to run BEFORE an account
        // existed — which is why this pair was guest-allowed. The gate order in `iosApp.swift`
        // is now disclaimer → SIGN-IN → onboarding, so by the time `OnboardingViewModel`
        // PUTs the profile there is a real account to attach it to. ⚠️ Reverse that order and
        // every onboarding answer is dropped on a 401 the client never surfaces.
        case .getMyInvestorProfile, .updateMyInvestorProfile:
            return .signInRequired

        // Push never reaches a guest: `device_tokens` is FK-bound to public.users and
        // auth-only, so a guest inbox is empty by construction and a guest price alert is
        // a rule that can never fire. Both are "durable cross-device identity" by
        // auth.md §1a's tier test — the same tier as settings and devices.
        case .listNotifications, .markNotificationsRead, .lookupNotification,
             .listPriceAlerts, .createPriceAlert, .updatePriceAlert, .deletePriceAlert:
            return .signInRequired

        // `.signInRequired`, like its sibling `.getUserCredits` above. A signed-out caller
        // would resolve to the SHARED guest sentinel, so serving that account's ledger would
        // hand every install one global pool's history. Guests are never metered, so their
        // statement is empty by construction — the backend uses `get_current_user` here for
        // the same reason.
        case .listCreditHistory:
            return .signInRequired

        // Both take `get_current_user_id`. Short-circuiting a tokenless `signOut` is harmless —
        // its only caller already ignores the result — and saves a guaranteed-401 round trip.
        case .signOut, .changePassword, .setPassword:
            return .signInRequired

        // The email change (audit CC-09): both take `get_current_user_id` and act on the
        // caller's own account. NOT auth endpoints (`isAuthEndpoint`), for .setPassword's
        // reason: a 401 comes from the dependency, before any code is checked, so the
        // refresh-and-retry replays a request whose codes were never spent.
        case .changeEmail, .confirmEmailChange:
            return .signInRequired

        // Both take `get_current_user` (2026-11-26, migration 214): sign-out-all and the
        // re-authentication before account deletion act on the caller's own account.
        case .signOutAllDevices, .reauthenticate:
            return .signInRequired
        }
    }

    /// Kept as a thin alias so the debug logger reads naturally. Not a gate — `APIClient`
    /// switches on `authPolicy` directly.
    nonisolated var requiresAuth: Bool { authPolicy == .signInRequired }

    // MARK: - Timeout

    nonisolated var timeout: TimeInterval {
        switch self {
        case .generateResearch, .getTickerReport, .regenerateResearchReportPDF:
            return 120 // 2 minutes for AI generation / inline PDF render
        case .getResearchReportPDF:
            return 60 // binary PDF download
        case .deleteAccount:
            // Purges every table, then revokes Apple's grant, then removes the sign-in. Cut off
            // at 30 s, a deletion that was going to succeed read as a failure.
            return 90
        case .sendChatMessage:
            return 60 // 1 minute for chat
        case .streamChatMessage:
            return 120 // SSE stream stays open while tokens arrive
        case .getTechnicalAnalysis, .getTechnicalAnalysisDetail,
             .getCryptoTechnicalAnalysis, .getCryptoTechnicalAnalysisDetail:
            return 45 // 45 seconds for technical indicator computation
        case .getStockOverview:
            return 60 // 1 minute for aggregated overview (many FMP calls)
        case .getStockOverviewCore,
             .getIndexCore, .getETFCore, .getCommodityCore, .getCryptoCore:
            return 20 // fast subset (quote + cached chart); surface a hang quickly
        case .getCryptoDetail, .getIndexDetail, .getETFDetail, .getCommodityDetail:
            return 60 // 1 minute for aggregated detail
        case .getCryptoSentiment:
            return 60 // 1 minute — first call may warm ApeWisdom cache
        case .getWhaleProfile:
            return 60 // 1 minute for whale profile (may fetch from FMP)
        case .getHomeDashboard:
            // The first screen of every launch. The server bounds each of its six sections
            // (≤ 8 s guards in home_dashboard_service / signals / trillion) plus the users-row
            // read, so a flow silent for 15 s is stalled, not slow: fail it and let the
            // first-load retry (+2 s, +5 s) or the 60 s tick re-send, rather than wait out 30 s.
            // A backend↔iOS test keeps this above the slowest server guard.
            return 15
        case .getPortfolioQuality:
            // The portfolio Snapshots rate up to 10 holdings on five axes on demand (50 reads,
            // cache first); the server caps the whole
            // fan-out at QUALITY_TOTAL_BUDGET_SECONDS (20 s) and answers the rest "Not
            // rated", plus the portfolio and price reads before it. The default 30 s would
            // cut a slow-but-bounded answer into "Couldn't load". Pinned with the server
            // budget by test_portfolio_insights_scoring.py.
            return 45
        case .generatePortfolioDigest:
            // The server writes the summary under ONE overall deadline,
            // PORTFOLIO_DIGEST_DEADLINE_SECONDS (50 s, capped at 55 by its Field), then answers
            // `generating` if its caller's wait ran out. 75 s covers the cap plus the join grace
            // and network margin, so the app never gives up before the server answers. Pinned
            // to the backend's IOS_GENERATE_TIMEOUT_SECONDS by test_portfolio_digest_service.py.
            return 75
        default:
            return 30 // 30 seconds default
        }
    }
}

// MARK: - Request Bodies

nonisolated struct SignInRequest: Encodable, Sendable {
    let email: String
    let password: String
}

nonisolated struct SignUpRequest: Encodable, Sendable {
    let email: String
    let password: String
    let displayName: String
}

/// `widgetHoldingsGrant` is Optional so the synthesised encoder OMITS it (`encodeIfPresent`) unless
/// the widget asked: the encoder's `.convertToSnakeCase` sends it as `widget_holdings_grant`.
nonisolated struct RefreshTokenRequest: Encodable, Sendable {
    let refreshToken: String
    var widgetHoldingsGrant: Bool? = nil
}

/// `PUT /widget/push-token`. Encoded by hand so a nil `token` goes out as an explicit JSON
/// `null` (the server's "clear it"), never as an absent key — the backend model forbids unknown
/// fields and must not have to guess what a missing one meant.
nonisolated struct WidgetPushTokenRequestBody: Encodable, Sendable {
    let grantId: String
    let token: String?
    let environment: String

    enum CodingKeys: String, CodingKey {
        case grantId = "grant_id"
        case token
        case environment
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(grantId, forKey: .grantId)
        try container.encode(token, forKey: .token)
        try container.encode(environment, forKey: .environment)
    }
}

nonisolated struct LogoutRequest: Encodable, Sendable {
    let refreshToken: String
}

/// Exactly ONE credential: `password`; or `provider` + `idToken` (+ `nonce` for Apple), as for
/// `/auth/oauth`; or `supabaseAccessToken` (the web Google flow). nil fields are omitted on the
/// wire (`encodeIfPresent`), which is what the server's "exactly one" check reads.
nonisolated struct ReauthenticateRequestBody: Encodable, Sendable {
    var password: String?
    var provider: String?
    var idToken: String?
    var nonce: String?
    var supabaseAccessToken: String?
    /// Apple only: the fresh single-use authorization code. The server exchanges it for the
    /// refresh token account deletion revokes (SOC-04) — the way an account last signed in on
    /// 1.0–1.03 gets a revocable grant right before it is deleted. `authorization_code` on the
    /// wire (the encoder converts to snake_case); an older backend ignores it.
    var authorizationCode: String?
}

nonisolated struct ReauthenticateResponse: Decodable, Sendable {
    let reauthToken: String
    let expiresIn: Int

    enum CodingKeys: String, CodingKey {
        case reauthToken = "reauth_token"
        case expiresIn = "expires_in"
    }
}

// Password recovery. Property names are camelCase; the encoder's convertToSnakeCase maps
// them to the backend's `new_password` / `current_password`.
nonisolated struct ForgotPasswordRequest: Encodable, Sendable {
    let email: String
}

nonisolated struct ResetPasswordRequest: Encodable, Sendable {
    let email: String
    let code: String
    let newPassword: String
}

nonisolated struct ChangePasswordRequest: Encodable, Sendable {
    let currentPassword: String
    let newPassword: String
}

/// No `currentPassword` (there is none) and no `email` — the server resolves it from the
/// token's subject, so this request cannot be aimed at another account.
nonisolated struct SetPasswordRequest: Encodable, Sendable {
    let code: String
    let newPassword: String
}

/// Exactly one of `currentPassword` / `code` is non-nil; the synthesized `Encodable` omits the
/// nil one, which is what the backend's exactly-one-proof check reads.
nonisolated struct ChangeEmailRequest: Encodable, Sendable {
    let newEmail: String
    let currentPassword: String?
    let code: String?
}

/// No addresses: the server reads both from the account.
nonisolated struct ConfirmEmailChangeRequest: Encodable, Sendable {
    let currentCode: String
    let newCode: String
}

nonisolated struct ResendConfirmationRequest: Encodable, Sendable {
    let email: String
}

/// `{email, code, password}`. The password is the one the user just typed; the server checks
/// the code FIRST, so a password alone never confirms anything.
nonisolated struct ConfirmEmailRequest: Encodable, Sendable {
    let email: String
    let code: String
    let password: String
}

nonisolated struct OAuthSignInRequest: Encodable, Sendable {
    let provider: String
    let idToken: String
    let nonce: String?
    let displayName: String?
    /// → `authorization_code`. The synthesized encoder skips a nil optional, so a Google
    /// sign-in's body is exactly what it was before.
    let authorizationCode: String?
}

nonisolated struct SessionExchangeRequest: Encodable, Sendable {
    let supabaseAccessToken: String
}

/// POST /billing/verify body. Only the signed blob — deliberately NOT a product id or
/// tier, so the client cannot influence what it gets entitled to.
nonisolated struct VerifyPurchaseRequestBody: Encodable, Sendable {
    let signedTransaction: String
}

/// Generic `{ "message": "..." }` acknowledgement returned by the password endpoints.
nonisolated struct MessageResponse: Decodable, Sendable {
    let message: String
}

/// `POST /auth/change-password` — acknowledgement WITH replacement credentials.
///
/// Changing a password stamps `users.password_changed_at` server-side, after which every token
/// minted before that instant is rejected — including the one this app is holding, the one it
/// just used to make this very request. Without adopting these, the next call 401s, the refresh
/// interceptor's own staleness check rejects that too, and the user is signed out seconds after
/// being told the change succeeded.
///
/// The tokens are minted AFTER the stamp, so this device survives while every OTHER device is
/// still evicted — which is the entire point of the feature.
/// The credentials are OPTIONAL, and that is load-bearing rather than defensive vagueness.
/// The app and the backend deploy independently: a build carrying this type can run against a
/// Railway instance that predates it and still returns a bare `{"message": ...}`. Declaring the
/// tokens as required would make that decode THROW — after the password had already been
/// changed — so the user would see an error for an operation that succeeded, and be signed out
/// anyway. Absent tokens simply mean "this server can't rotate yet"; the caller keeps the old
/// behaviour instead of failing.
nonisolated struct PasswordChangedResponse: Decodable, Sendable {
    let message: String
    let accessToken: String?
    let refreshToken: String?
    let userId: String?

    // APIClient does not set `.convertFromSnakeCase`, so these are mapped by hand.
    enum CodingKeys: String, CodingKey {
        case message
        case accessToken = "access_token"
        case refreshToken = "refresh_token"
        case userId = "user_id"
    }
}

/// `POST /auth/change-email` and `POST /auth/change-email/confirm` (audit CC-09).
///
/// `status` is a STRING on the wire, read through `isChanged`: only "changed" means the account's
/// address is now `email`. Anything else — "codes_sent", or a value a newer backend adds — reads
/// as "check both inboxes", the reading that claims nothing happened. Decoding the field as an
/// enum would make an unknown value THROW after the server already did the work.
///
/// "codes_sent" is also the answer when another account already uses the address (no email goes
/// out then): this route never says which addresses have accounts (sign-up does, by design, since 2026-11-26), so neither may this app.
/// Nothing here re-mints the session — the caller's tokens are untouched by an email change.
nonisolated struct EmailChangeResponse: Decodable, Sendable {
    let status: String
    let email: String
    let message: String

    var isChanged: Bool { status == "changed" }
}

nonisolated struct UpdateAvatarRequestBody: Encodable, Sendable {
    let imageBase64: String
}

/// ⚠️ NO `avatarUrl`. The column is SERVER-OWNED — written only by POST/DELETE
/// /users/me/avatar, which construct the URL from bytes they validated and stored. While it
/// was client-writable, any token holder could aim their avatar at an arbitrary URL, including
/// one inside our own private bucket, which the read path then SIGNS.
nonisolated struct UpdateProfileRequest: Encodable, Sendable {
    let displayName: String?
}

/// PUT /users/me/settings body. Keys inside `preferences` are already snake_case
/// (the @AppStorage keys), so the encoder's convertToSnakeCase leaves them intact.
nonisolated struct UpdateUserSettingsRequestBody: Encodable, Sendable {
    let preferences: [String: PreferenceValue]
}

/// POST /users/me/notifications/read body. `all: true` marks everything and `ids` is
/// ignored — the two are deliberately one call so "mark all read" is not N requests.
nonisolated struct MarkNotificationsReadRequestBody: Encodable, Sendable {
    let ids: [String]
    /// Encoded as `dedup_keys` by the client's snake-case key strategy, matching
    /// `MarkReadRequest` on the backend.
    let dedupKeys: [String]
    let all: Bool
}

nonisolated struct CreatePriceAlertRequestBody: Encodable, Sendable {
    let ticker: String
    let kind: String
    let threshold: Double
    let assetType: String
    let repeatMode: String
}

/// PATCH body. Every field is Optional and nil ones are OMITTED by the encoder, so a
/// patch that only changes `isActive` cannot accidentally clear the threshold.
nonisolated struct UpdatePriceAlertRequestBody: Encodable, Sendable {
    let threshold: Double?
    let isActive: Bool?
    let repeatMode: String?
}

/// `termsVersion` goes out as `terms_version` (the encoder's convertToSnakeCase).
nonisolated struct TermsAcceptanceRequestBody: Encodable, Sendable {
    let termsVersion: String
    let surface: String
}

nonisolated struct DeviceRegisterRequestBody: Encodable, Sendable {
    let token: String
    let platform: String
    let environment: String?
}

nonisolated struct AddToWatchlistRequest: Encodable, Sendable {
    let stockId: String
    /// Omitted from the JSON when nil, so the body is byte-identical to the old one for
    /// callers that genuinely cannot say (the backend then resolves a bare coin ticker
    /// toward the coin, matching the app's own search ordering).
    let assetType: String?
}

nonisolated struct RemoveFromWatchlistRequest: Encodable, Sendable {
    let stockId: String
    /// "crypto" makes the backend delete the PAIR row (`BTCUSD`) first. Without it the
    /// backend tries the raw spelling first — right for the equity screens, and wrong for
    /// the crypto screen, whose star sends the bare symbol for the COIN: with both rows
    /// present it deleted the user's same-ticker ETF/REIT instead. Omitted when nil.
    let assetType: String?
    /// True → the backend deletes only when no portfolio of the caller still holds the ticker,
    /// answering `removed: false` otherwise. Omitted when nil (today's unconditional delete).
    let onlyIfUnreferenced: Bool?
}

nonisolated struct GenerateResearchRequest: Encodable, Sendable {
    let stockId: String
    let investorPersona: String
    let askIfRepeat: Bool
}

nonisolated struct RateReportRequest: Encodable, Sendable {
    let rating: Int
    let feedback: String?
}

nonisolated struct CreateChatSessionRequest: Encodable, Sendable {
    let stockId: String?
    var contextType: String? = nil   // ChatContextType raw value (screen the user asks from)
    var referenceId: String? = nil   // ticker / "TICKER|persona" / slug / book order
}

nonisolated struct SendChatMessageRequest: Encodable, Sendable {
    let message: String
    let context: String?
    var contextType: String? = nil   // per-message override of the session's context type
    var referenceId: String? = nil   // per-message override of the session's reference id
}

nonisolated struct UpdateChatSessionRequestBody: Encodable, Sendable {
    let title: String?
    let isSaved: Bool?
}


/// One row of the bulk-update payload sent to ``PUT /tracking/assets/holdings``.
/// Setting both ``shares`` and ``marketValue`` to nil clears the holding values
/// for that ticker — the row stays on the user's watchlist but stops counting
/// toward the diversification score.
nonisolated struct HoldingUpdateItem: Encodable, Sendable {
    let ticker: String
    let shares: Double?
    let marketValue: Double?
    /// True when the user typed this dollar amount in this save: it is worth that much NOW and
    /// moves with the price from here. Absent (never false) for a row sent back untouched, whose
    /// value keeps following the price since it was first typed. An older server ignores it.
    var enteredNow: Bool? = nil

    enum CodingKeys: String, CodingKey {
        case ticker
        case shares
        case marketValue = "market_value"
        case enteredNow = "entered_now"
    }
}

nonisolated struct EnrichStockNewsRequest: Encodable, Sendable {
    let articleIds: [String]

    enum CodingKeys: String, CodingKey {
        case articleIds = "article_ids"
    }
}

/// Updates-screen enrichment. Unlike the per-asset enrich endpoints the scope
/// travels in the BODY, not the path — the Market feed's scope (`__MARKET__`)
/// is not a URL-safe ticker.
nonisolated struct EnrichUpdatesNewsRequest: Encodable, Sendable {
    let scope: String
    let articleIds: [String]

    enum CodingKeys: String, CodingKey {
        case scope
        case articleIds = "article_ids"
    }
}

nonisolated struct BookBookmarkRequest: Encodable, Sendable {
    let bookKey: String

    enum CodingKeys: String, CodingKey {
        case bookKey = "book_key"
    }
}

/// Body for PUT / DELETE `/api/v1/learn/money-move-bookmark`. The slug travels in the body
/// rather than the path so it never needs percent-encoding — same reasoning as BookBookmarkRequest.
nonisolated struct MoneyMoveBookmarkRequest: Encodable, Sendable {
    let slug: String
}
