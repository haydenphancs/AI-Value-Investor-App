//
//  AppDelegate.swift
//  ios
//
//  UIApplicationDelegate for APNs. Wired via @UIApplicationDelegateAdaptor in iosApp.
//  Token handling is delegated to PushNotificationManager; ROUTING is delegated to
//  NotificationRouter, so the decision "where does this tap land" is testable without
//  launching the app.
//

import UIKit
import UserNotifications

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {

    /// `UNNotificationCategory` identifiers. These MUST match the `thread_id` the backend
    /// registry ships in `aps.category` (`notification_kinds.NotificationKind.thread_id`),
    /// or iOS finds no category and silently renders the notification with no action
    /// buttons — no error, no log, just a banner that does less than it should.
    private enum Category {
        static let watchlist = "watchlist"
        static let earnings = "earnings"
        static let smartMoney = "smart_money"
        static let priceAlert = "price_alert"
        static let app = "app"
        // `CATEGORY_MATCH` / thread_id "match" — the profile-match kind. It was MISSING from
        // `all` until 2026-08-14, which is precisely the silent failure the doc comment above
        // describes: the backend shipped `aps.category = "match"`, iOS found no registered
        // category, and every profile-match push arrived with no View / Mark as Read buttons.
        // Nothing logs this. Adding a kind to `notification_kinds.py` means adding it here.
        static let match = "match"

        static let all = [watchlist, earnings, smartMoney, priceAlert, app, match]
    }

    private enum Action {
        static let view = "CAYDEX_VIEW"
        static let markRead = "CAYDEX_MARK_READ"
    }

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        registerCategories()

        // Re-register on EVERY launch when already authorized. Apple requires this —
        // the device token can change (restore from backup, reinstall, OS update) and
        // is only re-delivered in response to a registration call.
        //
        // Without it, `registerForRemoteNotifications()` ran in exactly one place: the
        // grant branch of `requestAuthorization()` during onboarding. A guest who
        // granted there had their token parked in memory, and it died with the
        // process — so iOS reported notifications as authorized while the backend
        // never held a token, forever. Adversarial review caught this; it made push
        // silently unreachable for the app's own default (guest-first) path.
        Task { @MainActor in
            await PushNotificationManager.shared.registerIfAuthorized()
        }
        return true
    }

    /// And again on EVERY foreground, not only at launch.
    ///
    /// iOS hands over a device token only in response to a registration call. Granting
    /// permission in iOS Settings and returning to the app therefore produced a screen that
    /// looked completely healthy — banner gone, every toggle live — with nothing registered
    /// on the backend until the process was killed and relaunched. That silently defeated the
    /// one recovery path the permission banner exists to offer.
    func applicationDidBecomeActive(_ application: UIApplication) {
        Task { @MainActor in
            await PushNotificationManager.shared.registerIfAuthorized()
        }
    }

    /// Give every notification family a "View" and a "Mark as Read" button.
    ///
    /// Registered at launch rather than lazily: iOS matches `aps.category` against the
    /// set registered at the time the notification ARRIVES, so a category registered
    /// later is too late for the notification that needed it.
    private func registerCategories() {
        let view = UNNotificationAction(
            identifier: Action.view,
            title: "View",
            options: [.foreground]
        )
        let markRead = UNNotificationAction(
            identifier: Action.markRead,
            title: "Mark as Read",
            // NOT `.foreground`: marking read should not yank the user into the app.
            options: []
        )

        let categories = Category.all.map { identifier in
            UNNotificationCategory(
                identifier: identifier,
                actions: [view, markRead],
                intentIdentifiers: [],
                options: []
            )
        }
        UNUserNotificationCenter.current().setNotificationCategories(Set(categories))
    }

    // APNs handed us a device token → forward to the push manager.
    func application(
        _ application: UIApplication,
        didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data
    ) {
        Task { @MainActor in
            PushNotificationManager.shared.didRegister(deviceToken: deviceToken)
        }
    }

    func application(
        _ application: UIApplication,
        didFailToRegisterForRemoteNotificationsWithError error: Error
    ) {
        // Expected in the Simulator / when the Push capability isn't provisioned.
        #if DEBUG
        print("⚠️ [Push] didFailToRegisterForRemoteNotifications: \(error.localizedDescription)")
        #endif
        // Keep the REAL error. `"apns"` was a hardcoded literal, so in production a missing
        // entitlement, a network failure and a provisioning problem were indistinguishable —
        // on the one failure that makes push unreachable for that device entirely.
        let code = (error as NSError).code
        Analytics.shared.track(.pushRegisterFailed, [
            "reason": .string("apns_\(code)"),
        ])
    }

    // Show alerts while the app is in the foreground.
    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        let info = notification.request.content.userInfo
        let forThisSession = await MainActor.run { () -> Bool in
            // Sent to ANOTHER account: this phone's device row outlived that account's session
            // here (a detach needs a live credential, and some session ends send none). It does
            // nothing inside this one: its badge is that account's unread count, and its banner
            // that account's alert.
            let sentTo = PushRecipientTag.tag(in: info)
            guard AppActions.shared.pushRecipient(sentTo) != .anotherAccount else { return false }
            syncBadge(from: info)
            Analytics.shared.track(.pushReceived, ["kind": .string(kindDimension(info))])
            // A report finished or was refunded while the app is open: re-read the wallet.
            PushNotificationManager.shared.noteCreditMovingPush(info)
            return true
        }
        guard forThisSession else { return [] }
        // `.list` is not optional chrome. Without it a notification that arrives while
        // the app is in the FOREGROUND shows its banner and is then gone — it is never
        // added to Notification Center, so pulling down five minutes later shows nothing
        // and the alert has no second chance to be read.
        return [.banner, .list, .badge, .sound]
    }

    // The TAP — lock screen, Notification Center, a banner (app backgrounded, killed or in
    // front), and the "View" action, which has no branch of its own. Without this, a
    // notification that says "NVDA moved 8%" opened the app to whatever tab was last used.
    //
    // It opens the notification's DETAIL screen, never the ticker directly. The developer:
    // "open the detail screen first, so they can read the content before they decide to go
    // any further." So this hands over the notification ITSELF — title, body, delivery time
    // and the payload keys — not just a destination; the destinations are offered on the
    // detail screen, the same one Tracking → Alerts opens for its rows.
    //
    // Payload keys are set by the backend push dispatcher: `kind` names the notification
    // type, `route`/`ticker`/`asset_type`/`report_id` name the destination, `dedup_key` names
    // the inbox row (the detail screen fetches it for the full body — APNs gets a 180-char cut).
    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        let info = response.notification.request.content.userInfo

        // "Mark as Read" is a background action: do the work and stay out of the way.
        //
        // This used to fire one analytics event and return — a button registered on all
        // six categories, offered on every notification the app sends, that did nothing.
        // It could not have worked: the payload identified no row. The backend now sends
        // `dedup_key` (the other half of `notification_events`' unique index), which is
        // what the view model marks read.
        if response.actionIdentifier == Action.markRead {
            // With the account it was sent to: a dedup key is not unique across accounts.
            let countOwed = await NotificationInboxViewModel.shared.markReadFromNotificationAction(
                dedupKey: info["dedup_key"] as? String,
                sentTo: PushRecipientTag.tag(in: info)
            )
            // Its answer was counted before read state moved (two taps in the background, a
            // reset): asked again, and AWAITED, because iOS may suspend the app as soon as this
            // returns. An unawaited ask left the icon one too high until the next foreground
            // (review 2026-12-24, item A).
            if countOwed {
                await NotificationInboxViewModel.shared.refreshUnreadCount()
            }
            await MainActor.run {
                Analytics.shared.track(.pushOpened, ["action": "mark_read"])
            }
            return
        }

        let notification = response.notification
        let content = notification.request.content
        await MainActor.run {
            let pushed = PushedNotification(
                identifier: notification.request.identifier,
                title: content.title,
                body: content.body,
                userInfo: content.userInfo,
                deliveredAt: notification.date
            )
            Analytics.shared.track(.pushOpened, [
                "kind": .string(kindDimension(info)),
                "route": .string(NotificationRoute(payload: pushed.route).analyticsName),
            ])
            // EVERY payload opens its detail, including one with no ticker — that detail
            // simply offers no destination rows. Previously a payload without a `ticker` key
            // was a silent no-op: the banner was tappable, the tap did nothing, and nothing
            // was logged.
            PushNotificationManager.shared.handleTap(pushed)
            // The tap may be the first this process hears of a report's charge settling.
            PushNotificationManager.shared.noteCreditMovingPush(info)
        }

        // RECONCILE, never adopt — this is the phantom-badge fix.
        //
        // `aps.badge` is the server's count AT SEND TIME, computed as `unread + 1` where the
        // `+1` is *this* notification. Opening it is the one moment the count provably just
        // went down, so adopting that number re-asserts a stale, too-high value at exactly the
        // wrong instant. Measured in production: a report-ready push carried `badge: 1`, the
        // user opened it, the row was marked read 90 seconds later, server unread went to 0 —
        // and the icon still read 1 seven minutes later, which is what they reported.
        //
        // Asking the server instead costs one request on a path the user just interrupted
        // anyway, and it is the same call every foreground already makes.
        await NotificationInboxViewModel.shared.refreshUnreadCount()
    }

    /// Adopt the badge the server computed for a notification ARRIVING while the app is open.
    ///
    /// Server-computed on purpose: incrementing client-side drifts the moment a
    /// notification is delivered and not opened, and the badge is the one piece of
    /// notification state visible without launching the app.
    ///
    /// ⚠️ **Arrival only — never on the TAP.** `aps.badge` is `unread + 1` at SEND time, and
    /// that `+1` is the notification itself. On arrival that is exactly right: the row is now
    /// unread and the count really did go up. On a tap it is a stale over-count re-asserted at
    /// the one moment the true count went DOWN, which is the phantom badge users reported.
    /// `didReceive` calls `refreshUnreadCount()` instead. Do not "tidy" the two paths together.
    ///
    /// ⚠️ Writes the app-icon badge INDIRECTLY, through
    /// `AppState.notificationUnreadDidChange`. This method used to call `setBadgeCount`
    /// itself, and it was the only caller anywhere — so the icon was written when a push
    /// ARRIVED and never again. Three pushes lit up a "3" that survived opening the app,
    /// reading the Alerts tab and marking everything read on the server; only the next
    /// push could change it. One writer, fed by both paths, is the fix.
    @MainActor
    private func syncBadge(from info: [AnyHashable: Any]) {
        guard let aps = info["aps"] as? [String: Any],
              let badge = aps["badge"] as? Int, badge >= 0 else { return }
        AppState.notificationUnreadDidChange(badge)
    }

    /// Low-cardinality analytics dimension. `kind` is a fixed registry key, never a
    /// ticker — `props` is for dimensions, not user-specific values.
    private func kindDimension(_ info: [AnyHashable: Any]) -> String {
        (info["kind"] as? String) ?? "unknown"
    }
}
