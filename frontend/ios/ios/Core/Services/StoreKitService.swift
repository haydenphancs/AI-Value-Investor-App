//
//  StoreKitService.swift
//  ios
//
//  StoreKit 2 purchase flow for the Pro / Max subscriptions.
//
//  The client's job is deliberately narrow: present products, run the purchase sheet, and
//  hand Apple's SIGNED transaction to our backend. It never decides what the user is
//  entitled to — `POST /billing/verify` verifies the signature against Apple's certificate
//  chain and derives the tier from the verified payload. So a compromised client can at
//  worst submit a receipt that fails verification.
//
//  Three things here are easy to get wrong and are the reason this is a service rather than
//  view code:
//
//  1. `Transaction.updates` must be observed from app launch, not from when the paywall
//     opens. Apple delivers renewals, Ask-to-Buy approvals, and purchases completed while
//     the app was closed through that stream. Miss it and a renewal silently never applies.
//
//  2. A transaction must be `finish()`ed ONLY after the backend has recorded it. Finishing
//     early tells Apple "handled", and if our call failed the entitlement is lost with no
//     redelivery. Leaving it unfinished is the safe failure: Apple redelivers.
//
//  3. `Product.SubscriptionInfo.RenewalState` is NOT the entitlement source of truth here —
//     the backend is. Local state is only used to decide whether to bother calling.
//

import Combine
import Foundation
import OSLog
import StoreKit

/// Failures originating in the StoreKit layer itself, before the backend is involved.
///
/// Its own type rather than an `AppError`, mirroring how `APIClient` throws `APIError` and lets
/// `AppError.from(_:)` decide the user-facing case. It also keeps Apple's underlying
/// `VerificationResult.VerificationError` attached, which is the entire diagnostic — the
/// user-facing string deliberately does not carry it.
enum StoreKitError: Error {
    /// Apple's own signature check on the transaction failed.
    ///
    /// Thrown rather than returned as `nil`, because a `nil` return is invisible to the three
    /// sweeps that call `handle` in a loop: they record failures from `catch`, so a
    /// non-throwing failure produced `seen > 0, applied: 0, lastError: nil` — an "everything
    /// failed" result carrying no error and emitting no analytics.
    case unverified(underlying: Error)
}

extension Notification.Name {
    /// Posted after the backend has RECORDED a verified transaction, so the app can adopt the
    /// new tier and credit balance without waiting for a relaunch. Fired for interactive
    /// purchases and for `Transaction.updates` replays (restores, Ask-to-Buy, renewals) alike.
    static let caydexEntitlementChanged = Notification.Name("caydexEntitlementChanged")
}

@MainActor
final class StoreKitService: ObservableObject {
    static let shared = StoreKitService()

    /// Product identifiers. MUST match App Store Connect and the backend's
    /// `IAP_PRODUCT_*` settings exactly — a mismatch verifies fine and then fails to map
    /// to a plan, which is the confusing failure of "payment taken, nothing granted".
    enum ProductID {
        static let proMonthly = "com.phan.caydex.pro.monthly"
        static let maxMonthly = "com.phan.caydex.max.monthly"

        /// CONSUMABLE credit packs. The prefix matters: the backend routes a verified
        /// transaction to the credit path by product-id prefix (`IAP_CREDIT_PACK_PREFIX`),
        /// so a pack whose id does not start with `com.phan.caydex.credits.` is diagnosed as
        /// an unmapped SUBSCRIPTION and refused.
        static let creditsStarter = "com.phan.caydex.credits.starter"
        static let creditsPlus = "com.phan.caydex.credits.plus"
        static let creditsPower = "com.phan.caydex.credits.power"
        static let creditsMega = "com.phan.caydex.credits.mega"

        static let subscriptions: [String] = [proMonthly, maxMonthly]
        static let creditPacks: [String] = [creditsStarter, creditsPlus, creditsPower, creditsMega]
        /// One `Product.products(for:)` round-trip loads both families.
        static let all: [String] = subscriptions + creditPacks
    }

    enum PurchaseOutcome: Sendable, Equatable {
        case success(PurchaseApplied)
        /// The user dismissed the sheet. Not an error; never surfaced as one.
        case cancelled
        /// Ask to Buy / Screen Time — Apple will deliver later via `Transaction.updates`.
        case pending
        /// Apple's OWN signature check on the transaction failed, so it was never forwarded.
        ///
        /// Deliberately not `.pending`: nothing is coming later. This used to be laundered
        /// into `.pending` under a comment claiming "the backend accepted it but reported
        /// nothing usable" — the backend was never called — and the user was shown
        /// "Waiting for approval… it will be applied automatically" for a purchase that will
        /// never complete. Narrow (a tampered device, or a broken local certificate state)
        /// but the classification was simply false.
        case unverified
    }

    @Published private(set) var products: [Product] = []
    @Published private(set) var isLoadingProducts = false
    /// True while ANY purchase is in flight. Drives the one-at-a-time guard: every plan button
    /// disables, because two concurrent StoreKit sheets is not a state worth supporting.
    @Published private(set) var isPurchasing = false

    /// WHICH product is being purchased, or nil. Distinct from `isPurchasing` on purpose.
    ///
    /// The paywall renders one CTA per plan and drove the label from `isPurchasing` alone, so
    /// tapping "Choose Pro" made BOTH Pro and Max read "Processing…" — the app claiming to be
    /// buying two subscriptions at once, on the screen where a user is deciding what to pay
    /// for. Disabling every button is right; captioning every button is not.
    @Published private(set) var purchasingProductID: String?
    /// Non-nil when product loading failed, so the paywall can say so rather than showing
    /// an empty list that looks like "no plans available".
    @Published private(set) var productLoadError: String?

    /// Every id a caller has EVER asked for beyond `ProductID.all` — today, the packs the
    /// backend's catalog lists. Each answer REPLACES `products`, and the paywall's load passes
    /// no extras, so asking only for the current caller's ids dropped a server-added pack the
    /// Buy Credits screen had loaded: its price went blank and its Buy button dead-ended until
    /// that screen reloaded. Remembered here, every request asks for all of them.
    private var knownExtraProductIDs: Set<String> = []
    /// Bumped by every `loadProducts` call. Only the NEWEST call reports `productLoadError` and
    /// ends `isLoadingProducts`: an older call landing late must neither report over a request
    /// still out nor stop its spinner.
    private var productLoadGeneration = 0
    /// The generation whose answer `products` holds. An answer is published only when it is
    /// NEWER than this one, so an older, smaller set never replaces a newer one — but an
    /// overtaken SUCCESS still lands while no newer answer has. Publishing only the newest
    /// call's answer threw that success away whenever the newer call failed or was abandoned,
    /// and the shared list stayed empty under Buy Credits until the user tapped Try Again.
    private var publishedProductGeneration = 0

    private var updatesTask: Task<Void, Never>?

    /// The verify in flight for each transaction, by id: one per transaction, whoever asks for
    /// it (`handleOnce`).
    private var verifying: [UInt64: Task<PurchaseApplied, Error>] = [:]
    /// Transactions whose purchase joined a verify a sweep had started: the purchase reports the
    /// grant, so the sweep counts it as recorded earlier.
    private var reportedByPurchase: Set<UInt64> = []

    /// A purchase left unfinished because no session could send its verify: refused before it
    /// was sent (between restore attempts the `.restoring` window holds no token), or a caller
    /// skipped its drain for that reason. Apple redelivers it only at the next launch, and a
    /// session that heals for the same account runs no drain of its own, so it sat unapplied
    /// until then (review 2026-12-24, item C). The same-account heal pays it (`payOwedDrain`),
    /// and any drain clears it: a drain reads every unfinished transaction. A verify answered
    /// `.authUnavailable` sets it too. That has two causes: the refresh that would have carried it
    /// could not complete, or the server could not read the account (its own 503
    /// `AUTH_UNAVAILABLE`). Sent while signed in, no heal follows it: the next drain (a Buy
    /// Credits visit, Restore Purchases, a sign-in) or Apple's redelivery at the next launch sends
    /// it (review #3, PUR-2). Sent in a restore's armed window, before `.authenticated` is
    /// published, the restore's heal pays it (review #4, D4).
    private(set) var drainOwed = false

    private init() {}

    // MARK: - Lifecycle

    /// Start observing `Transaction.updates`. Call once, at app launch.
    ///
    /// Idempotent: calling again is a no-op rather than starting a second listener, which
    /// would double-submit every transaction.
    func startObservingTransactions() {
        guard updatesTask == nil else { return }
        updatesTask = Task.detached { [weak self] in
            for await update in Transaction.updates {
                // Swallow per-transaction failures deliberately: throwing out of this loop
                // would END the listener, so one backend hiccup would stop every FUTURE
                // renewal from ever being applied. The transaction is left unfinished, so
                // Apple redelivers it on the next launch.
                do {
                    try await self?.handleOnce(verificationResult: update, origin: "updates")
                } catch {
                    // Release-VISIBLE, not just a DEBUG print. `.claude/rules/auth.md` §6 bans
                    // `#if DEBUG`-only reporting on a path that moves money, and this listener
                    // is where renewals, Ask-to-Buy approvals and redeliveries land — the
                    // failures nobody is watching for. `Analytics` is an actor with a
                    // `nonisolated` `track`, so this is safe from the detached task.
                    Analytics.shared.track(.backgroundSyncFailed, [
                        "op": .string("iap_updates"),
                        "code": .string(AppError.from(error).analyticsCode),
                    ])
                    #if DEBUG
                    print("🔴 [StoreKit] updates listener: \(error) — left unfinished for redelivery")
                    #endif
                }
            }
        }
    }

    func stopObservingTransactions() {
        updatesTask?.cancel()
        updatesTask = nil
    }

    // MARK: - Products

    /// Load the App Store products.
    ///
    /// `extraProductIDs` lets a caller add ids that came from the BACKEND catalog. The pack
    /// list is a DB table, so a pack added server-side is rendered by `BuyCreditsView`
    /// immediately — but if we only ever ask Apple for the four hardcoded ids, that new pack
    /// has no `Product`: its price falls back to the USD-only catalog string and its Buy button
    /// dead-ends on "That pack isn't available right now". Asking for the union keeps the two
    /// catalogs from drifting.
    ///
    /// The union is of every id EVER requested (`knownExtraProductIDs`), not just this call's:
    /// the answer replaces `products` wholesale, so a narrower later call (the paywall passes
    /// no extras) would otherwise drop what an earlier one loaded. Overlapping calls: an answer
    /// is published only over an OLDER one (`publishedProductGeneration`), and only the newest
    /// call (`productLoadGeneration`) reports an error or ends the spinner.
    func loadProducts(extraProductIDs: [String] = []) async {
        knownExtraProductIDs.formUnion(
            extraProductIDs.filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        )
        productLoadGeneration &+= 1
        let generation = productLoadGeneration
        isLoadingProducts = true
        productLoadError = nil
        do {
            let requested = Array(Set(ProductID.all).union(knownExtraProductIDs))
            let loaded = try await Product.products(for: requested)
            // Published unless a NEWER answer already is. An overtaken success still lands when
            // the newer call is out, failed or was abandoned; the newer call's answer, if it
            // comes, replaces it (it asked for a superset of these ids).
            if generation > publishedProductGeneration {
                publishedProductGeneration = generation
                // Cheapest first so the paywall order is stable regardless of what StoreKit
                // returns; `Product.products(for:)` does not guarantee request order.
                products = loaded.sorted { $0.price < $1.price }
            }
            // The error and the spinner belong to the newest call, which reports for itself.
            guard generation == productLoadGeneration else { return }
            if products.isEmpty {
                // Distinguish "Apple returned nothing" from "we haven't asked yet". Usually
                // means the products aren't configured, or no StoreKit config in DEBUG.
                productLoadError = "No purchase options are available right now."
            }
        } catch {
            // A failure of an overtaken call says nothing about the newer one still out.
            guard generation == productLoadGeneration else { return }
            if Task.isCancelled || AppError.from(error).isCancellation {
                // Abandoned, not failed: the screen that asked has gone, so there is nothing to
                // report. The spinner still ends below: no other call would end it.
                Self.log.info("product load cancelled")
            } else {
                // `products` is left as it was: a failed refresh must not blank prices that loaded.
                productLoadError = "Couldn't load purchase options. Please try again."
                let ns = error as NSError
                Self.log.error("product load failed: \(ns.domain, privacy: .public) code=\(ns.code, privacy: .public)")
                #if DEBUG
                print("🔴 [StoreKit] product load failed: \(error)")
                #endif
            }
        }
        isLoadingProducts = false
    }

    /// Tier → App Store product id. Pure mapping, independent of whether products have loaded.
    ///
    /// Split out from `product(for:)` so the paywall can compare against `purchasingProductID`
    /// without depending on `products` being populated — the mapping is what identifies a plan,
    /// the loaded `Product` is just the thing you buy with.
    func productID(for tier: String) -> String? {
        switch tier.lowercased() {
        case "pro": return ProductID.proMonthly
        case "premium", "max": return ProductID.maxMonthly
        default: return nil
        }
    }

    func product(for tier: String) -> Product? {
        guard let id = productID(for: tier) else { return nil }
        return products.first { $0.id == id }
    }

    /// The loaded consumable products, keyed by id, for the Buy Credits screen.
    ///
    /// A filtered view rather than a second `@Published` array: one source of truth for what
    /// Apple returned means the two screens cannot disagree about which products exist.
    func creditPackProduct(id: String) -> Product? {
        products.first { $0.id == id }
    }

    // MARK: - Purchase

    /// Run the purchase sheet and, on success, hand the signed transaction to the backend.
    ///
    /// Throws only for genuine failures. Cancellation returns `.cancelled` because a user
    /// tapping "Cancel" is not an error and must not raise an alert.
    ///
    /// `accountID` is the signed-in user's id, stamped onto the purchase as StoreKit's
    /// `appAccountToken` and returned by Apple INSIDE the signed payload. It is the only thing
    /// that can catch a first delivery landing in the wrong session: user A buys, the verify
    /// call fails so the transaction stays unfinished, A signs out, B signs in on the same
    /// device, and `Transaction.updates` redelivers into B's session. There is no prior
    /// purchase row for the server's dedup check to catch that, so without the token B is
    /// credited for what A paid. The caller supplies it because this service deliberately
    /// holds no `AppState` reference.
    func purchase(_ product: Product, accountID: String? = nil) async throws -> PurchaseOutcome {
        // ONE purchase at a time, decided before anything is set or awaited. Both screens
        // disable their buttons while `isPurchasing`, but that is a promise the UI makes, and
        // this is the money path: a second call that slipped through (a tap queued before the
        // first one's `Task` ran, a future caller) would present a second App Store sheet, and
        // its `defer` would clear the flags of the purchase still on screen. `.cancelled`
        // because nothing happened here; the purchase in flight reports its own outcome.
        guard !isPurchasing else {
            Self.log.info("purchase of \(product.id, privacy: .public) ignored: another purchase is in flight")
            return .cancelled
        }
        isPurchasing = true
        purchasingProductID = product.id
        defer {
            isPurchasing = false
            purchasingProductID = nil
        }

        var options: Set<Product.PurchaseOption> = []
        // A non-UUID id (or none) simply omits the option — Apple requires a UUID here, and a
        // purchase that cannot carry the token must still be allowed to complete. The server
        // treats an absent token as "unproven but permitted" and logs it.
        if let accountID, let token = UUID(uuidString: accountID) {
            options.insert(.appAccountToken(token))
        }

        // `product.purchase()` presents Apple's payment sheet, and a failure to PRESENT it
        // throws here rather than returning a `.userCancelled` / `.pending` case. Those
        // failures arrive as opaque `NSError`s from Apple's own daemons — `ASDErrorDomain`
        // (appstored) and `AMSErrorDomain` (AppleMediaServices) — whose `localizedDescription`
        // is only "The operation couldn't be completed", so the domain + code are the entire
        // diagnostic. Logging them here is what makes a presentation failure legible; without
        // it the error travelled silently to `AppError.unknown` and, because the paywall only
        // rendered `errorMessage` while the catalog was absent, showed the user nothing at all.
        let result: Product.PurchaseResult
        do {
            result = try await product.purchase(options: options)
        } catch {
            // Apple can also report a dismissed sheet by THROWING it rather than returning
            // `.userCancelled` (module-qualified: this app declares its own `StoreKitError`).
            // A cancel is never an error, so it must not reach the "Purchase Failed" alert.
            if case .userCancelled? = error as? StoreKit.StoreKitError {
                Self.log.info("purchase sheet for \(product.id, privacy: .public) cancelled by the user")
                return .cancelled
            }
            let ns = error as NSError
            // Release-visible: the domain + code are the whole diagnostic (see above).
            Self.log.error("purchase sheet failed for \(product.id, privacy: .public): \(ns.domain, privacy: .public) code=\(ns.code, privacy: .public)")
            #if DEBUG
            print("🔴 [StoreKit] purchase sheet failed for \(product.id): "
                  + "\(ns.domain) code=\(ns.code) — \(ns.localizedDescription)")
            if !ns.userInfo.isEmpty { print("🔴 [StoreKit] userInfo: \(ns.userInfo)") }
            #endif
            // A network failure arrives WRAPPED. Rethrow the `URLError` itself so
            // `AppError.from` says "no connection" instead of StoreKit's generic sentence —
            // the same unwrap `syncAndRestore` does. Never a CANCELLED one: `AppError.from`
            // reads that as `.cancelled`, whose message is "", and the "Purchase Failed" alert
            // would open with no text. It stays StoreKit's own error.
            if case .networkError(let urlError)? = error as? StoreKit.StoreKitError,
               urlError.code != .cancelled {
                throw urlError
            }
            throw error
        }

        switch result {
        case .success(let verification):
            // Checked HERE rather than by catching `StoreKitError.unverified` from `handle`,
            // because this is the one caller that must not treat it as an error to report:
            // `.unverified` is a `PurchaseOutcome` the sheet renders with its own copy.
            // Folding it into `.pending` told the user to wait for something never coming.
            guard case .verified = verification else { return .unverified }
            let applied = try await handleOnce(verificationResult: verification, origin: "purchase")
            return .success(applied)

        case .userCancelled:
            return .cancelled

        case .pending:
            // Ask to Buy, or SCA. Apple delivers the transaction later through
            // `Transaction.updates`, which is why that listener has to be running.
            return .pending

        @unknown default:
            // A future StoreKit case. Pending is the honest answer: we don't know that it
            // succeeded, and Apple will redeliver if it did.
            return .pending
        }
    }

    /// Re-submit whatever Apple currently considers entitled.
    ///
    /// Required by App Review 3.1.1 ("you should make sure you have a restore mechanism").
    /// Returns the number of entitlements submitted, so the UI can distinguish "restored
    /// your subscription" from "nothing to restore" — the latter is the common case for
    /// someone who never subscribed, and showing a generic success there is confusing.
    @discardableResult
    func restorePurchases() async -> SweepResult {
        var result = SweepResult()
        // `currentEntitlements` is the source for restore: it holds only ACTIVE
        // entitlements, unlike `Transaction.all` which includes expired history.
        for await entitlement in Transaction.currentEntitlements {
            let id = entitlement.unsafePayloadValue.id   // for counting only, never trusted
            result.see(id)
            // `catch`, not `try?`. Swallowing here is what made "Restore Purchases" answer
            // "No previous purchases found for this Apple Account" to a user whose
            // entitlements Apple DID return but whose every submission failed — telling
            // someone with an active subscription that they never bought anything.
            do {
                let applied = try await handleOnce(verificationResult: entitlement, origin: "restore")
                result.count(applied, id: id)
            } catch {
                result.record(error, id: id, op: "iap_restore")
            }
        }
        return result
    }

    /// What a user-tapped "Restore Purchases" found: both sweeps, plus the App Store sync.
    struct RestoreResult: Sendable {
        /// `Transaction.unfinished` — consumables (and any renewal) never recorded server-side.
        var drained: SweepResult
        /// `Transaction.currentEntitlements` — active subscriptions.
        var restored: SweepResult
        /// `AppStore.sync()` failed for a reason other than the user cancelling the Apple
        /// Account prompt. Shown ONLY when both sweeps came back empty: a sweep that found
        /// something is the real answer, and a sync hiccup next to it is noise.
        var syncError: Error?
        /// The user dismissed the Apple Account prompt, so the App Store was never asked. With
        /// nothing found on this device either, "no purchases" would be a claim nobody checked.
        var syncCancelled = false

        // By transaction, not by attempt: a renewal that was never recorded is in BOTH sweeps,
        // so adding the two counts said "2 purchases" for one, and reported as failed a purchase
        // the second sweep had just applied.
        var seen: Int { drained.seenIDs.union(restored.seenIDs).count }
        var applied: Int { appliedIDs.count }
        private var appliedIDs: Set<UInt64> { drained.appliedIDs.union(restored.appliedIDs) }
        var creditsGranted: Int { drained.creditsGranted + restored.creditsGranted }
        var subscriptionsRestored: Int { drained.subscriptionsRestored + restored.subscriptionsRestored }
        var packReplays: Int { drained.packReplays + restored.packReplays }
        /// Transactions Apple handed us that the backend did not accept, across both sweeps.
        var failed: Int { seen - applied }
        /// The most useful failure to show: the subscription sweep's first, matching the order
        /// the restore copy has always used. Never one a later attempt put right.
        var lastError: Error? {
            let done = appliedIDs
            return restored.lastError(excluding: done) ?? drained.lastError(excluding: done)
        }

        /// " One purchase couldn't be applied yet: …" when ANY transaction failed while
        /// another succeeded, else "". A partial failure used to vanish whenever anything else
        /// in the sweep succeeded, so an unapplied paid purchase was reported nowhere.
        var partialFailureSuffix: String {
            guard failed > 0 else { return "" }
            let err = AppError.from(lastError ?? StoreKitService.unexplainedSweepFailure)
            let lead = failed == 1
                ? " One purchase couldn't be applied yet: "
                : " \(failed) purchases couldn't be applied yet: "
            return lead + err.message
        }

        /// The Restore Purchases copy shared by General Settings and the paywall.
        ///
        /// Classified from what the BACKEND applied, not from counts alone. Counts said
        /// "Restored your subscription." to a non-subscriber whenever anything at all was
        /// accepted — a credit pack the server had already recorded (a replay, 0 credits) or a
        /// renewal of a subscription that has since lapsed (winning tier free).
        var subscriptionMessage: String {
            if applied > 0 {
                let base: String
                if subscriptionsRestored > 0 && creditsGranted > 0 {
                    base = "Restored your subscription and added \(creditsGranted) credits."
                } else if subscriptionsRestored > 0 {
                    base = "Restored your subscription."
                } else if creditsGranted > 0 {
                    base = "Added \(creditsGranted) credits from a previous purchase."
                } else if packReplays > 0 {
                    base = "Credits from that purchase were already added to your account."
                } else {
                    // Accepted, but nothing that entitles: a lapsed subscription's transaction.
                    base = "Your purchases are up to date. No active subscription was found to restore."
                }
                return base + partialFailureSuffix
            }
            if seen > 0 {
                // Apple returned purchases and EVERY submission failed. "No previous purchases"
                // there tells someone who paid that they never bought anything.
                let err = AppError.from(lastError ?? StoreKitService.unexplainedSweepFailure)
                return "We found your purchase but couldn't restore it: " + err.message
            }
            if let syncError {
                return "Couldn't check the App Store for your purchases: "
                    + AppError.from(syncError).message
            }
            if syncCancelled { return Self.cancelledMessage }
            return "No previous purchases found for this Apple Account."
        }

        static let cancelledMessage =
            "Restore was cancelled, so we couldn't check the App Store for your purchases."
    }

    /// The fallback error for a sweep that counted a failure but kept no error — which
    /// `record(_:op:)` should make impossible, so it is a last resort, not a message.
    static var unexplainedSweepFailure: AppError {
        .unknown(message: "The purchase couldn't be applied. Please try again.")
    }

    /// "Restore Purchases" as the USER taps it: sync with the App Store, then both sweeps.
    ///
    /// `AppStore.sync()` is what makes a restore work on a NEW or switched device. Without it,
    /// `Transaction.currentEntitlements` holds only what this device already knows, so a
    /// subscriber restoring on a fresh phone could be told "No previous purchases found".
    ///
    /// ⚠️ Call this ONLY from a button the user tapped. `AppStore.sync()` may present the Apple
    /// Account password prompt; from the launch / sign-in drain or the `Transaction.updates`
    /// listener that is a password sheet nobody asked for. Those keep calling
    /// `drainUnfinishedTransactions()` directly.
    func syncAndRestore() async -> RestoreResult {
        var syncError: Error?
        var syncCancelled = false
        do {
            try await AppStore.sync()
        } catch StoreKit.StoreKitError.userCancelled {
            // The app module declares its own `StoreKitError`, so Apple's needs its module name.
            // The user dismissed the Apple Account prompt. Not a failure: the sweeps below still
            // read whatever this device already holds.
            syncCancelled = true
            Self.log.info("AppStore.sync cancelled by the user; sweeping local transactions")
        } catch {
            // The error CASE is the diagnostic (networkError, systemError, notEntitled, …).
            Self.log.error("AppStore.sync failed: \(String(reflecting: error), privacy: .public)")
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("iap_app_store_sync"),
                "code": .string(AppError.from(error).analyticsCode),
            ])
            // A network failure arrives wrapped; unwrap it so `AppError.from` can say "no
            // connection" instead of StoreKit's generic sentence. Never a CANCELLED one: that
            // reads as `.cancelled`, whose message is "", and the restore message ended in
            // "…for your purchases: " with nothing after it.
            if case .networkError(let urlError)? = error as? StoreKit.StoreKitError,
               urlError.code != .cancelled {
                syncError = urlError
            } else {
                syncError = error
            }
        }
        // Unfinished FIRST, matching the order both restore buttons always used: a pack whose
        // verify never landed is only reachable there, and finishing a renewal there first
        // means the entitlement sweep reads it as already recorded.
        let drained = await drainUnfinishedTransactions()
        let restored = await restorePurchases()
        return RestoreResult(drained: drained, restored: restored,
                             syncError: syncError, syncCancelled: syncCancelled)
    }

    private static let log = Logger(subsystem: "com.phan.caydex", category: "storekit")

    // MARK: - A drain owed to the next heal

    /// Record that a purchase may sit unfinished until the session heals: a caller skipped its
    /// drain because no session could send it (`drainOwed`).
    func noteDrainOwed() {
        drainOwed = true
        Self.log.notice("a drain was skipped for want of a session; the next heal or sign-in runs it")
    }

    /// Run the drain owed to this heal (`drainOwed`). Called by `AppState.onAuthenticated`'s
    /// same-account branch, which runs no drain of its own; a no-op when nothing is owed. A
    /// recorded purchase announces itself (`.caydexEntitlementChanged`), which re-reads the plan
    /// and the credits.
    func payOwedDrain() {
        guard drainOwed else { return }
        drainOwed = false
        Self.log.notice("a purchase left unfinished while no session could send it is sent now, at the heal")
        Task { await drainUnfinishedTransactions() }
    }

    /// A verify that failed for want of a usable session: refused before it was sent (no token:
    /// `.signInRequired`), or answered `.authUnavailable` (its refresh could not complete, or the
    /// server could not read the account). Which of them a heal pays depends on when it was sent:
    /// see `drainOwed`. The transaction is fine; no session could send it.
    private static func owesDrain(_ error: Error) -> Bool {
        switch AppError.from(error) {
        case .signInRequired, .authUnavailable: return true
        default: return false
        }
    }

    // MARK: - One verify per transaction

    /// `handle`, ONE verify at a time per transaction (review 2026-12-24, item D).
    ///
    /// Every send comes here: the purchase, Restore Purchases, the updates listener, and every
    /// drain (a sign-in's fan-out, a cut fan-out, an owed drain, Buy Credits, Manage
    /// Subscription, the restore flow). Nothing stopped two sending the same transaction: a Buy
    /// Credits load's drain, a sign-in's drain and the purchase itself all read a pack that is
    /// still unfinished. Both verifies reached the server, which grants a transaction once and
    /// answers the second "replay". When the drain's landed first, the purchase told the user
    /// the pack was "already applied" and their balance "unchanged", over a balance that had
    /// just gone up. A caller that finds a verify in flight for the same transaction waits for
    /// that one and is told what it did, and `finish()` (in `handle`, after the verify) runs
    /// once. When a purchase takes part, only the purchase reports the grant: a sweep that
    /// joined it, or led a verify it joined, counts it as recorded earlier. Otherwise the
    /// caller whose verify went out reports it, and every caller that waited counts it as
    /// recorded earlier, so the grant is announced once (review #3, PUR-3).
    ///
    /// Not covered: a drain that finishes the transaction before the purchase returns from
    /// Apple's sheet. The purchase then sends its own verify and is told "replay".
    ///
    /// A verify refused for want of a usable session leaves the transaction unfinished and owes
    /// a drain (`drainOwed`, which says who pays it).
    @discardableResult
    private func handleOnce(
        verificationResult: VerificationResult<Transaction>, origin: String
    ) async throws -> PurchaseApplied {
        // An unverified one is never sent, so there is nothing to share: `handle` throws.
        guard case .verified(let transaction) = verificationResult else {
            return try await handle(verificationResult: verificationResult, origin: origin)
        }
        let id = transaction.id
        let interactive = origin == "purchase"
        if let inFlight = verifying[id] {
            Self.log.info("verify (\(origin, privacy: .public)) joins the one in flight for the same transaction")
            if interactive { reportedByPurchase.insert(id) }
            let applied = try await inFlight.value
            return interactive ? applied : applied.recordedEarlier
        }
        // A task of its own, so a caller that leaves (a dismissed screen) cannot cancel the verify
        // another caller is waiting for.
        let verify = Task { try await self.handle(verificationResult: verificationResult, origin: origin) }
        verifying[id] = verify
        let outcome = await verify.result
        verifying[id] = nil
        let joinedByPurchase = reportedByPurchase.remove(id) != nil
        if case .failure(let error) = outcome, Self.owesDrain(error) {
            drainOwed = true
            Self.log.notice("a purchase stays unfinished (\(origin, privacy: .public)): no session could send it; the next heal or drain sends it")
        }
        let applied = try outcome.get()
        return joinedByPurchase && !interactive ? applied.recordedEarlier : applied
    }

    // MARK: - Verification hand-off

    /// Send a signed transaction to the backend and finish it only once recorded.
    ///
    /// Returns what the backend applied. Every failure THROWS — there is no "failed quietly"
    /// return value. It used to answer an unverified transaction with `nil`, which the three
    /// sweeps below could not see: they classify from `catch`, so the failure reached the user
    /// as `allFailed` with a nil `lastError` ("The purchase couldn't be applied. Please try
    /// again.") and emitted no analytics at all, on a payment path.
    ///
    /// Handles BOTH product families. That is the point: subscriptions and consumable credit
    /// packs differ only in what the server does with them, while the parts that are easy to
    /// get wrong — never finishing an unverified transaction, finishing only AFTER the server
    /// has recorded it, finishing a terminal 409 so Apple stops redelivering, and announcing
    /// the change — are identical and must not be duplicated into a second code path.
    @discardableResult
    private func handle(
        verificationResult: VerificationResult<Transaction>, origin: String
    ) async throws -> PurchaseApplied {
        switch verificationResult {
        case .unverified(_, let error):
            // Apple itself could not verify this. Do NOT forward it and do NOT finish it —
            // forwarding wastes a round-trip on something guaranteed to fail server-side, and
            // finishing would discard something we cannot prove is not a real purchase.
            //
            // THROW rather than return nil. The transaction stays unfinished either way; what
            // changes is that the sweeps can now see it, so it is reported and counted instead
            // of silently producing "nothing applied, no error".
            #if DEBUG
            print("🔴 [StoreKit] unverified transaction (\(origin)): \(error)")
            #endif
            throw StoreKitError.unverified(underlying: error)

        case .verified(let transaction):
            // The JWS Apple signed — `VerificationResult.jwsRepresentation`, NOT
            // `Transaction.jsonRepresentation`. The backend re-verifies Apple's signature over
            // this blob, so it must be the signed envelope and deliberately not the decoded
            // fields, which a client can edit.
            //
            // ⚠️ This previously sent `String(decoding: transaction.jsonRepresentation,
            // as: UTF8.self)` under a comment asserting that WAS the JWS. It is not: that
            // property is the decoded payload as JSON. Two consequences, and the second is
            // the one that matters:
            //   1. Every verification failed. PyJWT split the JSON on "." and base64-decoded
            //      the first fragment, yielding binary — `DecodeError: Invalid header string:
            //      'utf-8' codec can't decode byte 0x9a`. A 400 on every purchase, in every
            //      environment, so IAP could never have worked in production either.
            //   2. It inverted the security property the comment claims. The decoded JSON is
            //      exactly the client-editable form; had the server accepted it, a caller
            //      could have minted any transaction they liked.
            let signed = verificationResult.jwsRepresentation

            let applied: PurchaseApplied
            do {
                applied = try await AccountRepository.shared
                    .verifyPurchase(signedTransaction: signed)
            } catch {
                // TERMINAL failures must be FINISHED, not retried.
                //
                // Leaving a transaction unfinished is right for a transient failure — Apple
                // redelivers it, so a backend outage delays the entitlement instead of losing
                // a purchase. But it is wrong for a condition that can never clear: ownership
                // of an App Store transaction never moves between accounts, so a purchase
                // bound to a different Caydex account fails identically on every attempt.
                // Left unfinished, `Transaction.updates` re-delivers it on EVERY launch,
                // forever, and the user is told each time to "reopen the app shortly".
                //
                // (The backend previously returned 503 SYSTEM_BUSY here, which made this
                // indistinguishable from a real outage. It now returns 409
                // PURCHASE_ALREADY_LINKED, which is what makes this branch possible.)
                //
                // The terminal-and-finishable conditions, and ONLY these four. Each is a 409
                // that no later delivery can ever turn into a grant, so leaving it unfinished
                // only replays the same refusal on every launch:
                //   .purchaseAlreadyLinked — recorded against ANOTHER Caydex account, which was
                //                            credited for it.
                //   .purchaseRevoked       — Apple refunded or cancelled it.
                //   .purchaseOwnerDeleted  — its appAccountToken names a DELETED account. No one
                //                            can ever sign in as the buyer, and granting it to
                //                            whoever is signed in now would hand one person's
                //                            purchase to another. A refund is Apple's or
                //                            support's (owner decision 2026-12-21: finish it).
                //   .sandboxPurchaseLimit  — a TestFlight / App Review (Sandbox) credit pack
                //                            refused because that pack was already granted to
                //                            this account this month. Never charged, so nothing
                //                            real is lost, and it must not return every launch.
                //                            Finished ONLY while Apple's own signed payload says
                //                            the transaction is not `.production` (`.sandbox`,
                //                            or `.xcode` under StoreKit testing). The server
                //                            sends this code only for a verified Sandbox
                //                            transaction; the client checks again because a
                //                            PAID purchase finished on a server slip is lost for
                //                            good. A production one stays unfinished (below).
                // ⚠️ `.purchaseAccountMismatch` (409 PURCHASE_ACCOUNT_MISMATCH) is deliberately
                // NOT here, and the exclusion is load-bearing. The server refused BEFORE
                // recording anything — no `credit_purchases` row, nobody credited — and the
                // buying account still EXISTS, so the same transaction is redelivered and
                // granted once it signs in. Finishing it would delete a purchase the user paid
                // for, with no redelivery left to repair it. Nor is anything transient here
                // (`.rateLimited`, a 5xx, a network or decode error): the same transaction
                // verifies later, and Apple redelivers it only while it stays unfinished.
                let mapped = AppError.from(error)
                var isTerminalAndFinishable = false
                if case .purchaseAlreadyLinked = mapped { isTerminalAndFinishable = true }
                if case .purchaseRevoked = mapped { isTerminalAndFinishable = true }
                if case .purchaseOwnerDeleted = mapped { isTerminalAndFinishable = true }
                if case .sandboxPurchaseLimit = mapped, transaction.environment != .production { isTerminalAndFinishable = true }
                if isTerminalAndFinishable {
                    await transaction.finish()
                    // Release-visible: a finished transaction never comes back, so the log says
                    // which product and why (the transaction id stays private: an App Store
                    // identifier of the user's purchase).
                    let finishedID = String(transaction.id)
                    let reason = mapped.analyticsCode
                    Self.log.notice("finished transaction \(finishedID, privacy: .private) for \(transaction.productID, privacy: .public) (\(origin, privacy: .public)): \(reason, privacy: .public) can never be granted")
                    throw error
                }

                // Only a PRODUCTION transaction gets here with this code: the gate above finished
                // every other one. The server and Apple then disagree about a purchase that may
                // have been PAID, so it stays UNFINISHED (the next drain sends it again, and a
                // server fix grants it) and the disagreement is an error in release, never a notice.
                if case .sandboxPurchaseLimit = mapped {
                    let keptID = String(transaction.id)
                    let reason = mapped.analyticsCode
                    let environment = transaction.environment.rawValue
                    Self.log.error("kept transaction \(keptID, privacy: .private) for \(transaction.productID, privacy: .public) (\(origin, privacy: .public)) UNFINISHED: the server answered \(reason, privacy: .public) for a \(environment, privacy: .public) transaction, and only a non-Production one is finished")
                }

                // Left UNFINISHED on purpose. Apple redelivers unfinished transactions on
                // the next launch, so a backend outage delays the entitlement instead of
                // losing a purchase the user paid for.
                #if DEBUG
                print("🔴 [StoreKit] backend verify failed (\(origin)); leaving unfinished: \(error)")
                #endif
                throw error
            }

            // Recorded server-side — now safe to tell Apple we've handled it.
            await transaction.finish()

            // Adopt the new entitlement IN THIS SESSION.
            //
            // The backend has the tier and the credits; the app did not. Nothing re-read them
            // after a purchase: none of the five paywall presentations passes an `onDismiss`,
            // `PaywallView` has no `.onDisappear`, and `ProfileView.onAppear` does not re-fire
            // when a sheet above it closes. So a user paid, the sheet dismissed, and the app
            // still showed Free with the old credit balance — and `canGenerateResearch` still
            // gated them — until the next cold launch. The most likely reaction to that is a
            // refund request, or a second purchase.
            //
            // Placed here rather than in `PaywallViewModel` deliberately: this is the single
            // funnel for BOTH an interactive purchase and the `Transaction.updates` replay
            // (restores, Ask-to-Buy approvals, renewals), so a fix in the paywall would miss
            // every non-interactive grant.
            //
            // Announced rather than called: `StoreKitService` holds no `AppState` reference, and
            // injecting one would mean changing `configure(...)` in iosApp.swift. `AppState`
            // subscribes to this in its own initialiser.
            NotificationCenter.default.post(name: .caydexEntitlementChanged, object: nil)
            return applied
        }
    }

    // MARK: - Unfinished-transaction recovery

    /// Re-submit every transaction Apple still considers unfinished.
    ///
    /// This is the restore mechanism for CONSUMABLES. `restorePurchases()` above cannot do it:
    /// `Transaction.currentEntitlements` excludes consumables by design, so a credit pack that
    /// was paid for but never recorded — the app was killed mid-purchase, the network dropped,
    /// or `verifyPurchase` was refused because the user was signed out — is invisible to it.
    /// `Transaction.unfinished` is where those live.
    ///
    /// Safe to call repeatedly: the server's grant is idempotent per transaction id, so a
    /// re-submission of something already recorded returns "replay" and grants nothing.
    ///
    /// Returns how many were successfully applied.
    @discardableResult
    func drainUnfinishedTransactions() async -> SweepResult {
        // One at a time rather than a task group: this runs at sign-in and on every Buy
        // Credits load, and a user with several stranded transactions would otherwise fire
        // that many concurrent `POST /billing/verify` calls at once.
        //
        // Reads every unfinished transaction, so whatever a refusal owed is paid by this one; a
        // verify refused again during it owes again (`handleOnce`).
        drainOwed = false
        var result = SweepResult()
        for await unfinished in Transaction.unfinished {
            let id = unfinished.unsafePayloadValue.id   // for counting only, never trusted
            result.see(id)
            do {
                let applied = try await handleOnce(verificationResult: unfinished,
                                                   origin: "unfinished")
                result.count(applied, id: id)
            } catch {
                result.record(error, id: id, op: "iap_drain_unfinished")
            }
        }
        return result
    }

    /// Outcome of a sweep over Apple's transactions.
    ///
    /// Replaces a bare `Int`, which could not distinguish the three states a user needs told
    /// apart — "you had nothing to restore", "we restored N", and "we found N and every one of
    /// them FAILED". The old code collapsed all three with `try?`, so a user whose purchases
    /// could not be applied was told "Nothing to restore" while their money sat unclaimed.
    struct SweepResult: Sendable {
        /// Transactions Apple handed us, by id: one can come back from more than one sweep.
        private(set) var seenIDs: Set<UInt64> = []
        /// Of those, the ones the backend accepted.
        private(set) var appliedIDs: Set<UInt64> = []
        /// Every failure, oldest first.
        private var failures: [(id: UInt64, error: Error)] = []

        var seen: Int { seenIDs.count }
        var applied: Int { appliedIDs.count }
        /// Credits actually added (0 for subscriptions, and 0 for a replay).
        var creditsGranted = 0
        /// Subscriptions the backend applied that leave the account on a PAID tier. A lapsed
        /// subscription's transaction is accepted too, but its winning tier is free — counting
        /// it here is how a non-subscriber was told "Restored your subscription."
        var subscriptionsRestored = 0
        /// Credit packs the backend had ALREADY recorded: accepted, 0 credits added.
        var packReplays = 0
        /// The last failure, for the user-facing message.
        var lastError: Error? { lastError(excluding: appliedIDs) }

        /// The last failure of a transaction not in `done`.
        func lastError(excluding done: Set<UInt64>) -> Error? {
            failures.last { !done.contains($0.id) }?.error
        }

        mutating func see(_ id: UInt64) { seenIDs.insert(id) }

        /// True when Apple gave us transactions and NONE could be applied — the state that
        /// must never render as "nothing to restore".
        var allFailed: Bool { seen > 0 && applied == 0 }

        /// Transactions Apple handed us that the backend did not accept.
        var failed: Int { max(0, seen - applied) }

        /// Tally what the backend applied for ONE transaction. Classified from the verify
        /// response, never from the count alone (see `RestoreResult.subscriptionMessage`).
        mutating func count(_ purchase: PurchaseApplied, id: UInt64) {
            appliedIDs.insert(id)
            creditsGranted += purchase.creditsGranted
            if purchase.isCreditPack {
                if purchase.wasReplay && purchase.creditsGranted == 0 { packReplays += 1 }
            } else {
                // `tier` is the account's WINNING tier after this transaction.
                let tier = purchase.tier.trimmingCharacters(in: .whitespaces).lowercased()
                if !tier.isEmpty && tier != "free" { subscriptionsRestored += 1 }
            }
        }

        mutating func record(_ error: Error, id: UInt64, op: String) {
            failures.append((id, error))
            // Release-visible. `.claude/rules/auth.md` §6 bans `#if DEBUG`-only reporting on a
            // user-initiated path: a release build that says nothing is exactly how a whole
            // class of silent failures survived unnoticed.
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string(op),
                "code": .string(AppError.from(error).analyticsCode),
            ])
            #if DEBUG
            print("🔴 [StoreKit] \(op) failed: \(AppError.from(error).message)")
            #endif
        }
    }
}
