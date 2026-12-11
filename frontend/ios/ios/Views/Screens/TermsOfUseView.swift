//
//  TermsOfUseView.swift
//  ios
//
//  Screen: Terms of Use (EULA). Authored for Caydex — a fintech + AI research app.
//  NOTE: this is a strong starting draft, not certified legal advice; have counsel
//  review before publishing. The same text is mirrored at caydexinvest.com/terms
//  (documents/legal/terms.html) for the App Store Connect metadata link.
//

import SwiftUI

struct TermsOfUseView: View {
    var body: some View {
        LegalDocumentView(
            title: "Terms of Use",
            lastUpdated: "December 10, 2026",
            intro: "These Terms of Use (\u{201C}Terms\u{201D}) govern your access to and use of the Caydex mobile application and related services (the \u{201C}App\u{201D}), operated by Caydex (\u{201C}we,\u{201D} \u{201C}us,\u{201D} or \u{201C}our\u{201D}). By downloading, accessing, or using the App, you agree to be bound by these Terms. If you do not agree, do not use the App.",
            sections: Self.sections
        ) {
            // The arbitration notice must be conspicuous, so it is drawn in bold here rather
            // than inside the plain `intro` text (the HTML copy bolds it too). It names
            // "Section 15" by position: a section inserted before Governing Law & Dispute
            // Resolution must update this number in all three Terms copies.
            Text("IMPORTANT: Section 15 (Governing Law & Dispute Resolution) requires disputes to be resolved by binding individual arbitration and waives class actions and jury trials, unless you opt out within 30 days as described there.")
                .font(AppTypography.bodySmall)
                .fontWeight(.bold)
                .foregroundColor(AppColors.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, AppSpacing.lg)
        }
    }

    static let sections: [LegalSection] = [
        LegalSection(
            heading: "Eligibility & Acceptance",
            paragraphs: [
                "You must be at least 18 years old (or the age of majority in your jurisdiction) and able to form a binding contract to use the App. By using the App you represent that you meet these requirements.",
                "These Terms incorporate our Privacy Policy and in-app Disclaimers by reference. Continued use of the App after changes to these Terms take effect, as described in Changes to These Terms, constitutes acceptance of the revised Terms."
            ]
        ),
        LegalSection(
            heading: "Not Financial Advice",
            paragraphs: [
                "The App is an educational and informational research tool. Nothing in the App constitutes financial, investment, legal, tax, or other professional advice, a recommendation, or an offer or solicitation to buy or sell any security or financial instrument.",
                "Caydex is not a registered investment adviser, broker-dealer, or financial planner. You are solely responsible for your own investment decisions and their outcomes. Past performance does not guarantee future results, and all investing involves risk, including the possible loss of principal. Consult a qualified professional before making investment decisions.",
                "The App is intended to be a bona fide publication of general and regular circulation: its analysis, ratings, scores, estimates, and research are produced by the same methodology for every user, are made available on a regular basis to every user of the same plan, and are not timed to, or tailored around, any user\u{2019}s trades. Chat answers, personalized explanations, Portfolio Insights, and weekly portfolio summaries respond to what you ask or enter, but they use the same impersonal methodology and are never tailored advice.",
                "Ratings, scores, valuation and technical meters, fair-value estimates, persona views, and other model outputs are hypothetical, assumption-based opinions \u{2014} not statements of fact, predictions, or guarantees. Forward-looking statements may not come true. You must not rely on any single output.",
                "Everything the App produces is general and impersonal. Ratings, scores, fair-value estimates, and research reports are produced from public data by the same methodology for every user, and are not adapted to your portfolio, holdings, financial situation, risk tolerance, or objectives. Where a feature uses figures you enter yourself — Portfolio Insights or a portfolio\u{2019}s weekly summary — it only describes the data you provided, by the same methodology for every portfolio: for example, how the portfolio is spread across sectors, how concentrated it is, or how its holdings moved. It does not recommend that you buy, sell, hold, add to, or reduce anything, does not suggest how much of anything to own, and does not assess whether a portfolio or a security is suitable for you, your goals, or your circumstances. If you ask Cay AI about one of your portfolios, it is instructed to describe the data you provided in the same way and not to make any such recommendation, suggestion, or assessment; AI output can still be wrong.",
                "Learning preferences. You may optionally tell us how you prefer to learn — your self-described experience level, how technical you want explanations to be, how long answers should be, which subjects you find interesting, and what you want to get better at. If you turn on personalized explanations, we use those preferences only to decide which information to show you first and how to word an explanation. They never change our analysis, ratings, scores, or estimates, which are produced by the same methodology for every user, and they never make any output a recommendation that a security is suitable for you. We do not ask for, and these preferences do not tell us, your finances, risk tolerance, time horizon, tax situation, or investment objectives — and the App does not adapt its analysis to those things. You can turn personalized explanations off at any time in the App, which stops them being used.",
                "Caydex is independent. We hold no positions in the securities covered by the App, we receive no compensation from any issuer, and no company can pay to be featured, rated, scored, or covered. We do not sell advertising or paid placement to issuers, and no third party directs or reviews our ratings before publication.",
                "We do not provide brokerage, custody, or execution services. We never hold your money or securities, we cannot place trades, and no fiduciary or advisory relationship is created between you and Caydex by your use of the App."
            ]
        ),
        LegalSection(
            heading: "AI-Generated Content",
            paragraphs: [
                "The App uses artificial intelligence to generate analysis, reports, summaries, and chat responses, to help write some Learn articles (each reviewed by Caydex before publication), and to narrate Learn content in a synthetic voice. AI output may be inaccurate, incomplete, outdated, or misleading, and may not reflect real-world events. Treat all AI output as informational only and independently verify anything you rely on.",
                "Cay AI cannot assess your personal financial situation, and it does not provide individualized allocation, position-sizing, or suitability advice. Do not treat any answer as such advice. If you ask Cay AI about one of your portfolios, it is instructed to describe only the figures you entered and not to recommend changes to the portfolio; AI output can still be wrong. A portfolio\u{2019}s weekly summary describes only the figures you entered and does not recommend changes to the portfolio. Cay AI does not know your wider finances, goals, or other accounts.",
                "Investor \u{201C}personas\u{201D} and similar features are educational simulations. They do not represent the actual views, statements, or endorsement of any real person."
            ]
        ),
        LegalSection(
            heading: "Accounts & Security",
            paragraphs: [
                "Some features require an account. You are responsible for maintaining the confidentiality of your credentials and for all activity under your account. Notify us promptly of any unauthorized use.",
                "You agree to provide accurate information and to keep it up to date. We may suspend or terminate accounts that violate these Terms."
            ]
        ),
        LegalSection(
            heading: "Credits, Subscriptions & Billing",
            paragraphs: [
                "The App uses a credit system for AI features (for example, AI reports and Cay AI chat). Free accounts receive a monthly allowance of credits that resets at the start of each calendar month, US Eastern Time. Paid subscription tiers provide an allowance for each billing period: when your subscription starts, and each time it renews, your allowance is set to the tier's full amount. Unused allowance credits do not roll over into the next billing period, and they end when your subscription ends, after which the free allowance applies. If you upgrade from one paid tier to a higher one, your allowance is set to the new tier's full amount immediately, and your unused credits carry over on top of it, up to the share of the current billing period that has already passed (the App Store refunds the rest of that period). Credits already spent remain spent.",
                "Credit packs are separate. Credits you buy as a one-time credit pack are held in a separate balance, do not expire, and are never reset when an allowance renews. Your allowance is spent first, so a pack is only drawn on once your current allowance is used up.",
                "Reward credits. We may add free credits to your account at our sole discretion \u{2014} for example, as a thank-you when you report an issue through Help Us Improve and we can confirm it. We review every report, but not every report qualifies (for example, duplicates or issues we cannot reproduce), and we add reward credits only after that review. Reward credits are promotional: they have no cash value, cannot be transferred, sold, or exchanged, and are never given for App Store ratings or reviews. They are held in the same balance as credit-pack credits and do not expire, but we may remove reward credits granted in error or obtained through misuse, and we may change or end this program at any time. Because that balance is shared, if Apple refunds a credit pack we remove that pack\u{2019}s credits from it, including ones already used, which can reduce or use up reward credits held there.",
                "Subscriptions are billed through your Apple App Store account. Payment is charged at confirmation of purchase, and subscriptions renew automatically for the same period and price unless canceled at least 24 hours before the end of the current period. Subscriptions are billed and managed by Apple: you can manage or cancel them in your Apple ID settings (Settings \u{203A} [your name] \u{203A} Subscriptions), and deleting the App does not cancel a subscription. Subscription price changes follow Apple\u{2019}s notice-and-consent process.",
                "Except where required by applicable law or the App Store\u{2019}s policies, purchases and credits are non-refundable. Prices and allocations may change prospectively; changes will not affect a billing period already paid for.",
                "All credits \u{2014} allowance credits, credit-pack credits, and reward credits \u{2014} are a limited licence to use features of the App. They have no cash value and cannot be transferred, sold, or redeemed for money."
            ]
        ),
        LegalSection(
            heading: "Acceptable Use",
            paragraphs: [
                "You agree not to: (a) reverse engineer, decompile, or attempt to extract source code except as permitted by law; (b) scrape, harvest, or bulk-export data from the App; (c) resell, redistribute, or commercially exploit the App or its content without authorization; (d) interfere with or disrupt the App\u{2019}s operation or security; (e) attempt to circumvent usage limits, credit accounting, or access controls; or (f) use the App for any unlawful purpose.",
                "You are responsible for complying with all laws and regulations applicable to you, including securities laws in your jurisdiction."
            ]
        ),
        LegalSection(
            heading: "Market Data & Third-Party Content",
            paragraphs: [
                "Market data, financial statements, prices, and related information are provided by third-party sources and may be delayed, inaccurate, or incomplete. Quotes may be delayed by 15\u{2013}20 minutes or more depending on the exchange and provider.",
                "We do not guarantee the accuracy, completeness, or timeliness of any data. Where the App\u{2019}s data conflicts with an official exchange or filing, the official source controls. Third-party content is the responsibility of its providers.",
                "Web search results. When Cay AI searches the web \u{2014} because you asked it to, or automatically because Caydex\u{2019}s own data could not answer your question \u{2014} the answer may draw on, and link to, web pages found by our third-party web search provider, each shown with its publisher and, when known, its date. Those results are third-party content that we do not control or verify, and they do not reflect Caydex\u{2019}s views; they may be outdated, inaccurate, or incomplete, and links take you to sites we do not operate. An Updates Insights card that explains a large price move may also draw on, and list among its sources, web pages found by our web search providers; they are third-party content in the same way. You may use web results shown in the App only for your own personal, non-commercial use, and you may not scrape, copy, store, cache, resell, or redistribute them, or use them to build, train, or improve any artificial intelligence or machine learning model, dataset, or search service.",
                "Public records data. Insider transaction (Form 4), institutional holdings (13F), and US Congress periodic transaction reports come from public filings and are shown to all users for general informational and news purposes. Filings are made after the fact, from days to weeks later (insider Form 4 reports generally within two business days; 13F holdings reports up to 45 days after the end of the quarter; Congressional reports within their statutory windows), may be amended, and may be incomplete. A disclosed trade does not imply wrongdoing, inside knowledge, or any view on the security by any person. You may not use this data for any commercial purpose, to solicit anyone (including for donations), to determine anyone\u{2019}s credit rating, or to harass, profile, or target any person. Federal law restricts such uses of Congressional disclosure reports."
            ]
        ),
        LegalSection(
            heading: "Notifications & Alerts",
            paragraphs: [
                "Price alerts, push notifications, and widgets are a convenience. Their delivery depends on Apple, your device, and your network, and they may be delayed, missed, or out of date. They are not trading signals or recommendations, and you should not rely on them to time trades."
            ]
        ),
        LegalSection(
            heading: "Intellectual Property",
            paragraphs: [
                "The App, including its software, design, text, and branding, is owned by Caydex or its licensors and is protected by intellectual property laws. Subject to these Terms, we grant you a limited, personal, non-exclusive, non-transferable, revocable license to use the App for your own non-commercial use.",
                // Carve-out added deliberately: without it, the sentence above claimed
                // Caydex owns ALL text in the app, which is not true of market data,
                // news, filings, or the ideas discussed in our book study guides.
                "This does not claim ownership of third-party material presented in the App. Market data, news content, corporate filings, and other third-party information belong to their respective owners and are used under licence or as public records \u{2014} see Data Sources in the App. Our educational summaries of published books are our own original writing about those books; the underlying books, their titles, and their authors\u{2019} rights belong to their respective owners, and Caydex is not affiliated with, authorised, or endorsed by any author or publisher.",
                "Third-party names, marks, and logos are the property of their owners. We use them to identify companies, securities, data providers, and works we discuss. Their use does not imply any affiliation with, sponsorship by, or endorsement of Caydex.",
                "You retain ownership of content you submit, and grant us a license to process it as needed to operate and improve the App."
            ]
        ),
        LegalSection(
            heading: "Copyright Complaints",
            paragraphs: [
                "We respect intellectual property rights and respond to clear notices of alleged copyright infringement concerning material in the App.",
                "If you believe material in the App infringes your copyright, send a written notice to copyright@caydexinvest.com including: (1) your physical or electronic signature; (2) identification of the copyrighted work you claim is infringed; (3) identification of the material you claim is infringing and enough detail for us to locate it in the App; (4) your name, address, telephone number, and email; (5) a statement that you have a good-faith belief the use is not authorised by the copyright owner, its agent, or the law; and (6) a statement that the information in your notice is accurate and, under penalty of perjury, that you are the copyright owner or authorised to act on the owner\u{2019}s behalf.",
                "We will review complete notices promptly and may remove or disable access to material we determine is likely infringing. If you believe your material was removed in error, you may send a counter-notice to the same address with equivalent detail.",
                "Please note that under U.S. law you may be liable for damages, including costs and attorneys\u{2019} fees, if you knowingly misrepresent that material is infringing."
            ]
        ),
        LegalSection(
            heading: "Disclaimer of Warranties",
            paragraphs: [
                "The App is provided \u{201C}as is\u{201D} and \u{201C}as available,\u{201D} without warranties of any kind, express or implied, including merchantability, fitness for a particular purpose, non-infringement, and any warranty regarding accuracy, reliability, or uninterrupted operation, to the maximum extent permitted by law."
            ]
        ),
        LegalSection(
            heading: "Limitation of Liability",
            paragraphs: [
                "To the maximum extent permitted by law, Caydex and its operators will not be liable for any indirect, incidental, special, consequential, or punitive damages, or for any investment losses or lost profits, arising from or related to your use of the App.",
                "Our total aggregate liability for any claim relating to the App will not exceed the greater of the amount you paid us in the 12 months before the claim or USD $50.",
                "Nothing in these Terms limits or excludes liability that cannot be limited or excluded by law, including liability for fraud, gross negligence, or wilful misconduct. To the extent permitted by law, any claim relating to these Terms or the App must be brought within one year after it arises."
            ]
        ),
        LegalSection(
            heading: "Indemnification",
            paragraphs: [
                "You agree to indemnify and hold harmless Caydex and its operators from any claims, damages, liabilities, and expenses (including reasonable legal fees) arising from your use of the App, your content, or your violation of these Terms or applicable law."
            ]
        ),
        LegalSection(
            heading: "Termination",
            paragraphs: [
                "We may suspend or terminate your access to the App at any time for conduct that violates these Terms or that we reasonably believe is harmful to other users, us, or third parties. You may stop using the App at any time; certain provisions (including intellectual property, disclaimers, limitation of liability, and dispute resolution) survive termination."
            ]
        ),
        LegalSection(
            heading: "Governing Law & Dispute Resolution",
            paragraphs: [
                "These Terms are governed by the laws of the State of Delaware, United States, without regard to its conflict-of-laws rules, except where local consumer-protection law provides otherwise.",
                "Informal resolution first. Before starting a formal proceeding, send written notice to support@caydexinvest.com describing your claim and the relief you want. If we have a dispute with you, we will send written notice to your account email. You and Caydex will try in good faith to resolve the dispute informally, and neither party may start arbitration until 60 days after the notice is received.",
                "Binding individual arbitration. Except where prohibited by law, any dispute arising from these Terms or the App that is not resolved informally will be resolved by binding individual arbitration rather than in court. The arbitration will be administered by the American Arbitration Association under its Consumer Arbitration Rules and, where applicable, its Mass Arbitration Supplementary Rules.",
                "Exceptions. Either party may bring an individual claim in small-claims court if it qualifies, and either party may ask a court for an injunction to stop the misuse of intellectual property.",
                "Class-action and jury-trial waiver. You and Caydex waive the right to a jury trial and to participate in a class action. Claims may be brought only on an individual basis.",
                "Opting out. You may opt out of arbitration and of the class-action and jury-trial waiver by emailing support@caydexinvest.com within 30 days of first accepting these Terms or, if you accepted an earlier version of these Terms, within 30 days after we notify you of this version, whichever is later. Include your name, your account email, and a statement that you opt out of arbitration and of the class-action and jury-trial waiver. If you validly opted out of arbitration under an earlier version of these Terms, that opt-out remains effective and also covers the class-action and jury-trial waiver.",
                "If a claim for public injunctive relief cannot be arbitrated under applicable law, that claim will proceed in court after the arbitration ends, and the rest of this section remains enforceable. Except for small-claims matters, which may be brought in the small-claims court where you live, any matter that is not arbitrated will be decided by the state or federal courts located in Delaware. Nothing here limits your statutory rights that cannot be waived."
            ]
        ),
        LegalSection(
            heading: "Changes to These Terms",
            paragraphs: [
                "We may update these Terms from time to time. We will update the \u{201C}Last updated\u{201D} date and, where appropriate, provide additional notice. Your continued use of the App after changes take effect constitutes acceptance.",
                "For material changes, we will give notice in the App or by email at least 30 days before they take effect. A change to the Governing Law & Dispute Resolution section does not apply to a dispute already notified to us before the change takes effect. If you accepted an earlier version of these Terms, the material changes this version makes (including those to the Governing Law & Dispute Resolution section) take effect 30 days after we notify you of them in the App or by email; until then, the earlier version continues to apply to you."
            ]
        ),
        LegalSection(
            heading: "Apple App Store Terms",
            paragraphs: [
                "If you downloaded the App from Apple\u{2019}s App Store, the following also applies. These Terms are between you and Caydex only, not Apple, and Apple is not responsible for the App or its content.",
                "Your licence to use the App is limited to Apple-branded products that you own or control, as permitted by the Usage Rules in the App Store Terms of Service, including use by other accounts in your Family Sharing group where the App Store allows it.",
                "Caydex alone is responsible for providing maintenance and support for the App; Apple has no obligation to provide any maintenance or support.",
                "If the App fails to conform to any applicable warranty, you may notify Apple, and Apple will refund the purchase price, if any, of the App to you. To the maximum extent permitted by law, Apple has no other warranty obligation with respect to the App. Any other claims, losses, liabilities, damages, costs, or expenses attributable to any failure to conform to any warranty are Caydex\u{2019}s sole responsibility, to the extent not effectively disclaimed under these Terms.",
                "Caydex, not Apple, is responsible for addressing any claims by you or a third party relating to the App or your possession or use of it, including product liability claims, claims that the App fails to meet any legal or regulatory requirement, claims under consumer protection, privacy, or similar laws, and claims that the App or your use of it infringes a third party\u{2019}s intellectual property rights. Caydex, not Apple, is responsible for the investigation, defence, settlement, and discharge of any such intellectual property claim.",
                "You represent that you are not located in a country subject to a US Government embargo or designated by the US Government as a \u{201C}terrorist supporting\u{201D} country, and that you are not listed on any US Government list of prohibited or restricted parties.",
                "You must comply with applicable third-party terms when using the App, for example your wireless carrier\u{2019}s terms. Questions, complaints, or claims about the App go to Caydex at support@caydexinvest.com.",
                "Apple and its subsidiaries are third-party beneficiaries of these Terms, and once you accept these Terms, Apple will have the right to enforce them against you as a third-party beneficiary."
            ]
        ),
        LegalSection(
            heading: "Export Controls & Sanctions",
            paragraphs: [
                "You will not use, export, or re-export the App in violation of US export control or sanctions laws."
            ]
        ),
        LegalSection(
            heading: "General",
            paragraphs: [
                "If any part of these Terms is found unenforceable, the rest remains in effect. These Terms, together with our Privacy Policy and in-app Disclaimers, are the entire agreement between you and Caydex about the App.",
                "You may not assign or transfer these Terms without our consent; we may assign them in connection with a merger, acquisition, or sale of assets. Our failure to enforce any provision is not a waiver of it. We are not liable for delays or failures caused by events beyond our reasonable control. Headings are for convenience only. Provisions of these Terms survive as stated in the Termination section."
            ]
        ),
        LegalSection(
            heading: "Contact",
            paragraphs: [
                "Questions about these Terms? Contact us at support@caydexinvest.com."
            ]
        )
    ]
}

#Preview {
    NavigationStack {
        TermsOfUseView()
    }
}
