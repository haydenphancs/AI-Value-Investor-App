//
//  PrivacyPolicyView.swift
//  ios
//
//  Screen: Privacy Policy. Authored for Caydex. NOTE: strong starting draft, not
//  certified legal advice — have counsel review before publishing, and consider
//  whether a named sub-processor list is required in your jurisdiction. Mirrored at
//  caydexinvest.com/privacy (documents/legal/privacy.html) for the App Store
//  Connect Privacy Policy URL (required for all apps).
//

import SwiftUI

struct PrivacyPolicyView: View {
    var body: some View {
        LegalDocumentView(
            title: "Privacy Policy",
            lastUpdated: "December 13, 2026",
            // The summary is deliberately FIRST and in the intro rather than as a numbered
            // section: "we don't sell your data" is the single thing users most want to know,
            // and burying it in §5 (where it lived) meant almost nobody ever read it. The
            // numbered sections below still govern; this only surfaces what they already say.
            intro: """
                This Privacy Policy explains how Caydex (\u{201C}we,\u{201D} \u{201C}us,\u{201D} or \u{201C}our\u{201D}) collects, uses, and shares information when you use the Caydex mobile application and related services (the \u{201C}App\u{201D}). By using the App, you agree to this Policy.

                THE SHORT VERSION

                •  We do not sell your personal information. We never have, to anyone, for any price \u{2014} and we do not \u{201C}share\u{201D} it for cross-context behavioural advertising either, as those terms are defined by US state privacy laws.

                •  There are no advertisers, ad networks, or third-party trackers in this app. We do not use the advertising identifier (IDFA) and run no analytics SDK, so nothing you do here follows you across other apps or websites. That is why iOS never asks you for tracking permission.

                •  We never connect to your brokerage. We hold no money or securities and cannot place trades. Any holdings in Portfolio Insights are figures you typed in yourself.

                •  Your identity is not sent to the AI or to our web search provider. When you use Cay AI, your name, email, account identifier and watchlist are not transmitted with your message or with a web search. Your portfolios and holdings are not sent either, unless you ask Cay AI about one of your portfolios or Caydex writes its weekly summary (only while Portfolio Insights is on and you have allowed AI chat) \u{2014} and even then we send only its tickers and their percentage weights, figures Caydex computes from them (such as how concentrated the portfolio is), and market data, news and Caydex ratings about them, never the dollar amounts or share counts you entered or the portfolio\u{2019}s name.

                •  You can delete your account and its data from inside the app: Profile \u{2192} Settings \u{2192} Delete Account. Emails you send to support are kept until you ask us to delete them.

                This summary is for readability. The full detail below governs, and nothing here limits it.
                """,
            sections: Self.sections
        )
    }

    static let sections: [LegalSection] = [
        LegalSection(
            heading: "Information We Collect",
            paragraphs: [
                "Account information: if you create an account, we collect your email address and any display name you provide.",
                "Usage information: content you create or request in the App, such as watchlists, portfolios, generated research reports, saved items, chat messages, and preferences.",
                "Learning preferences: if you answer the optional questions during setup or in Settings, we store how you described your experience level, how technical you want explanations to be, how long you want answers, which subjects interest you, and what you want to get better at. We use them only to choose what to show you first and how to word an explanation \u{2014} never to change our analysis, ratings, or estimates, which are the same for every user. We do not ask for your finances, risk tolerance, time horizon, tax situation, or investment objectives. Personalized explanations are off until you turn them on, and you can turn them off again at any time in Settings.",
                "Search activity (anonymous): when you tap a result in a search screen, the App tells us which ticker you picked so we can show everyone the tickers people search for most. We keep only a daily count per ticker \u{2014} never who picked it: no account, device, IP address, or time of day is stored with the count, and repeat picks of the same ticker by one account are de-duplicated for a week. The words you type into search are sent only to run that search; they are not stored with your account or in these counts, though, like any request, they can appear briefly in our server and error-monitoring logs, which are kept only for those providers\u{2019} short retention periods.",
                "Holdings you enter: if you use Portfolio Insights, the share counts or position values you type in. These are self-reported by you \u{2014} we never connect to a brokerage and never see your actual account. The share counts and values themselves are never sent to our AI provider; section 3 describes what is sent if you ask Cay AI about one of your portfolios or when its weekly summary is written.",
                "Portfolio Insights setting: if you turn on Portfolio Insights and allow AI chat, we store on our servers that Portfolio Insights is on for your account, which version of the AI permission you accepted, and when it was turned on and last updated, so that weekly summaries can be written while you are not using the App (section 3).",
                "Support reports you send us: if you use Help Us Improve, what you type, your app version, device model and iOS version, your plan, a short report code, and \u{2014} only if you choose to attach one \u{2014} a screenshot you pick yourself. If you are signed in, the report also includes your account ID so we can match it to your account. Nothing is read from your photo library unless you select an image, you can see and edit the whole message before you send it, and we use it only to reproduce and fix the problem, to reply to you, and, if we can confirm the issue, to add reward credits to that account.",
                "Device information: app version, device type, IP address, and general technical/log data used for reliability, security, and abuse prevention. A push notification token if you enable notifications.",
                "An install identifier: a random identifier we generate on first launch and store in your device\u{2019}s keychain. We send it with requests to apply fair-usage limits and to keep your learning progress before you sign in. It is not derived from your device or Apple ID, is not shared with advertisers, and is not used to track you across other apps or websites. Because it lives in the keychain it can persist if you delete and reinstall the App; signing in supersedes it.",
                "We do not ask for or store your brokerage credentials, bank account numbers, or trading account access. Payment is handled by the Apple App Store; we do not receive your full payment card details."
            ]
        ),
        LegalSection(
            heading: "How We Use Information",
            paragraphs: [
                "To provide and operate the App\u{2019}s features, including generating AI research, syncing your preferences and content across devices, and maintaining your credit balance and subscription.",
                "To secure the App, prevent abuse, debug issues, and improve features and performance.",
                "To send you notifications you have enabled, and to communicate with you about your account or the service.",
                "To show anonymous, aggregated lists in search \u{2014} \u{201C}Trending searches\u{201D} and \u{201C}Most added\u{201D} over the last 7 days. A ticker appears in \u{201C}Most added\u{201D} only when at least three accounts added it, and in \u{201C}Trending searches\u{201D} only after at least three de-duplicated picks; the lists never show who, and never show counts. They describe activity in the App and are not a recommendation."
            ]
        ),
        LegalSection(
            heading: "AI Processing",
            paragraphs: [
                "Cay AI chat sends what you type to a third-party AI provider for processing. We ask for your explicit permission before this happens for the first time, and chat does not work until you give it. You can withdraw that permission at any time in Settings \u{2192} General \u{2022} AI Chat Data Permission; chat then stops working until you allow it again, portfolio weekly summaries are no longer written, and the rest of the App is unaffected. The permission is kept on each device: withdrawing it on one device does not withdraw it on your others, and weekly summaries keep being written while Portfolio Insights is on with the permission on another of your devices.",
                "What is sent for chat: your message, the recent messages in that conversation, and market data for whatever you are viewing so the answer is relevant. What is NOT sent: your name, email, account identifier, or watchlist. Your portfolios and holdings are not sent either, except as described in the next paragraph when you ask about one of your portfolios.",
                "Portfolio questions and weekly summaries: if you ask Cay AI about one of your portfolios, we send our AI provider a description of that one portfolio, built from the figures you entered: its tickers; each holding\u{2019}s weight as a percentage of the portfolio; the holdings\u{2019} sectors, industries, and company sizes; how concentrated the portfolio is and its diversification score; Caydex\u{2019}s quality ratings for its holdings; dated events such as upcoming earnings; and how each holding has moved recently. When Caydex writes that portfolio\u{2019}s weekly summary (Pro and Max plans), it sends less: the portfolio\u{2019}s tickers and their sectors; how its holdings and the wider market moved that week; recent news headlines and short news summaries about the holdings that moved most; and short sentences Caydex writes about how the portfolio\u{2019}s Snapshot ratings changed. We never send the dollar amounts or share counts you entered, or the portfolio\u{2019}s name. A chat about a portfolio never runs a web search. In such a chat, Cay AI is instructed to describe only the portfolio you entered, not to recommend trades or assess whether the portfolio suits you; AI output can still be wrong. A weekly summary describes only the portfolio you entered and the week\u{2019}s market data and news about its holdings \u{2014} it does not recommend trades or assess whether the portfolio suits you. Weekly summaries are written automatically, without you asking, while Portfolio Insights is on and you have allowed AI chat: for your portfolios with at least two holdings (up to a weekly limit per account), every Saturday morning, and when you view a portfolio that has no summary for the current week yet. To stop them, turn Portfolio Insights off or withdraw the AI permission on each device where you turned them on. After you reinstall the App or sign in on a new device, Portfolio Insights starts off there while the record below stays; turning it on and then off there removes the record. So that they can be written while you are not using the App, we keep a record on our servers that Portfolio Insights is on for your account and which version of the AI permission you accepted; it is deleted when you turn Portfolio Insights off, withdraw the permission, or delete your account, and signing out does not remove it. Portfolio questions and weekly summaries are available only after you have allowed AI chat on a permission screen that describes them, and withdrawing that permission stops them too. A chat about a portfolio is saved like any other conversation. A weekly summary is stored with the portfolio it describes, may be replaced or removed when a newer one is written, and is deleted when you delete that portfolio or your account.",
                "Web search in chat: in any chat, Cay AI may run a web search when you ask it to search the web, look something up, or double-check something (for example, \u{201C}check the latest news\u{201D}), and automatically when Caydex\u{2019}s own data cannot answer your question (for example, a question about a lawsuit or a product launch). The one exception is a chat about one of your portfolios, which never runs a web search. Cay AI is instructed not to use web search for prices or other market data. A short search query that Cay AI writes from your question \u{2014} such as the company or its ticker, the topic, and a time period \u{2014} is sent to our web search provider. Amounts, percentages, links, and email addresses are removed from the query before it is sent, and your name, email, account identifier, watchlist, portfolio, and holdings are never sent with it. Web search is available only while you are signed in, and is limited to a set number of searches per day. The answer is saved with that conversation like any other chat message, along with a note that it used a web search. The list of web sources it used (each source\u{2019}s title, publisher, date, and link) is saved with the answer, so it appears again when you reopen the conversation, and it is deleted when you delete that conversation or your account. We keep no other copy of a chat\u{2019}s search results, apart from a temporary in-memory copy for a few minutes so the same question is not searched twice. Web sources are third-party content that we do not control or verify: they may be outdated or wrong, they are not Caydex\u{2019}s view, and their links open the publisher\u{2019}s own page. Searching in any chat, and searching without being asked, happen only after you have allowed AI chat on a permission screen that describes them; until then, Cay AI searches the web only in a chat about a research report, and only when you ask.",
                "Web search for Updates Insights: when a stock on the Updates tab makes a large price move (unusual for that stock, or 10% or more), or turns around after one, Caydex may search the web for the reason. Only the company\u{2019}s name and whether the stock is up or down are sent to our web search provider \u{2014} never anything about you. When our web search cannot run or finds no reason, Caydex may ask a second provider, Anthropic, to search the web, sending only the company\u{2019}s name and whether the stock is up or down \u{2014} again, never anything about you. The Insights card that explains the move is stored with the title and link of each web page it used, and every user who views that card sees them.",
                "Generated research reports are produced from public market data. They contain no content you have typed and no information about you.",
                "Our AI provider processes this data on our behalf to return a response, and is instructed not to use it for their own purposes. Do not submit sensitive personal information you would not want processed this way. AI output is generated automatically and may be inaccurate."
            ]
        ),
        LegalSection(
            heading: "Service Providers",
            paragraphs: [
                "We rely on the following providers to run the App: Supabase (database, authentication, and file storage); Railway (application hosting); Google (the AI processing described above); Brave Software (web search in Cay AI chat and for Updates Insights, as described above); Anthropic (web search for Updates Insights, as described above); Sentry (error and crash monitoring); and Apple (in-app purchases and push notification delivery).",
                "Market and financial data flows the other way \u{2014} we request it from data providers using a ticker symbol, and we do not send them anything about you. Those providers are listed in the App under Profile \u{2192} Data Sources.",
                "These providers may process your information only as needed to perform services for us and are bound by confidentiality and data-protection obligations. Our servers and these providers are located in the United States."
            ]
        ),
        LegalSection(
            heading: "How We Share Information",
            paragraphs: [
                "We do not sell your personal information. We share information only with the service providers described above, when required by law or legal process, to protect our rights or users\u{2019} safety, or in connection with a business transfer (such as a merger or acquisition), subject to this Policy."
            ]
        ),
        LegalSection(
            heading: "Data Retention",
            paragraphs: [
                "Content you create \u{2014} chat conversations, generated research reports, watchlists, holdings, learning progress, and bookmarks \u{2014} is kept until you delete it or delete your account. We do not expire it on a timer, so that your saved research stays available. You can delete individual conversations and reports at any time. A portfolio\u{2019}s weekly summary is stored with that portfolio and is deleted with it. The record that Portfolio Insights is on for your account (section 3) is kept until you turn Portfolio Insights off, withdraw the AI permission, or delete your account.",
                "Short-lived operational records are cleared automatically: fair-usage counters are deleted after 7 days, anonymous search counts after 14 days, and cached market data expires on its own schedule.",
                "Deleting your account removes your account record and everything linked to it: chat conversations and messages, research reports and their generated PDF files, watchlists, portfolios and holdings (with their weekly summaries), saved items, followed entities, settings, learning progress, notification tokens, credit balance, and credit history. This happens immediately, not on a delay. Error-monitoring records may persist for a short retention period at our monitoring provider; these contain diagnostic information and a pseudonymous account identifier, not your name or email. Emails you send to support, including Help Us Improve reports, are kept in our support mailbox and are not deleted with your account; ask us at support@caydexinvest.com to delete them.",
                "When you delete your account we keep one thing for 90 days: a one-way, keyed fingerprint of its email address and of its Apple or Google sign-in ID. It cannot be turned back into your email or linked to the deleted account, and it is used only to decide whether a new account created with the same email, Apple ID or Google account receives the free welcome credits again. After 90 days it is no longer used, and it is removed the next time an account is created or deleted.",
                "You can delete your account in the App under Profile \u{2192} Settings \u{2192} Delete Account."
            ]
        ),
        LegalSection(
            heading: "Security",
            paragraphs: [
                "We use administrative, technical, and organizational measures designed to protect your information, including encryption in transit and access controls. No method of transmission or storage is completely secure, so we cannot guarantee absolute security."
            ]
        ),
        LegalSection(
            heading: "Your Rights & Choices",
            paragraphs: [
                "Depending on your location, you may have rights to access, correct, delete, or export your personal information, or to object to or restrict certain processing. You can update your profile in the App, manage notifications in Settings, and delete your account from the App\u{2019}s settings, which removes your associated data as described above.",
                "To exercise other rights or ask a question, contact us at support@caydexinvest.com. We will respond consistent with applicable law."
            ]
        ),
        LegalSection(
            heading: "Push Notifications",
            paragraphs: [
                "If you enable notifications, we register a device token to deliver alerts you choose (such as research completion or watchlist activity). You can disable notifications at any time in the App or in your device settings."
            ]
        ),
        LegalSection(
            heading: "Children\u{2019}s Privacy",
            paragraphs: [
                "The App is not directed to children and is intended for users 18 and older. We do not knowingly collect personal information from children. If you believe a child has provided us information, contact us and we will delete it."
            ]
        ),
        LegalSection(
            heading: "International Users",
            paragraphs: [
                "We may process and store information in the United States and other countries where we or our service providers operate. By using the App, you understand your information may be transferred to jurisdictions with different data-protection laws than your own, subject to appropriate safeguards where required."
            ]
        ),
        LegalSection(
            heading: "Changes to This Policy",
            paragraphs: [
                "We may update this Policy from time to time. We will update the \u{201C}Last updated\u{201D} date and, where appropriate, provide additional notice. Your continued use of the App after changes take effect constitutes acceptance."
            ]
        ),
        LegalSection(
            heading: "Contact",
            paragraphs: [
                "Questions about this Privacy Policy? Contact us at support@caydexinvest.com."
            ]
        )
    ]
}

#Preview {
    NavigationStack {
        PrivacyPolicyView()
    }
}
