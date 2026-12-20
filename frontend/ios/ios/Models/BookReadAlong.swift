//
//  BookReadAlong.swift
//  ios
//
//  Per-sentence read-along timings for the Book Library narration. For each book/core, the list of
//  narrated blocks (headings + paragraphs, in render order; the action plan is excluded) with each
//  sentence's start/end offset (seconds) within the single book audio file. Drives sentence
//  highlighting in BookCoreDetailView as the narration plays.
//
//  Generated from backend/data/book_audio/*.manifest.json + the authored core text by
//  backend/scripts/gen_book_read_along.py. Do not hand-edit — regenerate from source.
//

import Foundation

// ReadAlongSentence / ReadAlongBlock are defined in ReadAlongModels.swift (shared across the
// Book Library, Money Moves, and Investor Journey read-along features).

extension ReadAlongBlock {
    /// [curriculumOrder: [coreNumber: [blocks in narration order]]].
    static let byBook: [Int: [Int: [ReadAlongBlock]]] = makeByBook()

    /// Built ONE STATEMENT PER CORE, never as a single literal. As one ~4,300-call literal this
    /// table made the Swift type checker's memory grow roughly quadratically — tens of GB in the
    /// emit-module job — and kernel-panicked a 16 GB Mac (2026-09-25). A function body is also
    /// skipped by emit-module. Pinned by backend/tests/test_ios_no_giant_literals.py.
    private static func makeByBook() -> [Int: [Int: [ReadAlongBlock]]] {
        var books: [Int: [Int: [ReadAlongBlock]]] = [:]
        var cores: [Int: [ReadAlongBlock]]
        // Book 1
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Hamster Wheel of Emotion", start: 14.34, end: 15.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You wake up, you go to work, you pay your bills, you wait for the weekend.", start: 16.66, end: 20.34),
                ReadAlongSentence(text: "Repeat until you die.", start: 20.78, end: 22.34),
                ReadAlongSentence(text: "This isn't just a routine; it’s a trap designed by your own biology.", start: 22.8, end: 26.84),
                ReadAlongSentence(text: "Most people are driven by two primal emotions: Fear (of not having money) and Greed (the desire for a better lifestyle).", start: 27.38, end: 34.18),
                ReadAlongSentence(text: "When you get a raise, the Fear temporarily subsides, but Greed immediately kicks in, whispering that you need a new car, a bigger house, or that luxury vacation.", start: 34.66, end: 43.36),
                ReadAlongSentence(text: "So, you spend the raise.", start: 44.08, end: 45.94),
                ReadAlongSentence(text: "The Fear returns.", start: 46.44, end: 47.88),
                ReadAlongSentence(text: "You run faster.", start: 48.36, end: 49.22),
                ReadAlongSentence(text: "You are in the Rat Race, and the friction burning you out isn't your boss—it’s your own emotional reaction to money.", start: 49.78, end: 56.62),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 10-Cent Lesson", start: 57.32, end: 58.46),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author tells the story of being nine years old and making a deal with his \"Rich Dad.\"", start: 58.92, end: 62.84),
                ReadAlongSentence(text: "He agrees to work in a convenience store for 10 cents an hour.", start: 63.36, end: 66.12),
                ReadAlongSentence(text: "He slaves away for three weeks, dusting cans, hating the work, and feeling exploited.", start: 66.5, end: 71.58),
                ReadAlongSentence(text: "Finally, he marches to his Rich Dad to quit, demanding a raise.", start: 72.14, end: 75.94),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Rich Dad smiles.", start: 76.42, end: 77.36),
                ReadAlongSentence(text: "\"Now you sound like most of my employees,\" he says.", start: 77.88, end: 81.34),
                ReadAlongSentence(text: "He explains that if he had just given the boy a raise, he would have learned nothing but how to be a better employee.", start: 82.08, end: 87.67),
                ReadAlongSentence(text: "Instead, Rich Dad offers him a new deal: \"I’ll teach you, but I won’t pay you at all.\"", start: 88.33, end: 92.98),
                ReadAlongSentence(text: "By taking the paycheck away, the boy was forced to stop thinking like a worker looking for a wage and start thinking like an owner looking for an opportunity.", start: 93.56, end: 101.22),
                ReadAlongSentence(text: "His brain, no longer sedated by a salary, eventually spotted a business opportunity right in the store—a comic book library—that made him far more than 10 cents.", start: 101.86, end: 111.45),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 Trap", start: 112.03, end: 113.25),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, the Rat Race has upgraded.", start: 113.71, end: 116.81),
                ReadAlongSentence(text: "It’s no longer just about paying bills; it’s about the \"Golden Handcuffs\" of remote work comfort and the subtle threat of AI displacement.", start: 117.41, end: 124.39),
                ReadAlongSentence(text: "The \"safe job\" is a myth.", start: 124.81, end: 126.85),
                ReadAlongSentence(text: "If your primary income relies on trading hours for dollars, you are essentially shorting your own future.", start: 127.41, end: 132.57),
                ReadAlongSentence(text: "The modern employee mindset says, \"I need to learn prompt engineering so I don't get fired.\"", start: 133.03, end: 137.89),
                ReadAlongSentence(text: "The wealthy mindset says, \"I will build an AI agent that does the work for me while I sleep.\"", start: 138.41, end: 143.01),
                ReadAlongSentence(text: "The trap today is thinking that \"upskilling\" for a salary is freedom.", start: 143.71, end: 147.27),
                ReadAlongSentence(text: "It is not.", start: 147.87, end: 148.43),
                ReadAlongSentence(text: "It is just a shinier wheel.", start: 148.91, end: 150.45),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Illusion of Wealth", start: 208.65, end: 209.87),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the secret that keeps the middle class exhausted: You are looking at the wrong scoreboard.", start: 210.59, end: 215.81),
                ReadAlongSentence(text: "Most professionals believe that a high salary equals wealth.", start: 216.21, end: 219.79),
                ReadAlongSentence(text: "It doesn’t.", start: 220.35, end: 220.93),
                ReadAlongSentence(text: "You can earn $250,000 a year and still be technically insolvent if your monthly burn rate matches your income.", start: 221.41, end: 228.83),
                ReadAlongSentence(text: "The friction isn't your paycheck; it’s your financial literacy.", start: 229.61, end: 232.83),
                ReadAlongSentence(text: "You have been trained to read words, but you haven't been trained to read numbers.", start: 233.45, end: 237.65),
                ReadAlongSentence(text: "Consequently, you spend your life building someone else's business (your boss's), buying someone else's investments (the bank's), and paying someone else's bills (the government's).", start: 238.07, end: 247.91),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Tale of Two Columns", start: 248.35, end: 249.77),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illustrates this with a simple, brutal truth that shattered the worldview of a young couple.", start: 250.37, end: 255.13),
                ReadAlongSentence(text: "They celebrate a pay raise by buying their \"dream home.\"", start: 255.57, end: 258.21),
                ReadAlongSentence(text: "They proudly list this house under the \"Asset\" column of their financial statement.", start: 258.91, end: 262.87),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But the author's mentor, the \"Rich Dad,\" draws a simple diagram to prove them wrong.", start: 263.27, end: 267.75),
                ReadAlongSentence(text: "He defines an asset not by accounting tradition, but by the direction of cash flow.", start: 268.25, end: 273.07),
                ReadAlongSentence(text: "An asset puts money in your pocket.", start: 273.71, end: 275.65),
                ReadAlongSentence(text: "A liability takes money out.", start: 276.07, end: 277.97),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Because that house requires a mortgage, property taxes, insurance, and maintenance, cash is flowing out.", start: 278.45, end: 284.81),
                ReadAlongSentence(text: "Therefore, the house is a liability.", start: 285.5, end: 287.48),
                ReadAlongSentence(text: "The \"Rich Dad\" explains that the poor work for money to pay expenses; the middle class buys liabilities they think are assets (like houses and cars); but the rich focus entirely on the Asset Column—acquiring things that generate cash while they sleep.", start: 288.04, end: 302.89),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 Camouflage", start: 303.38, end: 305.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, the \"Liability Trap\" is even more sophisticated.", start: 306.32, end: 310.48),
                ReadAlongSentence(text: "It’s no longer just a house; it’s digital.", start: 310.86, end: 313.44),
                ReadAlongSentence(text: "It is the crypto \"investment\" that has zero utility and generates no yield—that is speculation, not an asset.", start: 314.0, end: 320.94),
                ReadAlongSentence(text: "It is the five different AI software subscriptions you pay for monthly but don’t use to generate income.", start: 321.74, end: 327.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, true assets have evolved.", start: 328.06, end: 330.6),
                ReadAlongSentence(text: "An asset might be a high-yield DeFi staking protocol, a dividend-paying ETF, or a piece of code you wrote once that sells itself repeatedly.", start: 331.02, end: 339.16),
                ReadAlongSentence(text: "Conversely, \"Buy Now, Pay Later\" schemes for consumer goods are the modern shackles.", start: 339.84, end: 346.2),
                ReadAlongSentence(text: "The principle remains: If you have to work to keep it, it's a job.", start: 346.74, end: 350.08),
                ReadAlongSentence(text: "If you have to pay to keep it, it's a liability.", start: 350.62, end: 353.02),
                ReadAlongSentence(text: "If it pays you to keep it, it's an asset.", start: 353.68, end: 358.24),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Government's First Bite", start: 406.74, end: 408.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the raw deal you signed up for without reading the fine print: You work for money, the government takes a huge bite (taxes), and you try to live on what’s left.", start: 408.82, end: 417.56),
                ReadAlongSentence(text: "The harder you work, the more they take.", start: 418.3, end: 420.16),
                ReadAlongSentence(text: "It’s a rigged game.", start: 420.8, end: 421.88),
                ReadAlongSentence(text: "Most people think tax law is a punishment for making money.", start: 422.42, end: 426.14),
                ReadAlongSentence(text: "It isn’t.", start: 426.18, end: 426.62),
                ReadAlongSentence(text: "It’s an incentive system designed by the wealthy to reward the wealthy.", start: 427.2, end: 431.2),
                ReadAlongSentence(text: "If you are an employee, you are playing the game on \"Hard Mode.\"", start: 431.74, end: 435.1),
                ReadAlongSentence(text: "You earn, you get taxed, and then you spend.", start: 435.56, end: 437.81),
                ReadAlongSentence(text: "You are paying the bill for everyone else's roads and schools before you even buy your own groceries.", start: 438.55, end: 443.82),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Magic Folder", start: 444.35, end: 445.31),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author reveals a secret that completely demystifies the word \"Corporation.\"", start: 445.79, end: 450.13),
                ReadAlongSentence(text: "He explains that a corporation isn't a factory with smokestacks or a skyscraper with a logo.", start: 450.89, end: 455.89),
                ReadAlongSentence(text: "It is simply a file folder with some legal documents in it.", start: 456.49, end: 459.55),
                ReadAlongSentence(text: "It is a legal entity that creates a body without a soul.", start: 460.07, end: 463.09),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Why does this matter?", start: 463.47, end: 464.59),
                ReadAlongSentence(text: "Because this \"body\" has magic powers.", start: 465.05, end: 467.55),
                ReadAlongSentence(text: "The rich use this legal shield to flip the script on the government.", start: 468.05, end: 471.49),
                ReadAlongSentence(text: "An individual earns, pays tax, and spends what is left.", start: 472.21, end: 475.59),
                ReadAlongSentence(text: "A corporation earns, spends everything it can (expenses), and then pays tax on what is left.", start: 476.21, end: 481.87),
                ReadAlongSentence(text: "The author tells the story of how he uses his corporation to pay for his car, his \"board meetings\" in Hawaii, and his health club membership—all with pre-tax dollars.", start: 482.51, end: 490.95),
                ReadAlongSentence(text: "The corporation is the shield that protects his wealth from the taxman’s first bite.", start: 491.37, end: 495.81),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Solopreneur's Edge", start: 496.11, end: 498.31),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, you don't need a boardroom to have a corporation.", start: 498.55, end: 502.41),
                ReadAlongSentence(text: "You just need a laptop.", start: 502.83, end: 504.19),
                ReadAlongSentence(text: "The \"Gig Economy\" and remote work have democratized the Corporate Shield.", start: 504.73, end: 509.07),
                ReadAlongSentence(text: "If you are a freelancer, a content creator, or a consultant, you are a business.", start: 509.75, end: 514.55),
                ReadAlongSentence(text: "That high-end laptop you use for coding?", start: 515.25, end: 517.41),
                ReadAlongSentence(text: "That’s a business expense.", start: 517.93, end: 519.39),
                ReadAlongSentence(text: "That trip to a tech conference in Tokyo?", start: 519.85, end: 521.91),
                ReadAlongSentence(text: "That’s travel and education.", start: 522.65, end: 524.39),
                ReadAlongSentence(text: "Even a portion of your home internet and rent can be a write-off if you have a compliant home office.", start: 525.17, end: 530.53),
                ReadAlongSentence(text: "The modern wealthy don't evade taxes; they just use the incentives (like depreciation on real estate or R&D credits for AI development) that the government wants them to use.", start: 530.98, end: 541.37),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"I Can't\" Paralysis", start: 586.62, end: 588.96),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most people are blind.", start: 589.28, end: 590.36),
                ReadAlongSentence(text: "They walk down the street and see buildings, businesses, and people.", start: 590.76, end: 594.64),
                ReadAlongSentence(text: "A wealthy person walks down the same street and sees deals.", start: 595.2, end: 598.54),
                ReadAlongSentence(text: "The friction for the average person is a mental firewall: the belief that \"I don't have the money\" is a stop sign.", start: 599.24, end: 605.18),
                ReadAlongSentence(text: "It isn’t; it’s a question.", start: 605.64, end: 607.26),
                ReadAlongSentence(text: "When you say \"I can't afford it,\" your brain shuts down.", start: 607.84, end: 611.0),
                ReadAlongSentence(text: "You stop looking.", start: 611.44, end: 612.2),
                ReadAlongSentence(text: "You become a victim of the economy rather than a master of it.", start: 612.54, end: 616.06),
                ReadAlongSentence(text: "The failure here isn't a lack of resources; it's a lack of imagination.", start: 616.58, end: 620.66),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Phoenix Fire Sale", start: 621.04, end: 622.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illustrates this with a story from the recession.", start: 622.95, end: 625.87),
                ReadAlongSentence(text: "While everyone else was screaming that the sky was falling, the author saw a clearance sale.", start: 626.35, end: 630.71),
                ReadAlongSentence(text: "He recounts finding a house in Phoenix during a market crash.", start: 630.92, end: 633.81),
                ReadAlongSentence(text: "The home was worth $75,000, but the owner was desperate, and the bank was foreclosing.", start: 634.19, end: 638.95),
                ReadAlongSentence(text: "The price? $20,000.", start: 639.13, end: 640.89),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the twist: The author didn’t have $20,000.", start: 641.49, end: 643.83),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But he didn't let that stop him.", start: 645.33, end: 646.99),
                ReadAlongSentence(text: "He borrowed the $2,000 down payment from a friend for 90 days for $200 interest.", start: 647.51, end: 653.01),
                ReadAlongSentence(text: "He bought the house, advertised it, and sold it for $60,000 almost at once, with no money down.", start: 653.48, end: 660.2),
                ReadAlongSentence(text: "The buyer signed a note, a promise to pay him over time.", start: 660.2, end: 664.64),
                ReadAlongSentence(text: "That deal added $40,000 to his asset column.", start: 664.64, end: 668.68),
                ReadAlongSentence(text: "It was not cash in his pocket.", start: 668.68, end: 670.88),
                ReadAlongSentence(text: "It was money owed to him, with interest.", start: 670.88, end: 673.92),
                ReadAlongSentence(text: "He didn’t work for that money; he invented it.", start: 674.26, end: 676.42),
                ReadAlongSentence(text: "He used his financial intelligence to bridge the gap between a seller in pain and a buyer in need.", start: 676.88, end: 682.4),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 Arbitrage", start: 682.86, end: 684.96),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, you don't need to drive around Phoenix to find deals; the opportunities are digital and move at the speed of light.", start: 685.58, end: 693.36),
                ReadAlongSentence(text: "The \"distressed seller\" might be a tech startup liquidating assets, or a mispriced token in a DeFi liquidity pool.", start: 694.1, end: 701.0),
                ReadAlongSentence(text: "The \"house\" might be an undervalued domain name, a neglected newsletter with 10,000 subscribers, or an inefficiency in an AI workflow that you can automate and sell.", start: 701.6, end: 712.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, \"inventing money\" means spotting informational asymmetry.", start: 712.98, end: 716.54),
                ReadAlongSentence(text: "It’s realizing that Company A needs a specific dataset that Company B gives away for free, and you become the bridge.", start: 717.18, end: 724.22),
                ReadAlongSentence(text: "It’s using an AI agent to analyze thousands of real estate listings or crypto pairs instantly to find the one that is mispriced.", start: 724.76, end: 731.34),
                ReadAlongSentence(text: "The principle is the same: You are not buying with cash; you are buying with insight.", start: 732.0, end: 736.88),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Specialist's Curse", start: 796.15, end: 797.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the lie that universities sell you: \"Specialize to succeed.\"", start: 798.15, end: 802.29),
                ReadAlongSentence(text: "They tell you to become the best neurosurgeon, the sharpest coder, or the most nuanced accountant.", start: 803.01, end: 808.39),
                ReadAlongSentence(text: "The friction is that specialization is a form of dependency.", start: 809.07, end: 812.55),
                ReadAlongSentence(text: "When you know more and more about less and less, you become a cog that only fits into one specific machine.", start: 813.07, end: 819.17),
                ReadAlongSentence(text: "If that machine breaks (or the industry shifts), you are obsolete.", start: 819.65, end: 823.39),
                ReadAlongSentence(text: "Most people fail to build wealth because they are too busy protecting their \"career path\" to notice they are walking off a cliff.", start: 824.09, end: 830.61),
                ReadAlongSentence(text: "They cling to job security, unaware that \"JOB\" is an acronym for \"Just Over Broke.\"", start: 831.15, end: 836.39),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Best-Selling\" Author", start: 836.87, end: 838.41),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illustrates this with a stinging encounter with a talented young newspaper reporter.", start: 838.85, end: 843.37),
                ReadAlongSentence(text: "She had a Master’s degree in English and wrote beautifully, but she was struggling to make a living from her novels.", start: 843.89, end: 849.25),
                ReadAlongSentence(text: "She asked the author for advice.", start: 849.77, end: 851.41),
                ReadAlongSentence(text: "His answer?", start: 851.85, end: 852.35),
                ReadAlongSentence(text: "\"Go take a sales training course.\"", start: 852.87, end: 854.71),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "She was insulted.", start: 854.71, end: 856.19),
                ReadAlongSentence(text: "She began packing her briefcase.", start: 856.48, end: 858.6),
                ReadAlongSentence(text: "Why, she asked, should someone with her degree go to school to learn how to sell?", start: 858.6, end: 863.6),
                ReadAlongSentence(text: "The author gently pointed to the notes she had written about him.", start: 863.6, end: 867.6),
                ReadAlongSentence(text: "They said \"best-selling author,\" he told her, not \"best-writing author.\"", start: 867.6, end: 872.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He explained that the world is full of talented, poor people.", start: 872.38, end: 876.58),
                ReadAlongSentence(text: "They are one skill away from great wealth.", start: 877.2, end: 879.0),
                ReadAlongSentence(text: "The reporter was a master of the product (writing) but ignored the system (selling).", start: 879.34, end: 883.7),
                ReadAlongSentence(text: "The author urges you to seek work for what you will learn, not what you will earn.", start: 884.22, end: 888.0),
                ReadAlongSentence(text: "He joined the Marine Corps to learn leadership and Xerox to learn sales—skills that became the foundation of his empire.", start: 888.48, end: 894.66),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 \"Full Stack\" Human", start: 895.02, end: 898.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, the danger of specialization is existential.", start: 898.54, end: 902.8),
                ReadAlongSentence(text: "AI Agents can now write the code, draft the legal contract, and generate the marketing copy.", start: 903.3, end: 908.72),
                ReadAlongSentence(text: "If you are just a \"writer\" or just a \"coder,\" you are competing with a bot that costs pennies.", start: 909.34, end: 914.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The \"Wiser\" strategy today is to become a \"Full Stack\" operator.", start: 914.88, end: 918.8),
                ReadAlongSentence(text: "You don't need to be the best at any one thing; you need to be in the top 25% of three things that rarely go together—like Finance + Design + AI Prompting.", start: 919.26, end: 930.66),
                ReadAlongSentence(text: "That unique intersection is where your value lies.", start: 931.42, end: 934.35),
                ReadAlongSentence(text: "The modern wealthy treat their day jobs as paid apprenticeships.", start: 934.8, end: 938.28),
                ReadAlongSentence(text: "They rotate roles not because they are flaky, but because they are acquiring the infinity stones of business: Management of Cash Flow, Management of Systems, and Management of People.", start: 939.09, end: 949.12),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"What If\" Paralyzing Agent", start: 1006.95, end: 1009.29),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the tragedy: You have the financial literacy.", start: 1009.83, end: 1012.93),
                ReadAlongSentence(text: "You understand assets vs. liabilities.", start: 1013.25, end: 1016.46),
                ReadAlongSentence(text: "You see the deal.", start: 1016.71, end: 1017.49),
                ReadAlongSentence(text: "And then… you freeze.", start: 1018.0, end: 1019.5),
                ReadAlongSentence(text: "The friction isn't the market; it’s the voice in your head screaming, \"What if the tenant leaves?\"", start: 1020.07, end: 1024.57),
                ReadAlongSentence(text: "\"What if the crypto market crashes?\"", start: 1024.85, end: 1026.43),
                ReadAlongSentence(text: "\"What if I lose my job?\"", start: 1026.71, end: 1027.79),
                ReadAlongSentence(text: "This is the \"Inner Saboteur.\"", start: 1028.65, end: 1030.11),
                ReadAlongSentence(text: "It turns smart people into cowards and keeps the middle class safely poor.", start: 1030.47, end: 1033.99),
                ReadAlongSentence(text: "The problem is that your brain is wired to survive, not to thrive.", start: 1034.43, end: 1038.37),
                ReadAlongSentence(text: "It treats a financial risk like a saber-toothed tiger.", start: 1038.91, end: 1041.75),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Colonel and the Alamo", start: 1042.09, end: 1044.09),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author confronts this fear—the fear of losing money—head-on.", start: 1044.24, end: 1048.06),
                ReadAlongSentence(text: "He tells the story of the Texans and the Alamo.", start: 1048.44, end: 1051.0),
                ReadAlongSentence(text: "When the Alamo fell, everyone died.", start: 1051.42, end: 1053.3),
                ReadAlongSentence(text: "It was a tragic, total defeat.", start: 1053.66, end: 1055.56),
                ReadAlongSentence(text: "But Texans didn’t bury their heads in shame.", start: 1056.1, end: 1058.34),
                ReadAlongSentence(text: "They shouted, \"Remember the Alamo!\" and used that failure as the fuel to win their independence.", start: 1058.94, end: 1065.0),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He contrasts this with the \"Chicken Littles\" of the world—the cynics who run around yelling, \"The sky is falling!\" whenever there is a rumor of a recession.", start: 1065.5, end: 1072.96),
                ReadAlongSentence(text: "He explains that cynics criticize, but winners analyze.", start: 1073.18, end: 1076.72),
                ReadAlongSentence(text: "Criticism blinds you; analysis opens your eyes.", start: 1077.02, end: 1080.26),
                ReadAlongSentence(text: "He tells the story of finding a great townhouse deal for a friend.", start: 1080.49, end: 1085.37),
                ReadAlongSentence(text: "The friend agreed to buy, then backed out, because a neighbor told him it was a bad deal.", start: 1085.37, end: 1090.97),
                ReadAlongSentence(text: "The neighbor was not even an investor.", start: 1090.97, end: 1093.13),
                ReadAlongSentence(text: "Prices went up, and the friend missed out.", start: 1093.13, end: 1096.09),
                ReadAlongSentence(text: "The lesson?", start: 1096.3, end: 1096.82),
                ReadAlongSentence(text: "Don't let the noise of the world drown out the whisper of opportunity.", start: 1097.32, end: 1100.82),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Algorithmic Doomer", start: 1101.56, end: 1102.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, the \"Chicken Littles\" have a megaphone.", start: 1103.18, end: 1106.72),
                ReadAlongSentence(text: "They are the algorithmic feeds on your phone, optimized to keep you terrified because fear drives engagement.", start: 1107.18, end: 1113.66),
                ReadAlongSentence(text: "The \"Inner Saboteur\" is now powered by AI-generated deepfakes and 24/7 \"Crash Coming Soon\" YouTube thumbnails.", start: 1114.44, end: 1123.36),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Laziness has also evolved.", start: 1124.14, end: 1125.6),
                ReadAlongSentence(text: "Today, laziness doesn't look like sleeping on the couch; it looks like \"busyness.\"", start: 1126.02, end: 1130.85),
                ReadAlongSentence(text: "You are too busy answering emails, checking Slack, and \"researching\" (watching tutorials) to actually do anything.", start: 1131.53, end: 1137.72),
                ReadAlongSentence(text: "This is \"productive procrastination.\"", start: 1138.31, end: 1140.49),
                ReadAlongSentence(text: "The modern winner ignores the comment section.", start: 1141.03, end: 1143.31),
                ReadAlongSentence(text: "They realize that if an investment feels \"safe\" to the herd, it’s already too late.", start: 1143.77, end: 1148.41),
                ReadAlongSentence(text: "The Saboteur tells you to wait for certainty.", start: 1149.15, end: 1151.27),
                ReadAlongSentence(text: "The Wiser investor knows certainty is expensive.", start: 1151.89, end: 1154.74),
            ]),
        ]
        cores[7] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Knowledge Coma", start: 1206.03, end: 1207.05),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the final, most dangerous trap: You are smarter now.", start: 1207.65, end: 1211.47),
                ReadAlongSentence(text: "You have read the Cores.", start: 1212.13, end: 1213.31),
                ReadAlongSentence(text: "You understand the math.", start: 1213.81, end: 1214.93),
                ReadAlongSentence(text: "And yet, tomorrow morning, you will likely wake up and do exactly what you did today.", start: 1215.43, end: 1219.65),
                ReadAlongSentence(text: "This is the \"Knowledge Coma.\"", start: 1220.43, end: 1221.87),
                ReadAlongSentence(text: "The friction isn't ignorance anymore; it is inertia.", start: 1222.79, end: 1225.61),
                ReadAlongSentence(text: "Most people collect financial advice like baseball cards—they categorize it, admire it, and show it off, but they never play the game.", start: 1226.39, end: 1233.67),
                ReadAlongSentence(text: "They are waiting for the \"perfect time\" or the \"perfect deal,\" unaware that perfection is just procrastination in a tuxedo.", start: 1234.23, end: 1240.91),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Power of \"I Don't Want\"", start: 1241.49, end: 1243.15),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author shatters this paralysis not with a spreadsheet, but with a piece of paper.", start: 1243.67, end: 1247.93),
                ReadAlongSentence(text: "He tells the story of how he found his \"Why\"—the fuel that outlasted his fear.", start: 1248.51, end: 1253.07),
                ReadAlongSentence(text: "He didn't start by writing down \"I want to be rich.\"", start: 1253.63, end: 1256.47),
                ReadAlongSentence(text: "That was too vague.", start: 1256.83, end: 1257.87),
                ReadAlongSentence(text: "Instead, he sat down and ruthlessly listed what he didn't want.", start: 1258.25, end: 1262.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He didn't want to work all his life.", start: 1262.47, end: 1264.79),
                ReadAlongSentence(text: "He didn't like being an employee.", start: 1264.79, end: 1267.39),
                ReadAlongSentence(text: "And he hated that his own father was always too busy working to come to his football games.", start: 1267.39, end: 1273.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He explains that this \"List of Don'ts\" created a pressure cooker of emotion.", start: 1274.12, end: 1278.27),
                ReadAlongSentence(text: "It wasn't just a wish; it was a rejection of mediocrity.", start: 1279.01, end: 1281.88),
                ReadAlongSentence(text: "This deep-seated emotional leverage—the \"Power of Spirit\"—is the only force strong enough to push you through the inevitable obstacles of the first 90 days.", start: 1282.46, end: 1292.12),
                ReadAlongSentence(text: "Without a burning \"Why,\" the \"How\" is useless.", start: 1292.53, end: 1295.57),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 \"Micro-Step\" Revolution", start: 1296.22, end: 1299.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, the barrier to entry has collapsed.", start: 1300.01, end: 1303.51),
                ReadAlongSentence(text: "You don't need $50,000 for a down payment or a license to trade.", start: 1303.89, end: 1307.29),
                ReadAlongSentence(text: "The \"Launchpad\" today is built on micro-actions.", start: 1307.85, end: 1310.55),
                ReadAlongSentence(text: "The author couldn't buy 0.0001% of a building in 1997.", start: 1310.93, end: 1314.61),
                ReadAlongSentence(text: "Today, you can.", start: 1316.09, end: 1317.45),
                ReadAlongSentence(text: "You can buy fractional shares of real estate, tokenized gold, or a slice of a startup for the price of a latte.", start: 1317.91, end: 1323.93),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern error is thinking you need to \"launch\" a massive enterprise.", start: 1324.57, end: 1329.75),
                ReadAlongSentence(text: "You don't.", start: 1330.07, end: 1330.51),
                ReadAlongSentence(text: "You need to launch a habit.", start: 1330.85, end: 1332.13),
                ReadAlongSentence(text: "The \"Wiser\" approach uses automation to bypass your willpower entirely.", start: 1332.65, end: 1337.37),
                ReadAlongSentence(text: "You don't \"decide\" to invest; you set up a smart contract or an auto-debit that invests for you before you even wake up.", start: 1338.19, end: 1345.81),
                ReadAlongSentence(text: "You build the wealth architecture once, and then you let the machine run.", start: 1346.41, end: 1349.98),
            ]),
        ]
        books[1] = cores
        // Book 2
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Illusion of Competence", start: 7.94, end: 9.4),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the uncomfortable truth: 90% of people who think they are \"investing\" are actually just gambling with better odds.", start: 9.86, end: 17.64),
                ReadAlongSentence(text: "The friction in your financial life usually stems from a single category error.", start: 18.32, end: 22.74),
                ReadAlongSentence(text: "You treat the stock market like a casino where the chips are expensive and the rules are vague.", start: 23.38, end: 28.06),
                ReadAlongSentence(text: "You assume that because you bought a stock and held it for a year, you are an investor.", start: 28.54, end: 32.5),
                ReadAlongSentence(text: "You aren't.", start: 32.98, end: 33.64),
                ReadAlongSentence(text: "If you bought it based on a feeling, a tip, or a chart pattern, you are speculating.", start: 34.24, end: 38.82),
                ReadAlongSentence(text: "And the market loves to punish speculators who believe they are investors.", start: 39.28, end: 43.23),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Trinity of Safety", start: 43.77, end: 45.02),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author solves this by demanding we sign a mental contract before spending a dime.", start: 45.78, end: 50.39),
                ReadAlongSentence(text: "He strips away the noise and offers a ruthless definition.", start: 50.87, end: 54.61),
                ReadAlongSentence(text: "An operation is only an investment if it meets three specific criteria upon thorough analysis:", start: 55.33, end: 61.07),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Safety of Principal: You are reasonably sure you won't lose your initial cash.", start: 61.85, end: 66.13),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Adequate Return: You aren't looking for a lottery ticket; you are looking for a fair rent on your money.", start: 66.61, end: 71.89),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Thorough Analysis: You have done the math on the underlying business, not just the stock price.", start: 72.49, end: 78.13),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine a man betting on a horse race.", start: 78.63, end: 80.75),
                ReadAlongSentence(text: "He studies the track record, the jockey, and the weather.", start: 81.23, end: 83.95),
                ReadAlongSentence(text: "He is informed, but he is still gambling because he has no safety of principal—if the horse loses, his money vanishes.", start: 84.45, end: 91.35),
                ReadAlongSentence(text: "The \"Intelligent Investor\" refuses to bet on the horse; he buys the racetrack.", start: 91.79, end: 97.13),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Gamification Trap", start: 97.51, end: 98.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, this distinction is harder to see because the casino has moved into your pocket.", start: 99.35, end: 104.57),
                ReadAlongSentence(text: "Trading apps reward you with bright colors, badges, and alerts, conditioning you to crave action over analysis.", start: 104.79, end: 111.87),
                ReadAlongSentence(text: "We see this in the \"Crypto Craze\" or the \"AI Gold Rush.\"", start: 112.13, end: 115.55),
                ReadAlongSentence(text: "Buying a digital token because you hope a billionaire tweets about it is not investing; it is the \"Greater Fool Theory\"—hoping someone else will pay more for your mistake.", start: 116.55, end: 125.43),
                ReadAlongSentence(text: "The danger today isn't just market volatility; it’s the user interface of your life designed to make speculation feel like strategy.", start: 126.35, end: 133.77),
                ReadAlongSentence(text: "If your asset relies entirely on hype to succeed, you aren't investing in a business; you're investing in a narrative.", start: 134.55, end: 142.0),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Safety Paradox", start: 180.38, end: 181.46),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The greatest trick the financial industry ever pulled was convincing you that cash is \"safe.\"", start: 182.2, end: 187.44),
                ReadAlongSentence(text: "You look at your bank account, and the number stays the same or grows slightly.", start: 188.18, end: 191.8),
                ReadAlongSentence(text: "You feel a warm sense of security.", start: 192.46, end: 194.2),
                ReadAlongSentence(text: "You sleep well.", start: 194.72, end: 195.52),
                ReadAlongSentence(text: "But this is a hallucination.", start: 195.86, end: 197.14),
                ReadAlongSentence(text: "In the physical world, if you left a car in a garage for twenty years, you’d expect it to rust.", start: 197.6, end: 202.92),
                ReadAlongSentence(text: "Money is no different, yet we treat it as if it’s immune to decay.", start: 203.4, end: 207.04),
                ReadAlongSentence(text: "The friction here is psychological: we are wired to fear the volatility of the stock market (where prices bounce up and down visibly), so we run into the arms of a guaranteed loss.", start: 207.76, end: 217.7),
                ReadAlongSentence(text: "We choose the slow bleed over the bumpy ride.", start: 218.22, end: 220.36),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Yardstick That Shrank", start: 220.68, end: 221.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illustrates this with a brutal reality check from the first half of the 20th century.", start: 222.62, end: 227.53),
                ReadAlongSentence(text: "Picture a careful investor who, scared by market crashes, put 100% of his wealth into high-grade bonds.", start: 228.0, end: 235.19),
                ReadAlongSentence(text: "This man felt prudent.", start: 235.46, end: 236.74),
                ReadAlongSentence(text: "He collected his fixed interest checks like clockwork.", start: 237.31, end: 240.12),
                ReadAlongSentence(text: "But while he was staring at the stable numbers on his statements, the world around him changed.", start: 240.54, end: 245.02),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The price of bread, housing, and energy doubled.", start: 245.66, end: 248.68),
                ReadAlongSentence(text: "The \"yardstick\" of money had shrunk.", start: 249.2, end: 250.9),
                ReadAlongSentence(text: "By the time this investor needed to spend his principal, it had lost half its purchasing power.", start: 251.23, end: 256.95),
                ReadAlongSentence(text: "The man hadn't lost dollars; he had lost lifestyle.", start: 257.19, end: 259.89),
                ReadAlongSentence(text: "The \"safe\" investment was actually a trap that guaranteed he would be poorer at the end than when he started.", start: 260.41, end: 267.07),
                ReadAlongSentence(text: "The author’s lesson is stark: Inflation is a thief that works in the dark, and keeping all your money in \"safe\" cash is not prudence—it is a decision to let the thief empty your house while you watch.", start: 267.75, end: 279.01),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The High-Yield Hallucination", start: 279.51, end: 280.85),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, this enemy is even more deceptive.", start: 281.21, end: 284.27),
                ReadAlongSentence(text: "You open a High-Yield Savings Account (HYSA) offering 5% and think you are winning.", start: 284.81, end: 290.45),
                ReadAlongSentence(text: "You aren’t.", start: 291.03, end: 291.63),
                ReadAlongSentence(text: "You are barely treading water.", start: 292.11, end: 293.53),
                ReadAlongSentence(text: "If inflation is running at 3.5% and taxes take another 1.5 points out of that 5%, your real return is zero.", start: 293.9, end: 302.78),
                ReadAlongSentence(text: "You are running on a financial treadmill just to stay in the same place.", start: 303.01, end: 306.31),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Furthermore, the \"basket of goods\" has changed.", start: 306.87, end: 309.49),
                ReadAlongSentence(text: "The author worried about the price of milk; you need to worry about the cost of healthcare, college tuition, and prime real estate, which often inflate significantly faster than the government's official CPI numbers.", start: 310.09, end: 322.25),
                ReadAlongSentence(text: "If you are paying 1% to a financial advisor to manage a portfolio of cash and bonds that yields 4%, you are essentially paying someone to manage your slow bankruptcy.", start: 322.89, end: 332.69),
                ReadAlongSentence(text: "In a world of unlimited fiat currency printing, holding cash is like holding a melting ice cube.", start: 333.3, end: 339.06),
                ReadAlongSentence(text: "You cannot save your way to wealth in a currency that is designed to depreciate.", start: 339.51, end: 343.88),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Price Tag Panic", start: 351.22, end: 352.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine you own a house you love.", start: 352.96, end: 354.94),
                ReadAlongSentence(text: "You know its value: good roof, solid foundation, great neighborhood.", start: 355.48, end: 359.26),
                ReadAlongSentence(text: "Now imagine a stranger stands on your lawn every single morning yelling a different price at you.", start: 359.88, end: 364.34),
                ReadAlongSentence(text: "Monday he screams, \"I'll give you $500,000!\"", start: 365.12, end: 366.96),
                ReadAlongSentence(text: "Tuesday he whispers, \"The market is crashing!", start: 368.88, end: 371.52),
                ReadAlongSentence(text: "I'll only give you $150,000!\"", start: 372.08, end: 372.66),
                ReadAlongSentence(text: "Wednesday he is euphoric again and offers $900,000.", start: 374.48, end: 376.74),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most people would close the blinds and ignore him.", start: 378.52, end: 381.3),
                ReadAlongSentence(text: "But in the stock market, you do the opposite.", start: 381.72, end: 384.08),
                ReadAlongSentence(text: "You let this stranger dictate your emotional state.", start: 384.54, end: 387.24),
                ReadAlongSentence(text: "When he yells a low price, you panic and sell your house cheap.", start: 387.82, end: 391.34),
                ReadAlongSentence(text: "When he yells a high price, you feel rich and buy more houses.", start: 391.84, end: 395.48),
                ReadAlongSentence(text: "This is the friction: you confuse the price on the screen with the value of the business.", start: 396.04, end: 400.32),
                ReadAlongSentence(text: "You let the fluctuating price tag determine your worth, rather than the quality of the merchandise.", start: 400.84, end: 405.92),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Partner You Can't Fire", start: 406.42, end: 408.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author introduces us to this stranger.", start: 409.24, end: 411.64),
                ReadAlongSentence(text: "His name is \"Mr. Market.\"", start: 411.92, end: 413.92),
                ReadAlongSentence(text: "He is your business partner in a private company.", start: 414.2, end: 416.54),
                ReadAlongSentence(text: "Mr. Market is obliging but emotionally unstable.", start: 416.83, end: 420.75),
                ReadAlongSentence(text: "Every day, without fail, he names a price at which he will either buy your interest or sell you his.", start: 421.01, end: 427.01),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The catch?", start: 427.47, end: 428.03),
                ReadAlongSentence(text: "His price has nothing to do with the business's actual performance.", start: 428.45, end: 432.65),
                ReadAlongSentence(text: "It is based entirely on his mood.", start: 433.01, end: 434.91),
                ReadAlongSentence(text: "When he is manic (optimistic), he sees only sunshine and names a high price.", start: 435.45, end: 440.71),
                ReadAlongSentence(text: "When he is depressed (pessimistic), he sees only trouble and names a low price.", start: 441.39, end: 446.48),
                ReadAlongSentence(text: "The author’s solution is a mindset shift: Mr. Market is there to serve you, not to guide you.", start: 446.61, end: 453.12),
                ReadAlongSentence(text: "You are not forced to deal with him.", start: 453.44, end: 455.06),
                ReadAlongSentence(text: "If his offer is ridiculous, you ignore him.", start: 455.66, end: 458.4),
                ReadAlongSentence(text: "If his offer is a bargain, you buy.", start: 458.96, end: 460.86),
                ReadAlongSentence(text: "If his offer is absurdly high, you sell.", start: 461.4, end: 464.14),
                ReadAlongSentence(text: "You are the adult in the room; he is the hysterical child.", start: 464.58, end: 467.64),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Algorithm of Anxiety", start: 468.2, end: 469.86),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, Mr. Market isn't just a guy on your lawn; he is in your pocket, buzzing every 15 minutes.", start: 470.27, end: 476.31),
                ReadAlongSentence(text: "He is the notification on your phone saying \"Bitcoin is down 10%\" or \"Nvidia hits all-time high.\"", start: 476.64, end: 482.88),
                ReadAlongSentence(text: "The modern Mr. Market is amplified by algorithms designed to trigger your dopamine and cortisol.", start: 483.0, end: 489.4),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the \"Flash Crash\" or the meme-stock frenzy.", start: 489.69, end: 492.99),
                ReadAlongSentence(text: "These are Mr. Market on steroids—crowds and trading programs reacting to each other rather than to business fundamentals.", start: 493.36, end: 500.84),
                ReadAlongSentence(text: "If you own an S&P 500 ETF, you own the 500 biggest companies in America.", start: 501.03, end: 506.57),
                ReadAlongSentence(text: "Did the value of Coca-Cola or Microsoft actually drop 20% in a week because of a geopolitical rumor?", start: 507.35, end: 513.77),
                ReadAlongSentence(text: "No.", start: 514.27, end: 514.37),
                ReadAlongSentence(text: "Their factories didn't burn down.", start: 515.07, end: 516.63),
                ReadAlongSentence(text: "Their customers didn't vanish.", start: 517.09, end: 518.75),
                ReadAlongSentence(text: "Only the price tag changed.", start: 519.29, end: 520.83),
                ReadAlongSentence(text: "If you react to the notification, you are letting the algorithm trade against you.", start: 521.33, end: 525.71),
                ReadAlongSentence(text: "You must view volatility not as risk, but as the fee you pay for higher returns.", start: 526.21, end: 531.33),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Myth of the Mastermind", start: 555.19, end: 556.95),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a persistent lie in finance that \"effort equals return.\"", start: 557.37, end: 561.41),
                ReadAlongSentence(text: "In your job, if you work 80 hours a week, you get a promotion.", start: 562.23, end: 565.75),
                ReadAlongSentence(text: "In the stock market, if you work 80 hours a week analyzing charts, reading news, and tweaking your portfolio, you will likely underperform a dead person.", start: 566.29, end: 574.5),
                ReadAlongSentence(text: "The friction here is ego.", start: 574.96, end: 576.38),
                ReadAlongSentence(text: "You believe you are smarter than the market.", start: 577.12, end: 578.98),
                ReadAlongSentence(text: "You believe you can time the top and the bottom.", start: 579.66, end: 582.36),
                ReadAlongSentence(text: "You believe that \"doing nothing\" is lazy.", start: 582.92, end: 585.18),
                ReadAlongSentence(text: "But in investing, activity is the enemy of returns.", start: 585.86, end: 589.58),
                ReadAlongSentence(text: "The more you touch your portfolio, the more you incur fees, taxes, and emotional errors.", start: 590.28, end: 595.82),
                ReadAlongSentence(text: "The goal of the Fortress is to protect you from your own desire to be clever.", start: 596.32, end: 599.96),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 50/50 Split", start: 600.44, end: 601.66),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author solves this by creating a specific category for people who want to get rich without making investing their second job: the \"Defensive Investor.\"", start: 602.04, end: 611.18),
                ReadAlongSentence(text: "He proposes a radical simplicity.", start: 611.74, end: 613.8),
                ReadAlongSentence(text: "Imagine a portfolio that is a perfect balance scale.", start: 614.4, end: 617.26),
                ReadAlongSentence(text: "On one side, you have high-grade bonds (lending money to stable governments or corporations).", start: 617.8, end: 623.48),
                ReadAlongSentence(text: "On the other side, you have a diversified list of leading common stocks (owning a piece of the economy).", start: 624.1, end: 629.56),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author suggests a baseline split of 50% stocks and 50% bonds.", start: 630.1, end: 635.94),
                ReadAlongSentence(text: "This is your \"Fortress.\"", start: 636.7, end: 638.16),
                ReadAlongSentence(text: "When the stock market crashes and people are jumping out of windows, your bonds usually hold up much better, and your portfolio often drops only about half as much as the market.", start: 638.39, end: 647.95),
                ReadAlongSentence(text: "You sleep well.", start: 648.2, end: 648.9),
                ReadAlongSentence(text: "When the market booms and your neighbor is bragging about his gains, your stocks participate in the rally.", start: 649.48, end: 655.5),
                ReadAlongSentence(text: "You never fully lose, and you never miss out.", start: 655.92, end: 658.54),
                ReadAlongSentence(text: "The genius is in the maintenance: if stocks go up and become 60% of your portfolio, you simply sell some stocks and buy bonds to get back to 50/50.", start: 658.94, end: 667.02),
                ReadAlongSentence(text: "This forces you to do the one thing everyone fails at: sell high and buy low, automatically.", start: 668.64, end: 674.61),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Autopilot Advantage", start: 675.26, end: 676.87),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, building this Fortress is easier than the author could have ever dreamed.", start: 677.33, end: 681.67),
                ReadAlongSentence(text: "In his day, you had to buy individual bonds and pick 20 different stocks.", start: 682.49, end: 687.79),
                ReadAlongSentence(text: "Today, you can build the entire Fortress with two clicks using low-cost Index Funds or ETFs (Exchange Traded Funds).", start: 688.47, end: 696.43),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Instead of picking \"winners\" (which is hard), you buy the entire S&P 500 or a Total World Stock ETF.", start: 697.01, end: 703.81),
                ReadAlongSentence(text: "You own Apple, Microsoft, Amazon, and hundreds or even thousands of other companies.", start: 704.35, end: 710.39),
                ReadAlongSentence(text: "If one goes bankrupt, you don't even notice.", start: 710.76, end: 713.14),
                ReadAlongSentence(text: "If a new AI giant emerges, you automatically own it.", start: 713.64, end: 716.78),
                ReadAlongSentence(text: "This is the \"Boglehead\" philosophy (named after Jack Bogle, who popularized index funds), which is the modern spiritual successor to Graham’s Defensive strategy.", start: 717.46, end: 726.92),
                ReadAlongSentence(text: "It accepts that you cannot predict the future, so you simply own the entire economy.", start: 727.5, end: 732.42),
                ReadAlongSentence(text: "It turns investing from a stress-inducing hunt for \"the next Bitcoin\" into a boring, reliable utility bill that pays you.", start: 733.1, end: 739.9),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Hero Complex", start: 747.02, end: 748.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the seduction: You believe that if you are smarter, faster, and read more news than your neighbor, you will make more money.", start: 748.58, end: 756.66),
                ReadAlongSentence(text: "You view the stock market as a test of your intelligence.", start: 757.26, end: 760.44),
                ReadAlongSentence(text: "This is the \"Hero Complex,\" and it is the fastest way to underperform.", start: 760.96, end: 765.4),
                ReadAlongSentence(text: "The friction is simple: you are not competing against your neighbor.", start: 765.94, end: 768.96),
                ReadAlongSentence(text: "You are competing against institutional algorithms that read every news headline in milliseconds and price it in before you’ve even unlocked your phone.", start: 769.72, end: 778.3),
                ReadAlongSentence(text: "If you try to \"win\" by buying the same popular, high-growth companies everyone else loves, you are paying a premium for a consensus view.", start: 779.11, end: 787.23),
                ReadAlongSentence(text: "You are buying a Ferrari at full sticker price and hoping to sell it for a profit.", start: 787.67, end: 791.77),
                ReadAlongSentence(text: "That isn't investing; that's wishful thinking.", start: 792.39, end: 795.13),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Negative Art", start: 795.73, end: 796.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author solves this by redefining what it means to be \"Enterprising.\"", start: 797.29, end: 801.03),
                ReadAlongSentence(text: "He clarifies that being an Enterprising Investor is not about taking more risk; it is about doing more work.", start: 801.81, end: 808.41),
                ReadAlongSentence(text: "It is a job description, not a personality type.", start: 809.09, end: 812.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author warns against the siren song of \"Growth Stocks\"—the companies that everyone knows are the future.", start: 813.09, end: 819.39),
                ReadAlongSentence(text: "He tells the story of the investor who buys the great companies of the era (like the radio or airline pioneers) and loses everything because the price was already bid up to perfection.", start: 819.93, end: 830.49),
                ReadAlongSentence(text: "Instead, the Enterprising Investor practices a \"negative art.\"", start: 830.99, end: 834.73),
                ReadAlongSentence(text: "They avoid the popular.", start: 835.23, end: 836.41),
                ReadAlongSentence(text: "They hunt in the scrap heap.", start: 837.01, end: 838.47),
                ReadAlongSentence(text: "They look for \"bargain issues\"—stocks selling for less than their working capital.", start: 839.07, end: 844.23),
                ReadAlongSentence(text: "They buy when the news is bad, the outlook is gloomy, and the crowd is selling.", start: 844.77, end: 848.87),
                ReadAlongSentence(text: "The Enterprising Investor makes their money not by predicting the future, but by correcting the market's mistakes in the present.", start: 849.25, end: 855.49),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Edge of Discomfort", start: 855.97, end: 857.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, the \"easy\" information is gone.", start: 858.03, end: 860.77),
                ReadAlongSentence(text: "You cannot find a bargain just by looking at a P/E ratio on Yahoo Finance because a million other people have seen it too.", start: 861.05, end: 868.21),
                ReadAlongSentence(text: "Today, the \"Enterprising\" edge is almost entirely psychological.", start: 868.77, end: 872.51),
                ReadAlongSentence(text: "It is the ability to endure social pain.", start: 873.08, end: 875.24),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Think about the collapse of Meta (Facebook) in 2022 or the energy sector when oil prices went negative in 2020.", start: 875.75, end: 883.18),
                ReadAlongSentence(text: "The \"Enterprising\" move wasn't to buy Nvidia when it was on every magazine cover; it was to buy the unloved, \"boring,\" or \"dead\" sectors when everyone else was chasing AI hype.", start: 884.74, end: 895.28),
                ReadAlongSentence(text: "If you are buying a stock that makes you feel smart at a dinner party, you are likely overpaying.", start: 895.94, end: 900.74),
                ReadAlongSentence(text: "The modern Enterprising strategy often involves \"Deep Value\" or \"Special Situations\"—spinoffs, distressed assets, or small-cap companies too small for the big funds to touch.", start: 901.46, end: 912.04),
                ReadAlongSentence(text: "You are looking for the \"ick factor\"—assets that are fundamentally sound but temporarily hated.", start: 912.48, end: 917.94),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Protocol", start: 918.58, end: 919.22),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Croupier's Cut", start: 941.82, end: 942.76),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The financial industry is built on a single, powerful myth: \"Investing is too complicated for you to do alone; you need an expert.\"", start: 943.46, end: 951.02),
                ReadAlongSentence(text: "So, you hand your money to a mutual fund manager—a \"star\" in a suit who promises to navigate the market's storms.", start: 951.8, end: 958.52),
                ReadAlongSentence(text: "You pay them a 1% or 2% fee every year, regardless of whether they make you money or lose it.", start: 959.0, end: 965.34),
                ReadAlongSentence(text: "The friction here is mathematical, not emotional.", start: 966.07, end: 968.73),
                ReadAlongSentence(text: "That 2% fee sounds small, but over 30 years, it can consume up to 40% of your total wealth.", start: 969.54, end: 976.53),
                ReadAlongSentence(text: "You are taking 100% of the risk, providing 100% of the capital, and giving away nearly half the upside to a manager who, statistically, will fail to beat the market anyway.", start: 977.29, end: 988.71),
                ReadAlongSentence(text: "You aren't hiring a guide; you're carrying a parasite.", start: 989.49, end: 992.05),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Rearview Mirror Trap", start: 992.53, end: 993.95),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author saw this coming decades ago.", start: 994.27, end: 996.25),
                ReadAlongSentence(text: "He identified the fatal flaw in how mutual funds are sold: Performance Chasing.", start: 996.65, end: 1001.25),
                ReadAlongSentence(text: "He describes the investor who looks at a list of funds, picks the one that went up 50% last year, and assumes it will do the same next year.", start: 1001.59, end: 1009.63),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today every fund ad carries the line \"past performance is not a guarantee of future results.\"", start: 1009.63, end: 1015.83),
                ReadAlongSentence(text: "Graham's chapter shows why that line is true.", start: 1015.83, end: 1018.63),
                ReadAlongSentence(text: "He observed that funds with spectacular returns usually achieved them by taking spectacular risks or getting lucky in a specific sector.", start: 1018.75, end: 1027.07),
                ReadAlongSentence(text: "Once that sector cools off, the \"genius\" manager looks like a fool, and the investor who bought in at the top suffers the crash.", start: 1027.63, end: 1034.73),
                ReadAlongSentence(text: "The author’s advice was calm and practical: do not chase the fund with the hottest record.", start: 1034.99, end: 1040.23),
                ReadAlongSentence(text: "Even a large, well-run fund will rarely do much better than the market average.", start: 1040.23, end: 1044.63),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Index Revolution", start: 1044.63, end: 1046.75),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the trap is even more subtle.", start: 1047.0, end: 1049.0),
                ReadAlongSentence(text: "We have \"Thematic ETFs\"—funds dedicated to AI, Cannabis, or Space Travel.", start: 1049.64, end: 1055.56),
                ReadAlongSentence(text: "These are the modern version of the \"hot\" mutual funds Graham warned about.", start: 1056.36, end: 1060.76),
                ReadAlongSentence(text: "They package a compelling narrative (e.g., \"Robots are the future!\") and charge you a premium to own a basket of hype.", start: 1061.26, end: 1068.04),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The \"Wiser\" analysis, championed by John Bogle, the man who made index funds popular, is that you should stop looking for the needle in the haystack and just buy the haystack.", start: 1068.2, end: 1078.56),
                ReadAlongSentence(text: "The modern S&P 500 Index Fund allows you to fire the manager.", start: 1078.8, end: 1082.56),
                ReadAlongSentence(text: "Instead of paying 1.5% for a human to guess which stocks will go up, you pay 0.03% to a computer to own all the stocks.", start: 1083.04, end: 1091.92),
                ReadAlongSentence(text: "In a world where information is instant, the \"edge\" that active managers used to have is gone.", start: 1092.4, end: 1098.48),
                ReadAlongSentence(text: "Over long periods, index funds have beaten close to 90% of professional fund managers, largely because they cost so little.", start: 1098.74, end: 1106.79),
            ]),
        ]
        cores[7] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The greatest lie on Wall Street is a single number: \"EPS\" (Earnings Per Share).", start: 1112.59, end: 1117.55),
                ReadAlongSentence(text: "The friction is that you are trained to treat this number as a hard fact.", start: 1118.21, end: 1121.87),
                ReadAlongSentence(text: "When a company \"beats earnings estimates,\" the stock pops, and you feel safe.", start: 1122.45, end: 1127.41),
                ReadAlongSentence(text: "But in reality, \"Net Income\" is often an opinion—a flexible figure massaged by accountants to make management look good.", start: 1127.93, end: 1135.39),
                ReadAlongSentence(text: "Cash, on the other hand, is a fact.", start: 1136.05, end: 1138.17),
                ReadAlongSentence(text: "Most investors fail because they buy a company based on the headline profit number without realizing the business is actually bleeding cash to keep the lights on.", start: 1138.67, end: 1147.09),
                ReadAlongSentence(text: "They are buying a beautifully painted car with no engine.", start: 1147.89, end: 1150.87),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Kitchen Sink Trap", start: 1151.29, end: 1152.37),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author exposes this by taking us into the dark room of corporate accounting.", start: 1153.21, end: 1157.03),
                ReadAlongSentence(text: "He shows how companies use big \"special charges\" to move their losses around.", start: 1157.2, end: 1162.32),
                ReadAlongSentence(text: "Today the trick is called the \"Big Bath\": a new CEO arrives and immediately writes off every possible bad investment, lawsuit, and mistake in a single quarter.", start: 1162.32, end: 1172.52),
                ReadAlongSentence(text: "This makes the company look terrible for three months (which the CEO blames on the previous guy), but it clears the decks so that future earnings look artificially explosive.", start: 1172.76, end: 1181.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today you will also meet \"Pro Forma\" earnings—earnings that exclude \"bad stuff.\"", start: 1181.8, end: 1186.96),
                ReadAlongSentence(text: "It is like a man saying he saved $1,000 this month, provided you ignore the $5,000 he spent on gambling because that was a \"one-time event.\"", start: 1186.96, end: 1196.2),
                ReadAlongSentence(text: "The author’s solution is to never trust a single year of earnings.", start: 1196.2, end: 1200.6),
                ReadAlongSentence(text: "He looks at the average over seven to ten years, with those special charges counted in.", start: 1200.6, end: 1205.68),
                ReadAlongSentence(text: "And if a company says it is making millions but isn't paying dividends or building up cash, ask yourself: Where is the money?", start: 1205.68, end: 1213.76),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The EBITDA Alibi", start: 1213.98, end: 1215.52),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, this manipulation has evolved into \"Adjusted EBITDA\" (Earnings Before Interest, Taxes, Depreciation, and Amortization).", start: 1216.36, end: 1225.76),
                ReadAlongSentence(text: "This is a metric often used by high-growth Tech and AI companies to pretend they are profitable when they are not.", start: 1226.38, end: 1232.88),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the WeWork debacle, where the company used \"Community Adjusted EBITDA\" to hide massive losses.", start: 1233.5, end: 1240.4),
                ReadAlongSentence(text: "Or look at modern software companies that pay their employees in millions of dollars of Stock-Based Compensation (SBC).", start: 1241.33, end: 1248.43),
                ReadAlongSentence(text: "They claim to be \"profitable\" on an adjusted basis because they treat that stock issuance as free money.", start: 1249.41, end: 1255.55),
                ReadAlongSentence(text: "But it isn't free—it dilutes you.", start: 1256.11, end: 1258.45),
                ReadAlongSentence(text: "It slices the pizza into more pieces, making your slice smaller.", start: 1258.99, end: 1262.93),
                ReadAlongSentence(text: "If you only look at the \"Non-GAAP\" earnings promoted in the press release, you are being legally lied to.", start: 1263.53, end: 1269.19),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Protocol", start: 1269.67, end: 1270.19),
            ]),
        ]
        cores[8] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Vacuum Trap", start: 1302.05, end: 1303.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The biggest mistake you make is falling in love with a stock in isolation.", start: 1303.69, end: 1307.55),
                ReadAlongSentence(text: "You see a company—let's say a popular coffee chain—and you think, \"I love their coffee, the line is always out the door, this must be a great investment.\"", start: 1308.41, end: 1316.97),
                ReadAlongSentence(text: "You buy it because the story feels good.", start: 1317.55, end: 1319.71),
                ReadAlongSentence(text: "This is the \"Vacuum Trap.\"", start: 1320.63, end: 1322.12),
                ReadAlongSentence(text: "You are judging an asset without a benchmark.", start: 1322.65, end: 1325.15),
                ReadAlongSentence(text: "It is like buying a house for $1 million without checking if the identical house next door just sold for $500,000.", start: 1325.52, end: 1331.15),
                ReadAlongSentence(text: "Friction arises because you are judging the quality of the product rather than the value of the business.", start: 1332.68, end: 1337.92),
                ReadAlongSentence(text: "A great company can be a terrible investment if you pay the wrong price.", start: 1338.46, end: 1342.54),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Tale of Two Companies", start: 1342.98, end: 1344.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author shatters this illusion by playing a game of \"Spot the Difference.\"", start: 1345.06, end: 1348.74),
                ReadAlongSentence(text: "He takes pairs of companies that sit next to each other on the stock exchange list—often a popular \"glamour\" stock and an unloved \"boring\" stock—and places their financials side by side.", start: 1349.13, end: 1360.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Picture Company A (the darling), which trades at 40 times its earnings, and Company B (the outcast), which trades at 10 times its earnings.", start: 1360.73, end: 1370.53),
                ReadAlongSentence(text: "Company A has a great story, but its balance sheet is loaded with debt.", start: 1370.71, end: 1374.41),
                ReadAlongSentence(text: "Company B is boring, but it has zero debt and twice the cash reserves.", start: 1374.93, end: 1379.83),
                ReadAlongSentence(text: "To justify its price, Company A would have to grow at a miraculous rate for a decade, while Company B just has to stay alive to make you money.", start: 1380.03, end: 1389.29),
                ReadAlongSentence(text: "By forcing a head-to-head comparison, the \"obvious\" choice often flips.", start: 1389.72, end: 1393.86),
                ReadAlongSentence(text: "The glamour stock is revealed as a speculation; the boring stock is revealed as the investment.", start: 1394.48, end: 1400.22),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Tesla\" Premium", start: 1400.74, end: 1402.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, this disparity has exploded.", start: 1402.92, end: 1405.62),
                ReadAlongSentence(text: "We see it in the \"Magnificent Seven\" versus the rest of the market.", start: 1406.1, end: 1409.6),
                ReadAlongSentence(text: "You might look at a high-flying EV maker or an AI chip designer trading at 80x earnings and think it's the only game in town.", start: 1410.22, end: 1417.68),
                ReadAlongSentence(text: "But if you run the \"Comparison Test\" against a legacy competitor—say, a boring semiconductor firm or an established auto manufacturer—you often find that the \"old\" company has higher profit margins, better dividends, and a valuation that is 80% cheaper.", start: 1418.32, end: 1434.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern market pays a massive premium for \"narrative.\"", start: 1434.62, end: 1437.6),
                ReadAlongSentence(text: "It overvalues the disruptor and undervalues the incumbent.", start: 1438.04, end: 1441.26),
                ReadAlongSentence(text: "The Wiser Analysis isn't that you should never buy the growth stock; it’s that you must quantify exactly how much \"optimism\" you are paying for.", start: 1441.9, end: 1450.24),
                ReadAlongSentence(text: "If you are paying 5x more for a dollar of earnings from Company X than from Company Y, you better be certain Company X is five times better.", start: 1450.94, end: 1460.03),
                ReadAlongSentence(text: "Usually, it isn't.", start: 1460.79, end: 1461.91),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Protocol", start: 1462.37, end: 1462.89),
            ]),
        ]
        cores[9] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Junk Food Portfolio", start: 1499.27, end: 1500.51),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most investors suffer from financial obesity.", start: 1501.11, end: 1503.99),
                ReadAlongSentence(text: "You fill your portfolio with \"empty calories\"—companies that have great stories but zero nutritional value.", start: 1504.75, end: 1511.09),
                ReadAlongSentence(text: "You buy the hot EV startup that hasn't sold a car, or the biotech firm with no revenue, because you are hungry for growth.", start: 1511.71, end: 1518.67),
                ReadAlongSentence(text: "The friction is that in a bull market, junk rises just like quality.", start: 1519.41, end: 1523.35),
                ReadAlongSentence(text: "You feel smart holding these fragile companies.", start: 1523.97, end: 1526.33),
                ReadAlongSentence(text: "But when the market turns, the junk crashes 90% and never recovers, while the quality stocks just go on a diet.", start: 1526.97, end: 1533.57),
                ReadAlongSentence(text: "You fail because you have no standards; you let any stock into your house just because it knocked on the door.", start: 1534.31, end: 1540.09),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Seven-Point Bouncer", start: 1540.56, end: 1542.28),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author solves this by hiring a ruthless bouncer for your portfolio.", start: 1542.47, end: 1546.19),
                ReadAlongSentence(text: "He creates a specific \"Defensive Screen\"—a checklist of seven strict requirements that a company must meet before you even consider buying it.", start: 1546.95, end: 1555.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author tells us that a Defensive Investor is not a talent scout looking for the next big thing; he is a quality control inspector.", start: 1555.56, end: 1563.44),
                ReadAlongSentence(text: "He demands:", start: 1563.86, end: 1564.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Adequate Size: No small, risky companies.", start: 1565.0, end: 1568.0),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Strong Financials: Current assets must be at least twice current liabilities.", start: 1568.6, end: 1573.32),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Earnings Stability: Positive earnings for the last 10 years.", start: 1573.98, end: 1577.68),
                ReadAlongSentence(text: "No losses allowed.", start: 1578.18, end: 1579.32),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Dividend Record: Uninterrupted payments for 20 years.", start: 1579.86, end: 1582.82),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Earnings Growth: A minimum increase of 33% over the last 10 years.", start: 1583.32, end: 1588.58),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Moderate P/E: The price should not be more than 15 times average earnings.", start: 1589.02, end: 1593.32),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Moderate Price-to-Book: The price should not be more than 1.5 times the book value.", start: 1593.86, end: 1599.14),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If a stock fails even one of these tests, the bouncer throws it out.", start: 1599.62, end: 1603.48),
                ReadAlongSentence(text: "It doesn't matter if it's the \"future of technology\"; if it doesn't have the numbers, it doesn't get in.", start: 1604.06, end: 1609.28),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Zombie Apocalypse", start: 1609.82, end: 1611.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, this screen is your only defense against \"Zombie Companies\"—firms that don't earn enough profit to cover the interest on their debt.", start: 1611.72, end: 1619.14),
                ReadAlongSentence(text: "In the last decade of near-zero interest rates, thousands of these zombies have survived by borrowing cheap money.", start: 1619.64, end: 1626.12),
                ReadAlongSentence(text: "They are the SPACs, the unprofitable tech IPOs, and the \"disruptors\" that bleed cash.", start: 1626.74, end: 1632.32),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You can apply Graham’s screen to filter out the noise of the modern tech bubble.", start: 1632.9, end: 1637.38),
                ReadAlongSentence(text: "While you might relax the P/E ratio slightly for high-quality tech giants (who have asset-light models), the core principle remains: Profits matter.", start: 1637.83, end: 1646.61),
                ReadAlongSentence(text: "Dividends matter.", start: 1647.21, end: 1648.23),
                ReadAlongSentence(text: "A company like Uber or Airbnb in their early years would have been rejected by this screen—and Graham would be fine with that.", start: 1648.85, end: 1655.37),
                ReadAlongSentence(text: "He would rather miss a Google than suffer a WeWork.", start: 1655.81, end: 1658.53),
                ReadAlongSentence(text: "Today, you can automate this by looking at \"Dividend Aristocrats\" or \"Quality Factor\" ETFs, which check for some of the same signs of quality.", start: 1658.86, end: 1668.94),
                ReadAlongSentence(text: "But they do not check the price, so you still have to do that part yourself.", start: 1668.94, end: 1672.98),
            ]),
        ]
        cores[10] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Dumpster Diver's Dilemma", start: 1680.84, end: 1682.24),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "To be an Enterprising Investor, you must be willing to do something that feels physically repulsive: you must buy what others are throwing away.", start: 1682.84, end: 1690.48),
                ReadAlongSentence(text: "The friction here is intense social pressure.", start: 1691.42, end: 1693.64),
                ReadAlongSentence(text: "When a company is failing, the headlines are screaming \"Bankruptcy!\" and your friends are laughing at it.", start: 1694.12, end: 1699.18),
                ReadAlongSentence(text: "To buy it then requires a stomach of steel.", start: 1699.64, end: 1701.98),
                ReadAlongSentence(text: "Most people fail at this because they crave the safety of the herd.", start: 1702.46, end: 1706.0),
                ReadAlongSentence(text: "They want to buy \"good\" companies that are winning.", start: 1706.56, end: 1709.86),
                ReadAlongSentence(text: "But the Enterprising Investor knows a secret: a \"bad\" company at a dirt-cheap price is a better investment than a \"good\" company at an exorbitant price.", start: 1710.34, end: 1719.12),
                ReadAlongSentence(text: "You aren't looking for quality; you are looking for a mispricing so severe that the market is practically handing you free money.", start: 1719.6, end: 1725.88),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Cigar Butt Strategy", start: 1726.56, end: 1727.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author famously formalized this with the concept of the \"Net-Net.\"", start: 1728.32, end: 1732.52),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of a specific type of bargain that was once common: a company trading for less than its liquidation value.", start: 1733.08, end: 1739.86),
                ReadAlongSentence(text: "Imagine a company that has $10 million in cash and inventory, owes $2 million in debt, and has a market cap of only $5 million.", start: 1740.4, end: 1748.33),
                ReadAlongSentence(text: "Even if the business shuts down tomorrow, sells the inventory, and pays off the debt, there is $8 million left.", start: 1748.92, end: 1754.83),
                ReadAlongSentence(text: "If you buy the whole company for $5 million, you make an instant $3 million profit.", start: 1755.51, end: 1759.85),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is the \"Cigar Butt\" approach.", start: 1760.43, end: 1762.01),
                ReadAlongSentence(text: "You find a discarded cigar on the street that is soggy and gross, but it has one good puff left in it.", start: 1762.63, end: 1767.85),
                ReadAlongSentence(text: "It’s free, so that puff is pure profit.", start: 1768.41, end: 1771.05),
                ReadAlongSentence(text: "The author’s solution for the Enterprising Investor is to hunt for these statistical anomalies—companies worth more dead than alive—and buy a basket of them.", start: 1771.79, end: 1780.19),
                ReadAlongSentence(text: "You don't care about their future; you care that you bought a dollar bill for 50 cents.", start: 1780.91, end: 1785.03),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Hidden Assets of the Digital Age", start: 1785.59, end: 1787.93),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern market, true \"Net-Nets\" are rare because computers find them instantly.", start: 1788.45, end: 1793.25),
                ReadAlongSentence(text: "However, the principle remains the most powerful tool in deep value investing.", start: 1793.93, end: 1798.49),
                ReadAlongSentence(text: "Today, the \"hidden assets\" aren't factories or piles of coal; they are intellectual property, user bases, or even Bitcoin treasuries.", start: 1799.29, end: 1808.91),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider a legacy tech company that everyone thinks is a dinosaur.", start: 1809.63, end: 1813.41),
                ReadAlongSentence(text: "The stock is crushed.", start: 1813.93, end: 1815.35),
                ReadAlongSentence(text: "But on its balance sheet, it owns a massive portfolio of patents or a stake in a hot AI startup that the market has forgotten about.", start: 1815.73, end: 1823.23),
                ReadAlongSentence(text: "Or consider a retail chain that owns its own real estate.", start: 1823.69, end: 1827.31),
                ReadAlongSentence(text: "The market values the business at zero because \"retail is dead,\" but the land under the stores is worth more than the stock price.", start: 1827.75, end: 1834.97),
                ReadAlongSentence(text: "This is the modern \"sum-of-the-parts\" trade.", start: 1835.45, end: 1837.89),
                ReadAlongSentence(text: "You are looking for \"Special Situations\" where the market is so focused on the dying business that it ignores the valuable assets locked inside.", start: 1838.73, end: 1846.69),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Protocol", start: 1847.26, end: 1848.02),
            ]),
        ]
        cores[11] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Optimism Blindfold", start: 1873.24, end: 1875.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The most dangerous defect in the human brain is the ability to ignore data that contradicts a happy story.", start: 1875.68, end: 1881.7),
                ReadAlongSentence(text: "You buy a stock because the CEO is charismatic and the vision is \"world-changing.\"", start: 1882.36, end: 1887.02),
                ReadAlongSentence(text: "When the footnotes in the financial report show massive debt or insider selling, you gloss over them.", start: 1887.66, end: 1892.74),
                ReadAlongSentence(text: "\"They're just investing for growth,\" you tell yourself.", start: 1893.26, end: 1895.86),
                ReadAlongSentence(text: "The friction is that you are analyzing the narrative, not the structure.", start: 1896.42, end: 1899.82),
                ReadAlongSentence(text: "You are admiring the paint job on a house while termites are eating the foundation.", start: 1900.5, end: 1904.3),
                ReadAlongSentence(text: "By the time the floor collapses, it is too late.", start: 1904.82, end: 1907.52),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Conglomerate House of Cards", start: 1908.06, end: 1910.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author masterfully exposes this by taking us back to the \"Conglomerate Boom.\"", start: 1910.66, end: 1914.82),
                ReadAlongSentence(text: "He tells the story of companies that stopped inventing products and started inventing accounting tricks.", start: 1915.26, end: 1920.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine a boring company that decides to become \"exciting\" by buying up random businesses—a steel mill, an airline, a rental car agency.", start: 1920.7, end: 1930.46),
                ReadAlongSentence(text: "On paper, their revenue explodes.", start: 1931.14, end: 1933.3),
                ReadAlongSentence(text: "The CEO looks like a genius.", start: 1933.74, end: 1935.38),
                ReadAlongSentence(text: "But the author peels back the curtain to reveal the rot: they paid for these acquisitions with overpriced stock and massive debt.", start: 1936.09, end: 1943.75),
                ReadAlongSentence(text: "The \"growth\" was an illusion created by merging sloppy businesses together.", start: 1944.63, end: 1948.93),
                ReadAlongSentence(text: "The \"Synergy\" they promised never happened.", start: 1949.53, end: 1952.41),
                ReadAlongSentence(text: "When the economy slowed down, the debt remained, but the cash flow vanished.", start: 1952.91, end: 1956.63),
                ReadAlongSentence(text: "The stock, once a darling of Wall Street, lost about 95% of its value.", start: 1956.83, end: 1961.91),
                ReadAlongSentence(text: "The lesson?", start: 1962.09, end: 1962.57),
                ReadAlongSentence(text: "Complexity is often a mask for fraud.", start: 1962.95, end: 1965.59),
                ReadAlongSentence(text: "If you cannot understand how a company makes money in two sentences, it probably doesn't.", start: 1966.11, end: 1970.87),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Community Adjusted\" Reality", start: 1971.23, end: 1973.11),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the red flags are hidden in plain sight under the guise of \"Innovation.\"", start: 1973.59, end: 1978.11),
                ReadAlongSentence(text: "The modern equivalent of the Conglomerate trick is the \"Pivot.\"", start: 1978.69, end: 1982.31),
                ReadAlongSentence(text: "When a crypto exchange collapses, or an \"AI\" startup implodes, the signs were always there.", start: 1982.91, end: 1988.13),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the recent \"SPAC\" (Special Purpose Acquisition Company) mania.", start: 1988.55, end: 1993.23),
                ReadAlongSentence(text: "Companies with zero revenue were taken public based on PowerPoint slides projecting billions in future sales.", start: 1993.58, end: 2000.66),
                ReadAlongSentence(text: "Or look at the \"WeWork\" disaster, where the company invented a metric called \"Community Adjusted EBITDA\" to pretend that renting desks at a loss was actually profitable.", start: 2000.94, end: 2010.94),
                ReadAlongSentence(text: "They removed the \"bad\" costs (like marketing and head office costs) to show a \"good\" number.", start: 2011.58, end: 2018.18),
                ReadAlongSentence(text: "This is not accounting; it is fiction.", start: 2018.51, end: 2020.87),
                ReadAlongSentence(text: "If a company pivots its entire business model to the latest buzzword (like adding \"Blockchain\" in 2017 or \"AI\" in 2024) without a working product, run.", start: 2021.51, end: 2032.05),
                ReadAlongSentence(text: "They are selling you stock, not software.", start: 2032.61, end: 2034.67),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Protocol", start: 2035.31, end: 2035.9),
            ]),
        ]
        cores[12] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Perfectionist's Fallacy", start: 2055.42, end: 2057.14),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The biggest lie you tell yourself is that you can predict the future.", start: 2057.82, end: 2061.46),
                ReadAlongSentence(text: "You build complex spreadsheets projecting revenue for the next ten years.", start: 2062.0, end: 2065.86),
                ReadAlongSentence(text: "You tell yourself, \"If they grow at 15% and margins stay at 20%, the stock is worth exactly $142.50.\"", start: 2066.38, end: 2072.36),
                ReadAlongSentence(text: "The friction here is arrogance.", start: 2074.14, end: 2076.84),
                ReadAlongSentence(text: "The world is chaotic.", start: 2077.34, end: 2078.86),
                ReadAlongSentence(text: "Pandemics happen.", start: 2079.44, end: 2080.48),
                ReadAlongSentence(text: "Wars start.", start: 2080.98, end: 2081.88),
                ReadAlongSentence(text: "CEOs get fired.", start: 2082.3, end: 2083.68),
                ReadAlongSentence(text: "If your investment only works when everything goes perfectly, you are not investing; you are walking a tightrope without a net.", start: 2084.24, end: 2091.16),
                ReadAlongSentence(text: "One gust of wind, and you are dead.", start: 2091.68, end: 2093.78),
                ReadAlongSentence(text: "Most people fail because they pay a price that demands perfection.", start: 2094.16, end: 2097.88),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Engineering Secret", start: 2098.5, end: 2099.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author boils down the secret of investment success into three words: Margin of Safety.", start: 2100.28, end: 2105.62),
                ReadAlongSentence(text: "To explain it, his most famous student, Warren Buffett, borrowed a picture from the world of engineering.", start: 2105.97, end: 2112.01),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In a 1984 talk, printed at the back of the book, Buffett spoke about building a bridge.", start: 2112.01, end: 2117.45),
                ReadAlongSentence(text: "If you need a bridge to support a 10,000-pound truck, do you build it to hold exactly 10,000 pounds?", start: 2117.84, end: 2124.88),
                ReadAlongSentence(text: "No.", start: 2125.58, end: 2125.68),
                ReadAlongSentence(text: "If the truck is slightly heavier or the steel is slightly weaker, the bridge collapses.", start: 2126.38, end: 2130.94),
                ReadAlongSentence(text: "You build it to hold 30,000 pounds.", start: 2131.44, end: 2133.8),
                ReadAlongSentence(text: "That extra 20,000 pounds of capacity is your \"Margin of Safety.\"", start: 2134.32, end: 2138.68),
                ReadAlongSentence(text: "It is the buffer that allows for rust, bad weather, and human error.", start: 2139.2, end: 2143.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In investing, this means if you calculate a business is worth $100 a share (its \"intrinsic value\"), you do not pay $100.", start: 2143.58, end: 2151.24),
                ReadAlongSentence(text: "You pay $60.", start: 2152.7, end: 2153.08),
                ReadAlongSentence(text: "That $40 gap is your protection.", start: 2154.42, end: 2156.36),
                ReadAlongSentence(text: "It means the company can have a bad year, the economy can tank, or your math can be wrong, and you still have a good chance of coming out fine.", start: 2156.51, end: 2164.82),
                ReadAlongSentence(text: "It is not a promise.", start: 2164.82, end: 2166.34),
                ReadAlongSentence(text: "You can still lose money on one stock, and that is why the author tells you to own many.", start: 2166.34, end: 2171.7),
                ReadAlongSentence(text: "You win by refusing to pay full price for value.", start: 2172.09, end: 2175.18),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Buffer Against Chaos", start: 2175.53, end: 2177.7),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern world, this concept is the only thing standing between you and total ruin.", start: 2177.97, end: 2182.84),
                ReadAlongSentence(text: "We live in an era of \"Black Swans\"—unpredictable events like COVID-19 or the 2008 Financial Crisis that shatter standard economic models.", start: 2183.38, end: 2193.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the investors who bought \"safe\" tech stocks at 100 times earnings in 2021 because \"rates will stay low forever.\"", start: 2193.74, end: 2201.34),
                ReadAlongSentence(text: "They had zero Margin of Safety.", start: 2202.06, end: 2203.7),
                ReadAlongSentence(text: "When rates rose, their portfolios fell 70%.", start: 2204.3, end: 2206.48),
                ReadAlongSentence(text: "Contrast this with the investor who bought energy stocks when oil was negative in 2020.", start: 2207.9, end: 2212.34),
                ReadAlongSentence(text: "They bought assets for pennies on the dollar.", start: 2213.78, end: 2215.76),
                ReadAlongSentence(text: "Even if the transition to green energy happens faster than expected, their low price gives them a lot of room to be wrong.", start: 2215.97, end: 2222.65),
                ReadAlongSentence(text: "In a world of algorithms and AI trading, the Margin of Safety is your humility.", start: 2222.95, end: 2227.95),
                ReadAlongSentence(text: "It is the admission that you don't know what will happen next, so you demand a discount to compensate for your ignorance.", start: 2228.51, end: 2234.49),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Protocol", start: 2234.87, end: 2235.36),
            ]),
        ]
        books[2] = cores
        // Book 3
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Have you ever noticed how the smartest people in the room often make the most disastrous financial decisions?", start: 6.88, end: 12.16),
                ReadAlongSentence(text: "The friction comes from a fundamental misunderstanding: we treat finance like it is physics.", start: 12.84, end: 17.26),
                ReadAlongSentence(text: "We believe it operates on immutable laws, formulas, and perfectly rational answers.", start: 17.76, end: 23.1),
                ReadAlongSentence(text: "We assume that if we just build a complex enough system—perhaps engineering intricate data architecture to process market trends and chart the future—we can perfectly conquer the market.", start: 23.84, end: 33.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But human beings aren't code.", start: 33.94, end: 35.34),
                ReadAlongSentence(text: "We fail because we optimize for a spreadsheet instead of optimizing for a peaceful night's sleep.", start: 35.76, end: 40.52),
                ReadAlongSentence(text: "When you design a flawless financial plan on a quiet Sunday afternoon, you are acting rationally.", start: 41.18, end: 45.68),
                ReadAlongSentence(text: "When the market drops 15% on a Tuesday morning and your heart starts pounding, rationality evaporates.", start: 46.38, end: 52.58),
                ReadAlongSentence(text: "The perfectly calculated plan shatters against the reality of human emotion.", start: 53.36, end: 57.32),
                ReadAlongSentence(text: "The secret the industry tries to hide is that trying to be completely, coldly rational is actually a trap.", start: 57.77, end: 63.6),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Fever of the Era", start: 64.12, end: 65.25),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author tells a compelling story about how our personal history dictates our financial reality.", start: 65.92, end: 71.11),
                ReadAlongSentence(text: "Imagine two different people.", start: 71.87, end: 73.13),
                ReadAlongSentence(text: "One was born in 1950 and watched the stock market go essentially nowhere during their formative years in the 1970s.", start: 73.63, end: 79.77),
                ReadAlongSentence(text: "The other was born in 1970 and came of age during the unstoppable roaring bull market of the 1990s.", start: 80.29, end: 85.97),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If you ask both of them about risk, you will get two entirely opposite answers.", start: 86.59, end: 90.75),
                ReadAlongSentence(text: "And the fascinating part?", start: 91.41, end: 92.41),
                ReadAlongSentence(text: "No one is crazy.", start: 92.91, end: 93.95),
                ReadAlongSentence(text: "The author points out that every financial decision makes perfect sense to the person making it at that exact moment, heavily filtered through the tiny sliver of economic history they personally experienced.", start: 94.39, end: 104.11),
                ReadAlongSentence(text: "We are all viewing money through a highly distorted, individualized lens.", start: 104.49, end: 108.21),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Because our lenses are so biased, the author argues that aiming for strict rationality is a vulnerability.", start: 108.93, end: 114.29),
                ReadAlongSentence(text: "A purely rational investor might look at historical data and decide to leverage themselves to the absolute limit because the expected return is mathematically positive.", start: 114.79, end: 122.63),
                ReadAlongSentence(text: "But a reasonable investor knows that if a sudden dip causes a margin call, or simply triggers enough anxiety to force a panic exit, the math is entirely useless.", start: 123.25, end: 131.45),
                ReadAlongSentence(text: "You must aim for a strategy that is reasonable enough to let you stay in the game long-term, even if it isn't flawlessly rational on paper.", start: 132.35, end: 139.87),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Trading the Algorithm for the Human", start: 140.53, end: 142.01),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s drag this into the reality of right now.", start: 142.47, end: 144.31),
                ReadAlongSentence(text: "We are living in an era of overwhelming technological acceleration.", start: 144.91, end: 148.93),
                ReadAlongSentence(text: "AI infrastructure is booming, data centers are eating massive amounts of capital, and markets swing wildly based on geopolitical murmurs or the sudden movement of a single crypto whale.", start: 149.69, end: 160.57),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, you hold an unprecedented amount of analytical power right in your pocket.", start: 161.29, end: 166.19),
                ReadAlongSentence(text: "You can deploy an autonomous Deep Research Agent to parse a decade of dense 10-K filings in minutes, and it might tell you exactly what you need to know about a company.", start: 166.81, end: 175.07),
                ReadAlongSentence(text: "The AI feels no fear.", start: 175.47, end: 176.65),
                ReadAlongSentence(text: "It doesn't sweat.", start: 176.99, end: 177.59),
                ReadAlongSentence(text: "It only sees pure expected value and cold, hard rationality.", start: 178.15, end: 182.01),
                ReadAlongSentence(text: "But you are the one who has to stare at the screen when a sudden supply chain shock causes those exact companies to plummet 20% in a week.", start: 182.73, end: 189.22),
                ReadAlongSentence(text: "When you look at your phone and see those red numbers flashing across your live widget, the psychological pain immediately overrides the AI's logical blueprint.", start: 189.78, end: 197.31),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In today's world of frictionless, hyper-fast mobile finance, the ultimate edge isn't just having the most sophisticated data or the fastest alert system.", start: 197.74, end: 206.5),
                ReadAlongSentence(text: "It is building a strategy that actively accommodates your own human flaws.", start: 207.18, end: 210.98),
                ReadAlongSentence(text: "If maintaining a theoretically \"perfect\" portfolio keeps you staring at the ceiling at 2 AM, it is a catastrophic strategy for you.", start: 211.46, end: 218.02),
                ReadAlongSentence(text: "Wealth isn't built by the person with the smartest data; it is built by the person who creates a framework reasonable enough to survive their own worst impulses.", start: 218.68, end: 227.29),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Listen closely.", start: 259.21, end: 259.81),
                ReadAlongSentence(text: "The financial world is obsessed with the myth of the self-made visionary.", start: 260.35, end: 264.01),
                ReadAlongSentence(text: "When we see someone accumulate massive wealth, our immediate instinct is to dissect their morning routine, their work ethic, and their precise execution.", start: 264.45, end: 271.83),
                ReadAlongSentence(text: "We assume their success is a direct, one-to-one output of their intelligence.", start: 272.48, end: 276.13),
                ReadAlongSentence(text: "Conversely, when we fail, we beat ourselves up, assuming we just weren't smart enough or didn't grind hard enough.", start: 276.83, end: 282.54),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is the friction that breaks most investors.", start: 283.12, end: 285.36),
                ReadAlongSentence(text: "We completely ignore the massive, invisible forces constantly acting upon our lives and our portfolios.", start: 285.98, end: 292.08),
                ReadAlongSentence(text: "We look at the winners and try to perfectly replicate their exact steps, completely forgetting that it is impossible to replicate their exact circumstances.", start: 292.56, end: 300.52),
                ReadAlongSentence(text: "When you believe you are in complete control of the outcome, every loss destroys your confidence, and every win inflates your ego to dangerous levels.", start: 301.06, end: 308.36),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Tragic Flip of the Coin", start: 308.92, end: 310.22),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illustrates this profound truth with the story of Bill Gates and his high school friend, Kent Evans.", start: 310.66, end: 315.36),
                ReadAlongSentence(text: "In 1968, Bill Gates attended Lakeside School, which happened to be one of the only high schools in the entire world with access to a computer.", start: 316.12, end: 323.42),
                ReadAlongSentence(text: "The odds of a teenager having access to that kind of computing power at that time were roughly one in a million.", start: 324.16, end: 328.96),
                ReadAlongSentence(text: "That extraordinary stroke of luck set the stage for the creation of Microsoft.", start: 329.44, end: 333.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But there is a darker half to this story.", start: 334.34, end: 336.18),
                ReadAlongSentence(text: "Gates had a best friend named Kent Evans.", start: 336.8, end: 338.86),
                ReadAlongSentence(text: "Kent was just as brilliant as Gates, just as obsessed with coding, and shared the exact same world-changing ambition.", start: 339.32, end: 345.34),
                ReadAlongSentence(text: "But before they even graduated, Kent died in a tragic mountaineering accident.", start: 345.94, end: 350.3),
                ReadAlongSentence(text: "The odds of a high school student dying on a mountain are also about one in a million.", start: 351.0, end: 354.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Gates experienced a one-in-a-million stroke of positive variance.", start: 355.06, end: 358.56),
                ReadAlongSentence(text: "That is luck.", start: 359.0, end: 359.94),
                ReadAlongSentence(text: "Kent experienced a one-in-a-million stroke of negative variance.", start: 360.66, end: 364.04),
                ReadAlongSentence(text: "That is risk.", start: 364.46, end: 365.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Luck and risk are siblings; they are doppelgängers.", start: 365.76, end: 368.9),
                ReadAlongSentence(text: "The author reveals that outcomes are rarely just the result of individual effort.", start: 369.4, end: 373.48),
                ReadAlongSentence(text: "Furthermore, the vast majority of massive financial success is driven by \"tails\"—extreme, rare outlier events.", start: 374.12, end: 381.93),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In finance, as in business, you can be completely wrong half the time and still make a fortune, provided your few successful ventures catch a massive tailwind.", start: 382.82, end: 391.29),
                ReadAlongSentence(text: "You don't need to be right every time.", start: 391.93, end: 393.61),
                ReadAlongSentence(text: "You just need to survive long enough to catch the right wave.", start: 393.95, end: 396.23),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Catching the Algorithmic Tailwind", start: 396.85, end: 398.27),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let's drag this into the reality of the modern market.", start: 398.67, end: 400.85),
                ReadAlongSentence(text: "Think about the explosive rise of AI and data center infrastructure over the last few years.", start: 401.25, end: 406.43),
                ReadAlongSentence(text: "Someone who heavily allocated capital into specific GPU manufacturers five years ago might be parading around as a visionary genius today.", start: 407.15, end: 414.99),
                ReadAlongSentence(text: "But were they truly predicting the exact trajectory of generative AI, or did they happen to be standing in the right sector right before a massive, unpredictable technological boom reshaped the global economy?", start: 415.69, end: 425.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If you try to flawlessly replicate their specific strategy now, assuming it was pure skill, you might end up swallowing the \"risk\" side of the coin just as the market cycle shifts.", start: 425.93, end: 435.25),
                ReadAlongSentence(text: "In today’s hyper-connected environment—where a single regulatory shift in Clean Energy, a sudden breakthrough in decentralized networks, or an overnight geopolitical trade war can erase billions in value—you cannot accurately predict the future.", start: 436.07, end: 449.93),
                ReadAlongSentence(text: "The variables are too dense.", start: 450.59, end: 451.77),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Your objective is not to be a flawless oracle.", start: 452.25, end: 454.29),
                ReadAlongSentence(text: "Your objective is endurance.", start: 454.75, end: 456.69),
                ReadAlongSentence(text: "You must construct a system robust enough to weather the 99 terrible or mediocre days so that your capital is still sitting at the table when that 1 extraordinary day of massive returns finally arrives.", start: 457.37, end: 468.51),
                ReadAlongSentence(text: "The secret isn't predicting the tails; it's surviving the wait.", start: 469.21, end: 472.71),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Have you ever noticed that hitting your financial targets rarely feels as good as you thought it would?", start: 479.29, end: 483.35),
                ReadAlongSentence(text: "You hustle, you scrape, you finally hit that magic number in your portfolio—and within forty-eight hours, the satisfaction evaporates.", start: 483.79, end: 490.94),
                ReadAlongSentence(text: "You immediately set a new, higher target.", start: 491.44, end: 493.6),
                ReadAlongSentence(text: "The friction here is that most people believe wealth is a numbers game, but it is actually a psychology game.", start: 493.98, end: 499.5),
                ReadAlongSentence(text: "We fail at this because we allow our ego to scale linearly with our net worth.", start: 500.01, end: 504.04),
                ReadAlongSentence(text: "We step onto a hedonic treadmill, convinced that if we just get a little bit more, we will finally arrive.", start: 504.54, end: 510.1),
                ReadAlongSentence(text: "But the goalpost has wheels.", start: 510.78, end: 512.18),
                ReadAlongSentence(text: "People destroy perfectly good financial plans, taking catastrophic risks, simply because they are playing a game of comparison they can never win.", start: 512.78, end: 520.18),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Phantom in the Ferrari", start: 521.18, end: 522.28),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author crystalizes this trap through a brilliant concept called the \"Man in the Car Paradox.\"", start: 522.82, end: 527.48),
                ReadAlongSentence(text: "Imagine you are walking down the street and a sleek, roaring $200,000 Ferrari pulls up to the stoplight.", start: 528.3, end: 533.58),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "What goes through your mind?", start: 533.96, end: 534.84),
                ReadAlongSentence(text: "You almost never look at the driver and think, \"Wow, the guy driving that car is incredibly cool and successful.", start: 535.54, end: 541.48),
                ReadAlongSentence(text: "I admire him.\"", start: 542.38, end: 543.06),
                ReadAlongSentence(text: "Instead, you look at the car and think, \"If I had that car, people would think I am cool.\"", start: 543.7, end: 548.76),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Do you see the tragic irony?", start: 549.54, end: 550.74),
                ReadAlongSentence(text: "The driver purchased the Ferrari explicitly to signal their wealth and command your admiration.", start: 551.3, end: 555.38),
                ReadAlongSentence(text: "But you bypass the driver entirely, using their expensive possession as a mirror to reflect your own desires for status.", start: 556.02, end: 562.1),
                ReadAlongSentence(text: "Nobody is as impressed with your stuff as you are.", start: 562.8, end: 565.14),
                ReadAlongSentence(text: "The author also notes the tragic trajectory of incredibly wealthy executives—people who already had hundreds of millions of dollars—who committed financial crimes just to get a little bit more.", start: 565.8, end: 575.16),
                ReadAlongSentence(text: "They risked something they had and needed (their freedom and reputation) for something they didn't have and didn't need (a higher ranking on a billionaire's list).", start: 575.82, end: 583.84),
                ReadAlongSentence(text: "They completely forgot how to define the word \"enough.\"", start: 584.38, end: 586.84),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Flexing in the Digital Colosseum", start: 587.38, end: 589.24),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let's pull this into the hyper-connected reality of today.", start: 589.66, end: 592.36),
                ReadAlongSentence(text: "The \"Man in the Car\" is no longer just a guy at a stoplight; he is everywhere.", start: 592.78, end: 596.78),
                ReadAlongSentence(text: "The ego trap has gone digital, frictionless, and infinite.", start: 597.36, end: 600.86),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Fifteen years ago, you only had to compare your financial success to your immediate neighbors.", start: 601.56, end: 606.12),
                ReadAlongSentence(text: "Today, because of social media, remote work digital nomads, and viral trading communities, you are forced to compare your portfolio to the top 0.001% of the global internet.", start: 606.73, end: 617.23),
                ReadAlongSentence(text: "You might execute a brilliant, disciplined strategy, securing a solid, sustainable return on a clean energy ETF or a well-researched AI infrastructure play.", start: 618.03, end: 627.07),
                ReadAlongSentence(text: "You should be thrilled.", start: 627.28, end: 628.4),
                ReadAlongSentence(text: "But then you open your phone and see a 19-year-old who turned a stimulus check into millions by gambling on a decentralized crypto token.", start: 628.5, end: 635.34),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Instantly, your very reasonable success feels like a failure.", start: 635.78, end: 638.96),
                ReadAlongSentence(text: "Your ego screams that you are falling behind.", start: 639.4, end: 641.36),
                ReadAlongSentence(text: "In the modern market, the ultimate scarcity isn't capital or data; it is the psychological armor required to ignore what everyone else is doing.", start: 642.2, end: 650.36),
                ReadAlongSentence(text: "If you let the viral screenshots of overnight tech millionaires dictate your baseline for success, you will eventually take uncharacteristic risks that blow up your entire life's work.", start: 651.06, end: 660.38),
                ReadAlongSentence(text: "You have to realize that comparing your behind-the-scenes reality to someone else's curated highlight reel is a rigged game.", start: 661.16, end: 667.48),
                ReadAlongSentence(text: "The only way to win is to refuse to play.", start: 667.92, end: 670.02),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Curse of the Maximum Yield", start: 705.84, end: 707.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is a secret that the loudest voices in the financial media desperately want you to ignore: hunting for the highest possible return is usually what destroys your wealth.", start: 707.92, end: 716.52),
                ReadAlongSentence(text: "The friction here is rooted in our impatience.", start: 717.18, end: 719.4),
                ReadAlongSentence(text: "We treat investing like a drag race, constantly scanning the horizon for the fastest-moving vehicle.", start: 719.78, end: 724.82),
                ReadAlongSentence(text: "If one asset is up 20% and ours is only up 8%, we feel like we are losing.", start: 725.34, end: 729.74),
                ReadAlongSentence(text: "So, we switch lanes.", start: 730.24, end: 731.52),
                ReadAlongSentence(text: "We pivot.", start: 731.84, end: 732.24),
                ReadAlongSentence(text: "We interrupt the process.", start: 732.66, end: 733.76),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But wealth creation isn't a drag race; it is a glacier.", start: 734.5, end: 737.38),
                ReadAlongSentence(text: "Most people fail because they misunderstand the fundamental math of compounding.", start: 738.08, end: 742.22),
                ReadAlongSentence(text: "They think compounding is about earning massive percentages every single year.", start: 742.9, end: 747.61),
                ReadAlongSentence(text: "It isn't.", start: 748.25, end: 748.68),
                ReadAlongSentence(text: "Compounding is a stubborn, slow-moving machine that only requires one input to work its magic: unbroken, continuous time.", start: 749.18, end: 756.83),
                ReadAlongSentence(text: "Every time you panic, chase a new trend, or try to dodge a market dip, you unplug the machine and reset the clock to zero.", start: 757.55, end: 764.09),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The $81 Billion Birthday and the Price of Admission", start: 764.59, end: 767.51),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author shatters this illusion by pointing to the most famous investor alive: Warren Buffett.", start: 767.97, end: 772.45),
                ReadAlongSentence(text: "We attribute Buffett’s fortune to supreme stock-picking intelligence.", start: 772.91, end: 776.41),
                ReadAlongSentence(text: "But the author reveals a staggering mathematical reality: of Buffett's roughly $84.5 billion net worth (at the time the book was written), $81.5 billion of it came after his 65th birthday.", start: 777.13, end: 786.99),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buffett isn't the greatest investor of all time because he had the highest annual returns.", start: 787.51, end: 791.45),
                ReadAlongSentence(text: "In fact, there are quantitative fund managers who boast significantly higher average annual returns than him.", start: 792.03, end: 796.99),
                ReadAlongSentence(text: "Buffett's secret is simply that he has been achieving good returns uninterrupted for three-quarters of a century.", start: 797.45, end: 802.13),
                ReadAlongSentence(text: "He never stopped the engine.", start: 802.89, end: 803.95),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But how do you keep the engine running when the market collapses?", start: 805.07, end: 807.63),
                ReadAlongSentence(text: "The author explains this through the metaphor of a \"fee versus a fine.\"", start: 808.11, end: 811.73),
                ReadAlongSentence(text: "When you get a speeding ticket, that is a fine.", start: 812.25, end: 814.35),
                ReadAlongSentence(text: "It means you did something wrong; you are being punished and you should change your behavior.", start: 814.77, end: 818.87),
                ReadAlongSentence(text: "But when you pay $150 to get into Disneyland, that is a fee.", start: 819.27, end: 822.73),
                ReadAlongSentence(text: "It is simply the price of admission to experience something great.", start: 823.29, end: 826.67),
                ReadAlongSentence(text: "Market volatility—the agonizing 20% or 30% drops—is not a fine.", start: 827.47, end: 832.87),
                ReadAlongSentence(text: "It does not mean you made a mistake.", start: 833.41, end: 834.75),
                ReadAlongSentence(text: "It is the unavoidable fee you must pay to access the theme park of long-term compounding.", start: 835.21, end: 840.19),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Weathering the AI Super-Cycle", start: 840.69, end: 842.33),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s contextualize this for the modern market.", start: 842.83, end: 844.97),
                ReadAlongSentence(text: "We are currently watching a massive structural shift regarding artificial intelligence, autonomous networks, and global data center expansion.", start: 845.55, end: 852.75),
                ReadAlongSentence(text: "The long-term trajectory of these technologies is incredibly profound.", start: 853.36, end: 856.88),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "However, the day-to-day reality of participating in this super-cycle is brutal.", start: 857.53, end: 861.96),
                ReadAlongSentence(text: "A sudden semiconductor export restriction, a minor trade war whisper, or an unexpected shift in remote-work enterprise spending can send a perfectly healthy AI infrastructure company plummeting 35% in a single month.", start: 862.42, end: 874.72),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "When modern investors see that flash crash on their screens, their instinct is to view it as a speeding ticket.", start: 875.18, end: 880.36),
                ReadAlongSentence(text: "They think, “I made a mistake, I need to exit immediately to stop the pain.”", start: 881.0, end: 884.2),
                ReadAlongSentence(text: "But if you truly understand the underlying thesis of the asset, that 35% drop is just the admission fee.", start: 885.08, end: 890.56),
                ReadAlongSentence(text: "If you refuse to pay the fee of modern market volatility, you will never be allowed to stay on the ride long enough to let the compounding engine do its actual work.", start: 891.08, end: 899.06),
                ReadAlongSentence(text: "You cannot get a multi-decade technological tailwind for free.", start: 899.56, end: 902.76),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Getting wealthy is glamorous; staying wealthy is agonizingly dull.", start: 908.08, end: 911.46),
                ReadAlongSentence(text: "The financial world glorifies the ascent.", start: 912.08, end: 914.16),
                ReadAlongSentence(text: "We obsess over the visionaries who see what no one else sees, the risk-takers who put everything on the line, and the bold optimists who look at a skeptical market and confidently declare, \"I am right, and everyone else is wrong.\"", start: 914.7, end: 926.56),
                ReadAlongSentence(text: "Getting money absolutely demands this aggressive, forward-leaning posture.", start: 927.74, end: 931.4),
                ReadAlongSentence(text: "You must be optimistic enough to believe that the future will be larger and more profitable than the past.", start: 932.12, end: 936.92),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But here is the brutal friction that shatters most portfolios: the very psychological traits required to make money are the exact traits that will mathematically guarantee you lose it.", start: 937.38, end: 945.82),
                ReadAlongSentence(text: "People fail because they treat wealth generation and wealth preservation as the exact same discipline.", start: 946.44, end: 951.62),
                ReadAlongSentence(text: "They are not just different skills; they are polar opposites.", start: 952.16, end: 954.96),
                ReadAlongSentence(text: "To keep your wealth, you must undergo a complete psychological inversion.", start: 955.52, end: 959.32),
                ReadAlongSentence(text: "You have to trade your visionary optimism for a creeping, constant paranoia.", start: 960.12, end: 965.32),
                ReadAlongSentence(text: "You must assume that your past success was largely a byproduct of a temporary tailwind, and that tomorrow's market is actively conspiring to take it all back.", start: 966.12, end: 975.18),
                ReadAlongSentence(text: "When you refuse to shift gears—when you keep your foot slammed on the accelerator of optimism after you have already won the race—you eventually drive your portfolio straight off a cliff.", start: 975.94, end: 985.21),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Ghost of Jesse Livermore and the Mechanics of Survival", start: 985.88, end: 988.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illustrates this catastrophic failure to shift gears through the haunting story of Jesse Livermore.", start: 989.33, end: 994.4),
                ReadAlongSentence(text: "In the early 20th century, Livermore was arguably the greatest stock trader alive.", start: 995.04, end: 999.09),
                ReadAlongSentence(text: "When the catastrophic market crash of 1929 hit, wiping out a generation of wealth and plunging the nation into the Great Depression, Livermore’s wife met him at the door in tears, sure they were ruined like everyone else they knew.", start: 999.29, end: 1011.61),
                ReadAlongSentence(text: "But Livermore returned home with unbelievable news: he had aggressively shorted the market.", start: 1011.83, end: 1016.03),
                ReadAlongSentence(text: "While the world burned, Livermore made the modern equivalent of over three billion dollars in a single day.", start: 1016.43, end: 1022.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He had achieved the ultimate financial victory.", start: 1022.58, end: 1024.62),
                ReadAlongSentence(text: "He was invincible.", start: 1025.16, end: 1026.28),
                ReadAlongSentence(text: "But Livermore could not turn off the risk-taking engine that made him a billionaire.", start: 1026.88, end: 1030.46),
                ReadAlongSentence(text: "He kept placing massive, highly leveraged, wildly optimistic bets on the market, assuming his own genius was a permanent shield.", start: 1031.0, end: 1038.0),
                ReadAlongSentence(text: "He lacked the paranoia required to protect what he had built.", start: 1038.72, end: 1041.52),
                ReadAlongSentence(text: "Four years later, Livermore had lost absolutely everything, culminating in tragedy.", start: 1042.34, end: 1047.04),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This story perfectly highlights the author’s concept of \"Room for Error,\" often called the margin of safety.", start: 1047.8, end: 1053.18),
                ReadAlongSentence(text: "Room for error is the unspoken, unglamorous secret of the world's most enduring investors.", start: 1053.86, end: 1058.96),
                ReadAlongSentence(text: "It is the understanding that your predictive models will eventually be wrong.", start: 1061.58, end: 1065.26),
                ReadAlongSentence(text: "If your financial plan requires the market to perform exactly as you predicted in order for you to survive, you are playing Russian roulette.", start: 1066.06, end: 1073.36),
                ReadAlongSentence(text: "Building an unbreakable defense means engineering a life and a portfolio that can endure a reality where your assumptions are completely shattered.", start: 1073.7, end: 1081.04),
                ReadAlongSentence(text: "It is the realization that survival is not just one of the strategies; survival is the only foundation upon which compounding can actually work.", start: 1081.82, end: 1089.32),
                ReadAlongSentence(text: "If you are forced out of the game during a downturn, your past brilliance is entirely erased.", start: 1089.82, end: 1094.42),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Surviving the Algorithmic Meat Grinder", start: 1095.02, end: 1097.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Fast forward to our current reality.", start: 1097.6, end: 1099.06),
                ReadAlongSentence(text: "The velocity of money and the sheer speed of information have violently accelerated.", start: 1099.6, end: 1103.86),
                ReadAlongSentence(text: "We are navigating an era of unprecedented leverage and hyperspeed narrative-driven markets.", start: 1104.3, end: 1109.1),
                ReadAlongSentence(text: "Consider the billions of dollars currently flowing into AI infrastructure and massive data centers, the wild swings of clean energy ETFs reacting to a single regulatory rumor, or the chaotic, 24/7 global casino of cryptocurrency.", start: 1109.88, end: 1123.56),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In this hyper-connected environment, the illusion of safety is a dangerous and intoxicating trap.", start: 1124.12, end: 1130.04),
                ReadAlongSentence(text: "People build complex, highly optimized portfolios that work flawlessly—right up until a sudden geopolitical trade war severs a critical semiconductor supply chain, or an unforeseen algorithmic shift triggers a cascading flash crash across the network.", start: 1130.52, end: 1144.62),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, having room for error isn't just about keeping a percentage of your portfolio in cash.", start: 1145.34, end: 1150.1),
                ReadAlongSentence(text: "It is about structural, psychological defense.", start: 1150.7, end: 1153.66),
                ReadAlongSentence(text: "It means asking yourself what happens if the remote work trend completely reverses, commercial real estate collapses, and the specific tech sector you are heavily exposed to experiences a decade-long winter.", start: 1154.52, end: 1164.98),
                ReadAlongSentence(text: "A modern margin of safety means recognizing that the unprecedented will happen.", start: 1165.78, end: 1170.24),
                ReadAlongSentence(text: "If you have leveraged yourself to the absolute maximum to capture the upside of the current AI super-cycle, you have left yourself zero room for error.", start: 1170.54, end: 1178.52),
                ReadAlongSentence(text: "When the inevitable, unpredictable macro-shock arrives, that lack of a safety net will force you to liquidate your positions at the absolute worst time just to survive.", start: 1178.52, end: 1187.6),
                ReadAlongSentence(text: "You must be skeptical enough to build a massive financial moat today, precisely so you can afford to be optimistic about the decades to come.", start: 1188.08, end: 1194.06),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is a reality most people completely misunderstand about capital: we are conditioned to view money strictly as a medium of exchange for physical goods.", start: 1249.6, end: 1258.32),
                ReadAlongSentence(text: "You earn money to exchange it for a car, a house, a vacation, or a watch.", start: 1259.0, end: 1263.18),
                ReadAlongSentence(text: "The friction that traps almost every investor is the belief that if you are not actively spending your money on something tangible, that money is sitting idle and useless.", start: 1263.74, end: 1272.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Because of this, people only save with a specific purchase in mind.", start: 1272.92, end: 1276.42),
                ReadAlongSentence(text: "They save for a down payment.", start: 1276.94, end: 1278.24),
                ReadAlongSentence(text: "They save for a wedding.", start: 1278.66, end: 1279.74),
                ReadAlongSentence(text: "But when you only view money as a ticket to acquire things, you inevitably fall victim to lifestyle creep.", start: 1280.22, end: 1285.84),
                ReadAlongSentence(text: "The moment your income increases, your desires stretch to match it.", start: 1286.3, end: 1289.66),
                ReadAlongSentence(text: "You upgrade your apartment, you upgrade your car, and suddenly your new, massive income is entirely spoken for.", start: 1290.22, end: 1296.52),
                ReadAlongSentence(text: "You feel wealthy because you are surrounded by expensive items, but you are actually chained to a higher burn rate.", start: 1297.24, end: 1302.68),
                ReadAlongSentence(text: "You are forced to work harder, take on more stress, and answer to more people just to maintain the baseline.", start: 1303.3, end: 1308.66),
                ReadAlongSentence(text: "You have succeeded in acquiring money, but you have failed to acquire the one thing money is actually designed to buy.", start: 1309.12, end: 1315.2),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Highest Dividend", start: 1315.88, end: 1316.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author shatters this consumption mindset by revealing what he considers the single greatest intrinsic value of a dollar.", start: 1317.12, end: 1323.86),
                ReadAlongSentence(text: "He argues that the absolute highest dividend money can possibly pay is the ability to control your own time.", start: 1324.52, end: 1329.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "To illustrate this, the author points to a book by Karl Pillemer, who studies aging.", start: 1329.81, end: 1333.85),
                ReadAlongSentence(text: "He interviewed about a thousand older Americans about what they had learned in life.", start: 1333.85, end: 1337.73),
                ReadAlongSentence(text: "Not one of them said the secret to happiness was working hard to earn money and buy things.", start: 1337.73, end: 1342.53),
                ReadAlongSentence(text: "None of them cared about the size of their former houses or the prestige of their titles.", start: 1342.86, end: 1346.6),
                ReadAlongSentence(text: "The overwhelmingly common denominator for happiness was having quality time, strong relationships, and the autonomy to dictate their own schedules.", start: 1347.36, end: 1354.58),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author explains that the most powerful form of saving is saving for absolutely nothing at all.", start: 1355.2, end: 1360.12),
                ReadAlongSentence(text: "You do not need a specific reason to save.", start: 1360.44, end: 1362.46),
                ReadAlongSentence(text: "When you save without a goal, you are no longer saving to buy a product; you are saving to buy options.", start: 1363.2, end: 1368.46),
                ReadAlongSentence(text: "You are purchasing a hedge against life's inevitable unpredictability.", start: 1369.24, end: 1372.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Every unspent dollar in your bank account represents a tiny piece of your future that you own outright.", start: 1372.78, end: 1377.74),
                ReadAlongSentence(text: "It represents the ability to take a lower-paying job that you actually love, the ability to walk away from a toxic boss, or the ability to take a six-month sabbatical without your life falling apart.", start: 1378.24, end: 1389.61),
                ReadAlongSentence(text: "True wealth is waking up in the morning and saying, \"I can do whatever I want today.\"", start: 1390.17, end: 1393.97),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Digital Sweatshop", start: 1394.71, end: 1395.69),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s translate this into the hyper-accelerated modern era.", start: 1396.23, end: 1399.03),
                ReadAlongSentence(text: "Look around at the current boom in tech, remote work, and the frantic race to capitalize on artificial intelligence.", start: 1399.81, end: 1405.21),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "We now have a generation of highly paid \"digital nomads\" and tech executives making staggering amounts of money.", start: 1405.83, end: 1411.85),
                ReadAlongSentence(text: "But look closely at their lives.", start: 1412.31, end: 1413.75),
                ReadAlongSentence(text: "A remote worker might be pulling in $300,000 a year, but if they are terrified of being replaced by the latest generative AI model, and are chained to their Slack notifications 24/7 to prove their productivity, they are not free.", start: 1414.43, end: 1425.95),
                ReadAlongSentence(text: "They have a massive income, but they are living in a digital sweatshop.", start: 1426.73, end: 1430.13),
                ReadAlongSentence(text: "They have zero autonomy over their Tuesday afternoon.", start: 1430.61, end: 1433.09),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Conversely, consider someone who built a modest, unglamorous portfolio—perhaps a steady accumulation of basic index funds or stable tech mainstays—but purposely kept their living expenses incredibly low.", start: 1433.63, end: 1445.07),
                ReadAlongSentence(text: "They don't have the income to charter a private jet, but they have accumulated enough unspent capital to insulate themselves from the AI panic.", start: 1445.79, end: 1452.87),
                ReadAlongSentence(text: "If their industry shifts or a global pandemic reshapes the economy, they don't have to scramble.", start: 1453.43, end: 1458.05),
                ReadAlongSentence(text: "They have the flexibility to pause, pivot, and retrain at their own pace.", start: 1458.71, end: 1462.71),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In today's world, where algorithms can execute trades in milliseconds and remote work blurs the line between the office and the bedroom, your time is under constant siege.", start: 1463.19, end: 1472.17),
                ReadAlongSentence(text: "If you are using your portfolio just to fund a more expensive lifestyle, you are missing his point.", start: 1472.83, end: 1477.55),
                ReadAlongSentence(text: "You should be using your portfolio to buy yourself out of the modern grind.", start: 1477.99, end: 1481.05),
                ReadAlongSentence(text: "Your wealth is measured not by what you can purchase, but by how many months you can truly \"live\" without asking anyone for permission!", start: 1481.73, end: 1488.77),
            ]),
        ]
        cores[7] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is a psychological trap that almost everyone falls into: we rely on visual cues to measure success.", start: 1494.51, end: 1500.25),
                ReadAlongSentence(text: "If you want to know if someone is physically fit, you look at them.", start: 1500.97, end: 1504.54),
                ReadAlongSentence(text: "If you want to know if someone is a good public speaker, you listen to them.", start: 1505.08, end: 1508.04),
                ReadAlongSentence(text: "So, logically, if you want to know if someone is doing well financially, you look at their lifestyle.", start: 1508.76, end: 1513.56),
                ReadAlongSentence(text: "You look at the car they drive, the zip code they live in, and the photos they post.", start: 1513.98, end: 1517.86),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The friction arises because this logic is entirely backwards when it comes to finance.", start: 1518.28, end: 1522.84),
                ReadAlongSentence(text: "The only definitive thing you know about someone driving a $100,000 car is that they have $100,000 less in the bank than they did yesterday—or worse, they are drowning in $100,000 of debt.", start: 1523.38, end: 1532.56),
                ReadAlongSentence(text: "People completely fail at building long-term security because they are trying to emulate the spending patterns of the rich, completely misunderstanding that true wealth is exactly what you cannot see.", start: 1532.96, end: 1543.86),
                ReadAlongSentence(text: "When you use your money to signal to the world how much money you have, you are actively destroying the very thing you are trying to display.", start: 1544.64, end: 1550.8),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Price of the Unbought", start: 1551.52, end: 1552.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author delivers a masterclass on this distinction by brutally separating two words society uses interchangeably: \"Rich\" and \"Wealthy.\"", start: 1553.1, end: 1560.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Rich is a current income.", start: 1561.4, end: 1562.8),
                ReadAlongSentence(text: "It is highly visible.", start: 1563.22, end: 1564.14),
                ReadAlongSentence(text: "Even someone drowning in debt can be \"rich\" if their monthly cash flow is high enough to cover the interest payments on their massive mansion and sports car.", start: 1564.64, end: 1572.34),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Wealth, however, is hidden.", start: 1573.02, end: 1574.5),
                ReadAlongSentence(text: "Wealth is the income not spent.", start: 1575.16, end: 1576.88),
                ReadAlongSentence(text: "The author tells the story of the singer Rihanna, who nearly went bankrupt and sued her financial advisor.", start: 1577.46, end: 1582.58),
                ReadAlongSentence(text: "The advisor’s defense was a profound, almost sarcastic truth: \"Was it really necessary to tell her that if you spend money on things, you will end up with the things and not the money?\"", start: 1583.28, end: 1591.88),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author confesses that his own personal financial strategy isn't about maximizing every single yield or driving a spectacular car.", start: 1592.66, end: 1600.22),
                ReadAlongSentence(text: "He and his family purposefully live a quiet, unglamorous lifestyle with a massive savings rate.", start: 1600.9, end: 1606.06),
                ReadAlongSentence(text: "Why?", start: 1606.6, end: 1606.88),
                ReadAlongSentence(text: "Because wealth is the luxury car not purchased.", start: 1607.46, end: 1610.32),
                ReadAlongSentence(text: "It is the big diamond ring not bought.", start: 1610.76, end: 1612.64),
                ReadAlongSentence(text: "It is the first-class upgrade declined.", start: 1613.14, end: 1615.0),
                ReadAlongSentence(text: "Wealth is financial assets that have not yet been converted into the stuff you see.", start: 1615.68, end: 1619.53),
                ReadAlongSentence(text: "It is a quiet, hidden ledger of options, flexibility, and unspent potential.", start: 1620.29, end: 1624.81),
                ReadAlongSentence(text: "If you cannot embrace the agonizingly boring act of leaving money alone, you will never build wealth; you will only ever build a facade.", start: 1625.48, end: 1632.47),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Digital Flex Economy", start: 1633.07, end: 1634.47),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s pull this into the hyper-visible reality of the present moment.", start: 1635.21, end: 1638.81),
                ReadAlongSentence(text: "The pressure to look rich has exponentially mutated.", start: 1639.47, end: 1642.11),
                ReadAlongSentence(text: "It is no longer just the guy in your neighborhood showing off a new lawnmower; it is a global, 24/7 digital colosseum.", start: 1642.65, end: 1649.33),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Look at the modern crypto ecosystem, or the explosive wealth narratives surrounding early AI infrastructure investments.", start: 1649.85, end: 1655.91),
                ReadAlongSentence(text: "Every single day, you are bombarded with screenshots of massive decentralized wallet balances, tech founders flashing their lavish remote-work setups in Bali, or traders showcasing massive overnight gains from an obscure Data Center REIT.", start: 1656.73, end: 1669.43),
                ReadAlongSentence(text: "This is the modern flex.", start: 1670.21, end: 1671.69),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But remember the rule of the unseen: you are only seeing the highlight reel.", start: 1672.21, end: 1675.79),
                ReadAlongSentence(text: "What that viral screenshot does not show you is the crippling margin debt holding that portfolio together.", start: 1676.21, end: 1681.47),
                ReadAlongSentence(text: "It does not show you the catastrophic tax liability waiting at the end of the year.", start: 1682.27, end: 1685.69),
                ReadAlongSentence(text: "It does not show you the insomnia.", start: 1686.19, end: 1687.49),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In an era where everyone can instantly broadcast their perceived success, the desire to convert your unspent capital into visible status is overwhelming.", start: 1688.19, end: 1695.57),
                ReadAlongSentence(text: "If you acquire a solid, life-changing return from a clean energy ETF, your ego will scream at you to immediately upgrade your lifestyle so the world knows you succeeded.", start: 1696.23, end: 1705.59),
                ReadAlongSentence(text: "You have to fight this modern instinct with everything you have.", start: 1706.13, end: 1708.69),
                ReadAlongSentence(text: "The ultimate flex in today's digital economy is having an unassailable, deeply secure financial foundation that absolutely no one on the internet knows about.", start: 1709.25, end: 1718.07),
                ReadAlongSentence(text: "True wealth is silent.", start: 1718.85, end: 1720.61),
            ]),
        ]
        cores[8] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the most dangerous assumption embedded in modern finance: the belief that the past is a perfect blueprint for the future.", start: 1727.47, end: 1734.82),
                ReadAlongSentence(text: "We are conditioned to treat financial history like a hard science.", start: 1735.56, end: 1738.21),
                ReadAlongSentence(text: "We look at past recessions, past technological revolutions, and past market crashes, and we build elaborate, hyper-detailed models to predict exactly what will happen next.", start: 1738.56, end: 1747.91),
                ReadAlongSentence(text: "The friction that destroys so many portfolios is the misplaced confidence that if you just study enough historical data, you can eliminate uncertainty.", start: 1748.45, end: 1756.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But people fail because they are studying a world that no longer exists.", start: 1756.96, end: 1760.62),
                ReadAlongSentence(text: "They build highly rigid, decades-long financial plans assuming two things will remain absolutely static: the macroeconomic environment, and their own personal desires.", start: 1761.06, end: 1771.16),
                ReadAlongSentence(text: "Both of these assumptions are fatal.", start: 1771.92, end: 1773.4),
                ReadAlongSentence(text: "When you lock yourself into a rigid, mathematically optimized master plan, you are completely defenseless when the world inevitably does something it has never done before.", start: 1774.04, end: 1782.22),
                ReadAlongSentence(text: "Even worse, you are trapped when you wake up a decade later and realize the person you are today no longer wants the things the person you were ten years ago was saving for.", start: 1782.86, end: 1792.14),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Prophet’s Fallacy and the Stranger in the Mirror", start: 1792.86, end: 1794.8),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author dismantles this rigid thinking by exposing two profound psychological blind spots.", start: 1795.22, end: 1800.84),
                ReadAlongSentence(text: "First, he addresses the illusion of history.", start: 1801.64, end: 1803.5),
                ReadAlongSentence(text: "Economic history is not a map of the future; it is a study of unprecedented, unpredictable surprises.", start: 1803.92, end: 1809.9),
                ReadAlongSentence(text: "Think about the most consequential economic events of the last century—the Great Depression, World War II, the dot-com bubble, or the 2008 financial crisis.", start: 1810.4, end: 1819.14),
                ReadAlongSentence(text: "None of these events were historically precedented when they occurred.", start: 1819.86, end: 1822.72),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If you only use history as a guide to the future, you act like a prophet who is only looking in the rearview mirror.", start: 1823.16, end: 1828.68),
                ReadAlongSentence(text: "You will successfully predict the previous crisis, but you will be completely blindsided by the next one, because the next crisis will look entirely different.", start: 1829.18, end: 1837.66),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author then pairs this with a brilliant concept from psychology: the \"End of History Illusion.\"", start: 1838.38, end: 1843.08),
                ReadAlongSentence(text: "If you look back at who you were ten years ago, you will easily recognize how drastically your goals, personality, and priorities have changed.", start: 1844.0, end: 1850.86),
                ReadAlongSentence(text: "However, when we look forward, we suffer from a massive failure of imagination.", start: 1851.62, end: 1856.16),
                ReadAlongSentence(text: "We almost always assume that who we are today is the finished product.", start: 1856.94, end: 1860.68),
                ReadAlongSentence(text: "We assume our current career ambitions, risk tolerance, and lifestyle desires will remain permanently fixed until we retire.", start: 1861.44, end: 1867.44),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This illusion leads to catastrophic financial rigidity.", start: 1868.14, end: 1870.72),
                ReadAlongSentence(text: "A young professional might commit to an extreme, punishing frugality strategy to retire at thirty-five, only to realize at thirty-five that they actually love their work and want the capital to start a massive business instead.", start: 1872.86, end: 1883.85),
                ReadAlongSentence(text: "The author warns that because you cannot predict the global economy, and you cannot even predict your own future personality, avoiding extreme financial commitments is the only way to survive.", start: 1884.46, end: 1893.05),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The AI Event Horizon and the Shifting Self", start: 1893.64, end: 1895.92),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s translate this into the hyper-volatile reality you are navigating right now.", start: 1896.46, end: 1900.21),
                ReadAlongSentence(text: "Look at the explosion of generative AI, the staggering energy demands of modern Data Centers, and the sudden, decentralized architecture of Crypto.", start: 1900.67, end: 1908.19),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If you try to map the current AI infrastructure super-cycle perfectly onto the 1990s internet boom, you will get crushed.", start: 1909.05, end: 1915.29),
                ReadAlongSentence(text: "The 1990s did not feature the same complex, interwoven geopolitical supply chains, immediate remote-work workforce distributions, or the instantaneous, algorithmic capital flight we see today.", start: 1915.95, end: 1927.15),
                ReadAlongSentence(text: "We are living in an era where an unexpected trade war over a tiny semiconductor component can freeze an entire global sector overnight.", start: 1927.97, end: 1934.35),
                ReadAlongSentence(text: "The world is writing new rules in real-time.", start: 1934.93, end: 1937.55),
                ReadAlongSentence(text: "History cannot save you here.", start: 1938.01, end: 1939.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "More importantly, your relationship to this new economy will evolve.", start: 1940.39, end: 1943.49),
                ReadAlongSentence(text: "Right now, you might have a high-risk tolerance.", start: 1944.15, end: 1946.41),
                ReadAlongSentence(text: "You might be perfectly content concentrating your capital into volatile tech ETFs, fully willing to endure brutal 30% swings.", start: 1946.93, end: 1953.71),
                ReadAlongSentence(text: "But what happens in seven years if you have a family, or decide to move across the country, or suddenly discover a passion for a totally different, lower-paying industry?", start: 1954.11, end: 1962.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If your financial architecture is so rigid that it only works if you remain an aggressive, risk-hungry tech investor forever, you are building a prison.", start: 1962.59, end: 1971.83),
                ReadAlongSentence(text: "True financial mastery in the modern era requires extreme adaptability.", start: 1972.43, end: 1976.73),
                ReadAlongSentence(text: "You have to build a system that leaves room for the global economy to shock you, and leaves room for you to shock yourself.", start: 1977.29, end: 1983.49),
                ReadAlongSentence(text: "You must refuse to become a prisoner to your own past predictions.", start: 1984.09, end: 1987.33),
            ]),
        ]
        cores[9] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the invisible trapdoor in the financial world: assuming everyone on the field is playing the exact same sport.", start: 2025.03, end: 2031.1),
                ReadAlongSentence(text: "Most people fail at wealth creation because they suffer from financial identity theft.", start: 2031.78, end: 2036.12),
                ReadAlongSentence(text: "They watch a stranger double their net worth in three weeks and immediately feel a sickening wave of FOMO.", start: 2037.3, end: 2042.58),
                ReadAlongSentence(text: "They assume, subconsciously, that the stranger’s victory is their own missed opportunity.", start: 2043.18, end: 2047.74),
                ReadAlongSentence(text: "But this is an illusion.", start: 2048.54, end: 2049.44),
                ReadAlongSentence(text: "The friction arises when you take a financial cue from someone who has radically different risk tolerances, goals, and time horizons than you do.", start: 2049.82, end: 2057.34),
                ReadAlongSentence(text: "You wouldn't watch a marathon runner sprinting the final 100 yards and decide to adopt that pace for the first mile of your own race.", start: 2057.86, end: 2064.64),
                ReadAlongSentence(text: "Yet, in the markets, everyday people constantly mimic the moves of institutional sprinters, completely forgetting they are supposed to be running a marathon.", start: 2065.44, end: 2073.42),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Tale of Two Bubbles", start: 2074.14, end: 2075.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author tells the story of the late 1990s Dot-Com bubble to illustrate this exact psychological blind spot.", start: 2075.54, end: 2082.42),
                ReadAlongSentence(text: "Why did otherwise rational, educated people pay utterly unjustifiable prices for internet companies with zero revenue?", start: 2083.2, end: 2090.22),
                ReadAlongSentence(text: "The common narrative is that people just lost their minds to greed.", start: 2090.64, end: 2093.34),
                ReadAlongSentence(text: "But the author argues something much more nuanced: the prices actually made perfect sense for the people setting them—the day traders.", start: 2093.88, end: 2100.44),
                ReadAlongSentence(text: "If a momentum trader acquires a tech stock at $60 with the sole intention of flipping it by lunchtime for $61, they don't care about cash flow, fundamentals, or a ten-year valuation.", start: 2101.3, end: 2110.66),
                ReadAlongSentence(text: "For their specific, short-term game, the price is entirely rational.", start: 2111.34, end: 2114.36),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The disaster strikes when a long-term investor, looking to fund a retirement two decades away, sees the day trader's momentum and copies the move.", start: 2115.06, end: 2122.76),
                ReadAlongSentence(text: "The long-term investor is operating under the delusion that the short-term trader knows something they don't.", start: 2123.38, end: 2127.98),
                ReadAlongSentence(text: "They take their cues from someone playing a fundamentally different game, and when the bubble bursts, the long-term player is left clutching the ashes while the day trader has long since moved on.", start: 2128.56, end: 2137.49),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The AI Illusion", start: 2138.2, end: 2139.28),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, this trap is infinitely more dangerous because the noise is deafening.", start: 2139.74, end: 2143.85),
                ReadAlongSentence(text: "We no longer just have day traders; we have high-frequency trading networks, deep learning models, and massive institutional capital dictating market momentum.", start: 2144.49, end: 2152.61),
                ReadAlongSentence(text: "Consider the current explosion in artificial intelligence and the massive capital flowing into data centers and semiconductor infrastructure.", start: 2153.29, end: 2159.57),
                ReadAlongSentence(text: "When a quantitative fund deploys a complex deep learning LSTM network or uses cluster analysis to detect micro-anomalies in tech valuations, that machine is optimizing for a game measured in days, hours, or even milliseconds.", start: 2160.05, end: 2172.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If an everyday investor opens an interface, sees a massive price spike driven by those algorithmic maneuvers, and decides to jump in for their 30-year portfolio, they are committing the ultimate unforced error.", start: 2172.75, end: 2182.79),
                ReadAlongSentence(text: "They are copying the homework of an entity that is solving an entirely different equation.", start: 2183.43, end: 2187.77),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The same applies to the rapid rotations into clean energy ETFs or reacting to geopolitical trade-war rumors.", start: 2188.35, end: 2194.75),
                ReadAlongSentence(text: "The headlines will scream about massive daily gains or steep drops, but those headlines never disclose the time horizon of the people taking the profits or cutting their losses.", start: 2195.33, end: 2204.25),
                ReadAlongSentence(text: "If you are building wealth for a decade from now, the daily noise of someone optimizing for tomorrow's closing bell is worse than useless to you—it is actively destructive.", start: 2204.93, end: 2213.99),
                ReadAlongSentence(text: "True financial clarity comes from writing down exactly what game you are playing, and then putting blinders on.", start: 2214.59, end: 2219.03),
                ReadAlongSentence(text: "You have to clearly define your own financial identity and ruthlessly ignore the noise from everyone else.", start: 2219.69, end: 2224.89),
            ]),
        ]
        cores[10] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Sit in any busy coffee shop, open up your laptop, and scroll through the day's financial headlines.", start: 2232.91, end: 2238.18),
                ReadAlongSentence(text: "Notice how the articles predicting a catastrophic market collapse are always written by people who sound like absolute geniuses.", start: 2238.97, end: 2246.09),
                ReadAlongSentence(text: "They use complex macroeconomic jargon, cite geopolitical trade wars, and weave intricate data models to prove that the sky is falling.", start: 2246.68, end: 2254.24),
                ReadAlongSentence(text: "In contrast, the person quietly saying, \"I think the market will probably be higher in ten years,\" sounds like a naive amateur.", start: 2254.66, end: 2261.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is the friction that destroys most portfolios.", start: 2262.1, end: 2264.6),
                ReadAlongSentence(text: "We are biologically wired to treat pessimism as an intellectual flex.", start: 2265.48, end: 2269.0),
                ReadAlongSentence(text: "Evolution taught our ancestors that treating a rustle in the bushes as a deadly predator kept them alive, while assuming it was just the wind got them killed.", start: 2269.96, end: 2278.12),
                ReadAlongSentence(text: "In the financial world, pessimism sounds like someone desperately trying to save your life.", start: 2278.9, end: 2283.02),
                ReadAlongSentence(text: "Optimism sounds like a cheap, oblivious sales pitch.", start: 2283.54, end: 2285.9),
                ReadAlongSentence(text: "The reason most people fail at long-term wealth creation is that they let the intellectual seduction of pessimism talk them out of the mathematical reality of human progress.", start: 2286.6, end: 2295.4),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Adaptation Blindspot", start: 2296.0, end: 2297.44),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author highlights a fatal flaw in pessimistic forecasting: it assumes human beings just stand still and blindly take the punishment.", start: 2297.78, end: 2304.64),
                ReadAlongSentence(text: "When experts predict a crisis, they almost always draw a straight, downward line from today's problem directly into the future.", start: 2305.02, end: 2311.76),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "What they consistently fail to model is human adaptation.", start: 2312.44, end: 2316.0),
                ReadAlongSentence(text: "The author points out the profound pessimism that follows major economic crashes or resource shortages.", start: 2316.62, end: 2321.6),
                ReadAlongSentence(text: "Consider the early 2000s, when the smartest people in the room mathematically \"proved\" we had reached peak oil production and global economies would soon grind to a halt.", start: 2322.1, end: 2331.64),
                ReadAlongSentence(text: "What the pessimists didn't calculate was that the looming threat of running out of oil created a massive, urgent financial incentive to invent horizontal drilling and fracking.", start: 2332.4, end: 2341.0),
                ReadAlongSentence(text: "The problem itself funded the solution.", start: 2341.72, end: 2344.0),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Optimism isn't the delusional belief that everything will be perfect, that crashes won't happen, or that you won't lose money in the short term.", start: 2344.82, end: 2351.04),
                ReadAlongSentence(text: "True financial optimism is the baseline belief that the odds of a good outcome are in your favor over time, because human beings are incredibly efficient at solving problems when their backs are against the wall.", start: 2351.8, end: 2361.8),
                ReadAlongSentence(text: "Pessimists extrapolate the disaster; optimists bank on the response.", start: 2362.24, end: 2366.68),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Cortisol Economy", start: 2367.14, end: 2368.36),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, this biological glitch is being ruthlessly exploited.", start: 2368.8, end: 2372.45),
                ReadAlongSentence(text: "You are not just fighting your own evolutionary wiring; you are fighting algorithms explicitly designed to monetize your anxiety.", start: 2373.19, end: 2379.89),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the current narrative around the technology sector.", start: 2380.69, end: 2382.95),
                ReadAlongSentence(text: "On any given day, you can find brilliantly articulated, data-backed reports explaining why the artificial intelligence infrastructure build-out is a massive, unsustainable bubble.", start: 2383.45, end: 2391.99),
                ReadAlongSentence(text: "You will read deeply researched white papers on how data center energy consumption will collapse the power grid, or how international trade wars will permanently sever the semiconductor supply chain.", start: 2392.43, end: 2401.65),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "These arguments sound incredibly urgent, smart, and terrifying.", start: 2402.39, end: 2406.17),
                ReadAlongSentence(text: "But they entirely discount the invisible army of engineers and entrepreneurs currently working 80-hour weeks to optimize GPU efficiency, pioneer next-generation cooling systems, and build resilient, localized supply chains.", start: 2406.83, end: 2419.23),
                ReadAlongSentence(text: "The media will amplify the looming disaster of an AI bottleneck because panic drives clicks and engagement.", start: 2419.85, end: 2425.75),
                ReadAlongSentence(text: "But betting on that doom means betting against thousands of incredibly smart people who are incentivized by billions of dollars to solve that exact bottleneck.", start: 2426.33, end: 2433.61),
                ReadAlongSentence(text: "History shows that betting against human ingenuity is a terrible long-term strategy.", start: 2434.09, end: 2438.49),
                ReadAlongSentence(text: "The smart money knows that pessimism is for the headlines, but optimism is for the portfolio.", start: 2439.33, end: 2444.43),
            ]),
        ]
        cores[11] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Look at the current state of the global market.", start: 2472.43, end: 2474.07),
                ReadAlongSentence(text: "We are navigating an era of unprecedented chaos—shifting interest rates, volatile geopolitical trade wars, and entire industries being upended overnight by new technologies.", start: 2474.87, end: 2484.71),
                ReadAlongSentence(text: "In the middle of this storm, human beings are desperate for a map.", start: 2485.59, end: 2488.33),
                ReadAlongSentence(text: "We crave a predictable world, one where a simple, guaranteed formula leads directly to financial freedom.", start: 2489.03, end: 2494.65),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This craving is the invisible friction that destroys so many portfolios.", start: 2495.41, end: 2499.53),
                ReadAlongSentence(text: "When you desperately need an outcome to be true—because you feel behind on retirement, because inflation is eating your savings, or because you just want to escape the 9-to-5 grind—your brain stops processing cold, hard data.", start: 2500.15, end: 2511.93),
                ReadAlongSentence(text: "Instead, it starts hunting for a comforting narrative.", start: 2512.78, end: 2515.7),
                ReadAlongSentence(text: "Most people fail at investing not because they lack intelligence, but because they are easily seduced by storytellers who promise them exactly what they want to hear.", start: 2516.11, end: 2523.98),
                ReadAlongSentence(text: "They want a predictable universe so badly that they willingly accept financial fictions.", start: 2524.62, end: 2529.24),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Hallucination of the Oasis", start: 2529.58, end: 2531.32),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author highlights a profound psychological vulnerability: the more you want something to be true, the more likely you are to overestimate the odds of it actually being true.", start: 2531.98, end: 2540.62),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Think of a wanderer lost in the desert.", start: 2541.34, end: 2542.96),
                ReadAlongSentence(text: "When a person is dying of thirst, they don't just hope there is a lake over the next sand dune; their brain actually fabricates a mirage.", start: 2543.44, end: 2549.84),
                ReadAlongSentence(text: "They hallucinate an oasis because their body desperately needs water to survive.", start: 2550.6, end: 2554.22),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The exact same psychological mechanism operates in finance.", start: 2554.88, end: 2558.2),
                ReadAlongSentence(text: "If a person is 55 years old, severely underfunded for retirement, and terrified of running out of money, they are wandering in a financial desert.", start: 2558.68, end: 2566.76),
                ReadAlongSentence(text: "When a charismatic fund manager or a loud internet guru pitches them a revolutionary new strategy guaranteeing a 20% annual return, the investor doesn't look at the math.", start: 2567.4, end: 2576.78),
                ReadAlongSentence(text: "They don't audit the historical failure rate of such promises.", start: 2577.4, end: 2579.76),
                ReadAlongSentence(text: "They look at the pitch and see an oasis.", start: 2580.18, end: 2582.56),
                ReadAlongSentence(text: "They believe the story because the alternative—that they have to work for ten more years and drastically cut their standard of living—is too painful to accept.", start: 2583.32, end: 2591.36),
                ReadAlongSentence(text: "The narrative acts as an anesthetic against reality.", start: 2592.08, end: 2594.42),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Inevitability Trap", start: 2594.88, end: 2595.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the financial deserts are crowded, and the mirages are incredibly sophisticated.", start: 2596.42, end: 2600.84),
                ReadAlongSentence(text: "We see this vividly in the massive narratives surrounding the Clean Energy transition and the Electric Vehicle (EV) revolution.", start: 2601.52, end: 2607.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The story being aggressively pushed is that a carbon-neutral world is an absolute, inevitable certainty.", start: 2608.54, end: 2614.12),
                ReadAlongSentence(text: "Therefore, the narrative suggests, investing in any solar manufacturer or new EV startup is a guaranteed, morally righteous path to generational wealth.", start: 2614.7, end: 2623.32),
                ReadAlongSentence(text: "The story feels so good.", start: 2623.74, end: 2625.4),
                ReadAlongSentence(text: "It feels like buying into the dawn of the automotive age in 1910.", start: 2625.84, end: 2629.06),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Because everyday investors desperately want to align their money with their morals—and get rich doing it—they willingly suspend their disbelief.", start: 2630.52, end: 2637.44),
                ReadAlongSentence(text: "They ignore the cold data: that manufacturing hardware is a brutally low-margin, capital-intensive business.", start: 2638.12, end: 2643.82),
                ReadAlongSentence(text: "They completely dismiss the historical reality that in massive industrial revolutions, the early pioneers usually go completely bankrupt fighting vicious price wars before the ultimate winners emerge.", start: 2644.28, end: 2656.09),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The fiction is that a necessary global transition automatically equals a profitable, risk-free investment for you.", start: 2656.82, end: 2663.13),
                ReadAlongSentence(text: "It doesn't.", start: 2663.85, end: 2664.35),
                ReadAlongSentence(text: "But when you desperately want to secure your financial future while feeling like you are saving the planet, the \"Green Super-Cycle\" becomes your oasis.", start: 2664.85, end: 2672.73),
                ReadAlongSentence(text: "You believe the hype not because the financial fundamentals support the valuation, but because you deeply need the story to be true.", start: 2673.63, end: 2679.77),
                ReadAlongSentence(text: "Protecting your portfolio means realizing that just because an industry changes the world, doesn't mean it will make you rich.", start: 2680.57, end: 2685.55),
            ]),
        ]
        cores[12] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Walk into any bookstore or log onto any financial forum, and you will immediately notice a common delusion: everyone is desperately searching for the \"master key.\"", start: 2742.57, end: 2751.25),
                ReadAlongSentence(text: "The current state of the global market is a chaotic swirl of conflicting data, and in response, a multi-billion-dollar industry has emerged to sell you the illusion of a single, mathematically perfect formula.", start: 2752.25, end: 2763.77),
                ReadAlongSentence(text: "The friction that destroys everyday investors is the quiet, nagging belief that if they are struggling, it is simply because they haven't discovered the right algorithm or the correct spreadsheet yet.", start: 2764.27, end: 2773.13),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But personal finance is not physics; there are no universal laws that apply equally to every single person.", start: 2773.77, end: 2779.45),
                ReadAlongSentence(text: "What works brilliantly for a billionaire hedge fund manager with a forty-year time horizon will completely bankrupt a thirty-year-old teacher saving for a down payment.", start: 2780.21, end: 2788.35),
                ReadAlongSentence(text: "The failure rate in personal wealth creation has very little to do with poor mathematics.", start: 2788.69, end: 2793.13),
                ReadAlongSentence(text: "It has everything to do with adopting a strategy that fundamentally clashes with your unique psychological makeup.", start: 2793.85, end: 2799.79),
                ReadAlongSentence(text: "You cannot borrow someone else's financial philosophy any more than you can borrow their personality.", start: 2800.59, end: 2804.75),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Sleep Test", start: 2805.27, end: 2806.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author tells a highly revealing story about his own personal finances to illustrate this exact point.", start: 2806.45, end: 2812.11),
                ReadAlongSentence(text: "If you were to ask a high-powered supercomputer to design an investment portfolio for a young, high-income financial writer, the machine would output a very specific set of instructions.", start: 2812.71, end: 2821.17),
                ReadAlongSentence(text: "It would tell him to heavily leverage cheap debt, maximize his risk profile in the markets, and optimize every single dollar for the highest possible yield.", start: 2821.93, end: 2829.17),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Instead, the author does the exact opposite.", start: 2829.83, end: 2832.11),
                ReadAlongSentence(text: "He owns his house outright, refusing to carry a mortgage, and he keeps an uncomfortably large portion of his net worth sitting quietly in a standard bank account as plain, boring cash.", start: 2832.53, end: 2842.25),
                ReadAlongSentence(text: "A purely rational economist would look at this and scream.", start: 2843.05, end: 2845.55),
                ReadAlongSentence(text: "They would point to the spreadsheets proving that the author is losing out on massive compound interest and allowing inflation to slowly eat away at his cash reserves.", start: 2846.33, end: 2854.41),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But the author argues that he is not trying to win a spreadsheet competition.", start: 2855.13, end: 2858.51),
                ReadAlongSentence(text: "He is trying to win the \"sleep test.\"", start: 2859.05, end: 2860.87),
                ReadAlongSentence(text: "His personal philosophy is not optimized for maximum financial returns; it is optimized for independence and total peace of mind.", start: 2861.51, end: 2868.43),
                ReadAlongSentence(text: "He knows his own psychology.", start: 2869.19, end: 2870.45),
                ReadAlongSentence(text: "He knows that if a market crash wiped out his portfolio while he was heavily in debt, he would panic.", start: 2871.07, end: 2875.49),
                ReadAlongSentence(text: "By paying off his house and holding cash, he has built a financial fortress that prevents him from ever being forced to make a desperate decision.", start: 2876.13, end: 2883.7),
                ReadAlongSentence(text: "He chose a strategy that is technically sub-optimal in a spreadsheet, but wildly successful in real life, because it allows his family to sleep soundly at night.", start: 2884.47, end: 2893.8),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Robotic Sky", start: 2894.82, end: 2895.72),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the pressure to abandon your peace of mind for the sake of optimization is louder and more aggressive than ever.", start: 2896.18, end: 2901.82),
                ReadAlongSentence(text: "Look at the bleeding edge of the market right now: the explosive emergence of autonomous robotics and the rapidly developing eVTOL (electric vertical takeoff and landing) sector.", start: 2902.34, end: 2911.5),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The narratives surrounding these technologies are intoxicating.", start: 2912.1, end: 2914.9),
                ReadAlongSentence(text: "Social media feeds are flooded with aggressively smart analysts screaming that if you aren’t heavily exposed to the robotic supply chain or the new aerial mobility infrastructure, you are mathematically dooming your future.", start: 2915.62, end: 2926.58),
                ReadAlongSentence(text: "They present compelling, undeniable data showing how these sectors will reshape global transportation and labor.", start: 2927.28, end: 2932.8),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But here is where you must apply the author's logic: if putting a massive chunk of your net worth into a pre-revenue flying car startup makes you check your phone fifty times a day in a cold sweat, it is the wrong strategy for you.", start: 2933.3, end: 2944.2),
                ReadAlongSentence(text: "It does not matter if the math is right.", start: 2944.84, end: 2946.5),
                ReadAlongSentence(text: "Even if that specific eVTOL company goes on to completely dominate the sky in 2035, the extreme volatility between now and then will shake you out.", start: 2946.88, end: 2955.3),
                ReadAlongSentence(text: "You cannot reap the rewards of a mathematical home run if your psychological threshold forces you to abandon the game during the third inning.", start: 2956.08, end: 2962.72),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Your financial philosophy must act as a titanium filter against the noise of the \"next big thing.\"", start: 2963.1, end: 2967.98),
                ReadAlongSentence(text: "True wealth management in the modern era is recognizing that a boring, conservative portfolio that you can stick with during a terrifying market crash will infinitely outperform a genius-level robotics portfolio that causes you to panic-exit at the exact wrong moment.", start: 2968.94, end: 2983.14),
                ReadAlongSentence(text: "You must define your own psychological breaking point and architect your entire financial life to ensure you never cross it.", start: 2983.76, end: 2989.8),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Final Words for the Book", start: 2990.36, end: 2991.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The Psychology of Money reveals the ultimate paradox of finance: the most complex systems in the world are governed by the simplest human emotions.", start: 2991.98, end: 2998.86),
                ReadAlongSentence(text: "Intelligence, pedigree, and access to sophisticated data algorithms cannot save you from your own ego, fear, or greed.", start: 2999.5, end: 3006.64),
                ReadAlongSentence(text: "True wealth is never measured by the car in your driveway or the notifications on your screen.", start: 3007.32, end: 3011.58),
                ReadAlongSentence(text: "It is measured by the invisible, quiet reality of waking up every single morning and knowing that you have total control over your own time.", start: 3012.0, end: 3019.42),
                ReadAlongSentence(text: "Master your psychology, respect the role of luck, build an unbreakable margin of safety, and you will achieve the only financial goal that actually matters: absolute freedom.", start: 3020.16, end: 3029.91),
            ]),
        ]
        books[3] = cores
        // Book 4
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Smart Money\" Myth", start: 7.52, end: 8.76),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Come closer.", start: 9.52, end: 10.26),
                ReadAlongSentence(text: "Let’s be honest about why you’re nervous.", start: 10.88, end: 12.72),
                ReadAlongSentence(text: "You think the game is rigged.", start: 13.66, end: 15.02),
                ReadAlongSentence(text: "You look at the guys in the glass towers with their Bloomberg terminals, high-frequency trading algorithms, and billion-dollar research budgets, and you feel like a minnow swimming with sharks.", start: 15.52, end: 25.56),
                ReadAlongSentence(text: "You assume that to win, you need to play their game.", start: 26.3, end: 29.08),
                ReadAlongSentence(text: "But that is exactly why most retail investors get slaughtered—they try to imitate the \"pros\" without realizing that the pros are actually handcuffed.", start: 29.66, end: 38.24),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Institutional Handcuffs", start: 38.74, end: 40.16),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch, the legend who ran the Magellan Fund, used to laugh about this.", start: 40.62, end: 44.37),
                ReadAlongSentence(text: "He described the unwritten rules that paralyze professional fund managers.", start: 44.7, end: 49.45),
                ReadAlongSentence(text: "Imagine a fund manager at a cocktail party.", start: 50.12, end: 52.19),
                ReadAlongSentence(text: "He explains that he can’t just buy a stock because it’s profitable; he has to buy what is \"acceptable.\"", start: 52.97, end: 58.63),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Lynch said there was an unwritten rule on Wall Street: you will never lose your job for losing your client's money in IBM.", start: 58.93, end: 66.34),
                ReadAlongSentence(text: "If a manager buys IBM and it tanks, his boss shrugs—everyone holds IBM.", start: 66.68, end: 72.02),
                ReadAlongSentence(text: "But if that same manager buys a small, obscure company like a donut chain or a motel franchise, and that tanks?", start: 72.86, end: 78.98),
                ReadAlongSentence(text: "He’s fired for gambling.", start: 79.42, end: 80.7),
                ReadAlongSentence(text: "By the time an institution is \"allowed\" to buy a high-growth stock, the company has usually been performing well for years.", start: 81.2, end: 87.8),
                ReadAlongSentence(text: "The \"Smart Money\" is actually the \"Late Money.\"", start: 88.38, end: 90.86),
                ReadAlongSentence(text: "They are forced to wait until the coast is clear, leaving the biggest gains on the table for the flexible amateur who saw the lines out the door three years earlier.", start: 91.6, end: 99.18),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The ETF Blindspot", start: 99.74, end: 101.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This dynamic is even more aggressive in the modern era.", start: 101.92, end: 104.58),
                ReadAlongSentence(text: "Today, the market is dominated by passive ETFs and Index Funds.", start: 105.3, end: 109.78),
                ReadAlongSentence(text: "These funds operate on rigid rules—they must buy the biggest companies (like Apple or NVIDIA) regardless of valuation, and they cannot touch companies below a certain market cap.", start: 110.32, end: 121.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Think about the early days of Zoom or specialized AI tools.", start: 122.14, end: 125.68),
                ReadAlongSentence(text: "You might use a new piece of software at work every day, loving how it solves a problem.", start: 126.24, end: 131.18),
                ReadAlongSentence(text: "Meanwhile, few Wall Street analysts cover it yet because it’s small, and the giant S&P 500 funds can’t buy it because it’s not in their index.", start: 131.45, end: 140.81),
                ReadAlongSentence(text: "This creates a massive inefficiency.", start: 141.08, end: 143.12),
                ReadAlongSentence(text: "While the algorithms are fighting over fractions of a penny on Tesla, you have free rein in the under-followed small-cap market.", start: 143.53, end: 150.73),
                ReadAlongSentence(text: "Your lack of a \"compliance department\" is your greatest competitive advantage.", start: 151.17, end: 155.05),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Casino Fallacy", start: 193.06, end: 194.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most people treat the stock market like a casino, hoping for a lucky spin, but panicking the moment the dealer takes a chip.", start: 194.78, end: 201.25),
                ReadAlongSentence(text: "They buy high because their neighbor made a killing, and sell low because the news anchor looked worried.", start: 202.16, end: 207.77),
                ReadAlongSentence(text: "They fail not because they lack intelligence or data, but because they lack stomach.", start: 208.47, end: 213.09),
                ReadAlongSentence(text: "They haven't asked themselves the only question that matters before opening a brokerage account: \"What will I do when—not if—my portfolio drops 50%?\"", start: 213.91, end: 221.73),
                ReadAlongSentence(text: "If you don't have an answer, you are already the market's prey.", start: 223.29, end: 226.19),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Stomach Over the Brain", start: 226.69, end: 228.19),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch calls this \"The Mirror Test.\"", start: 228.69, end: 230.95),
                ReadAlongSentence(text: "Before buying a single share, you must stand in front of a mirror and ask yourself three questions: \"Do I own a house?", start: 231.73, end: 238.49),
                ReadAlongSentence(text: "Do I need the money before I can get it back?", start: 239.13, end: 241.37),
                ReadAlongSentence(text: "Do I have the personal qualities that will bring me success?\"", start: 241.99, end: 244.99),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Lynch tells the story of the frantic calls he’d get during market crashes.", start: 245.57, end: 249.23),
                ReadAlongSentence(text: "Even when his fund, Magellan, was the best performing in the world, the average investor in his fund made far less than the fund itself.", start: 249.5, end: 257.5),
                ReadAlongSentence(text: "Why did that happen?", start: 257.5, end: 259.1),
                ReadAlongSentence(text: "Because they bought in when he was on the cover of a magazine and sold out the moment the market dipped.", start: 259.1, end: 264.34),
                ReadAlongSentence(text: "They treated the stock market like a savings account that pays 15% interest.", start: 264.79, end: 269.05),
                ReadAlongSentence(text: "It doesn't.", start: 269.51, end: 270.05),
                ReadAlongSentence(text: "He explains that the most important organ for investing isn't the brain; it's the stomach.", start: 270.77, end: 275.93),
                ReadAlongSentence(text: "If you are susceptible to selling everything in a panic because \"The Big One\" is coming, you should never buy a stock in the first place.", start: 276.67, end: 283.51),
                ReadAlongSentence(text: "You are better off in a money market fund than being right about a company but wrong about your own psychology.", start: 284.21, end: 289.39),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Gamification Trap", start: 289.89, end: 291.17),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This \"stomach\" problem has only intensified in the age of instant information and gamified trading apps.", start: 291.73, end: 298.45),
                ReadAlongSentence(text: "In Lynch's day, you had to call a broker to sell; that friction saved people from themselves.", start: 299.17, end: 304.42),
                ReadAlongSentence(text: "Today, you can liquidate your life savings from a notification on your watch while waiting for a latte.", start: 304.94, end: 310.0),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the \"Crypto crashes\" or the meme-stock frenzies.", start: 310.86, end: 314.02),
                ReadAlongSentence(text: "Investors with high conviction in the technology (like blockchain) often get flushed out by 80% drawdowns because they used leverage or money they needed for next month's rent.", start: 314.82, end: 324.96),
                ReadAlongSentence(text: "The volatility is the price of admission for the returns.", start: 325.8, end: 328.58),
                ReadAlongSentence(text: "If you are constantly checking your portfolio app, getting a dopamine hit when it's green and a cortisol spike when it's red, you are failing the Mirror Test every single day.", start: 329.24, end: 338.74),
                ReadAlongSentence(text: "You are confusing volatility (the price moving around) with risk (permanent loss of capital).", start: 339.4, end: 345.04),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Prediction Addiction", start: 380.79, end: 382.57),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The single biggest waste of time for any investor is trying to predict the economy.", start: 383.43, end: 388.17),
                ReadAlongSentence(text: "You sit there, paralyzed, watching CNBC, terrified because the Fed might raise rates by a quarter point or because some pundit says a recession is \"imminent\" (they’ve been saying that for six years).", start: 388.99, end: 399.67),
                ReadAlongSentence(text: "You think you’re being responsible by waiting for the \"right time\" when the skies clear.", start: 400.13, end: 404.11),
                ReadAlongSentence(text: "But here is the brutal truth: the skies never clear.", start: 404.79, end: 408.15),
                ReadAlongSentence(text: "There is always something to worry about.", start: 409.11, end: 410.95),
                ReadAlongSentence(text: "If you spend 13 minutes a year thinking about economics, you've wasted 10 minutes.", start: 411.55, end: 416.45),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Cocktail Party Indicator", start: 416.99, end: 418.51),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch loved to poke fun at all this worry.", start: 418.73, end: 421.61),
                ReadAlongSentence(text: "He tells the story of how, in the 1950s, people were terrified of a nuclear war and a depression; in the 1970s, it was oil prices; in the 1980s, it was Japan taking over the world.", start: 421.92, end: 433.7),
                ReadAlongSentence(text: "There was never a year where a sensible person couldn’t find a dozen logical reasons to sell everything and hide under the bed.", start: 434.52, end: 441.27),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Lynch illustrated this with his \"Cocktail Party Theory.\"", start: 442.05, end: 445.11),
                ReadAlongSentence(text: "When he’d go to a party during a market bottom, no one wanted to talk about stocks; they talked about dentistry or the weather.", start: 446.03, end: 452.63),
                ReadAlongSentence(text: "When the market was up 30%, they’d ask him for tips.", start: 453.43, end: 456.67),
                ReadAlongSentence(text: "When the market was at a dangerous peak, they were giving him tips.", start: 457.15, end: 460.47),
                ReadAlongSentence(text: "His point was simple: the crowd is always reacting to what has happened, not what will happen.", start: 461.25, end: 467.13),
                ReadAlongSentence(text: "He joked that if economists could predict recessions and interest rates two times in a row, they would all be millionaires.", start: 467.42, end: 474.26),
                ReadAlongSentence(text: "And you can't do it either.", start: 474.26, end: 475.82),
                ReadAlongSentence(text: "Since you can't, you must ignore the macro and focus entirely on the micro: the specific earnings of the company in front of you.", start: 476.03, end: 482.65),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Doom-Scrolling Tax", start: 483.15, end: 484.63),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is even harder today because the \"noise\" has become a deafening roar.", start: 485.45, end: 489.89),
                ReadAlongSentence(text: "In Lynch's time, you had the evening news.", start: 490.47, end: 492.81),
                ReadAlongSentence(text: "Today, you have a 24/7 feed of \"doom-scrolling\" on X (Twitter) and YouTube thumbnails screaming \"MARKET COLLAPSE IMMINENT!\"", start: 493.57, end: 501.09),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Think about the COVID-19 crash.", start: 501.81, end: 503.63),
                ReadAlongSentence(text: "A few famous economists warned of a long depression.", start: 504.01, end: 507.4),
                ReadAlongSentence(text: "If you listened to the macro noise, you sold everything.", start: 508.14, end: 511.42),
                ReadAlongSentence(text: "But if you ignored the economy and looked at the micro, you saw that companies like Zoom, Peloton, and Amazon were seeing explosive, unprecedented demand.", start: 512.04, end: 520.88),
                ReadAlongSentence(text: "The economy was closed, but specific businesses were booming.", start: 521.58, end: 524.68),
                ReadAlongSentence(text: "The same applies to AI today.", start: 525.4, end: 527.14),
                ReadAlongSentence(text: "While pundits argue about a \"soft landing\" or \"hard landing\" for the GDP, specific companies are deploying LLMs and revolutionizing productivity regardless of what the Fed does next week.", start: 527.72, end: 537.84),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Wall Street Gatekeeper", start: 565.53, end: 566.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You probably think the best stock tips are hidden in a locked room on Wall Street, guarded by men in $5,000 suits whispering about \"proprietary data.\"", start: 567.43, end: 575.63),
                ReadAlongSentence(text: "So you ignore the most powerful investment tool you own: your eyes.", start: 576.57, end: 580.43),
                ReadAlongSentence(text: "You walk right past the next Apple or Starbucks every single day, use their products, complain about their competitors, and then go home to buy a stock you’ve never heard of because a stranger on the internet said it was \"ready to pop.\"", start: 581.19, end: 592.83),
                ReadAlongSentence(text: "This is madness.", start: 593.37, end: 594.31),
                ReadAlongSentence(text: "The best research isn't on a spreadsheet; it's in your shopping cart.", start: 595.07, end: 598.49),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Pantyhose Advantage", start: 599.07, end: 600.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch loved to humiliate the professional class with this concept.", start: 601.45, end: 604.95),
                ReadAlongSentence(text: "He tells the story of Hanes, the company that made L’eggs pantyhose.", start: 605.41, end: 609.27),
                ReadAlongSentence(text: "In the 1970s, Wall Street analysts were busy crunching numbers on steel mills and solar energy.", start: 609.85, end: 615.93),
                ReadAlongSentence(text: "Meanwhile, Lynch’s wife, Carolyn, came home raving about these new pantyhose sold in plastic eggs at the grocery store.", start: 616.77, end: 623.11),
                ReadAlongSentence(text: "They fit better, they were convenient, and she bought them every week.", start: 623.85, end: 627.39),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Lynch didn't run a complex discounted cash flow model initially.", start: 628.32, end: 631.65),
                ReadAlongSentence(text: "He just looked at the checkout line.", start: 632.25, end: 634.0),
                ReadAlongSentence(text: "He saw women buying them in droves.", start: 634.46, end: 636.74),
                ReadAlongSentence(text: "He realized that Hanes had a monopoly on the \"supermarket pantyhose\" niche.", start: 637.26, end: 641.28),
                ReadAlongSentence(text: "While the \"smart money\" was ignoring a boring clothing company, the stock went up six-fold.", start: 642.04, end: 646.42),
                ReadAlongSentence(text: "He applied the same logic to Dunkin’ Donuts.", start: 646.86, end: 649.38),
                ReadAlongSentence(text: "He didn't need an annual report to tell him the coffee was good; he just saw that the parking lot was full at 6:00 AM every single morning.", start: 649.96, end: 657.18),
                ReadAlongSentence(text: "If you like the product, chances are millions of others do too.", start: 658.12, end: 661.68),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"User Experience\" Alpha", start: 662.38, end: 664.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the digital age, this \"local knowledge\" advantage has exploded.", start: 664.94, end: 669.22),
                ReadAlongSentence(text: "You don't just shop at the mall; you work in specialized software environments and live in digital ecosystems.", start: 669.98, end: 675.9),
                ReadAlongSentence(text: "Think about the rise of Slack or CrowdStrike.", start: 676.3, end: 678.98),
                ReadAlongSentence(text: "Who knew about these first?", start: 679.72, end: 681.12),
                ReadAlongSentence(text: "Not the bankers.", start: 681.7, end: 682.5),
                ReadAlongSentence(text: "It was the IT professionals and office workers who started using them and realized, \"Wow, this is actually essential.\"", start: 682.98, end: 689.4),
                ReadAlongSentence(text: "Or consider the Ozempic/Wegovy craze.", start: 690.14, end: 692.4),
                ReadAlongSentence(text: "Long before the stock chart went parabolic, ordinary people in gyms and doctor’s offices were whispering about a \"miracle shot\" for weight loss.", start: 693.0, end: 700.44),
                ReadAlongSentence(text: "If you were a receptionist at a clinic or just a person struggling with weight, you had the \"insider info\" months before the hedge funds caught on.", start: 701.26, end: 709.26),
                ReadAlongSentence(text: "Your job, your hobbies, and your subscriptions are a goldmine of data that Wall Street can't access until the quarterly report comes out.", start: 710.1, end: 717.56),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Seduction of \"Sexy\"", start: 765.53, end: 766.77),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You are addicted to \"sexy.\"", start: 767.75, end: 768.97),
                ReadAlongSentence(text: "You want to own the company that’s curing cancer, mining asteroids, or inventing the next iPhone.", start: 769.67, end: 774.63),
                ReadAlongSentence(text: "You want a stock ticker you can drop into a conversation at a dinner party that makes you look sophisticated and plugged-in.", start: 775.21, end: 781.19),
                ReadAlongSentence(text: "But here is the secret that will make you rich while your sophisticated friends go broke: excitement is expensive.", start: 781.81, end: 788.37),
                ReadAlongSentence(text: "If a company is \"hot,\" it’s already overpriced.", start: 788.97, end: 791.67),
                ReadAlongSentence(text: "The path to massive wealth is paved with boredom, disgust, and toxic waste.", start: 792.23, end: 797.11),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Funeral Home Moat", start: 797.59, end: 798.93),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch didn’t just tolerate boring companies; he fetishized them.", start: 799.65, end: 803.31),
                ReadAlongSentence(text: "He tells the story of his absolute dream stock: Service Corporation International (SCI).", start: 804.09, end: 809.87),
                ReadAlongSentence(text: "What did they do?", start: 810.39, end: 810.99),
                ReadAlongSentence(text: "They buried people.", start: 811.63, end: 812.61),
                ReadAlongSentence(text: "They were a funeral home chain.", start: 813.09, end: 814.83),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Lynch loved SCI because it hit every single one of his \"Perfect Stock\" criteria: it had a boring name, it did something disagreeable (nobody likes thinking about death), and rumors about the industry were depressing.", start: 815.37, end: 827.19),
                ReadAlongSentence(text: "Wall Street analysts refused to cover it because they didn't want to call their clients and say, \"I've got a great deal on coffins.\"", start: 827.86, end: 834.5),
                ReadAlongSentence(text: "Because the pros ignored it, the stock price stayed low relative to its earnings for years, allowing Lynch to buy in cheap while the company quietly bought up mom-and-pop funeral homes across the country, compounding its value in the shadows.", start: 835.74, end: 848.62),
                ReadAlongSentence(text: "He even made up his perfect company.", start: 849.11, end: 851.79),
                ReadAlongSentence(text: "He called it \"Cajun Cleansers,\" and its boring job was to remove mildew stains from furniture, rare books, and curtains.", start: 851.79, end: 859.61),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Boredom Arbitrage", start: 859.61, end: 861.29),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This \"Boredom Arbitrage\" is even more potent today because the \"hype cycle\" moves faster than ever.", start: 861.86, end: 868.28),
                ReadAlongSentence(text: "When \"AI\" became the buzzword, stocks like NVIDIA and Microsoft skyrocketed instantly.", start: 869.08, end: 874.64),
                ReadAlongSentence(text: "The premiums were priced in within seconds.", start: 875.42, end: 877.96),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But look at the \"plumbing\" of the modern world.", start: 878.44, end: 880.68),
                ReadAlongSentence(text: "While everyone was betting on volatile crypto exchanges, companies like Waste Management (WM) or Cintas (CTAS) (uniform rentals) were printing money.", start: 881.46, end: 890.98),
                ReadAlongSentence(text: "Think about Costco.", start: 891.66, end: 892.54),
                ReadAlongSentence(text: "It’s a warehouse.", start: 893.22, end: 894.04),
                ReadAlongSentence(text: "It sells bulk toilet paper.", start: 894.7, end: 896.28),
                ReadAlongSentence(text: "It is the definition of unsexy.", start: 896.8, end: 898.9),
                ReadAlongSentence(text: "Yet, it has crushed the performance of most \"disruptive\" tech stocks over the long run because it dominates a niche, has a recurring revenue model (memberships), and is too boring for the \"get rich quick\" crowd to pump and dump.", start: 899.82, end: 912.4),
                ReadAlongSentence(text: "In the software world, look for the unsexy B2B SaaS companies that handle payroll or compliance—the stuff that has to happen for the economy to function, regardless of whether ChatGPT takes over the world.", start: 913.18, end: 924.36),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The One-Size-Fits-All Error", start: 945.23, end: 947.41),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You are judging a fish by its ability to climb a tree.", start: 948.11, end: 950.83),
                ReadAlongSentence(text: "You buy a utility company and get angry when it doesn't double in six months.", start: 951.39, end: 955.55),
                ReadAlongSentence(text: "You buy a high-growth tech stock and panic when it drops 20% in a week.", start: 956.11, end: 960.75),
                ReadAlongSentence(text: "You are losing money because you are applying the same rules to completely different games.", start: 961.27, end: 965.43),
                ReadAlongSentence(text: "You treat every ticker symbol as a \"stock,\" but that is like treating a racehorse, a dairy cow, and a house cat as just \"animals.\"", start: 966.13, end: 973.45),
                ReadAlongSentence(text: "If you try to milk the racehorse, you’re going to get kicked.", start: 974.21, end: 976.85),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Taxonomy of Profit", start: 977.49, end: 978.69),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch stopped this madness by creating a strict taxonomy.", start: 979.25, end: 982.47),
                ReadAlongSentence(text: "Before he bought a single share, he forced the company into one of six boxes: Slow Growers, Stalwarts, Fast Growers, Cyclicals, Asset Plays, or Turnarounds.", start: 983.11, end: 993.63),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of how this saved him with the auto industry.", start: 994.21, end: 997.33),
                ReadAlongSentence(text: "Most people treated car companies like \"Stalwarts\" (steady reliable growers like Coca-Cola).", start: 998.03, end: 1003.41),
                ReadAlongSentence(text: "Lynch recognized them as \"Cyclicals\"—companies whose fortunes rise and fall with the economy.", start: 1004.07, end: 1009.73),
                ReadAlongSentence(text: "When Ford was booming, amateurs bought more, thinking the growth was permanent.", start: 1010.53, end: 1014.43),
                ReadAlongSentence(text: "Lynch sold, knowing the cycle would inevitably turn.", start: 1015.37, end: 1018.03),
                ReadAlongSentence(text: "He viewed \"Fast Growers\" (like Taco Bell in its early days) as the only ones worth holding through volatility, whereas \"Turnarounds\" (like Chrysler) were pure plays on survival, not growth.", start: 1018.71, end: 1029.78),
                ReadAlongSentence(text: "If you don't know which category your stock is in, you don't know when to sell.", start: 1030.56, end: 1034.52),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Identity Crisis", start: 1035.24, end: 1036.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern market, misclassification is the primary cause of portfolio death.", start: 1036.76, end: 1041.54),
                ReadAlongSentence(text: "Look at Zoom or Peloton during the pandemic.", start: 1042.18, end: 1044.46),
                ReadAlongSentence(text: "Millions of investors mistook them for \"Fast Growers\" (permanent secular trends).", start: 1045.1, end: 1049.74),
                ReadAlongSentence(text: "In reality, they were \"Cyclicals\" tied to the \"stay-at-home\" cycle.", start: 1050.26, end: 1054.38),
                ReadAlongSentence(text: "When the world reopened, the cycle turned, and the stocks collapsed.", start: 1055.12, end: 1058.66),
                ReadAlongSentence(text: "The same applies to Crypto Miners.", start: 1059.2, end: 1060.92),
                ReadAlongSentence(text: "They are not \"tech growth stocks\"; they are commodity cyclicals tied to the price of Bitcoin.", start: 1061.68, end: 1066.94),
                ReadAlongSentence(text: "If Bitcoin drops, their earnings vanish.", start: 1067.56, end: 1070.04),
                ReadAlongSentence(text: "Conversely, Microsoft and Apple have transitioned from Fast Growers to \"Stalwarts.\"", start: 1070.58, end: 1075.44),
                ReadAlongSentence(text: "They won't make you rich overnight anymore, but they offer recession protection that a small-cap AI startup simply cannot.", start: 1076.2, end: 1082.9),
            ]),
        ]
        cores[7] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Price Tag Distraction", start: 1131.05, end: 1132.39),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You are hypnotized by the wrong number.", start: 1132.91, end: 1134.91),
                ReadAlongSentence(text: "You wake up, check your phone, and see a stock price.", start: 1135.63, end: 1138.49),
                ReadAlongSentence(text: "It went up $5, and you feel brilliant.", start: 1138.82, end: 1141.9),
                ReadAlongSentence(text: "The next day it falls $10, and you feel like a failure.", start: 1141.9, end: 1145.74),
                ReadAlongSentence(text: "You are letting the market’s mood swings dictate your emotional state.", start: 1146.08, end: 1149.42),
                ReadAlongSentence(text: "This is because you view a stock as a piece of paper that magically changes value, rather than what it actually is: a claim on a stream of cash.", start: 1150.04, end: 1158.06),
                ReadAlongSentence(text: "If you don't know exactly how the company makes a dollar of profit, you are walking blindfolded into traffic.", start: 1159.04, end: 1164.79),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Two-Minute Drill", start: 1165.33, end: 1166.24),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch had a simple cure for price-fixation: the \"Two-Minute Drill.\"", start: 1166.7, end: 1170.49),
                ReadAlongSentence(text: "Before buying, he forced himself to deliver a monologue.", start: 1171.17, end: 1174.05),
                ReadAlongSentence(text: "If he couldn't explain to a child in two minutes why the company's earnings were going to go up, he wouldn't buy.", start: 1174.61, end: 1179.99),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He loved to show charts where the stock price line wobbled all over the place like a drunk, while the earnings line climbed steadily upward like a staircase.", start: 1180.77, end: 1188.55),
                ReadAlongSentence(text: "His point?", start: 1188.95, end: 1189.39),
                ReadAlongSentence(text: "The drunk (price) eventually has to come home to the staircase (earnings).", start: 1190.15, end: 1194.21),
                ReadAlongSentence(text: "If a company’s earnings grow by 20% a year for a decade, the stock price will eventually follow, regardless of wars, recessions, or bad moods on Wall Street.", start: 1194.65, end: 1203.61),
                ReadAlongSentence(text: "He said that people may bet on the hourly wiggles in a stock, but in the long run it is the earnings that move it.", start: 1203.94, end: 1210.22),
                ReadAlongSentence(text: "He didn't care about the \"story\" unless the story ended in a check being cashed.", start: 1210.34, end: 1214.26),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Profitless Prosperity\" Myth", start: 1214.74, end: 1216.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, Silicon Valley has tried to convince you that \"Earnings don't matter\"—that \"Growth\" and \"Users\" and \"Total Addressable Market\" are the new metrics.", start: 1217.4, end: 1226.7),
                ReadAlongSentence(text: "This is a trap.", start: 1227.34, end: 1228.46),
                ReadAlongSentence(text: "Look at the SaaS (Software as a Service) boom of 2020-2021.", start: 1229.0, end: 1231.84),
                ReadAlongSentence(text: "Companies like Snowflake or Asana were trading at 50x or 100x revenue while losing millions of dollars.", start: 1234.54, end: 1241.56),
                ReadAlongSentence(text: "Investors said, \"It's a new paradigm!\"", start: 1242.12, end: 1244.6),
                ReadAlongSentence(text: "Then interest rates rose, and the floor fell out.", start: 1245.12, end: 1247.54),
                ReadAlongSentence(text: "The stocks that survived and thrived (like Microsoft or Alphabet) were the ones with massive, undeniable profits.", start: 1248.18, end: 1254.57),
                ReadAlongSentence(text: "Even Uber, the poster child for \"growth at all costs,\" only became a stable investment once it proved it could actually generate positive cash flow.", start: 1255.35, end: 1263.55),
                ReadAlongSentence(text: "The \"earnings engine\" is the only thing that keeps a stock afloat when the hype cycle ends.", start: 1264.31, end: 1269.11),
            ]),
        ]
        cores[8] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Balance Sheet Blindness", start: 1307.05, end: 1308.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You are driving a sports car at 150 miles per hour, but you’ve taped over the fuel gauge because \"math is boring.\"", start: 1309.55, end: 1315.79),
                ReadAlongSentence(text: "You love the speed—the rising stock price, the hype, the revolutionary technology.", start: 1316.55, end: 1321.05),
                ReadAlongSentence(text: "But you are ignoring the only thing that can kill you instantly: running out of gas.", start: 1321.81, end: 1326.63),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most investors treat the Balance Sheet like a terms-and-conditions document—they scroll right past it.", start: 1327.53, end: 1333.03),
                ReadAlongSentence(text: "They assume that if a company is \"changing the world,\" the money will sort itself out.", start: 1333.97, end: 1338.05),
                ReadAlongSentence(text: "This is a fatal error.", start: 1338.63, end: 1340.31),
                ReadAlongSentence(text: "Companies don't go bankrupt because they lack vision; they go bankrupt because they run out of cash.", start: 1340.99, end: 1346.29),
                ReadAlongSentence(text: "If you cannot spot the difference between a company that is \"investing in growth\" and one that is bleeding to death, you are not an investor; you are a philanthropist for bad management.", start: 1347.25, end: 1357.1),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Debt Detective", start: 1357.63, end: 1358.67),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch approached the balance sheet not like an accountant, but like a detective at a crime scene.", start: 1359.39, end: 1364.63),
                ReadAlongSentence(text: "He wasn't looking for \"perfect\" numbers; he was looking for the \"murder weapon\"—usually Debt.", start: 1365.1, end: 1370.04),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of Chrysler in the early 1980s.", start: 1370.96, end: 1373.52),
                ReadAlongSentence(text: "Everyone thought the company was dead.", start: 1374.04, end: 1375.82),
                ReadAlongSentence(text: "The stock was trading at miserable lows.", start: 1376.62, end: 1378.9),
                ReadAlongSentence(text: "But Lynch looked at the money and found a crucial detail that the market missed: Chrysler had about one billion dollars in cash, and the government had guaranteed more than one billion dollars of its loans.", start: 1379.28, end: 1390.32),
                ReadAlongSentence(text: "This meant Chrysler had time to turn the ship around.", start: 1390.68, end: 1393.6),
                ReadAlongSentence(text: "Lynch also taught that the kind of debt matters.", start: 1393.95, end: 1397.03),
                ReadAlongSentence(text: "With \"bank debt,\" the bank can ask for its money back at any time.", start: 1397.03, end: 1401.08),
                ReadAlongSentence(text: "With \"funded debt\" (long-term bonds), nobody can call it in as long as the company pays the interest.", start: 1401.08, end: 1406.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He also obsessed over Inventory.", start: 1407.26, end: 1409.02),
                ReadAlongSentence(text: "Lynch would look at a company’s sales growth versus its inventory growth.", start: 1409.98, end: 1413.62),
                ReadAlongSentence(text: "If sales were up 10% but inventory was up 30%, he ran for the exit.", start: 1413.95, end: 1419.99),
                ReadAlongSentence(text: "Why was that so bad?", start: 1419.99, end: 1421.59),
                ReadAlongSentence(text: "Because it meant the company was stuffing warehouses with products nobody wanted.", start: 1421.87, end: 1425.81),
                ReadAlongSentence(text: "In the retail world, unsold inventory is like rotting fish—the longer it sits, the more it stinks, and eventually, you have to pay someone to take it away (mark it down to zero).", start: 1426.47, end: 1436.13),
                ReadAlongSentence(text: "He viewed a buildup of inventory as a clear warning sign, often appearing months before the stock price collapsed.", start: 1436.51, end: 1443.47),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The ZIRP Zombie Apocalypse", start: 1443.6, end: 1446.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the last decade, we lived through a \"Zero Interest Rate Policy\" (ZIRP) fantasy world where debt was free.", start: 1446.7, end: 1454.0),
                ReadAlongSentence(text: "This created an entire generation of \"Zombie Companies\"—tech startups and growth stocks that survived only by constantly borrowing cheap money or issuing new shares.", start: 1454.86, end: 1463.98),
                ReadAlongSentence(text: "They had great revenue growth but terrible balance sheets.", start: 1464.8, end: 1467.58),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Now that interest rates have normalized, the tide has gone out, and we can see who is swimming naked.", start: 1468.16, end: 1473.52),
                ReadAlongSentence(text: "Look at the collapse of WeWork or the struggles of Peloton.", start: 1474.14, end: 1477.14),
                ReadAlongSentence(text: "These companies had incredible \"stories\" and \"revenue growth,\" but their balance sheets were ticking time bombs.", start: 1477.8, end: 1483.28),
                ReadAlongSentence(text: "They were burning cash faster than they could bring it in.", start: 1484.04, end: 1486.6),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, \"Financial Forensics\" means looking past the \"Adjusted EBITDA\" (which Charlie Munger famously called \"bullshit earnings\") and looking at Free Cash Flow.", start: 1487.36, end: 1496.72),
                ReadAlongSentence(text: "In the SaaS (Software as a Service) world, look at the \"Burn Rate.\"", start: 1497.38, end: 1500.8),
                ReadAlongSentence(text: "If a company has $100 million in the bank but burns $50 million a quarter, they have six months to live.", start: 1501.56, end: 1507.2),
                ReadAlongSentence(text: "No amount of \"AI integration\" announcements can save a company that cannot pay its server bills.", start: 1507.9, end: 1513.16),
            ]),
        ]
        cores[9] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Empire Builder Complex", start: 1567.05, end: 1568.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You love a charismatic CEO.", start: 1569.21, end: 1570.93),
                ReadAlongSentence(text: "You watch them on TV, radiating confidence, talking about \"synergies\" and \"ecosystems,\" and you think, \"This guy is a visionary.\"", start: 1571.79, end: 1579.33),
                ReadAlongSentence(text: "You are falling for the oldest trick in the book.", start: 1580.21, end: 1582.07),
                ReadAlongSentence(text: "Most managers, when left unsupervised with a pile of cash, do not act like responsible stewards; they act like emperors.", start: 1582.91, end: 1589.69),
                ReadAlongSentence(text: "They get bored with the core business that made them rich and start looking for excitement.", start: 1590.55, end: 1595.01),
                ReadAlongSentence(text: "They want to buy a movie studio, a sports team, or a competitor they don't understand, just to make their empire bigger.", start: 1595.59, end: 1602.15),
                ReadAlongSentence(text: "And they use your money to do it.", start: 1602.79, end: 1604.25),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Diworsification Disease", start: 1604.99, end: 1606.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch had a name for this disease: \"Diworsification.\"", start: 1607.33, end: 1610.59),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of companies that were printing money in a boring, profitable niche (like making razors or cigarettes) and then decided to \"diversify\" by buying completely unrelated businesses—like General Mills, the cereal company, buying toy makers and clothing stores.", start: 1610.85, end: 1627.1),
                ReadAlongSentence(text: "Lynch viewed a high dividend not just as a payout, but as a \"discipline.\"", start: 1627.7, end: 1631.72),
                ReadAlongSentence(text: "If a company commits to paying a dividend, the CEO can't waste that cash on a foolish acquisition.", start: 1632.68, end: 1638.16),
                ReadAlongSentence(text: "The money is gone; it’s in your pocket.", start: 1638.66, end: 1640.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He loved the \"dull\" management teams that simply raised the dividend every year.", start: 1641.38, end: 1645.58),
                ReadAlongSentence(text: "It was a signal that the business was real.", start: 1646.14, end: 1648.1),
                ReadAlongSentence(text: "Another famous investor, Geraldine Weiss, said it best: companies can fake earnings with accounting tricks, but \"dividends don't lie.\"", start: 1648.38, end: 1656.81),
                ReadAlongSentence(text: "You either have the cash to pay them, or you don't.", start: 1657.06, end: 1659.46),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Buyback Charade", start: 1660.11, end: 1661.16),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern tech world, \"Diworsification\" has a new face: \"Moonshots.\"", start: 1661.61, end: 1665.77),
                ReadAlongSentence(text: "Look at Meta (Facebook) in 2021 and 2022.", start: 1666.05, end: 1670.11),
                ReadAlongSentence(text: "They were generating billions in ad revenue, but they burned billions of it trying to build the \"Metaverse.\"", start: 1670.11, end: 1677.07),
                ReadAlongSentence(text: "The stock collapsed.", start: 1677.29, end: 1678.44),
                ReadAlongSentence(text: "It was only when Mark Zuckerberg cut costs in 2023 that the market began to forgive him.", start: 1678.62, end: 1684.9),
                ReadAlongSentence(text: "A year later, Meta paid its first dividend.", start: 1684.9, end: 1688.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the \"Dividend\" has a quieter, more tax-efficient cousin: the Stock Buyback.", start: 1688.33, end: 1693.09),
                ReadAlongSentence(text: "Companies like Apple don't just pay dividends; they use their massive cash piles to buy their own shares, reducing the share count and making your remaining shares more valuable.", start: 1693.63, end: 1703.37),
                ReadAlongSentence(text: "However, you must watch out for the \"fake buyback\"—where a company buys back stock just to offset the millions of shares they gave to employees as \"Stock-Based Compensation.\"", start: 1704.33, end: 1713.59),
                ReadAlongSentence(text: "That isn't returning capital; it's just treading water.", start: 1714.81, end: 1717.8),
            ]),
        ]
        cores[10] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Watering the Weeds", start: 1749.27, end: 1750.35),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You are likely guilty of the most destructive habit in investing: \"Cutting the flowers and watering the weeds.\"", start: 1751.05, end: 1756.39),
                ReadAlongSentence(text: "You buy a stock, and it goes up 40%.", start: 1757.09, end: 1758.71),
                ReadAlongSentence(text: "You get nervous.", start: 1760.05, end: 1760.85),
                ReadAlongSentence(text: "You think, \"I better sell and lock in the profit before it disappears.\"", start: 1761.65, end: 1765.21),
                ReadAlongSentence(text: "Then you look at your other stock that is down 40%.", start: 1765.95, end: 1767.71),
                ReadAlongSentence(text: "You think, \"I can’t sell this one at a loss; I’ll wait for it to come back.\"", start: 1769.12, end: 1773.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "So, you sell the winner and keep the loser.", start: 1773.91, end: 1776.47),
                ReadAlongSentence(text: "You have just penalized success and rewarded failure.", start: 1777.3, end: 1780.44),
                ReadAlongSentence(text: "Over time, this leaves you with a portfolio full of stagnant \"weeds\" and zero \"flowers.\"", start: 1781.14, end: 1786.3),
                ReadAlongSentence(text: "You are managing your emotions, not your money.", start: 1787.2, end: 1789.56),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Concentration Edge", start: 1790.1, end: 1791.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch viewed portfolio management as gardening.", start: 1791.8, end: 1794.76),
                ReadAlongSentence(text: "He argued that there is no magic number of stocks to own, but there is a magic rule: only own what you can follow.", start: 1795.36, end: 1801.64),
                ReadAlongSentence(text: "He mocked the idea of \"diversification\" for its own sake, calling it a \"foolish diversity.\"", start: 1801.96, end: 1808.04),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If you have a distinct \"edge\" in only one company, own one.", start: 1808.53, end: 1811.97),
                ReadAlongSentence(text: "If you find five great situations, own five.", start: 1812.53, end: 1815.11),
                ReadAlongSentence(text: "But don't buy a 10th stock just to \"spread risk\" if you don't know anything about it.", start: 1815.87, end: 1820.37),
                ReadAlongSentence(text: "Lynch’s strategy was to constantly rotate capital based on the \"story,\" not the price.", start: 1820.99, end: 1825.81),
                ReadAlongSentence(text: "If a \"Stalwart\" (steady grower) went up 50% and got expensive, he would sell it to buy a \"Fast Grower\" or a \"Turnaround\" that was just starting its journey.", start: 1826.63, end: 1835.35),
                ReadAlongSentence(text: "He didn't sell because the price was up; he sold because the opportunity had shifted to a better category.", start: 1836.15, end: 1841.63),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Fake Diversification\" Trap", start: 1842.25, end: 1845.41),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern ETF era, investors have fooled themselves into thinking they are diversified when they are actually just \"closet indexers.\"", start: 1845.85, end: 1854.03),
                ReadAlongSentence(text: "You might own an S&P 500 ETF, a \"Tech Growth\" ETF, and a \"US Momentum\" ETF.", start: 1854.73, end: 1861.87),
                ReadAlongSentence(text: "You think you have three distinct assets.", start: 1862.57, end: 1864.81),
                ReadAlongSentence(text: "In reality, all three are heavily weighted in NVIDIA, Microsoft, and Apple.", start: 1865.31, end: 1870.04),
                ReadAlongSentence(text: "You haven't diversified; you’ve just tripled your exposure to the same five companies.", start: 1870.88, end: 1875.74),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Similarly, \"Crypto Diversification\" is often a myth.", start: 1876.44, end: 1879.76),
                ReadAlongSentence(text: "Buying 20 different \"altcoins\" isn't diversification if they all crash 90% the moment Bitcoin sneezes.", start: 1880.38, end: 1887.2),
                ReadAlongSentence(text: "True allocation today means understanding correlation.", start: 1887.82, end: 1891.42),
                ReadAlongSentence(text: "If everything in your portfolio turns green on the same day, you aren't diversified; you're just lucky.", start: 1892.08, end: 1897.6),
                ReadAlongSentence(text: "A properly designed portfolio should have parts that zig when others zag—like holding cash or short-term treasuries to deploy when the \"Fast Growers\" crash.", start: 1898.46, end: 1908.26),
            ]),
        ]
        cores[11] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Loyalty Penalty", start: 1932.8, end: 1933.82),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You treat your stocks like a marriage, sticking with them \"for better or worse\" long after the love is gone.", start: 1934.66, end: 1940.22),
                ReadAlongSentence(text: "You bought a company because it had a great new product three years ago.", start: 1940.68, end: 1944.1),
                ReadAlongSentence(text: "Today, competitors have flooded the market, the CEO quit, and profit margins are shrinking.", start: 1945.1, end: 1950.34),
                ReadAlongSentence(text: "Yet you still hold on, paralyzed by nostalgia.", start: 1950.9, end: 1953.7),
                ReadAlongSentence(text: "You are investing in a memory, not a business.", start: 1954.52, end: 1957.5),
                ReadAlongSentence(text: "The most dangerous phrase in your vocabulary is \"I’ll just hold it for the long term,\" because \"long term\" is often just a euphemism for \"I’m too lazy to check if the thesis is broken.\"", start: 1958.38, end: 1969.24),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Life-Cycle Audit", start: 1969.98, end: 1971.14),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch didn't \"buy and hold\"; he \"bought and watched.\"", start: 1971.72, end: 1974.66),
                ReadAlongSentence(text: "He treated his portfolio like a constantly evolving narrative.", start: 1975.04, end: 1978.2),
                ReadAlongSentence(text: "He tells the story of Holiday Inn.", start: 1978.7, end: 1980.8),
                ReadAlongSentence(text: "In the 1950s and 60s, it was a classic \"Fast Grower.\"", start: 1981.4, end: 1985.24),
                ReadAlongSentence(text: "You could travel across America and see them popping up at every exit.", start: 1985.86, end: 1989.42),
                ReadAlongSentence(text: "The stock was a rocket ship.", start: 1989.98, end: 1991.76),
                ReadAlongSentence(text: "But by the mid-70s, the growth phase was mathematically over—they were everywhere.", start: 1992.2, end: 1997.08),
                ReadAlongSentence(text: "There was no more room to build.", start: 1997.84, end: 1999.5),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Lynch realized the \"story\" had changed.", start: 2000.06, end: 2002.6),
                ReadAlongSentence(text: "The company wasn't dying, but it had morphed from a sprinter into a slow jogger.", start: 2003.3, end: 2007.52),
                ReadAlongSentence(text: "The investors who kept expecting \"Fast Grower\" returns from a saturated \"Stalwart\" got crushed.", start: 2008.04, end: 2013.62),
                ReadAlongSentence(text: "He instituted a \"Two-Minute Drill\" re-check every few months.", start: 2014.53, end: 2018.01),
                ReadAlongSentence(text: "If the story had drifted—like a company moving from \"high growth\" to \"cyclical\"—he didn't hesitate to sell, even if he liked the stock.", start: 2018.61, end: 2025.81),
                ReadAlongSentence(text: "He knew that when the story ends, you have to leave the theater.", start: 2026.63, end: 2030.09),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Disruption Clock", start: 2030.55, end: 2031.57),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern world, \"stories\" rot faster than ever.", start: 2032.29, end: 2035.39),
                ReadAlongSentence(text: "Technology accelerates the lifecycle of companies.", start: 2036.23, end: 2039.29),
                ReadAlongSentence(text: "Think about BlackBerry.", start: 2040.01, end: 2041.31),
                ReadAlongSentence(text: "For years, it was the standard for business communication.", start: 2041.89, end: 2044.71),
                ReadAlongSentence(text: "It was a \"Fast Grower.\"", start: 2045.41, end: 2046.63),
                ReadAlongSentence(text: "Then the iPhone launched.", start: 2047.19, end: 2048.59),
                ReadAlongSentence(text: "The story didn't just change; it evaporated overnight.", start: 2049.31, end: 2052.25),
                ReadAlongSentence(text: "Investors who re-evaluated the \"moat\" (physical keyboards vs. touchscreens) got out.", start: 2052.67, end: 2059.07),
                ReadAlongSentence(text: "Those who relied on past glory (\"Everyone uses BBM!\") lost everything.", start: 2059.57, end: 2064.33),
                ReadAlongSentence(text: "The same happened with Peloton.", start: 2065.07, end: 2066.57),
                ReadAlongSentence(text: "The \"story\" was: \"Everyone is working out at home forever.\"", start: 2067.23, end: 2070.63),
                ReadAlongSentence(text: "Then gyms reopened.", start: 2071.29, end: 2072.47),
                ReadAlongSentence(text: "The story broke.", start: 2072.87, end: 2073.79),
                ReadAlongSentence(text: "If you didn't re-evaluate immediately when vaccines rolled out, you rode the stock all the way down.", start: 2074.53, end: 2079.89),
                ReadAlongSentence(text: "Today, you must watch for \"AI Disruption.\"", start: 2080.39, end: 2083.25),
                ReadAlongSentence(text: "Is your \"Stalwart\" software company about to be automated away by a Large Language Model?", start: 2084.19, end: 2088.75),
                ReadAlongSentence(text: "If the fundamental \"why\" of your investment is threatened by a new technology, you should recheck the whole story now, and not wait for the earnings report to confirm the damage.", start: 2089.19, end: 2099.15),
            ]),
        ]
        cores[12] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Emotional Inversion", start: 2131.27, end: 2132.83),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buying a stock is like falling in love—it’s exciting, full of promise, and driven by dopamine.", start: 2133.77, end: 2139.63),
                ReadAlongSentence(text: "Selling a stock is like a divorce—it’s painful, confusing, and driven by fear.", start: 2140.43, end: 2145.05),
                ReadAlongSentence(text: "Most investors are terrible at \"the breakup.\"", start: 2145.85, end: 2147.83),
                ReadAlongSentence(text: "You sell your winners too early because you’re terrified the profit will vanish (locking in a small gain), and you hold your losers too long because you can’t admit you were wrong (praying for a rebound).", start: 2148.63, end: 2158.24),
                ReadAlongSentence(text: "You are emotionally inverted: you are loyal to the things that hurt you and fickle with the things that help you.", start: 2158.76, end: 2163.89),
                ReadAlongSentence(text: "You need a prenup for your portfolio.", start: 2164.49, end: 2166.24),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Cyclical Peak", start: 2166.84, end: 2167.91),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Peter Lynch didn’t believe in \"target prices.\"", start: 2168.39, end: 2170.66),
                ReadAlongSentence(text: "He believed in \"Category Signals.\"", start: 2171.14, end: 2172.98),
                ReadAlongSentence(text: "He realized that the signal to sell a fast-growing restaurant chain is completely different from the signal to sell a boring chemical company.", start: 2173.58, end: 2180.42),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of the Cyclical Trap.", start: 2180.86, end: 2183.22),
                ReadAlongSentence(text: "Amateur investors love to buy Cyclicals (like auto companies or steel mills) when the P/E ratio is low, thinking they are getting a bargain.", start: 2183.9, end: 2192.4),
                ReadAlongSentence(text: "Lynch taught the exact opposite: with a Cyclical, a low P/E can be a warning to get out.", start: 2192.74, end: 2198.62),
                ReadAlongSentence(text: "Why?", start: 2199.06, end: 2199.36),
                ReadAlongSentence(text: "Because for a Cyclical, a low P/E means earnings are at a record high, the economy is booming, and everything is perfect.", start: 2200.28, end: 2207.82),
                ReadAlongSentence(text: "This is the top.", start: 2209.02, end: 2210.0),
                ReadAlongSentence(text: "The only place to go is down.", start: 2210.68, end: 2212.52),
                ReadAlongSentence(text: "Conversely, he advised holding Fast Growers (like a young Walmart or Taco Bell) even if the P/E looked high, provided the growth story was still intact.", start: 2213.24, end: 2222.08),
                ReadAlongSentence(text: "As long as they were opening new stores and same-store sales were rising, he held on.", start: 2222.84, end: 2227.72),
                ReadAlongSentence(text: "He didn't sell because the stock went up; he sold only when the company stopped growing or the valuation became mathematically impossible (like a Stalwart trading at 50x earnings).", start: 2228.5, end: 2238.54),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Algorithmic Front-Run", start: 2239.4, end: 2240.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In today’s hyper-speed market, \"The Exit\" is even more critical because algorithms punish missed expectations instantly.", start: 2241.38, end: 2248.84),
                ReadAlongSentence(text: "Look at the Semiconductor Industry (NVIDIA, AMD).", start: 2249.68, end: 2253.02),
                ReadAlongSentence(text: "These are the ultimate modern Cyclicals.", start: 2253.88, end: 2256.14),
                ReadAlongSentence(text: "When demand for AI chips is insatiable, their P/E ratios compress because earnings explode.", start: 2256.9, end: 2262.96),
                ReadAlongSentence(text: "That is precisely the danger zone.", start: 2263.6, end: 2265.38),
                ReadAlongSentence(text: "If you wait for the headlines to say \"Chip Shortage Over,\" the stock will have already dropped 40%.", start: 2266.08, end: 2270.56),
                ReadAlongSentence(text: "The market \"front-runs\" the cycle.", start: 2272.34, end: 2274.7),
                ReadAlongSentence(text: "Similarly, look at Crypto.", start: 2275.26, end: 2276.76),
                ReadAlongSentence(text: "The \"Sell the News\" phenomenon is real.", start: 2277.5, end: 2280.2),
                ReadAlongSentence(text: "When the Bitcoin ETF was finally approved in early 2024, the price dropped.", start: 2280.7, end: 2285.8),
                ReadAlongSentence(text: "Why?", start: 2286.2, end: 2286.48),
                ReadAlongSentence(text: "Because the anticipation was the trade.", start: 2286.84, end: 2289.32),
                ReadAlongSentence(text: "Once the event happened, the smart money exited into the liquidity provided by the retail crowd buying the headline.", start: 2289.8, end: 2295.56),
                ReadAlongSentence(text: "And for the \"COVID Winners\" (Zoom, DocuSign): The sell signal wasn't the price; it was the return to the office.", start: 2296.38, end: 2302.8),
                ReadAlongSentence(text: "The moment the behavioral trend shifted, the \"Fast Grower\" thesis died, and the exit protocol should have triggered immediately, regardless of the loss.", start: 2303.66, end: 2312.09),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Final Words", start: 2312.23, end: 2313.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Wall Street has spent billions constructing an illusion designed to intimidate you, desperate to make you believe that beating the market requires a team of analysts, expensive terminals, or complex deep learning models predicting price movements.", start: 2313.64, end: 2326.88),
                ReadAlongSentence(text: "In reality, their massive size and rigid institutional compliance rules are their fatal flaws, forcing them to buy late and locking them out of the most lucrative early-stage growth.", start: 2327.66, end: 2338.32),
                ReadAlongSentence(text: "By stripping away the macroeconomic noise and ignoring the seduction of \"sexy\" trends, you’ve discovered that your greatest competitive moat is your own daily life.", start: 2338.9, end: 2347.48),
                ReadAlongSentence(text: "The \"Smart Money\" is handcuffed, but you—the observant amateur—have the agility to spot the next massive winner in your shopping cart, your software stack, or your local neighborhood long before the big S&P 500 funds are allowed to buy in.", start: 2347.84, end: 2363.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Tomorrow morning, when the opening bell rings and the financial networks scream about the next imminent crisis, you are no longer the market's prey.", start: 2363.39, end: 2370.65),
                ReadAlongSentence(text: "You now operate with a ruthless, resilient system: you know how to leverage your local knowledge, run the financial forensics on an earnings engine, and execute strict exit protocols based on a company's true category rather than its stock price.", start: 2371.59, end: 2384.31),
                ReadAlongSentence(text: "You are no longer playing their gamified, high-frequency casino; you are playing the quiet, patient game of business ownership.", start: 2384.81, end: 2391.51),
                ReadAlongSentence(text: "So, trust the balance sheet, and just look around you—the edge has been yours the whole time, and now you finally know how to master it.", start: 2392.13, end: 2400.25),
            ]),
        ]
        books[4] = cores
        // Book 5
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Sanitized\" Trap", start: 8.22, end: 9.42),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the uncomfortable truth: if you are making investment decisions based solely on annual reports or CNBC headlines, you are already the \"sucker at the table.\"", start: 10.08, end: 19.46),
                ReadAlongSentence(text: "Why?", start: 20.1, end: 20.38),
                ReadAlongSentence(text: "Because that information has been sanitized by lawyers, polished by PR firms, and digested by millions of algorithms before you ever see it.", start: 21.04, end: 28.6),
                ReadAlongSentence(text: "Most investors fail because they analyze a stock like a consumer reading a menu.", start: 29.14, end: 33.56),
                ReadAlongSentence(text: "They look at the price and the description, assuming what is listed is exactly what will be served.", start: 34.44, end: 39.46),
                ReadAlongSentence(text: "But the real story—the one that drives 10x returns or prevents catastrophic losses—is never on the menu.", start: 39.96, end: 46.23),
                ReadAlongSentence(text: "It’s in the kitchen.", start: 47.1, end: 48.02),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Gossip Network", start: 48.56, end: 49.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Philip Fisher didn’t trust the menu.", start: 50.52, end: 52.23),
                ReadAlongSentence(text: "He called his method \"Scuttlebutt\"—an old naval term for the gossip around the water barrel.", start: 52.65, end: 57.81),
                ReadAlongSentence(text: "Fisher’s genius wasn't in analyzing balance sheets, but in acting like a detective.", start: 58.04, end: 62.48),
                ReadAlongSentence(text: "He believed that the most honest information about a company (Company A) never came from Company A itself.", start: 62.75, end: 69.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Instead, Fisher would go to Company B—their fiercest competitor—and ask, \"What is Company A doing that worries you?\"", start: 69.3, end: 76.26),
                ReadAlongSentence(text: "He would talk to suppliers, customers, and even former employees.", start: 76.94, end: 80.2),
                ReadAlongSentence(text: "He found that while a CEO might lie about their growth, a competitor will never lie about who they are losing customers to.", start: 80.84, end: 87.08),
                ReadAlongSentence(text: "This triangulation of \"gossip\" creates a 3D picture of reality that a spreadsheet never could.", start: 87.6, end: 93.04),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Digital Forensics", start: 93.64, end: 94.62),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Fisher had to rely on telephone calls and lunch meetings; you have a supercomputer in your pocket.", start: 95.16, end: 100.1),
                ReadAlongSentence(text: "Today, \"Scuttlebutt\" is digital forensics.", start: 100.7, end: 103.06),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Employee Sentiment: Don’t just read the ESG report.", start: 103.62, end: 106.76),
                ReadAlongSentence(text: "Go to Glassdoor or Blind.", start: 107.48, end: 109.34),
                ReadAlongSentence(text: "Are the engineers at that AI startup complaining about \"spaghetti code\" and high turnover?", start: 110.06, end: 114.84),
                ReadAlongSentence(text: "That’s a sell signal no earnings call will reveal.", start: 115.58, end: 118.04),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Customer Reality: If you’re looking at a consumer brand, ignore the projected sales deck.", start: 118.66, end: 123.7),
                ReadAlongSentence(text: "Go to Reddit or Twitter/X.", start: 124.46, end: 126.42),
                ReadAlongSentence(text: "Are early adopters raving about the product, or are they complaining about shipping delays?", start: 127.54, end: 132.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Supply Chain Checks: In the age of global logistics, tracking import data or supplier contracts can tell you if a company is actually ramping up production before they announce it.", start: 132.94, end: 142.38),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Better Mousetrap\" Fallacy", start: 188.41, end: 189.87),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the most expensive mistake you will ever make: assuming the best product wins.", start: 190.79, end: 195.03),
                ReadAlongSentence(text: "You find a tech company with faster chips, cleaner code, or a revolutionary drug.", start: 195.65, end: 200.03),
                ReadAlongSentence(text: "You pile in, convinced the world will beat a path to their door.", start: 200.55, end: 203.75),
                ReadAlongSentence(text: "One year later, the stock is flat, and a competitor with inferior tech is eating their lunch.", start: 204.45, end: 209.51),
                ReadAlongSentence(text: "Why?", start: 210.13, end: 210.41),
                ReadAlongSentence(text: "You fell for the \"Engineer’s Delusion.\"", start: 210.93, end: 212.77),
                ReadAlongSentence(text: "You audited the engine (the innovation) but ignored the transmission (the sales force).", start: 213.31, end: 217.69),
                ReadAlongSentence(text: "An engine without a transmission just makes noise; it doesn't move the car.", start: 218.41, end: 222.31),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Invisible Army", start: 223.07, end: 224.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Philip Fisher refused to invest in \"lab experiments.\"", start: 225.15, end: 227.91),
                ReadAlongSentence(text: "One of his famous fifteen points asks a simple question: does the company have an above-average sales organization?", start: 228.22, end: 235.34),
                ReadAlongSentence(text: "He warned that very few products are so good that they reach their full sales without expert selling.", start: 235.34, end: 241.58),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He knew that without a ruthless, efficient mechanism to educate the customer, innovation is just an expensive hobby.", start: 241.89, end: 248.25),
                ReadAlongSentence(text: "He looked for companies that treated their salespeople with the same reverence as their scientists.", start: 248.87, end: 253.31),
                ReadAlongSentence(text: "Fisher believed that good production, good research, and good selling are all needed.", start: 253.49, end: 258.77),
                ReadAlongSentence(text: "If one is weak, the company will struggle.", start: 258.77, end: 261.41),
                ReadAlongSentence(text: "The \"Common Stock\" winner wasn't just an inventor; it was a master storyteller.", start: 261.85, end: 266.39),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Distribution Moat", start: 267.27, end: 268.35),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the digital age, the most effective salesperson often isn’t a human in a suit; it’s the code itself.", start: 269.15, end: 274.57),
                ReadAlongSentence(text: "Fisher’s obsession with the \"sales organization\" has evolved into what we now call Product-Led Growth (PLG).", start: 275.44, end: 281.58),
                ReadAlongSentence(text: "Look at the battle between Slack and HipChat.", start: 282.6, end: 284.76),
                ReadAlongSentence(text: "HipChat had the first-mover advantage, but Slack didn't just build a chat app; they engineered a viral sales loop directly into the user experience.", start: 285.34, end: 293.52),
                ReadAlongSentence(text: "Fisher would tell you today that if a user needs a manual or a sales call just to start using the software, the engine is already stalling.", start: 294.36, end: 301.56),
                ReadAlongSentence(text: "The product must sell itself before the sales team even picks up the phone.", start: 302.2, end: 305.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This distinction is currently deciding the winners in the AI gold rush.", start: 306.64, end: 310.26),
                ReadAlongSentence(text: "Right now, thousands of startups are wrapping the exact same underlying models (LLMs) and claiming they have a revolutionary engine.", start: 310.82, end: 318.78),
                ReadAlongSentence(text: "They don't.", start: 319.38, end: 319.88),
                ReadAlongSentence(text: "The moat today isn't the algorithm, which is rapidly becoming a commodity; it’s the workflow and the community.", start: 321.66, end: 327.42),
                ReadAlongSentence(text: "A crypto project might have groundbreaking sharding technology, but if their Discord server is a ghost town or their documentation is impenetrable, the 'engine' is worthless.", start: 328.12, end: 338.08),
                ReadAlongSentence(text: "You must look for companies that obsess over the integration of their tech into daily life, not just the tech itself.", start: 338.74, end: 344.62),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Visionary\" Trap", start: 388.35, end: 389.43),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You watch the keynote.", start: 390.03, end: 391.17),
                ReadAlongSentence(text: "The CEO strides across the stage in a leather jacket, promising to revolutionize the industry with a single algorithm.", start: 391.73, end: 398.11),
                ReadAlongSentence(text: "You are hooked.", start: 398.81, end: 399.65),
                ReadAlongSentence(text: "You buy the stock.", start: 400.15, end: 401.03),
                ReadAlongSentence(text: "Six months later, you are down 40%.", start: 401.67, end: 403.21),
                ReadAlongSentence(text: "Why?", start: 404.77, end: 405.07),
                ReadAlongSentence(text: "Because you bought the sales pitch, not the operator.", start: 405.69, end: 408.61),
                ReadAlongSentence(text: "You fell for the \"Charisma Trap.\"", start: 409.05, end: 410.51),
                ReadAlongSentence(text: "Most investors fail here because they assess a captain only when the sea is calm.", start: 411.19, end: 415.27),
                ReadAlongSentence(text: "But a CEO’s true DNA isn't revealed in the CNBC interview when the stock is at an all-time high; it is revealed in the silence that follows a disaster.", start: 415.93, end: 424.65),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Clam\" Test", start: 425.17, end: 426.33),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Philip Fisher had a ruthless litmus test for management: The \"Clam\" Factor.", start: 426.99, end: 430.93),
                ReadAlongSentence(text: "He tells the story of management teams that were the darlings of Wall Street—friendly, accessible, and constantly issuing press releases—as long as the charts were green.", start: 431.65, end: 440.37),
                ReadAlongSentence(text: "But the moment a factory burned down or a product failed, the phone lines went dead.", start: 441.01, end: 445.59),
                ReadAlongSentence(text: "They \"clammed up.\"", start: 446.11, end: 447.01),
                ReadAlongSentence(text: "Fisher stayed away from companies like that.", start: 447.22, end: 449.82),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He realized that a management team that hides from its shareholders during a crisis lacks the fundamental integrity to build long-term wealth.", start: 450.18, end: 457.7),
                ReadAlongSentence(text: "He hunted for the rare leaders who were more talkative when losing money than when making it.", start: 458.4, end: 462.54),
                ReadAlongSentence(text: "For Fisher, candor in a crisis was the only true indicator of a company’s survival instinct.", start: 463.08, end: 468.1),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Era of the \"Twitter Meltdown\"", start: 468.64, end: 470.37),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, the \"Clam\" has evolved into the \"Deflector.\"", start: 471.08, end: 474.73),
                ReadAlongSentence(text: "We live in the age of the Cult CEO, where leaders often use social media to bypass scrutiny.", start: 475.52, end: 481.05),
                ReadAlongSentence(text: "Look at the crypto collapse of FTX.", start: 481.91, end: 484.07),
                ReadAlongSentence(text: "Investors were blinded by the effective altruism and the media persona, missing the complete lack of internal controls.", start: 484.79, end: 491.57),
                ReadAlongSentence(text: "The red flag wasn't silence; it was the noise of distraction.", start: 492.17, end: 495.41),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, you must analyze how a CEO handles \"technical debt\" and remote culture.", start: 496.09, end: 500.77),
                ReadAlongSentence(text: "When a tech giant misses a quarter, does the CEO take the blame for over-hiring, or do they blame \"lazy remote workers\" and demand a return to the office?", start: 501.47, end: 509.63),
                ReadAlongSentence(text: "The latter is a modern \"Clam\"—a leader refusing to own their strategic failure.", start: 510.15, end: 514.49),
                ReadAlongSentence(text: "True \"Management DNA\" in the 2020s looks like Jensen Huang at NVIDIA or Satya Nadella at Microsoft, who dissect their own failures publicly before the market can do it for them.", start: 515.17, end: 525.07),
                ReadAlongSentence(text: "They treat the shareholders as partners, not an audience to be managed.", start: 525.89, end: 529.27),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Limit Order\" Tragedy", start: 578.28, end: 579.9),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is how you lose a fortune while trying to save lunch money.", start: 580.68, end: 584.0),
                ReadAlongSentence(text: "You find the perfect company.", start: 584.7, end: 586.38),
                ReadAlongSentence(text: "You’ve done the \"Scuttlebutt.\"", start: 586.98, end: 588.06),
                ReadAlongSentence(text: "You know it’s the next big thing.", start: 588.56, end: 590.18),
                ReadAlongSentence(text: "The stock is trading at $50.50.", start: 590.82, end: 592.06),
                ReadAlongSentence(text: "You, trying to be a \"smart\" trader, put in a limit order at $50.00.", start: 593.42, end: 596.74),
                ReadAlongSentence(text: "You want that psychological win of getting a bargain.", start: 599.06, end: 601.76),
                ReadAlongSentence(text: "The stock dips to $50.05, then turns around and runs to $500.", start: 602.26, end: 606.38),
                ReadAlongSentence(text: "You missed a gain of almost 900% because you were haggling over 50 cents.", start: 607.69, end: 612.85),
                ReadAlongSentence(text: "Most investors fail not because they pick the wrong stock, but because they treat a generational asset like a used car, refusing to buy unless the sticker price is slashed.", start: 613.02, end: 622.78),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Eighths and Quarters\" Trap", start: 623.62, end: 625.47),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Philip Fisher saw this destroy more wealth than any bear market.", start: 626.05, end: 629.51),
                ReadAlongSentence(text: "He tells the story of an investor who identified a small, high-growth manufacturing company.", start: 630.01, end: 634.99),
                ReadAlongSentence(text: "The stock was trading around $35.50.", start: 636.01, end: 637.31),
                ReadAlongSentence(text: "The investor decided the \"fair value\" was exactly $35.00.", start: 639.29, end: 642.21),
                ReadAlongSentence(text: "He refused to pay the extra 50 cents—back then, stocks traded in \"eighths and quarters.\"", start: 644.35, end: 649.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He placed his order for 100 shares at $35.00 and waited.", start: 649.68, end: 654.52),
                ReadAlongSentence(text: "The stock never sold at $35.00 again.", start: 654.52, end: 658.01),
                ReadAlongSentence(text: "Almost twenty-five years later, counting the splits and stock dividends, each of those shares was worth more than $500.", start: 658.01, end: 666.05),
                ReadAlongSentence(text: "To save $50, he gave up more than $46,000.", start: 666.05, end: 671.01),
                ReadAlongSentence(text: "The investor had been \"right\" about everything—the product, the management, the growth—except the price.", start: 671.32, end: 677.14),
                ReadAlongSentence(text: "Fisher’s rule became absolute: If the company is truly a \"Common Stock\" compounder, the current price is almost irrelevant in the long run.", start: 677.66, end: 685.6),
                ReadAlongSentence(text: "Buying \"at the market\" is the only way to ensure you actually get a seat on the rocket.", start: 686.32, end: 690.1),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Algorithm Food", start: 690.27, end: 691.63),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In Fisher’s day, you were competing with other humans.", start: 691.91, end: 694.63),
                ReadAlongSentence(text: "Today, you are competing with High-Frequency Trading (HFT) algorithms that can see your limit order and front-run it.", start: 695.19, end: 701.55),
                ReadAlongSentence(text: "If you are trying to \"time\" an entry into a volatile asset like Bitcoin or a high-beta AI stock like NVIDIA, you are playing a losing game.", start: 702.13, end: 710.59),
                ReadAlongSentence(text: "These assets don't move in straight lines; they move in violent steps.", start: 711.33, end: 715.57),
                ReadAlongSentence(text: "If you wait for the \"perfect pullback\" in a parabolic trend (like the AI boom), you will likely be left on the platform.", start: 716.15, end: 722.63),
                ReadAlongSentence(text: "The modern market moves too fast for \"sniper\" precision on price.", start: 723.23, end: 727.03),
                ReadAlongSentence(text: "The only precision that matters is \"sniper\" precision on quality.", start: 727.93, end: 731.75),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Taking Profits\" Fallacy", start: 782.96, end: 784.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is the most painful lesson you will ever learn: you will likely make more money from the one stock you didn't sell than from all the brilliant trades you did.", start: 785.38, end: 793.44),
                ReadAlongSentence(text: "The amateur investor feels an itch when a stock goes up 50%.", start: 794.0, end: 796.66),
                ReadAlongSentence(text: "They think, \"I should take some chips off the table.\"", start: 798.18, end: 800.6),
                ReadAlongSentence(text: "They sell the winner and put that money into a \"cheaper\" stock that hasn't moved yet.", start: 801.04, end: 804.72),
                ReadAlongSentence(text: "This is called \"watering the weeds and cutting the flowers.\"", start: 805.44, end: 808.36),
                ReadAlongSentence(text: "You are systematically killing your compounders to feed your losers.", start: 809.08, end: 812.4),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Classmate Deal", start: 812.59, end: 814.27),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Philip Fisher explained this with a simple story.", start: 814.27, end: 817.39),
                ReadAlongSentence(text: "Imagine it is the day you finish college.", start: 817.39, end: 820.07),
                ReadAlongSentence(text: "All your classmates need cash right now.", start: 820.07, end: 822.71),
                ReadAlongSentence(text: "Each one offers you the same deal: give me money today, and I will give you a share of everything I earn for the rest of my life.", start: 822.71, end: 829.99),
                ReadAlongSentence(text: "You pick the classmates you believe in most.", start: 829.99, end: 832.55),
                ReadAlongSentence(text: "Ten years later, one of them is a huge success.", start: 832.55, end: 836.11),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Then someone offers you six times your money for that deal.", start: 836.11, end: 840.01),
                ReadAlongSentence(text: "Would you sell it, just because it went up, and give the money to a classmate who is going nowhere?", start: 840.01, end: 845.77),
                ReadAlongSentence(text: "Of course not.", start: 845.77, end: 846.85),
                ReadAlongSentence(text: "But investors do this with stocks every day.", start: 846.85, end: 849.89),
                ReadAlongSentence(text: "Fisher gave only three good reasons to sell: you made a mistake when you bought, the business has changed for the worse (Core 1, 2, or 3 breaks), or you have found a clearly better company.", start: 849.89, end: 860.09),
                ReadAlongSentence(text: "A higher price alone is never a reason.", start: 860.09, end: 863.03),
                ReadAlongSentence(text: "And when you do sell a winner, you also pay tax on the gain.", start: 863.03, end: 867.07),
                ReadAlongSentence(text: "If the job of the company is to grow, your job is to do nothing.", start: 867.65, end: 871.25),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Volatility Tax", start: 871.6, end: 873.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the crypto and tech era, the \"tax\" isn't just from the IRS; it's the volatility.", start: 873.65, end: 878.71),
                ReadAlongSentence(text: "Look at Amazon or Bitcoin.", start: 879.57, end: 881.23),
                ReadAlongSentence(text: "To capture the 10,000% gains, you had to sit through multiple drawdowns of 50%, 70%, even 90%.", start: 881.79, end: 888.21),
                ReadAlongSentence(text: "If you sold Bitcoin in 2013 because it \"doubled too fast,\" you missed the defining asset class of the decade.", start: 889.49, end: 896.15),
                ReadAlongSentence(text: "The same applies to early Tesla investors.", start: 896.95, end: 899.36),
                ReadAlongSentence(text: "The \"Forever Hold\" isn't about stubbornness; it's about recognizing that true disruption takes decades, not quarters, to play out.", start: 899.89, end: 907.41),
                ReadAlongSentence(text: "If you own an ETF like QQQ, you are effectively outsourcing this \"holding\" discipline—the index automatically holds the winners and drops the losers.", start: 908.06, end: 917.5),
                ReadAlongSentence(text: "But if you are picking individual stocks, you must be the algorithm that refuses to sell just because the ride gets bumpy.", start: 918.12, end: 924.3),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Macro\" Illusion", start: 964.18, end: 965.52),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is why you panic-sold at the bottom: You listened to a \"Macro Tourist.\"", start: 966.1, end: 970.8),
                ReadAlongSentence(text: "You let a stranger on television, who has never analyzed the specific company you own, convince you that the entire economy is collapsing.", start: 971.46, end: 978.68),
                ReadAlongSentence(text: "You looked at the \"market\" instead of the business.", start: 979.52, end: 981.7),
                ReadAlongSentence(text: "You obsessed over interest rates, election polls, and GDP forecasts—variables you cannot control and definitely cannot predict.", start: 982.3, end: 990.08),
                ReadAlongSentence(text: "Most investors fail because they treat the stock market like a voting machine, trying to guess what other people will do, rather than a weighing machine that measures what the company is doing.", start: 990.78, end: 1000.06),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Dividend\" Trap", start: 1000.92, end: 1002.04),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Philip Fisher saw investors constantly seduced by the wrong metrics.", start: 1002.52, end: 1006.22),
                ReadAlongSentence(text: "One of his most famous \"Don'ts\" was: \"Don't buy a stock just because the annual report has a nice tone.\"", start: 1006.98, end: 1012.78),
                ReadAlongSentence(text: "But his deeper lesson was about ignoring the crowd’s obsession with \"safety.\"", start: 1013.28, end: 1016.5),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of investors who would pass on a high-growth technology company because it didn’t pay a dividend.", start: 1017.36, end: 1023.1),
                ReadAlongSentence(text: "They wanted the \"safe,\" tangible check in the mail.", start: 1023.74, end: 1026.4),
                ReadAlongSentence(text: "They flocked to stagnant companies that paid 5% yields but whose stock price slowly bled to death over decades.", start: 1027.2, end: 1032.83),
                ReadAlongSentence(text: "Fisher realized that \"income\" is often a mask for a dying business.", start: 1033.44, end: 1037.05),
                ReadAlongSentence(text: "A company that pays out all its profits has admitted it has no more ideas on how to grow.", start: 1037.85, end: 1042.51),
                ReadAlongSentence(text: "The \"safe\" crowd was actually taking the biggest risk of all: the risk of obsolescence.", start: 1043.37, end: 1048.51),
                ReadAlongSentence(text: "He taught that true safety isn't in a dividend check; it's in a profit margin that is expanding.", start: 1049.29, end: 1053.89),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Algorithm of Fear", start: 1054.39, end: 1055.75),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the noise isn't just a quarterly report; it’s a 24/7 algorithmic assault.", start: 1056.25, end: 1061.51),
                ReadAlongSentence(text: "If you open Twitter/X or turn on CNBC, you are bombarded with \"Recession Imminent\" or \"Crypto is Dead\" headlines.", start: 1062.17, end: 1068.81),
                ReadAlongSentence(text: "These platforms are designed to maximize engagement, and fear drives engagement.", start: 1069.49, end: 1074.35),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The \"Fed\" Obsession: In 2023, every \"expert\" predicted a recession.", start: 1074.85, end: 1080.07),
                ReadAlongSentence(text: "If you sold your tech stocks (like Meta or NVIDIA) because you were scared of the Fed raising rates, you missed one of the greatest rallies in history.", start: 1080.85, end: 1087.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The \"Narrative\" vs. Numbers: Look at Netflix in 2022.", start: 1088.17, end: 1093.01),
                ReadAlongSentence(text: "The narrative was \"streaming is over.\"", start: 1093.56, end: 1095.76),
                ReadAlongSentence(text: "The stock crashed.", start: 1096.2, end: 1097.3),
                ReadAlongSentence(text: "But the numbers told a calmer story.", start: 1097.68, end: 1100.0),
                ReadAlongSentence(text: "Netflix did lose subscribers for two quarters, but it was still making billions in profit, and by the autumn it was growing again.", start: 1100.0, end: 1107.56),
                ReadAlongSentence(text: "If you listened to the noise, you sold.", start: 1107.97, end: 1110.13),
                ReadAlongSentence(text: "If you looked at the \"Engine\" (Core 2), you bought.", start: 1110.71, end: 1113.26),
            ]),
        ]
        books[5] = cores
        // Book 6
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The House Always Wins", start: 10.4, end: 11.94),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Listen closely.", start: 12.48, end: 13.5),
                ReadAlongSentence(text: "The reason most intelligent people fail at building wealth isn’t that they pick the wrong stocks.", start: 14.0, end: 19.2),
                ReadAlongSentence(text: "It’s that they are playing the wrong game entirely.", start: 19.82, end: 22.78),
                ReadAlongSentence(text: "You’ve been trained to believe that \"investing\" means outsmarting the person on the other side of the screen—finding that hidden gem before the crowd does.", start: 23.34, end: 32.4),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But here is the dirty secret the finance industry spends billions to hide: The stock market is a closed system.", start: 32.86, end: 40.1),
                ReadAlongSentence(text: "It’s a giant pie.", start: 40.62, end: 41.96),
                ReadAlongSentence(text: "If you take a bigger slice, someone else must take a smaller one.", start: 42.48, end: 45.64),
                ReadAlongSentence(text: "But standing between you and that pie is a massive industry of croupiers, dealers, and fixers.", start: 45.9, end: 51.96),
                ReadAlongSentence(text: "They don't care if the pie grows or shrinks, as long as they get their commission for cutting the slices.", start: 52.4, end: 57.22),
                ReadAlongSentence(text: "Before we even talk about strategy, we have to stop the bleeding.", start: 57.7, end: 61.52),
                ReadAlongSentence(text: "You aren't losing to the market; you are losing to the \"helpers.\"", start: 61.9, end: 64.82),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Parable: The Gotrocks Family", start: 65.42, end: 67.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In our source material, the author illustrates this with a brilliant metaphor: The Parable of the Gotrocks.", start: 67.94, end: 73.5),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine a wealthy family, the Gotrocks, who own 100% of the stock market.", start: 74.06, end: 79.16),
                ReadAlongSentence(text: "Every year, they reap the rewards of corporate America—dividends and earnings growth.", start: 79.5, end: 84.44),
                ReadAlongSentence(text: "They grow wealthier simply by sitting still.", start: 84.82, end: 87.34),
                ReadAlongSentence(text: "But then, a few smooth-talking \"Helpers\" (brokers) arrive.", start: 87.66, end: 91.88),
                ReadAlongSentence(text: "They convince cousin Jimmy that he can earn more if he sells his shares to cousin Sally.", start: 92.24, end: 96.72),
                ReadAlongSentence(text: "The Helpers take a fee for the transaction.", start: 97.22, end: 99.28),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Soon, the whole family is frantically swapping shares, hiring \"Managers\" to pick the best shares and \"Consultants\" to pick the best Managers.", start: 99.78, end: 108.41),
                ReadAlongSentence(text: "The result?", start: 108.84, end: 109.42),
                ReadAlongSentence(text: "The family’s total wealth begins to shrink.", start: 109.84, end: 112.27),
                ReadAlongSentence(text: "They are still owning the same companies, but now they are paying 20% of their profits to the Helpers.", start: 112.67, end: 118.75),
                ReadAlongSentence(text: "The lesson is ruthless in its simplicity: In investing, you get what you don't pay for.", start: 119.14, end: 124.89),
                ReadAlongSentence(text: "The Helpers add zero value; they subtract it.", start: 125.69, end: 129.01),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Trap: The Gamification of Speculation", start: 129.43, end: 132.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the \"Helpers\" don't just look like guys in suits on Wall Street; they look like fun, colorful apps on your phone.", start: 133.13, end: 140.29),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern version of the Gotrocks tragedy is happening right now in sectors like Crypto, AI, or Clean Energy.", start: 140.73, end: 147.99),
                ReadAlongSentence(text: "You see a \"commission-free\" trading app and think you’ve beaten the system.", start: 148.57, end: 152.67),
                ReadAlongSentence(text: "You haven't.", start: 153.17, end: 153.69),
                ReadAlongSentence(text: "When you trade the latest hot AI stock or chase a meme coin, you are generating data (Payment for Order Flow) that the app sells to high-frequency traders.", start: 154.15, end: 163.91),
                ReadAlongSentence(text: "You are the product.", start: 164.41, end: 165.69),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Every time you click \"trade\" to chase a cybersecurity trend or dump a stock because of a Trade War headline, you are effectively paying a toll.", start: 166.19, end: 174.65),
                ReadAlongSentence(text: "The friction has moved from expensive broker fees to invisible spreads and behavioral nudges designed to make you trade more.", start: 175.05, end: 182.39),
                ReadAlongSentence(text: "The \"Helpers\" have just digitized their skimming operation.", start: 182.87, end: 185.82),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Optical Illusion of Wealth", start: 231.15, end: 232.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a dangerous optical illusion that blinds almost everyone who opens a brokerage app.", start: 233.09, end: 238.71),
                ReadAlongSentence(text: "You see a green line going up, and you think you are \"winning.\"", start: 239.13, end: 242.23),
                ReadAlongSentence(text: "You see a red line going down, and you think you are \"losing.\"", start: 242.67, end: 246.09),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is the friction that destroys portfolios.", start: 246.53, end: 249.07),
                ReadAlongSentence(text: "You have been conditioned to believe that the price of a stock is the same thing as the value of the business.", start: 249.79, end: 255.85),
                ReadAlongSentence(text: "They are not.", start: 256.29, end: 256.95),
                ReadAlongSentence(text: "In fact, in the short term, they are often total opposites.", start: 257.47, end: 261.33),
                ReadAlongSentence(text: "Most investors fail because they are playing a game of psychological warfare against millions of strangers, trying to guess what they will pay for a stock tomorrow, rather than focusing on what the company actually does.", start: 261.73, end: 273.41),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The Tale of Two Games", start: 273.89, end: 276.17),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author, borrowing an idea from the business school dean Roger Martin, tells us that the stock market is actually two separate games played on the same field.", start: 277.35, end: 287.99),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Game One is \"The Real Market.\"", start: 288.24, end: 290.2),
                ReadAlongSentence(text: "This is the boring, slow game where companies—let’s say, a beverage giant or a manufacturer—sell products, pay rent, and distribute their profits to you as dividends.", start: 290.7, end: 301.04),
                ReadAlongSentence(text: "This game is driven by hard math: earnings growth and dividend yields.", start: 301.4, end: 305.6),
                ReadAlongSentence(text: "It is the \"Weighing Machine.\"", start: 306.04, end: 307.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Game Two is \"The Expectations Market.\"", start: 308.22, end: 311.14),
                ReadAlongSentence(text: "This is the loud, frantic game where investors bet on how much other investors will pay for those earnings in the future.", start: 311.68, end: 318.52),
                ReadAlongSentence(text: "This is the \"Voting Machine.\"", start: 318.9, end: 320.62),
                ReadAlongSentence(text: "The author illustrates this with the historic bubbles of the past: companies whose earnings (The Real Market) were solid, but whose stock prices (The Expectations Market) detached from reality, soared into the stratosphere, and inevitably crashed back to earth.", start: 321.04, end: 336.32),
                ReadAlongSentence(text: "The lesson?", start: 336.79, end: 337.4),
                ReadAlongSentence(text: "The \"Real Market\" always wins in the end.", start: 337.85, end: 340.46),
                ReadAlongSentence(text: "Speculation is just noise that cancels itself out over time.", start: 340.99, end: 344.29),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The AI Hall of Mirrors", start: 344.55, end: 347.37),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, this distinction is more critical—and harder to see—than ever.", start: 347.82, end: 352.21),
                ReadAlongSentence(text: "Look at the current explosion in Artificial Intelligence and Data Centers.", start: 352.75, end: 356.65),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The \"Real Market\" for AI is tangible: companies are building massive server farms, laying fiber optic cables, and selling software.", start: 357.15, end: 365.61),
                ReadAlongSentence(text: "There is real earnings growth here.", start: 366.07, end: 367.91),
                ReadAlongSentence(text: "But the \"Expectations Market\" has turned this into a casino.", start: 368.23, end: 371.37),
                ReadAlongSentence(text: "You see obscure tech stocks doubling overnight not because their profits doubled, but because the narrative changed.", start: 371.97, end: 378.77),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This applies perfectly to the crypto ecosystem or the \"clean energy\" boom.", start: 379.25, end: 384.37),
                ReadAlongSentence(text: "Often, the business of clean energy is growing steadily (solar panel installations are up), but the stocks are volatile wrecks because speculators piled in, drove the P/E ratios to the moon, and then fled.", start: 384.97, end: 396.61),
                ReadAlongSentence(text: "If you cannot distinguish the business (the solar panel sales) from the speculation (the stock price), you will panic when the price drops, even if the business is healthier than ever.", start: 397.21, end: 407.11),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Alpha Delusion", start: 438.34, end: 439.66),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the hardest pill to swallow.", start: 440.08, end: 442.1),
                ReadAlongSentence(text: "You have been told that if you study hard enough, read enough charts, and listen to enough podcasts, you can consistently beat the market.", start: 442.72, end: 449.86),
                ReadAlongSentence(text: "You believe that you can be the \"Alpha\"—the one who wins while others lose.", start: 450.44, end: 455.16),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But the market is not a classroom where everyone can get an \"A\" if they study.", start: 455.62, end: 459.44),
                ReadAlongSentence(text: "It is a poker table.", start: 460.0, end: 461.08),
                ReadAlongSentence(text: "For you to win a dollar of \"excess\" return, someone else must lose a dollar.", start: 461.46, end: 466.32),
                ReadAlongSentence(text: "And that \"someone else\" isn't a clueless amateur anymore.", start: 466.82, end: 469.68),
                ReadAlongSentence(text: "It is a Goldman Sachs algorithm, a sovereign wealth fund, or a Nobel Laureate.", start: 470.1, end: 475.46),
                ReadAlongSentence(text: "When you click \"buy\" on a hunch, that means someone else is selling, right?", start: 475.94, end: 480.18),
                ReadAlongSentence(text: "You have to ask: \"Who is on the other side of this trade, and why do they think I’m wrong?\"", start: 480.74, end: 485.54),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The Relentless Arithmetic", start: 485.9, end: 488.22),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author strips away the magic and leaves us with cold, hard arithmetic.", start: 488.74, end: 492.92),
                ReadAlongSentence(text: "He presents the \"Cost Matters Hypothesis.\"", start: 493.38, end: 495.84),
                ReadAlongSentence(text: "Imagine the market returns 10% this year.", start: 496.7, end: 499.46),
                ReadAlongSentence(text: "All investors, as a group, earn 10% before costs.", start: 500.08, end: 503.75),
                ReadAlongSentence(text: "But the financial system—the croupiers, the managers, the brokers—charges 2% to play the game.", start: 504.29, end: 510.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This means the average investor only takes home 8%.", start: 510.67, end: 513.26),
                ReadAlongSentence(text: "For you to get 12%, someone else must get 4%.", start: 514.49, end: 517.07),
                ReadAlongSentence(text: "It is a mathematical certainty.", start: 518.23, end: 519.95),
                ReadAlongSentence(text: "The author quotes Jack Meyer, who ran Harvard's endowment and called the investment business a \"giant scam.\"", start: 520.33, end: 528.16),
                ReadAlongSentence(text: "Its managers convince you they can find the winning stocks.", start: 528.16, end: 532.12),
                ReadAlongSentence(text: "But the data shows that over 15 or 20 years, almost no manager consistently wins.", start: 532.26, end: 537.9),
                ReadAlongSentence(text: "They are just flipping coins, and eventually, their luck runs out.", start: 538.39, end: 542.15),
                ReadAlongSentence(text: "The only winner is the house.", start: 542.59, end: 544.69),
                ReadAlongSentence(text: "The author acknowledges that yes, there are \"stars\"—the Warren Buffetts and Peter Lynchs of the world.", start: 545.21, end: 551.45),
                ReadAlongSentence(text: "But here is the catch: For every Buffett, there are a thousand managers who thought they were Buffett and failed.", start: 552.09, end: 558.39),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The Rise of the Machine", start: 558.81, end: 561.37),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the author's day, you were competing against men in trading pits.", start: 561.87, end: 565.61),
                ReadAlongSentence(text: "Today, you are competing against silicon.", start: 566.21, end: 568.51),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern context, \"Alpha\" has been eaten by code.", start: 568.91, end: 572.13),
                ReadAlongSentence(text: "High-frequency trading (HFT) firms use microwave towers to execute trades in microseconds, front-running news before it even hits your screen.", start: 572.45, end: 581.35),
                ReadAlongSentence(text: "In the crypto markets, \"MEV bots\" (Maximal Extractable Value) automatically drain value from retail traders.", start: 581.85, end: 588.97),
                ReadAlongSentence(text: "Even in the \"Value\" space, AI agents are scanning 10-Ks faster than you can open the file.", start: 589.53, end: 594.89),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "When you try to trade in and out of hot sectors like AI or Semiconductors, you are bringing a knife to a nuclear gunfight.", start: 595.25, end: 602.35),
                ReadAlongSentence(text: "The \"Smart Money\" isn't just smart; it's faster, richer, and more ruthless than you.", start: 602.75, end: 607.55),
                ReadAlongSentence(text: "The only way to win a rigged game is to refuse to play by their rules.", start: 608.25, end: 612.66),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Silent Heist", start: 676.69, end: 677.74),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a thief in your portfolio, and he is invisible.", start: 678.08, end: 681.51),
                ReadAlongSentence(text: "You spend hours researching whether \"Clean Energy\" or \"AI\" will boom next year, agonizing over getting a 10% return versus an 8% return.", start: 681.98, end: 691.03),
                ReadAlongSentence(text: "But while you are distracted by the upside, the \"Silent Heist\" is happening on the downside.", start: 691.43, end: 696.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The financial industry has mastered the art of presenting fees as \"small numbers.\"", start: 696.91, end: 701.56),
                ReadAlongSentence(text: "They say, \"It’s only 2%.\"", start: 701.9, end: 703.08),
                ReadAlongSentence(text: "You think, \"2% is nothing.", start: 704.58, end: 706.68),
                ReadAlongSentence(text: "I’ll still keep 98%.\"", start: 707.16, end: 707.82),
                ReadAlongSentence(text: "This is the single most expensive math error a human being can make.", start: 709.62, end: 713.56),
                ReadAlongSentence(text: "That \"tiny\" fee is not a one-time toll; it is a recurring cancer that metastasizes over time, consuming the majority of your wealth before you even retire.", start: 713.96, end: 724.88),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The Fourth Quartile Tragedy", start: 725.3, end: 727.54),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illustrates this with a terrifying bit of \"Humble Arithmetic.\"", start: 728.06, end: 732.32),
                ReadAlongSentence(text: "Imagine you invest a nest egg over an investment lifetime (about 50 years).", start: 733.06, end: 737.62),
                ReadAlongSentence(text: "The market is generous, giving you a steady 7% or 8% annual return.", start: 738.14, end: 743.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In Scenario A, you pay minimal costs.", start: 744.22, end: 746.92),
                ReadAlongSentence(text: "The \"Miracle of Compounding Returns\" works entirely for you.", start: 747.42, end: 751.14),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In Scenario B, you pay a \"modest\" 2.5% in total costs (management fees, transaction costs, and sales loads).", start: 751.96, end: 760.54),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The result?", start: 761.06, end: 761.56),
                ReadAlongSentence(text: "You don't lose 2.5% of your fortune.", start: 762.02, end: 765.14),
                ReadAlongSentence(text: "You lose nearly 70% of it.", start: 765.54, end: 768.22),
                ReadAlongSentence(text: "Yes, you heard that right, nearly 70%!", start: 768.68, end: 770.34),
                ReadAlongSentence(text: "The financial system—the \"croupiers\"—ends up taking more than two-thirds of the pie, leaving you, the one who took all the risk and put up all the capital, with the crumbs.", start: 771.89, end: 783.17),
                ReadAlongSentence(text: "The author’s lesson is stark: In investing, you get what you don't pay for.", start: 783.43, end: 787.57),
                ReadAlongSentence(text: "Costs are the only variable you can control with 100% certainty.", start: 788.23, end: 792.83),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The \"Thematic\" Trap", start: 793.43, end: 796.29),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, the \"2% Manager\" has been replaced by the \"Thematic ETF.\"", start: 796.95, end: 802.19),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Wall Street knows you want to invest in \"The Future\"—AI, Data Centers, Cybersecurity, or Remote Work.", start: 802.77, end: 809.61),
                ReadAlongSentence(text: "So, they package these exciting concepts into niche ETFs.", start: 810.15, end: 814.09),
                ReadAlongSentence(text: "Unlike a boring S&P 500 fund (which might charge 0.03%), these \"specialized\" funds often carry Expense Ratios of 0.75% or higher.", start: 814.47, end: 826.99),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Furthermore, in the world of Crypto, the costs are hidden in the \"Gas\" and the \"Spread.\"", start: 827.45, end: 832.11),
                ReadAlongSentence(text: "You might buy a meme coin thinking it's free, but the bid-ask spread (the difference between the buy and sell price) might be 1% instantly.", start: 832.61, end: 840.99),
                ReadAlongSentence(text: "If you trade in and out of that coin ten times a year, you have voluntarily paid a 10% tax on your own money.", start: 841.53, end: 848.81),
                ReadAlongSentence(text: "The modern \"Silent Heist\" isn't a check you write to a broker; it is the friction of hyper-activity in a gamified app.", start: 849.25, end: 856.63),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Government’s Invisible Equity", start: 889.84, end: 892.0),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a silent partner in your portfolio who contributes zero capital, takes zero risk, yet claims up to 37% of your profits.", start: 892.46, end: 900.7),
                ReadAlongSentence(text: "You know him as Uncle Sam.", start: 901.2, end: 902.66),
                ReadAlongSentence(text: "The friction here is a dangerous mental accounting error: you see a stock go up 20% and think you have made 20%.", start: 903.28, end: 909.74),
                ReadAlongSentence(text: "You haven't.", start: 909.98, end: 911.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most investors treat taxes as an afterthought, something to worry about in April.", start: 911.96, end: 916.48),
                ReadAlongSentence(text: "But in the mathematics of wealth, taxes are a compound interest penalty.", start: 917.0, end: 921.34),
                ReadAlongSentence(text: "Every time you sell a winner to buy a new stock, you trigger a \"taxable event.\"", start: 921.98, end: 926.46),
                ReadAlongSentence(text: "You are voluntarily severing the arm of your compound interest curve.", start: 927.0, end: 930.34),
                ReadAlongSentence(text: "You aren't just paying a bill; you are removing capital that could have been working for you for the next 30 years.", start: 930.82, end: 936.1),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The Tale of the \"Statue\" vs. The Trader", start: 936.5, end: 940.7),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illuminates this with a concept we can call the \"Tax Efficiency Gap.\"", start: 941.1, end: 945.7),
                ReadAlongSentence(text: "He compares two investors.", start: 946.3, end: 947.8),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Investor A owns an actively managed mutual fund.", start: 948.22, end: 951.66),
                ReadAlongSentence(text: "The manager is frantic, constantly selling \"overvalued\" stocks to buy \"undervalued\" ones.", start: 952.1, end: 957.86),
                ReadAlongSentence(text: "This fund has a turnover rate of 100%—meaning the entire portfolio is replaced every year.", start: 958.32, end: 964.98),
                ReadAlongSentence(text: "This generates massive short-term capital gains distributions, which are taxed at the highest income rates.", start: 965.62, end: 971.48),
                ReadAlongSentence(text: "Investor A is bleeding money every year, even if he never sells a single share of the fund itself.", start: 972.0, end: 977.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Investor B owns a broad market index fund.", start: 978.47, end: 981.5),
                ReadAlongSentence(text: "The fund manager does... nothing.", start: 982.03, end: 984.77),
                ReadAlongSentence(text: "He is a statue.", start: 985.15, end: 986.25),
                ReadAlongSentence(text: "He only sells if a company goes bankrupt or leaves the index.", start: 986.85, end: 990.11),
                ReadAlongSentence(text: "Because there is almost zero turnover, there are almost zero capital gains taxes.", start: 990.71, end: 995.91),
                ReadAlongSentence(text: "Investor B’s money compounds tax-deferred, growing like an IRA, simply because the vehicle is efficient.", start: 996.33, end: 1002.97),
                ReadAlongSentence(text: "The lesson?", start: 1003.43, end: 1004.07),
                ReadAlongSentence(text: "In investing, laziness is tax-efficient; activity is tax-punitive.", start: 1004.69, end: 1009.05),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The Crypto & ETF \"Shell Game\"", start: 1009.43, end: 1013.31),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the tax leak has turned into a flood, driven by the gamification of \"swapping.\"", start: 1013.69, end: 1019.21),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the modern Crypto investor.", start: 1019.91, end: 1021.83),
                ReadAlongSentence(text: "You swap Ethereum for Solana, then Solana for a \"Memecoin,\" then back to a Stablecoin.", start: 1022.41, end: 1027.75),
                ReadAlongSentence(text: "In your mind, you are just moving chips on a table.", start: 1028.13, end: 1031.35),
                ReadAlongSentence(text: "In the eyes of the IRS, every single swap is a sale and a purchase.", start: 1031.87, end: 1036.61),
                ReadAlongSentence(text: "You might trigger five taxable events in an hour.", start: 1037.05, end: 1040.03),
                ReadAlongSentence(text: "You could easily owe more in taxes than you have in cash if the market crashes after your trades.", start: 1040.67, end: 1045.95),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The same applies to the \"Sector Rotation\" game in stocks.", start: 1046.35, end: 1049.51),
                ReadAlongSentence(text: "You sell your \"Clean Energy\" ETF after a quick gain to buy a \"Data Center\" ETF because it's hot.", start: 1049.66, end: 1056.42),
                ReadAlongSentence(text: "You are converting potential long-term capital gains (usually taxed at 15% or 20%) into short-term gains (taxed at up to 37%).", start: 1056.42, end: 1067.18),
                ReadAlongSentence(text: "You are sprinting up an escalator that is moving down.", start: 1067.43, end: 1070.15),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Rearview Mirror Trap", start: 1076.93, end: 1078.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a fatal flaw in human psychology that the financial industry exploits with ruthless efficiency: We believe that what just happened is what will happen.", start: 1078.99, end: 1089.37),
                ReadAlongSentence(text: "When you see a fund with a \"5-Star Rating\" or a \"Top Performer 2024\" badge, your brain screams \"Safety!\" and \"Excellence!\"", start: 1089.91, end: 1097.52),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But in finance, the rearview mirror is broken.", start: 1097.91, end: 1100.8),
                ReadAlongSentence(text: "Buying a fund because it performed well last year is like betting on a roulette number because it just came up three times in a row.", start: 1101.38, end: 1108.54),
                ReadAlongSentence(text: "You are not buying \"excellence\"; you are buying \"peak valuation.\"", start: 1109.12, end: 1113.18),
                ReadAlongSentence(text: "You are arriving at the party exactly when the police are banging on the front door.", start: 1113.76, end: 1118.06),
                ReadAlongSentence(text: "The friction here is that you are chasing heat, but by the time you feel the warmth, the fire is already burning out.", start: 1118.54, end: 1124.88),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The Legend of the \"Comet\"", start: 1125.34, end: 1127.46),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author warns us to distinguish between \"Stars\" (permanent fixtures) and \"Comets\" (balls of gas that burn out).", start: 1127.86, end: 1134.66),
                ReadAlongSentence(text: "He tells the story of the \"Go-Go Years\" of the 1960s.", start: 1135.12, end: 1139.42),
                ReadAlongSentence(text: "There was a manager named Gerald Tsai who launched the Manhattan Fund.", start: 1139.84, end: 1143.36),
                ReadAlongSentence(text: "He was the \"financial wizard\" of his day, the genius who could do no wrong.", start: 1144.0, end: 1148.5),
                ReadAlongSentence(text: "His fund shot up like a rocket, attracting millions of dollars from investors desperate to get in on the magic.", start: 1148.98, end: 1155.7),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Then, gravity took over.", start: 1156.16, end: 1157.62),
                ReadAlongSentence(text: "The \"Reversion to the Mean\" kicked in.", start: 1157.98, end: 1160.04),
                ReadAlongSentence(text: "The Manhattan Fund didn't just underperform; it collapsed, losing 90% of its assets over the next few years.", start: 1160.27, end: 1168.47),
                ReadAlongSentence(text: "The author uses this tragedy to illustrate a statistical certainty: \"Yesterday’s winners are tomorrow’s losers.\"", start: 1168.65, end: 1174.99),
                ReadAlongSentence(text: "In one study, only about one in seven funds with a 5-star rating still had it ten years later.", start: 1175.37, end: 1182.81),
                ReadAlongSentence(text: "The \"Star\" system doesn't predict the future; it merely records the past.", start: 1182.98, end: 1187.28),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The \"Disruptor\" Delusion", start: 1187.72, end: 1190.8),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The \"Manhattan Fund\" has been reincarnated as the \"Disruptive Innovation\" ETF.", start: 1191.26, end: 1196.4),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Think of the recent obsession with \"star\" managers or the explosion of thematic ETFs focusing on \"AI Robotics\" or \"Crypto Miners.\"", start: 1196.94, end: 1205.14),
                ReadAlongSentence(text: "These funds post astronomical returns for one or two years.", start: 1205.66, end: 1209.26),
                ReadAlongSentence(text: "They appear on every CNBC segment.", start: 1209.64, end: 1212.46),
                ReadAlongSentence(text: "Influencers on Twitter crown the managers as visionaries.", start: 1213.04, end: 1216.58),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But look closer.", start: 1217.02, end: 1218.02),
                ReadAlongSentence(text: "These funds often concentrate their bets on high-risk, unprofitable tech stocks.", start: 1218.42, end: 1223.6),
                ReadAlongSentence(text: "When interest rates rise or the hype cycle breaks (as we saw in 2022), the \"Disruptor\" funds crash harder than the market.", start: 1224.12, end: 1231.34),
                ReadAlongSentence(text: "If you bought in after the 5-star year—which is what many retail investors do—you didn't buy the disruption; you paid for the bag.", start: 1231.65, end: 1241.17),
                ReadAlongSentence(text: "The \"Siren Song\" today is amplified by algorithms that feed you news about whoever is winning right now, blinding you to the cliff edge they are approaching.", start: 1241.45, end: 1251.27),
            ]),
        ]
        cores[7] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Treasure Hunter’s Curse", start: 1256.69, end: 1257.93),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "We are all born with a fatal flaw in our financial DNA: the belief that we are smarter than the average.", start: 1258.35, end: 1263.97),
                ReadAlongSentence(text: "The financial industry knows this.", start: 1264.47, end: 1266.37),
                ReadAlongSentence(text: "They treat the stock market like a vast, sandy beach and sell you a metal detector.", start: 1266.95, end: 1271.19),
                ReadAlongSentence(text: "They whisper that if you just study the charts hard enough, listen to the right podcasts, or subscribe to the premium newsletter, you will find the buried gold.", start: 1271.59, end: 1280.33),
                ReadAlongSentence(text: "You spend your days agonizing over whether to back \"Quantum Computing\" or \"Gene Editing,\" convinced that your research will reveal the next Amazon before the rest of the world catches on.", start: 1280.67, end: 1291.07),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The friction here is mathematical, and it is brutal.", start: 1291.57, end: 1294.25),
                ReadAlongSentence(text: "The stock market is not a beach full of gold; it is a graveyard of mediocrity dotted with a few spectacular supernovas.", start: 1294.59, end: 1301.73),
                ReadAlongSentence(text: "For every Apple, there are a thousand bankrupt startups.", start: 1302.25, end: 1305.63),
                ReadAlongSentence(text: "For every Bitcoin, there are ten thousand dead altcoins.", start: 1306.17, end: 1309.75),
                ReadAlongSentence(text: "Most investors fail because they exhaust themselves trying to find the needle, never realizing that the farm itself was for sale.", start: 1310.17, end: 1317.56),
                ReadAlongSentence(text: "They take on the risk of the needle (total loss) without ever guaranteeing the reward.", start: 1318.06, end: 1322.88),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The Laziest Man in the Room", start: 1323.36, end: 1325.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author, John Bogle, solved this problem with a metaphor so simple it insulted the entire financial establishment: \"Don't look for the needle in the haystack.", start: 1326.21, end: 1335.86),
                ReadAlongSentence(text: "Just buy the haystack!\"", start: 1336.26, end: 1337.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "To see why it works, imagine two investors.", start: 1337.65, end: 1341.29),
                ReadAlongSentence(text: "The first is the \"Picker.\"", start: 1341.54, end: 1342.94),
                ReadAlongSentence(text: "He is frantic.", start: 1343.38, end: 1344.18),
                ReadAlongSentence(text: "He reads annual reports until 2:00 AM, pays huge fees to managers, and constantly swaps one stock for another, trying to guess which company will survive.", start: 1344.56, end: 1354.56),
                ReadAlongSentence(text: "The second is the \"Haystack Owner.\"", start: 1354.92, end: 1356.9),
                ReadAlongSentence(text: "He is boring.", start: 1357.4, end: 1358.48),
                ReadAlongSentence(text: "He buys a single fund that owns a tiny slice of every public company in America.", start: 1359.04, end: 1364.28),
                ReadAlongSentence(text: "He goes to sleep.", start: 1364.82, end: 1365.72),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Over 50 years, a strange thing happens.", start: 1366.12, end: 1369.32),
                ReadAlongSentence(text: "The Picker misses the one or two stocks that drive all the market's returns—maybe he sold them too early, or maybe he never bought them at all.", start: 1369.86, end: 1378.0),
                ReadAlongSentence(text: "But the Haystack Owner?", start: 1378.4, end: 1379.42),
                ReadAlongSentence(text: "He owned the winners the entire time.", start: 1379.88, end: 1382.24),
                ReadAlongSentence(text: "He didn't have to find them; he simply couldn't miss them.", start: 1382.64, end: 1385.34),
                ReadAlongSentence(text: "By owning the entire market, he guaranteed that he would capture 100% of the innovation and growth of the corporate economy.", start: 1385.76, end: 1393.24),
                ReadAlongSentence(text: "He defeated the \"smart\" money by refusing to play their guessing game.", start: 1393.92, end: 1397.4),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The \"Magnificent Seven\" Paradox", start: 1397.84, end: 1400.96),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the \"Haystack\" strategy is not just a safety net; it is the only logical offense.", start: 1401.48, end: 1407.1),
                ReadAlongSentence(text: "The market has become incredibly top-heavy, dominated by what we now call the \"Magnificent Seven\" (companies like NVIDIA, Microsoft, Apple, etc.).", start: 1407.66, end: 1417.4),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2023 and 2024, if you tried to be clever and pick \"undervalued\" small-cap stocks, or if you bet heavily on a specific niche like \"Solar Energy\" or \"Electric Vehicles,\" you likely fell behind the market.", start: 1417.94, end: 1434.34),
                ReadAlongSentence(text: "Why?", start: 1434.68, end: 1434.94),
                ReadAlongSentence(text: "Because more than half of the market's return came from just those seven massive AI-adjacent companies.", start: 1435.52, end: 1442.4),
                ReadAlongSentence(text: "If you didn't own them, it was very hard to keep up.", start: 1442.4, end: 1446.72),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This applies perfectly to the current \"AI Super Cycle.\"", start: 1446.85, end: 1449.99),
                ReadAlongSentence(text: "You might be tempted to pick the specific startup making the cooling fans for data centers.", start: 1450.53, end: 1455.09),
                ReadAlongSentence(text: "That is a gamble.", start: 1455.45, end: 1456.91),
                ReadAlongSentence(text: "But if you buy the Total Market Index (the Haystack), you automatically own the chip designer (NVIDIA), the cloud provider (Microsoft), and the energy company powering the grid.", start: 1457.45, end: 1467.21),
                ReadAlongSentence(text: "You capitalize on the trend of AI without betting your life savings on which specific CEO will win the war.", start: 1467.67, end: 1474.23),
                ReadAlongSentence(text: "You turn the chaotic casino of \"stock picking\" into the reliable utility of \"capitalism capturing.\"", start: 1474.83, end: 1480.43),
            ]),
        ]
        cores[8] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Icarus Delusion", start: 1520.96, end: 1522.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a seduction in the stock market that destroys more wealth than any recession: the Parabola.", start: 1522.9, end: 1529.22),
                ReadAlongSentence(text: "You see a stock chart that looks like a vertical line—shooting straight to the moon—and your brain whispers, \"This is the new normal.\"", start: 1529.64, end: 1536.58),
                ReadAlongSentence(text: "You convince yourself that the rules have changed, that this company is so revolutionary it has escaped the laws of physics.", start: 1537.0, end: 1543.24),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The friction here is emotional.", start: 1543.62, end: 1545.38),
                ReadAlongSentence(text: "We are hardwired to chase momentum.", start: 1545.78, end: 1548.04),
                ReadAlongSentence(text: "When a stock doubles in a month, we feel a primal urge to jump on board, terrified of missing out.", start: 1548.34, end: 1553.86),
                ReadAlongSentence(text: "But in finance, what goes up abnormally fast doesn't just come down; it crashes.", start: 1554.32, end: 1559.14),
                ReadAlongSentence(text: "You aren't buying growth; you are buying the moment before the rubber band snaps.", start: 1559.78, end: 1564.18),
                ReadAlongSentence(text: "Most people fail because they mistake a temporary manic episode for a permanent shift in reality.", start: 1564.72, end: 1569.92),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The \"Nifty Fifty\" Massacre", start: 1570.28, end: 1572.62),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author, a historian of market folly, tells the story of the \"Nifty Fifty\" mania of the early 1970s.", start: 1573.12, end: 1580.16),
                ReadAlongSentence(text: "These were the \"AI darlings\" of their day—companies like Polaroid, Xerox, and Avon.", start: 1580.73, end: 1585.91),
                ReadAlongSentence(text: "They were considered \"one-decision\" stocks: buy them at any price and never sell.", start: 1586.51, end: 1591.47),
                ReadAlongSentence(text: "The most expensive ones traded at 80 or 90 times their earnings because investors believed their growth was infinite.", start: 1591.64, end: 1600.56),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Then, the \"Iron Law of Reversion to the Mean\" (RTM) kicked in.", start: 1600.72, end: 1604.62),
                ReadAlongSentence(text: "Bogle explains RTM as the gravitational force of finance.", start: 1605.2, end: 1609.3),
                ReadAlongSentence(text: "Corporate returns always gravitate back to the average over time.", start: 1609.86, end: 1613.46),
                ReadAlongSentence(text: "The \"Nifty Fifty\" didn't just stop going up; they collapsed, with famous names losing about 70% to 90% of their value.", start: 1613.72, end: 1623.92),
                ReadAlongSentence(text: "The companies were fine—Xerox didn't go out of business—but their valuations had detached from reality.", start: 1624.12, end: 1630.32),
                ReadAlongSentence(text: "The lesson?", start: 1630.68, end: 1631.18),
                ReadAlongSentence(text: "Trees do not grow to the sky.", start: 1631.64, end: 1633.24),
                ReadAlongSentence(text: "If a stock's price leaves its earnings behind, gravity will eventually pull it back down—usually with violence.", start: 1633.8, end: 1640.06),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The \"Super Cycle\" Trap", start: 1640.44, end: 1643.88),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Now, the \"Nifty Fifty\" has been replaced by the \"AI Super Cycle.\"", start: 1644.34, end: 1648.7),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Look at the recent explosion in Data Center stocks or the mania around specific \"AI Hardware\" manufacturers.", start: 1649.34, end: 1655.7),
                ReadAlongSentence(text: "You hear the exact same \"New Paradigm\" arguments: \"This time is different because of Generative AI!\" or \"Crypto is the future of money, so price doesn't matter!\"", start: 1656.22, end: 1666.16),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "We saw this recently with stocks like Super Micro Computer (SMCI) or various \"Altcoins.\"", start: 1666.7, end: 1673.06),
                ReadAlongSentence(text: "They went vertical, creating instant millionaires on paper.", start: 1673.5, end: 1676.52),
                ReadAlongSentence(text: "Then, RTM arrived.", start: 1677.02, end: 1678.38),
                ReadAlongSentence(text: "One bad earnings report, one regulatory headline, and the stock fell 50% in weeks.", start: 1678.82, end: 1684.5),
                ReadAlongSentence(text: "The \"Law of Gravity\" applies to everyone—even the company building the future.", start: 1685.07, end: 1689.51),
                ReadAlongSentence(text: "If the P/E ratio is expanding faster than the profits, you are essentially defying gravity without a parachute.", start: 1689.92, end: 1696.19),
                ReadAlongSentence(text: "When you buy into a \"Trade War\" beneficiary or a \"Remote Work\" darling after it has already tripled, you are not investing; you are volunteering to be the bag holder for the smart money that is already exiting.", start: 1696.61, end: 1709.29),
            ]),
        ]
        cores[9] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"All-Gas\" Suicide Pact", start: 1716.31, end: 1718.19),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a dangerous allergy in the modern investor's mind: an allergy to \"boring.\"", start: 1718.67, end: 1723.09),
                ReadAlongSentence(text: "You look at your portfolio and think, \"Why would I lend money to the government for a 4% yield when I could own NVIDIA or Bitcoin and make 40%?\"", start: 1723.61, end: 1731.29),
                ReadAlongSentence(text: "This logic seems flawless in a bull market.", start: 1732.57, end: 1734.71),
                ReadAlongSentence(text: "You view every dollar not in high-growth stocks as \"wasted capital.\"", start: 1735.13, end: 1739.31),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The friction here is that you are building a race car with a massive engine and absolutely no brakes.", start: 1739.71, end: 1745.79),
                ReadAlongSentence(text: "You are optimizing for speed, but you are ignoring survivability.", start: 1746.27, end: 1750.15),
                ReadAlongSentence(text: "Most investors fail not because they don't pick winners, but because they get shaken out of their winners.", start: 1750.77, end: 1756.37),
                ReadAlongSentence(text: "When the market drops 30%—and it will—the \"All-Gas\" investor panics and sells at the bottom to stop the pain.", start: 1756.77, end: 1763.99),
                ReadAlongSentence(text: "You don't need bonds to make you rich; you need them to keep you sane when the world is going crazy.", start: 1764.49, end: 1769.65),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The Anchor to Windward", start: 1770.17, end: 1772.25),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author, John Bogle, often used nautical metaphors to explain this unsexy truth.", start: 1772.73, end: 1777.93),
                ReadAlongSentence(text: "He viewed the stock market as a turbulent ocean.", start: 1778.39, end: 1780.97),
                ReadAlongSentence(text: "Stocks are the sails; they capture the wind and drive your wealth forward.", start: 1781.45, end: 1785.61),
                ReadAlongSentence(text: "But the wind is unpredictable.", start: 1785.93, end: 1787.33),
                ReadAlongSentence(text: "Sometimes it turns into a hurricane.", start: 1787.91, end: 1789.83),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Bogle argued that Bonds act as the \"Anchor to Windward\" (or the ballast in the ship).", start: 1790.39, end: 1795.88),
                ReadAlongSentence(text: "When the hurricane hits and stock prices are crashing, bonds usually hold their value or even go up (as investors flee to safety).", start: 1796.45, end: 1804.58),
                ReadAlongSentence(text: "Picture a \"Balanced Investor.\"", start: 1805.03, end: 1807.43),
                ReadAlongSentence(text: "While the aggressive \"Growth Investor\" is watching his net worth get cut in half during a crash—and is likely puking up his shares in a panic—the Balanced Investor looks at his bonds.", start: 1807.78, end: 1817.98),
                ReadAlongSentence(text: "They are steady.", start: 1818.36, end: 1818.96),
                ReadAlongSentence(text: "They offer a psychological cushion that allows him to say, \"I am down, but I am not out.\"", start: 1819.34, end: 1824.8),
                ReadAlongSentence(text: "The bonds don't drive the return; they ensure you survive the journey long enough to get the return.", start: 1825.44, end: 1830.82),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The \"Digital Gold\" Fallacy", start: 1831.14, end: 1834.44),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, the \"Anchor\" has been confusingly swapped for \"Digital Gold\" or \"Yield Farming.\"", start: 1834.88, end: 1840.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Many young investors today believe that Bitcoin or Ethereum is their \"hedge\" against the system.", start: 1840.94, end: 1846.66),
                ReadAlongSentence(text: "They think, \"If the stock market crashes, my Crypto will save me.\"", start: 1847.16, end: 1851.04),
                ReadAlongSentence(text: "But looking at the data from recent tech corrections (like 2022), we see the opposite: Crypto often correlates highly with speculative tech stocks.", start: 1851.86, end: 1861.32),
                ReadAlongSentence(text: "When AI and Data Center stocks crash, Crypto often crashes harder.", start: 1861.76, end: 1865.92),
                ReadAlongSentence(text: "That is not an anchor; that is just more sails.", start: 1866.44, end: 1870.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Similarly, \"High Yield\" fintech savings accounts or \"Stablecoin\" lending protocols are not bonds.", start: 1870.76, end: 1876.66),
                ReadAlongSentence(text: "They carry platform risk and regulatory risk.", start: 1877.06, end: 1880.28),
                ReadAlongSentence(text: "True bonds (like U.S. Treasuries) have often held steady, or even gone up, when stocks fell in a recession.", start: 1880.46, end: 1888.22),
                ReadAlongSentence(text: "If your portfolio is 100% Tesla, NVIDIA, and Solana, you don't have a portfolio; you have a single, leveraged bet on \"Risk On\" sentiment.", start: 1888.46, end: 1898.34),
                ReadAlongSentence(text: "When the mood changes, you have nowhere to hide.", start: 1898.78, end: 1901.3),
            ]),
        ]
        cores[10] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Weaponization of Access", start: 1939.03, end: 1940.93),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a paradox in modern finance: You have never had more access, yet you have never been more likely to blow yourself up.", start: 1941.39, end: 1949.71),
                ReadAlongSentence(text: "In the old days, if you wanted to bet on \"Cybersecurity\" or \"Lithium Mining,\" you had to call a broker, pay a huge commission, and buy specific stocks.", start: 1950.15, end: 1959.17),
                ReadAlongSentence(text: "The friction saved you.", start: 1959.59, end: 1960.91),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the financial industry has removed the friction.", start: 1961.51, end: 1964.93),
                ReadAlongSentence(text: "They have turned the stock market into a candy store.", start: 1965.45, end: 1968.17),
                ReadAlongSentence(text: "There is an ETF (Exchange Traded Fund) for everything—\"Gen Z Consumption,\" \"Space Exploration,\" \"Obesity Drugs.\"", start: 1968.69, end: 1976.35),
                ReadAlongSentence(text: "You see a headline about a Trade War, and within seconds, you can buy a \"Deglobalization ETF.\"", start: 1976.87, end: 1982.15),
                ReadAlongSentence(text: "The trap is subtle: You think you are \"diversifying\" because you bought a fund.", start: 1982.67, end: 1986.21),
                ReadAlongSentence(text: "In reality, you are just speculating on narrow, volatile themes with a product that looks safe but behaves like dynamite.", start: 1986.61, end: 1994.01),
                ReadAlongSentence(text: "The industry has weaponized access, handing you a bazooka and telling you it’s a water gun.", start: 1994.29, end: 1999.71),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Double-Edged Sword", start: 2000.13, end: 2001.51),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author, John Bogle, had a complicated relationship with the ETF.", start: 2001.99, end: 2006.25),
                ReadAlongSentence(text: "He actually launched the first index mutual fund for everyday investors.", start: 2006.62, end: 2011.5),
                ReadAlongSentence(text: "But when the first ETFs launched (like the \"Spider\" or SPY), he was horrified.", start: 2011.73, end: 2016.85),
                ReadAlongSentence(text: "He later called the ETF a wolf in sheep's clothing.", start: 2017.05, end: 2020.69),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of the ETF as a tool that was corrupted by its own utility.", start: 2020.77, end: 2025.99),
                ReadAlongSentence(text: "Think of the traditional index fund as a family sedan—boring, safe, and gets you to your destination (retirement).", start: 2026.27, end: 2034.83),
                ReadAlongSentence(text: "Bogle compared the ETF to a Purdey shotgun, a famous and very fine hunting gun.", start: 2034.83, end: 2040.95),
                ReadAlongSentence(text: "It is a powerful tool if you are a professional hunter (a trader), but if you leave it lying around the house, you are likely to blow your foot off.", start: 2041.11, end: 2048.31),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "His warning was prophetic.", start: 2048.79, end: 2050.53),
                ReadAlongSentence(text: "He saw that because ETFs could be traded instantly like stocks, investors would inevitably treat them like stocks.", start: 2050.87, end: 2058.78),
                ReadAlongSentence(text: "Instead of buying the \"Haystack\" and holding it for 50 years, they would trade the \"Haystack\" at 10:00 AM and sell it at 2:00 PM.", start: 2059.22, end: 2066.72),
                ReadAlongSentence(text: "He argued that the ETF structure encouraged the worst behavioral sin in investing: the illusion that you can time the market.", start: 2067.16, end: 2074.68),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The \"Thematic\" Shell Game", start: 2075.1, end: 2078.16),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, the \"Shotgun\" has evolved into a sniper rifle aimed at your wallet.", start: 2078.58, end: 2083.22),
                ReadAlongSentence(text: "The most dangerous trap today is the \"Thematic ETF.\"", start: 2083.78, end: 2087.28),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Wall Street knows you are smart enough to avoid high-fee mutual funds.", start: 2088.04, end: 2091.88),
                ReadAlongSentence(text: "So, they repackage active management as \"Thematic ETFs.\"", start: 2092.3, end: 2096.94),
                ReadAlongSentence(text: "You see funds for \"AI & Robotics,\" \"Clean Energy,\" \"Work From Home,\" or \"Next Gen Internet.\"", start: 2097.4, end: 2103.68),
                ReadAlongSentence(text: "These funds charge 0.60% or 0.75%—at least twenty times as much as a cheap S&P 500 ETF.", start: 2103.87, end: 2114.43),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Take the \"AI Data Center\" trend.", start: 2114.49, end: 2116.31),
                ReadAlongSentence(text: "You might rush to buy a niche ETF that holds cooling system manufacturers and chip designers.", start: 2116.79, end: 2122.15),
                ReadAlongSentence(text: "But look closely at the holdings.", start: 2122.55, end: 2124.09),
                ReadAlongSentence(text: "The top three stocks are likely NVIDIA, Microsoft, and Amazon.", start: 2124.45, end: 2128.27),
                ReadAlongSentence(text: "If you already own a total market fund, you already own these companies.", start: 2128.89, end: 2132.83),
                ReadAlongSentence(text: "You are paying a \"Thematic Tax\" of 0.75% just to double-count the same stocks you already have in your cheap index fund.", start: 2133.37, end: 2141.95),
                ReadAlongSentence(text: "The industry has tricked you into paying active fees for passive products by appealing to your desire to be part of the \"next big thing.\"", start: 2142.31, end: 2150.13),
            ]),
        ]
        cores[11] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Alchemy of Wall Street", start: 2193.61, end: 2195.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a term in finance invented purely to make you feel inadequate: \"Smart Beta.\"", start: 2195.47, end: 2200.36),
                ReadAlongSentence(text: "It implies, rather rudely, that the standard index fund you own is \"Dumb Beta.\"", start: 2200.84, end: 2206.07),
                ReadAlongSentence(text: "The friction here is intellectual vanity.", start: 2206.57, end: 2208.86),
                ReadAlongSentence(text: "Wall Street knows you have accepted that stock-picking is hard, so they have pivoted to a new seduction: \"Don't pick stocks; pick the perfect algorithm.\"", start: 2209.24, end: 2217.42),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "They sell you complex ETFs that claim to \"optimize\" the market.", start: 2217.9, end: 2222.0),
                ReadAlongSentence(text: "They promise to weight companies not by size, but by \"Quality,\" \"Momentum,\" or \"Volatility.\"", start: 2222.64, end: 2228.58),
                ReadAlongSentence(text: "It sounds like science.", start: 2229.04, end: 2230.12),
                ReadAlongSentence(text: "It looks like math.", start: 2230.54, end: 2231.36),
                ReadAlongSentence(text: "But in reality, it is marketing.", start: 2231.82, end: 2234.28),
                ReadAlongSentence(text: "It is the modern version of alchemy—trying to turn the lead of market averages into the gold of superior returns without taking on extra risk.", start: 2234.74, end: 2244.76),
                ReadAlongSentence(text: "Most investors fail here because they confuse a back-tested simulation with future reality.", start: 2245.36, end: 2251.0),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Story: The \"Data Mining\" Mirage", start: 2251.5, end: 2254.14),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author, John Bogle, spent his later years battling this specific hydra.", start: 2254.64, end: 2259.72),
                ReadAlongSentence(text: "When \"Fundamental Indexing\" (the grandfather of Smart Beta) arrived, claiming it could beat the S&P 500 by simply weighting stocks differently, Bogle was the loudest skeptic in the room.", start: 2260.24, end: 2271.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of the \"Data Mining\" trap.", start: 2272.34, end: 2274.92),
                ReadAlongSentence(text: "If you look at the last 50 years of data, you can always find a pattern that beat the market.", start: 2275.52, end: 2281.04),
                ReadAlongSentence(text: "Maybe it was \"stocks that start with the letter A\" or \"companies with blue logos.\"", start: 2281.58, end: 2286.44),
                ReadAlongSentence(text: "If you build a fund around that past pattern, it looks like a genius strategy.", start: 2286.94, end: 2291.22),
                ReadAlongSentence(text: "Bogle warned that these \"Smart\" funds were just active management in a robot mask.", start: 2291.98, end: 2296.56),
                ReadAlongSentence(text: "They had higher turnover (taxes) and higher fees.", start: 2296.84, end: 2300.24),
                ReadAlongSentence(text: "He argued that \"Smart Beta\" is just a bet that a specific factor (like Value or Small Cap) will win forever.", start: 2300.66, end: 2307.78),
                ReadAlongSentence(text: "But markets adapt.", start: 2308.3, end: 2309.78),
                ReadAlongSentence(text: "The moment a \"secret anomaly\" is packaged into an ETF and sold to millions, the edge disappears.", start: 2310.24, end: 2316.8),
                ReadAlongSentence(text: "The only thing that remains is the fee.", start: 2317.3, end: 2319.9),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The \"AI\" Black Box", start: 2320.46, end: 2323.8),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, \"Smart Beta\" has been given a sexy new makeover: Artificial Intelligence.", start: 2324.46, end: 2329.9),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You see ETFs now that claim to use \"AI and Machine Learning\" to rotate between sectors, or \"Sentiment Analysis\" to trade based on Twitter trends.", start: 2330.4, end: 2339.14),
                ReadAlongSentence(text: "You might see a \"Data Center Optimization\" ETF that claims to dynamically adjust its holdings based on electricity prices.", start: 2339.6, end: 2347.42),
                ReadAlongSentence(text: "This is the \"Smart Beta\" trap on steroids.", start: 2347.8, end: 2350.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the \"Quant\" strategies in Crypto or the complex \"Buffer ETFs.\"", start: 2351.08, end: 2356.04),
                ReadAlongSentence(text: "They are selling you a free lunch.", start: 2356.56, end: 2358.34),
                ReadAlongSentence(text: "But here is the irony: You already have AI.", start: 2358.8, end: 2361.86),
                ReadAlongSentence(text: "Your app gives you sentiment analysis and deep research.", start: 2362.36, end: 2365.54),
                ReadAlongSentence(text: "When you buy an \"AI ETF\" with a 0.75% expense ratio, you are often paying a middleman to do exactly what your phone can do for you.", start: 2365.88, end: 2374.6),
                ReadAlongSentence(text: "The author didn’t write about AI, but his logic cuts through the hype: If an algorithm truly had a guaranteed edge, the creator wouldn't sell it to you for a 0.75% fee; they would keep it secret and become a trillionaire!", start: 2375.22, end: 2389.2),
            ]),
        ]
        cores[12] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Most Expensive Friend You Have", start: 2394.62, end: 2396.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "We often hire financial advisors because we are scared.", start: 2397.51, end: 2400.43),
                ReadAlongSentence(text: "The stock market feels like a jungle, and we want a guide with a machete to hack through the vines of volatility.", start: 2400.91, end: 2407.11),
                ReadAlongSentence(text: "The friction is that this guide charges a toll—usually 1% of your assets per year—regardless of whether he leads you to safety or off a cliff.", start: 2407.65, end: 2416.39),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most people fail here because they view their advisor as a \"Market Beater.\"", start: 2416.81, end: 2420.71),
                ReadAlongSentence(text: "You hire them to find the best stocks or time the next crash.", start: 2421.15, end: 2424.77),
                ReadAlongSentence(text: "But the math says this is a fantasy.", start: 2425.19, end: 2427.77),
                ReadAlongSentence(text: "If an advisor could reliably beat the market by 2% a year, he wouldn't be managing your account for a 1% fee; he would be managing a hedge fund for billions.", start: 2428.25, end: 2437.65),
                ReadAlongSentence(text: "By hiring a human to do a job that a simple algorithm does better, you are often paying for a \"friend\" who slowly drains your retirement.", start: 2437.91, end: 2445.51),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Croupier\" vs. The Coach", start: 2445.85, end: 2448.39),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author, John Bogle, was ruthless about the \"Croupier\" class—the intermediaries who take a cut of every transaction.", start: 2448.91, end: 2455.41),
                ReadAlongSentence(text: "He argued that for 99% of investors, a stock-picking advisor is a net negative.", start: 2455.81, end: 2461.17),
                ReadAlongSentence(text: "The math of the \"Cost Matters Hypothesis\" proves that after fees, the average advised client must underperform the market.", start: 2461.65, end: 2468.99),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "However, Bogle offered a nuanced solution.", start: 2469.51, end: 2472.35),
                ReadAlongSentence(text: "He didn't say never hire an advisor.", start: 2472.97, end: 2475.39),
                ReadAlongSentence(text: "He said hire them for the right reason.", start: 2475.95, end: 2478.03),
                ReadAlongSentence(text: "Do not pay for \"Investment Management\" (picking stocks).", start: 2478.43, end: 2481.77),
                ReadAlongSentence(text: "Pay for \"Wealth Management\" (asset allocation, tax planning, and estate planning).", start: 2482.19, end: 2486.73),
                ReadAlongSentence(text: "But most importantly, pay for \"Behavioral Coaching.\"", start: 2487.25, end: 2490.95),
                ReadAlongSentence(text: "The only value an advisor truly adds is standing between you and the \"Sell\" button during a panic.", start: 2491.73, end: 2497.77),
                ReadAlongSentence(text: "If your advisor is just an expensive indexer who charges you to own the market, fire them.", start: 2498.25, end: 2503.41),
                ReadAlongSentence(text: "But if they are a psychologist who stops you from making a fatal mistake, they are worth every penny.", start: 2503.89, end: 2509.49),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The \"Finfluencer\" & The AI", start: 2510.11, end: 2513.75),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern world, the \"Advisor\" has mutated.", start: 2514.29, end: 2517.03),
                ReadAlongSentence(text: "You might not have a guy in a suit, but you have a \"Finfluencer\" on TikTok or YouTube screaming about \"The Next 100x Crypto\" or \"Why the Trade War Will Crash the Market.\"", start: 2517.51, end: 2527.86),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "These digital advisors are even more dangerous because they are unregulated and algorithmically incentivized to terrify you.", start: 2528.4, end: 2535.08),
                ReadAlongSentence(text: "They don't charge a 1% fee; they charge you your attention and your sanity.", start: 2535.5, end: 2540.06),
                ReadAlongSentence(text: "They push you into high-fee \"Copy Trading\" platforms or pump-and-dump schemes.", start: 2540.74, end: 2545.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "On the flip side, we now have \"Robo-Advisors\" and AI.", start: 2545.48, end: 2549.74),
                ReadAlongSentence(text: "The modern solution isn't necessarily a human; it is often a piece of software.", start: 2550.28, end: 2555.32),
                ReadAlongSentence(text: "An AI doesn't panic.", start: 2555.76, end: 2557.08),
                ReadAlongSentence(text: "It doesn't have an ego.", start: 2557.48, end: 2558.84),
                ReadAlongSentence(text: "It doesn't need to \"churn\" your account to prove it's working.", start: 2559.46, end: 2562.48),
                ReadAlongSentence(text: "Your own pocket device can now run the same \"Deep Research\" that a junior analyst at Goldman Sachs used to do.", start: 2562.78, end: 2568.1),
                ReadAlongSentence(text: "The democratization of data means the \"information edge\" your advisor claimed to have is gone.", start: 2568.82, end: 2575.2),
            ]),
        ]
        cores[13] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Curse of the \"Do Something\" Instinct", start: 2640.74, end: 2643.18),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a fatal flaw in human evolution that makes you a terrible investor: the biological bias for action.", start: 2643.62, end: 2651.38),
                ReadAlongSentence(text: "For two hundred thousand years, your ancestors survived because they were hyper-reactive.", start: 2652.0, end: 2657.84),
                ReadAlongSentence(text: "When a twig snapped in the jungle, the ones who paused to analyze the data were eaten; the ones who sprinted away survived to pass on their genes.", start: 2658.36, end: 2666.32),
                ReadAlongSentence(text: "You are the descendant of the paranoid and the twitchy.", start: 2666.8, end: 2669.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern financial markets, this survival instinct is a suicide pact.", start: 2670.03, end: 2674.43),
                ReadAlongSentence(text: "When the S&P 500 drops 20% in a month, or when a headline screams about \"Hyperinflation,\" your amygdala—the lizard brain—hijacks your logic.", start: 2674.95, end: 2684.75),
                ReadAlongSentence(text: "It screams, \"Don't just stand there, do something!", start: 2685.23, end: 2687.87),
                ReadAlongSentence(text: "Sell it all, hedge it, buy gold, move to cash!\"", start: 2688.08, end: 2691.96),
                ReadAlongSentence(text: "You feel a physical, visceral guilt if you are not taking action to \"fix\" the problem.", start: 2692.27, end: 2696.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The friction here is that investing is the only domain in human life where effort is negatively correlated with success.", start: 2697.19, end: 2704.49),
                ReadAlongSentence(text: "In your career, if you work harder, you make more money.", start: 2704.91, end: 2707.57),
                ReadAlongSentence(text: "In the gym, if you lift more, you get stronger.", start: 2707.99, end: 2710.59),
                ReadAlongSentence(text: "But in the stock market, the more you \"do\"—the more you trade, tinker, adjust, and react—the more likely you are to destroy your wealth.", start: 2711.11, end: 2719.31),
                ReadAlongSentence(text: "The \"insider secret\" that the financial industry spends billions to hide is that the most profitable activity you can engage in is often... absolutely nothing.", start: 2719.81, end: 2730.25),
                ReadAlongSentence(text: "The hardest thing to do in the world is to stand still while everyone around you is running for the exits.", start: 2730.57, end: 2735.97),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Odysseus Contract", start: 2736.51, end: 2737.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author, John Bogle, had a simple rule for this behavioral trap: stay the course.", start: 2737.91, end: 2743.71),
                ReadAlongSentence(text: "To see why it works, think of the ancient Greek myth of Odysseus and the Sirens.", start: 2743.71, end: 2749.83),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the Odyssey, the hero Odysseus has to sail his ship past the island of the Sirens.", start: 2750.03, end: 2755.25),
                ReadAlongSentence(text: "He knows that their song is so beautiful, so seductive, that any man who hears it will be compelled to steer his ship into the rocks and drown.", start: 2755.83, end: 2764.21),
                ReadAlongSentence(text: "Odysseus is smart enough to know that he is not strong enough to resist.", start: 2764.81, end: 2768.63),
                ReadAlongSentence(text: "He does not rely on his willpower.", start: 2769.13, end: 2770.93),
                ReadAlongSentence(text: "He does not say, \"I will just listen a little bit and then turn away.\"", start: 2771.35, end: 2774.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Instead, he creates a system to save him from himself.", start: 2775.35, end: 2778.73),
                ReadAlongSentence(text: "He orders his crew to plug their ears with beeswax so they cannot hear the noise.", start: 2779.13, end: 2783.71),
                ReadAlongSentence(text: "Then, he orders them to tie him tightly to the mast of the ship.", start: 2783.93, end: 2787.27),
                ReadAlongSentence(text: "He gives them strict instructions: \"No matter how much I scream, beg, or order you to untie me, you must bind me tighter.\"", start: 2787.71, end: 2795.17),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Bogle's Index Fund can be the modern investor’s \"mast.\"", start: 2795.49, end: 2799.89),
                ReadAlongSentence(text: "By buying the entire market and committing to hold it \"forever,\" you are tying yourself to the mast of American capitalism.", start: 2800.08, end: 2807.02),
                ReadAlongSentence(text: "You are admitting that you cannot predict the squalls of the market or the seductive song of the next \"hot stock.\"", start: 2807.56, end: 2813.56),
                ReadAlongSentence(text: "The beeswax is your refusal to engage with daily market noise.", start: 2814.04, end: 2817.9),
                ReadAlongSentence(text: "The strategy is not to outsmart the Sirens; it is to remove your ability to grab the wheel when you are emotionally compromised.", start: 2818.56, end: 2825.8),
                ReadAlongSentence(text: "The investor who is \"tied to the mast\" of the index survives the crash; the one who thinks he can steer through the rocks always drowns.", start: 2826.18, end: 2833.61),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The Notification Tsunami", start: 2834.07, end: 2837.72),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the Sirens have upgraded their technology.", start: 2838.32, end: 2841.12),
                ReadAlongSentence(text: "They don't just sing from an island; they buzz in your pocket 30 times a day.", start: 2841.72, end: 2846.35),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In Bogle’s era, if you wanted to panic-sell during a crash, you had to call a broker.", start: 2847.13, end: 2852.01),
                ReadAlongSentence(text: "That broker might be at lunch, or he might talk you out of it.", start: 2852.61, end: 2855.53),
                ReadAlongSentence(text: "There was friction.", start: 2856.13, end: 2857.17),
                ReadAlongSentence(text: "Today, the financial industry has removed every ounce of friction.", start: 2857.69, end: 2861.41),
                ReadAlongSentence(text: "You can FaceID and liquidate your life savings in three seconds while waiting for a latte.", start: 2861.79, end: 2867.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "We are living through a \"Notification Tsunami.\"", start: 2868.17, end: 2870.71),
                ReadAlongSentence(text: "You wake up to a red alert: \"Crypto Crash: Bitcoin down 12% in 20 minutes.\"", start: 2871.23, end: 2876.51),
                ReadAlongSentence(text: "Then a push notification from a news app: \"Fed Chair Warns of 'Pain' Ahead.\"", start: 2876.99, end: 2881.27),
                ReadAlongSentence(text: "Then you open X (Twitter) and see a respected \"Finfluencer\" posting a chart that looks like a cliff, captioned \"It’s over.\"", start: 2881.71, end: 2888.45),
                ReadAlongSentence(text: "This constant barrage is weaponized psychology.", start: 2888.95, end: 2891.73),
                ReadAlongSentence(text: "It keeps your cortisol levels high and your finger hovering over the \"Sell\" button.", start: 2892.29, end: 2896.23),
                ReadAlongSentence(text: "The modern Siren song is the \"Gamification of Panic.\"", start: 2896.63, end: 2899.95),
                ReadAlongSentence(text: "Trading apps cheer you with badges and bright green when you win, and flash red when you lose, treating your financial future like a dopamine-loop video game.", start: 2900.33, end: 2910.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In an age of hyper-reactive AI, your edge isn't speed—it's \"stillness\".", start: 2910.76, end: 2916.38),
                ReadAlongSentence(text: "Algorithms are designed to fight over the noise of the millisecond; you win by ruthlessly committing to the silence of the decade!", start: 2916.88, end: 2924.52),
            ]),
        ]
        books[6] = cores
        // Book 7
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Wall Street Civil War", start: 9.26, end: 11.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a secret war happening on Wall Street, and you are the casualty.", start: 11.8, end: 15.82),
                ReadAlongSentence(text: "Most investors think the stock market is one big casino where everyone is playing the same game.", start: 16.42, end: 21.9),
                ReadAlongSentence(text: "You aren't.", start: 22.24, end: 22.76),
                ReadAlongSentence(text: "There are actually two rival tribes fighting for your money, and they speak completely different languages.", start: 23.38, end: 29.64),
                ReadAlongSentence(text: "If you don't know which tribe you belong to, you will buy for the wrong reason and sell at the wrong time.", start: 30.64, end: 36.62),
                ReadAlongSentence(text: "The friction is confusion: You buy a stock because \"it's going up\" (Tribe A) but panic when the earnings report is bad (Tribe B).", start: 37.34, end: 44.8),
                ReadAlongSentence(text: "You are mixing oil and water, and your portfolio is the one catching fire.", start: 45.56, end: 50.14),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Castle vs. The Foundation", start: 50.42, end: 53.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author simplifies this chaos into two distinct philosophies.", start: 53.62, end: 57.87),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "First, there is the \"Firm Foundation\" theory.", start: 58.87, end: 61.91),
                ReadAlongSentence(text: "Imagine a cynical old appraiser looking at a house.", start: 62.51, end: 65.51),
                ReadAlongSentence(text: "He doesn't care if the house is pretty.", start: 66.07, end: 68.07),
                ReadAlongSentence(text: "He cares about the rent it generates, the cash flow, the dividend.", start: 68.77, end: 72.79),
                ReadAlongSentence(text: "He believes every asset has an intrinsic value—an anchor.", start: 73.43, end: 77.45),
                ReadAlongSentence(text: "If the price drifts too far above the anchor, he sells.", start: 78.17, end: 81.73),
                ReadAlongSentence(text: "If it falls below, he buys.", start: 82.15, end: 84.03),
                ReadAlongSentence(text: "He is playing the long game of math.", start: 84.47, end: 86.65),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Second, there is the \"Castle in the Air\" theory.", start: 87.25, end: 90.59),
                ReadAlongSentence(text: "This is the psychological game.", start: 91.31, end: 93.33),
                ReadAlongSentence(text: "The author describes this investor as someone building castles in the clouds.", start: 93.99, end: 98.63),
                ReadAlongSentence(text: "They don't care about the cash flow; they care about the crowd.", start: 99.41, end: 102.87),
                ReadAlongSentence(text: "They buy an asset simply because they believe a \"Greater Fool\" will come along tomorrow and pay more for it.", start: 103.63, end: 110.05),
                ReadAlongSentence(text: "They are surfing the waves of human hope and fear, not analyzing spreadsheets.", start: 110.81, end: 115.65),
                ReadAlongSentence(text: "The author warns that while \"Castles\" are more fun, they are built on nothing but air, and gravity eventually wins.", start: 116.43, end: 123.77),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 Hybrid", start: 124.63, end: 126.65),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The lines have blurred, but the danger is higher.", start: 127.55, end: 130.33),
                ReadAlongSentence(text: "The \"Castle in the Air\" is now turbo-charged by social media.", start: 131.09, end: 134.75),
                ReadAlongSentence(text: "A meme coin or a hyped AI startup with zero revenue can skyrocket simply because a subreddit or a TikTok trend decided it should.", start: 135.59, end: 144.67),
                ReadAlongSentence(text: "This is pure \"Castle\" building.", start: 145.33, end: 147.35),
                ReadAlongSentence(text: "It works until the music stops.", start: 148.09, end: 150.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Conversely, the \"Firm Foundation\" has become harder to find because algorithms have priced in \"intrinsic value\" instantly.", start: 151.01, end: 158.65),
                ReadAlongSentence(text: "You can't easily find an undervalued stock just by reading a balance sheet anymore—an AI bot beat you to it by 0.003 seconds.", start: 159.09, end: 168.03),
                ReadAlongSentence(text: "The modern \"Wiser\" investor knows that Bitcoin is a Castle (pure psychology, no cash flow) while a Dividend ETF is a Foundation.", start: 168.78, end: 178.38),
                ReadAlongSentence(text: "You can own both, but you must never confuse them.", start: 179.08, end: 182.1),
                ReadAlongSentence(text: "If you treat a Castle like a Foundation, you will lose everything waiting for a \"bounce back\" that never comes.", start: 182.88, end: 191.1),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The IQ Trap", start: 228.76, end: 229.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the embarrassing truth: High IQ does not protect you from financial stupidity.", start: 230.62, end: 236.16),
                ReadAlongSentence(text: "In fact, smart people are often more susceptible to bubbles because they are better at rationalizing their madness.", start: 236.92, end: 243.38),
                ReadAlongSentence(text: "The friction isn't a lack of data; it is a surplus of dopamine.", start: 244.16, end: 247.98),
                ReadAlongSentence(text: "When you see your neighbor—who you know is less intelligent than you—making a fortune on a \"sure thing,\" your brain breaks.", start: 248.48, end: 255.2),
                ReadAlongSentence(text: "Envy overrides logic.", start: 255.66, end: 257.36),
                ReadAlongSentence(text: "You buy at the top not because you believe the math, but because you cannot bear the pain of missing out.", start: 258.02, end: 264.18),
                ReadAlongSentence(text: "You are not investing; you are hallucinating wealth.", start: 264.74, end: 267.72),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The $50,000 Onion", start: 268.2, end: 269.8),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author inoculates you against this madness by taking you back to 17th-century Holland.", start: 270.22, end: 275.5),
                ReadAlongSentence(text: "He tells the story of Tulipmania, the original blueprint for every financial disaster since.", start: 276.24, end: 281.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "It started innocently.", start: 282.38, end: 283.68),
                ReadAlongSentence(text: "Tulips were rare and beautiful.", start: 284.1, end: 286.02),
                ReadAlongSentence(text: "But soon, the \"Castle in the Air\" builders arrived.", start: 286.32, end: 289.1),
                ReadAlongSentence(text: "Prices detached from reality.", start: 289.56, end: 291.36),
                ReadAlongSentence(text: "At the peak, a single Semper Augustus bulb sold for the equivalent of a mansion, a carriage, and horses.", start: 292.1, end: 298.72),
                ReadAlongSentence(text: "The author recounts the tragic comedy of a sailor who mistook a rare bulb for an onion and ate it with his herring—a breakfast that cost a fortune.", start: 299.56, end: 308.06),
                ReadAlongSentence(text: "When the fever broke, the price collapsed by 99% overnight.", start: 308.72, end: 313.3),
                ReadAlongSentence(text: "The bulb was still a bulb; only the hallucination had vanished.", start: 314.04, end: 318.05),
                ReadAlongSentence(text: "The lesson?", start: 318.4, end: 318.93),
                ReadAlongSentence(text: "An asset's price is what you pay; its value is what it does.", start: 319.55, end: 323.79),
                ReadAlongSentence(text: "If it does nothing but sit there, it is a speculation, not an investment.", start: 324.37, end: 328.82),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 \"New Paradigm\"", start: 329.26, end: 331.7),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Nowadays, we don't buy tulips; we buy \"narratives.\"", start: 332.26, end: 335.39),
                ReadAlongSentence(text: "The hallucination today wears a lab coat or a hoodie.", start: 335.87, end: 338.87),
                ReadAlongSentence(text: "It is the AI startup with no product but a $5 billion valuation.", start: 339.27, end: 343.93),
                ReadAlongSentence(text: "It is the \"Governance Token\" that governs nothing.", start: 344.55, end: 347.25),
                ReadAlongSentence(text: "It is the meme stock that rallies because an influencer posted a frog emoji.", start: 348.03, end: 352.63),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The mechanism is identical to the 1600s: Innovation + Easy Money + Fear of Missing Out (FOMO).", start: 353.27, end: 360.59),
                ReadAlongSentence(text: "The modern trap is the phrase, \"This time is different.\"", start: 361.13, end: 364.27),
                ReadAlongSentence(text: "You will hear, \"But crypto is the future of money!\" or \"AI is the new electricity!\"", start: 364.61, end: 369.97),
                ReadAlongSentence(text: "The author would remind you: The internet was the future in 1999, but about half of the dot-com companies were gone within five years.", start: 370.22, end: 379.42),
                ReadAlongSentence(text: "Being right about the technology does not mean you are right about the price.", start: 379.95, end: 384.55),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Fortune Teller’s Guild", start: 428.95, end: 430.35),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Humans are desperate for patterns.", start: 431.17, end: 433.07),
                ReadAlongSentence(text: "If you stare at clouds long enough, you see faces.", start: 433.71, end: 436.63),
                ReadAlongSentence(text: "If you stare at stock charts long enough, you see money.", start: 437.31, end: 440.55),
                ReadAlongSentence(text: "This is the friction: You want to believe there is a secret code, a \"Head and Shoulders\" pattern or a \"Golden Cross\" that predicts the future.", start: 441.09, end: 449.25),
                ReadAlongSentence(text: "You think if you just study the lines on the screen hard enough, you can outsmart the market.", start: 449.99, end: 454.45),
                ReadAlongSentence(text: "You are wrong.", start: 454.97, end: 455.95),
                ReadAlongSentence(text: "The market isn't a map; it’s a mirror reflecting your own wishful thinking.", start: 456.27, end: 460.73),
                ReadAlongSentence(text: "The people selling you these \"systems\" aren't rich from trading; they are rich from selling you the system.", start: 461.51, end: 466.75),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Coin Flip Experiment", start: 467.33, end: 468.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author destroys this entire industry—Technical Analysis—with a humiliating experiment.", start: 469.33, end: 475.87),
                ReadAlongSentence(text: "He asked his students to create a fake stock chart.", start: 476.31, end: 479.43),
                ReadAlongSentence(text: "They did this by flipping a coin: Heads meant the stock went up, Tails meant it went down.", start: 480.07, end: 485.17),
                ReadAlongSentence(text: "They plotted the results on graph paper.", start: 485.85, end: 487.83),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The result?", start: 488.25, end: 488.87),
                ReadAlongSentence(text: "The chart looked exactly like a real stock.", start: 489.47, end: 492.15),
                ReadAlongSentence(text: "It had trends, cycles, and \"resistance levels.\"", start: 492.91, end: 495.94),
                ReadAlongSentence(text: "When the author showed this fake chart to a famous technical analyst, the expert got excited.", start: 496.71, end: 501.81),
                ReadAlongSentence(text: "He analyzed the \"formations\" and confidently shouted, \"Buy immediately!", start: 502.39, end: 507.18),
                ReadAlongSentence(text: "This stock is about to break out!\"", start: 507.7, end: 509.66),
                ReadAlongSentence(text: "The author then gently revealed the truth: \"This isn't a company.", start: 510.3, end: 514.56),
                ReadAlongSentence(text: "This is a coin flip.\"", start: 515.2, end: 516.3),
                ReadAlongSentence(text: "The lesson was brutal.", start: 516.78, end: 518.06),
                ReadAlongSentence(text: "Technical analysts are often just predicting the past.", start: 518.46, end: 521.64),
                ReadAlongSentence(text: "They are analyzing noise and calling it music.", start: 522.14, end: 525.08),
                ReadAlongSentence(text: "If past prices predicted future prices, librarians would be the richest people in the world.", start: 525.72, end: 531.62),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Algorithmic Slaughterhouse", start: 532.48, end: 534.28),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The Technical Analysis trap is even deadlier because you aren't competing against a guy with a ruler; you are competing against High-Frequency Trading (HFT) bots.", start: 535.1, end: 545.04),
                ReadAlongSentence(text: "These AI algorithms analyze every tick, every pattern, and every millisecond of data.", start: 545.54, end: 551.84),
                ReadAlongSentence(text: "If there was a profitable pattern, the AI found it, exploited it, and erased it before your chart even loaded.", start: 552.6, end: 558.94),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Modern \"technical traders\" on crypto exchanges or forex apps are essentially playing a video game against a supercomputer set to \"God Mode.\"", start: 559.52, end: 568.54),
                ReadAlongSentence(text: "You might see a \"support level\" at $50,000 for Bitcoin.", start: 569.02, end: 572.78),
                ReadAlongSentence(text: "The bot sees your \"Stop Loss\" order sitting right below it.", start: 573.28, end: 576.74),
                ReadAlongSentence(text: "The bot will push the price down just enough to trigger your sale, steal your shares, and then rally the price back up.", start: 577.42, end: 583.9),
                ReadAlongSentence(text: "You are not the trader; you are the liquidity.", start: 584.54, end: 587.18),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Trap of \"Doing Your Homework\"", start: 628.15, end: 629.97),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the most painful lesson for smart people: You can do everything right and still lose.", start: 630.63, end: 636.59),
                ReadAlongSentence(text: "You can read every balance sheet, calculate every ratio, and perfectly model a company’s future cash flows.", start: 637.31, end: 644.33),
                ReadAlongSentence(text: "You can be the \"Warren Buffett\" of your friend group.", start: 644.87, end: 647.27),
                ReadAlongSentence(text: "But there is a fatal flaw in the logic of \"Fundamental Analysis.\"", start: 647.99, end: 651.43),
                ReadAlongSentence(text: "You believe that if you find a great company at a fair price, the stock must go up.", start: 651.87, end: 656.25),
                ReadAlongSentence(text: "The market does not care about your spreadsheet.", start: 656.81, end: 659.31),
                ReadAlongSentence(text: "The friction is that you are trying to predict the future with tools that only measure the past.", start: 659.71, end: 664.51),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Blindfolded Monkeys", start: 664.93, end: 666.29),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author exposes this illusion with a famous challenge to the entire financial industry.", start: 666.91, end: 672.07),
                ReadAlongSentence(text: "He declared that a blindfolded monkey throwing darts at the financial pages of a newspaper could select a portfolio that would do just as well as one carefully selected by experts.", start: 672.57, end: 683.01),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This wasn’t a joke; it was a mathematical gauntlet.", start: 683.63, end: 686.35),
                ReadAlongSentence(text: "He explains that even the smartest fundamental analysts are often wrong because of \"Random Events.\"", start: 686.91, end: 693.43),
                ReadAlongSentence(text: "A company might have a perfect balance sheet today, but tomorrow a factory burns down, a CEO gets indicted, or a new law bans their product.", start: 694.29, end: 703.72),
                ReadAlongSentence(text: "These are \"unknown unknowns.\"", start: 704.48, end: 706.56),
                ReadAlongSentence(text: "The author tells the story of how analysts loved the \"Nifty Fifty\"—the blue-chip stocks of the 1970s that could \"never fail.\"", start: 707.2, end: 714.52),
                ReadAlongSentence(text: "Xerox, Polaroid, Avon.", start: 715.06, end: 717.02),
                ReadAlongSentence(text: "They had great fundamentals.", start: 717.5, end: 718.88),
                ReadAlongSentence(text: "But investors had paid crazy prices for them, as much as 90 times earnings, and those \"safe\" stocks crashed by 70% to 90%.", start: 719.13, end: 729.21),
                ReadAlongSentence(text: "The lesson?", start: 729.42, end: 729.96),
                ReadAlongSentence(text: "Even valid information is useless if the market has already priced it in or if random chaos strikes tomorrow.", start: 730.72, end: 738.02),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The AI Forecasting fallacy", start: 738.7, end: 740.54),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The illusion of \"predicting fundamentals\" has moved to AI.", start: 741.12, end: 744.5),
                ReadAlongSentence(text: "We now have \"Predictive Analytics\" and \"Big Data\" models that claim to foresee earnings surprises.", start: 745.32, end: 751.08),
                ReadAlongSentence(text: "But here is the catch: If the AI works, everyone uses it.", start: 751.54, end: 755.88),
                ReadAlongSentence(text: "If everyone uses it, the advantage disappears instantly.", start: 756.64, end: 760.4),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern \"Fundamental Illusion\" is thinking you can out-analyze a market where machines do most of the trading.", start: 760.74, end: 768.06),
                ReadAlongSentence(text: "You might think NVIDIA or the latest Quantum Computing stock is undervalued based on its P/E ratio.", start: 768.4, end: 775.32),
                ReadAlongSentence(text: "But the market isn't pricing it on P/E; it's pricing it on liquidity flows and macroeconomic sentiment.", start: 775.92, end: 782.14),
                ReadAlongSentence(text: "You are playing chess while the market is playing a slot machine.", start: 782.64, end: 785.7),
                ReadAlongSentence(text: "The fundamental data is real, but its predictive power is largely a mirage in the short term.", start: 786.26, end: 791.88),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Ego of the Picker", start: 834.91, end: 836.27),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the hardest pill to swallow: You are not smarter than the market.", start: 836.91, end: 840.95),
                ReadAlongSentence(text: "Nobody is.", start: 841.53, end: 842.57),
                ReadAlongSentence(text: "The friction is your ego.", start: 843.19, end: 844.51),
                ReadAlongSentence(text: "You believe that because you read a few articles or follow a few experts, you have an \"edge.\"", start: 845.03, end: 850.45),
                ReadAlongSentence(text: "You think you can spot the next Apple or avoid the next crash before everyone else.", start: 850.95, end: 855.63),
                ReadAlongSentence(text: "This belief is expensive.", start: 856.23, end: 857.63),
                ReadAlongSentence(text: "Every time you try to outsmart the market by picking winners and losers, you are fighting a collective intelligence of millions of people, banks, and algorithms that have already priced in every piece of news you just read.", start: 858.41, end: 871.21),
                ReadAlongSentence(text: "You are betting against the wisdom of the crowd, and the house almost always wins.", start: 871.83, end: 876.61),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The $100 Bill on the Sidewalk", start: 877.21, end: 879.71),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author illustrates this with a classic economist joke.", start: 880.39, end: 883.57),
                ReadAlongSentence(text: "Two economists are walking down the street.", start: 883.99, end: 886.03),
                ReadAlongSentence(text: "One spots a $100 bill lying on the ground.", start: 886.99, end: 889.69),
                ReadAlongSentence(text: "\"Look!\" he says.", start: 890.15, end: 891.11),
                ReadAlongSentence(text: "\"A hundred dollars!\"", start: 891.65, end: 892.59),
                ReadAlongSentence(text: "The other economist doesn't even stop walking.", start: 893.11, end: 895.57),
                ReadAlongSentence(text: "\"It can't be real,\" he replies.", start: 896.17, end: 897.93),
                ReadAlongSentence(text: "\"If it were a real $100 bill, someone would have already picked it up.\"", start: 898.79, end: 902.75),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is the essence of the Efficient Market Hypothesis (EMH).", start: 904.29, end: 908.27),
                ReadAlongSentence(text: "The author explains that news travels so fast—instantly—that prices adjust immediately.", start: 908.93, end: 914.61),
                ReadAlongSentence(text: "By the time you hear good news about a company, the stock price has already gone up to reflect it.", start: 915.49, end: 921.07),
                ReadAlongSentence(text: "There are no \"free lunches\" (or $100 bills) lying around waiting for you to find them.", start: 921.91, end: 927.11),
                ReadAlongSentence(text: "The market is an \"Efficiency Engine\" that devours information and spits out a new price before you can even click \"Buy.\"", start: 927.32, end: 935.48),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Speed of Light", start: 935.57, end: 936.83),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Now, the Efficiency Engine has gone nuclear.", start: 937.35, end: 940.11),
                ReadAlongSentence(text: "Information doesn't just travel fast; it travels at the speed of light via fiber optic cables directly into the servers of High-Frequency Trading firms.", start: 940.73, end: 950.15),
                ReadAlongSentence(text: "If an AI detects a positive sentiment in a CEO's voice during an earnings call, it buys the stock before the CEO finishes the sentence.", start: 950.85, end: 959.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern investor who tries to \"beat the market\" is bringing a knife to a laser fight.", start: 960.51, end: 965.19),
                ReadAlongSentence(text: "You might think you found an \"undiscovered\" gem in the crypto market or a small-cap biotech stock.", start: 965.69, end: 971.09),
                ReadAlongSentence(text: "You didn't.", start: 971.61, end: 972.13),
                ReadAlongSentence(text: "You are just the last person to know.", start: 972.93, end: 975.05),
                ReadAlongSentence(text: "The \"Wiser\" move is to stop trying to beat the engine and instead hitch a ride on it.", start: 975.85, end: 980.37),
                ReadAlongSentence(text: "If you can't find the needle in the haystack, buy the whole haystack.", start: 980.89, end: 984.67),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Fake Diversity\" Scam", start: 1028.42, end: 1030.57),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most investors are walking around with a ticking time bomb in their pockets, and they call it a \"diversified portfolio.\"", start: 1031.33, end: 1038.27),
                ReadAlongSentence(text: "You think because you own Apple, Microsoft, NVIDIA, and Google, you are safe.", start: 1039.09, end: 1043.87),
                ReadAlongSentence(text: "You aren't.", start: 1044.51, end: 1045.01),
                ReadAlongSentence(text: "You just own four different flavors of the exact same risk.", start: 1045.61, end: 1049.37),
                ReadAlongSentence(text: "If the tech sector catches a cold, your entire financial life gets pneumonia.", start: 1049.99, end: 1054.65),
                ReadAlongSentence(text: "The friction here is the misunderstanding of correlation.", start: 1055.35, end: 1058.29),
                ReadAlongSentence(text: "You are not engineering risk; you are piling it up in one corner and hoping gravity doesn't notice.", start: 1058.85, end: 1064.45),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Island of Sun and Rain", start: 1064.95, end: 1066.89),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author explains the cure for this madness—Modern Portfolio Theory—with a simple parable about an island economy.", start: 1067.71, end: 1075.51),
                ReadAlongSentence(text: "Imagine there are only two companies on this island: a large beach resort and an umbrella manufacturer.", start: 1076.25, end: 1082.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "If you invest all your money in the resort, you make a fortune when it's sunny, but you go broke when it rains.", start: 1083.13, end: 1089.51),
                ReadAlongSentence(text: "It’s a rollercoaster.", start: 1089.95, end: 1091.19),
                ReadAlongSentence(text: "If you invest only in the umbrella company, you feast during storms but starve during the summer.", start: 1091.67, end: 1098.09),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The \"Free Lunch\" of economics appears when you buy both.", start: 1098.57, end: 1102.65),
                ReadAlongSentence(text: "Because their fortunes move in opposite directions (negative correlation), the volatility cancels out.", start: 1103.35, end: 1109.05),
                ReadAlongSentence(text: "You earn a steady, reliable return regardless of the weather.", start: 1109.63, end: 1113.17),
                ReadAlongSentence(text: "The author demonstrates that by combining volatile assets that zig when others zag, you can actually reduce your total risk without lowering your expected return.", start: 1113.95, end: 1124.15),
                ReadAlongSentence(text: "This is the mathematical miracle of diversification.", start: 1124.99, end: 1128.28),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 Correlation Crisis", start: 1128.67, end: 1131.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Now, the \"Island\" is global, and finding assets that don't move together is harder than ever.", start: 1131.93, end: 1137.42),
                ReadAlongSentence(text: "During a panic, \"all correlations go to one.\"", start: 1137.98, end: 1140.8),
                ReadAlongSentence(text: "When the market crashes, almost everything—stocks, real estate, even crypto—dumps together.", start: 1141.24, end: 1146.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The mistake today is thinking that Bitcoin is a \"hedge\" against the stock market.", start: 1147.2, end: 1152.14),
                ReadAlongSentence(text: "It often isn't; it’s just a high-beta tech stock that trades 24/7.", start: 1152.7, end: 1156.5),
                ReadAlongSentence(text: "True \"Risk Engineering\" in the modern era requires uncomfortable assets.", start: 1157.98, end: 1162.98),
                ReadAlongSentence(text: "It means holding boring government bonds, perhaps managed futures, or commodities like gold that actually move differently than your AI stocks.", start: 1163.92, end: 1173.12),
                ReadAlongSentence(text: "If your entire portfolio makes you happy at the same time, you are not diversified.", start: 1173.8, end: 1178.86),
                ReadAlongSentence(text: "You should always hate at least one thing you own.", start: 1179.48, end: 1183.72),
            ]),
        ]
        cores[7] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"New Coke\" of Finance", start: 1222.56, end: 1224.32),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Wall Street has a massive problem: Simple index funds work too well.", start: 1224.94, end: 1229.66),
                ReadAlongSentence(text: "They are cheap, effective, and boring.", start: 1230.59, end: 1233.07),
                ReadAlongSentence(text: "This is a disaster for fund managers who need to buy yachts.", start: 1233.61, end: 1237.22),
                ReadAlongSentence(text: "Their solution?", start: 1237.66, end: 1238.44),
                ReadAlongSentence(text: "Re-branding.", start: 1238.87, end: 1239.53),
                ReadAlongSentence(text: "They realized they couldn't sell \"Active Management\" anymore because the data proved it failed.", start: 1240.05, end: 1245.14),
                ReadAlongSentence(text: "So, they invented a sexy new term: \"Smart Beta.\"", start: 1245.81, end: 1249.11),
                ReadAlongSentence(text: "The friction here is marketing.", start: 1249.64, end: 1251.33),
                ReadAlongSentence(text: "You are being sold a product that claims to be \"smarter\" than the market—offering higher returns with lower risk.", start: 1251.87, end: 1258.73),
                ReadAlongSentence(text: "It sounds perfect.", start: 1259.29, end: 1260.37),
                ReadAlongSentence(text: "It is almost always a trap designed to extract higher fees for a slightly tweaked product.", start: 1261.25, end: 1267.31),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Tilt and the Trap", start: 1267.75, end: 1269.29),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author dissects this trend with the precision of a surgeon.", start: 1270.07, end: 1273.29),
                ReadAlongSentence(text: "He explains that \"Smart Beta\" strategies essentially take a boring index (like the S&P 500) and \"tilt\" it.", start: 1273.77, end: 1280.89),
                ReadAlongSentence(text: "Instead of buying companies based on size (Market Cap), they buy based on \"Factors\" like Value (cheap stocks), Momentum (rising stocks), or Low Volatility (stable stocks).", start: 1281.77, end: 1294.17),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He admits that historically, some of these factors have outperformed.", start: 1294.73, end: 1299.13),
                ReadAlongSentence(text: "Small companies and cheap \"value\" stocks had a good run in the 20th century.", start: 1299.75, end: 1304.43),
                ReadAlongSentence(text: "However, he warns that these anomalies often disappear the moment they are discovered.", start: 1304.91, end: 1309.71),
                ReadAlongSentence(text: "It’s like a secret fishing spot.", start: 1310.07, end: 1312.01),
                ReadAlongSentence(text: "Once you publish the coordinates in a magazine (or launch an ETF), the fish vanish.", start: 1312.67, end: 1317.41),
                ReadAlongSentence(text: "The \"Smart\" strategy often ends up being just a \"More Expensive\" strategy that underperforms the dumb index once you subtract the taxes and trading costs.", start: 1318.11, end: 1327.57),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 \"Factor Zoo\"", start: 1328.06, end: 1330.66),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The \"Smart\" marketing has evolved into \"Thematic\" and \"AI-Driven\" madness.", start: 1331.05, end: 1336.11),
                ReadAlongSentence(text: "We now have the \"Factor Zoo\"—hundreds of complex ETFs claiming to exploit obscure market inefficiencies.", start: 1336.95, end: 1344.11),
                ReadAlongSentence(text: "You might see an \"AI-Powered Sentiment ETF\" or a \"Work-From-Home Alpha Fund.\"", start: 1344.77, end: 1350.23),
                ReadAlongSentence(text: "These are the grandchildren of Smart Beta.", start: 1350.59, end: 1352.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The danger today is \"Overfitting.\"", start: 1353.49, end: 1356.25),
                ReadAlongSentence(text: "With supercomputers, I can find a correlation between anything.", start: 1356.81, end: 1360.75),
                ReadAlongSentence(text: "I can prove that buying stocks with the letter \"Q\" in their name outperforms the market on Tuesdays.", start: 1361.51, end: 1367.47),
                ReadAlongSentence(text: "An AI can generate a backtest that looks perfect.", start: 1368.21, end: 1371.41),
                ReadAlongSentence(text: "But it isn't a strategy; it's a coincidence.", start: 1372.19, end: 1374.91),
                ReadAlongSentence(text: "The modern \"Smart\" fund is often just a closet index fund charging you 0.75% for a service a robot does for 0.03%.", start: 1375.16, end: 1386.1),
            ]),
        ]
        cores[8] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Caveman in the Casino", start: 1433.85, end: 1435.37),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the biological glitch that destroys portfolios: Your brain is 200,000 years old.", start: 1436.15, end: 1442.83),
                ReadAlongSentence(text: "It was designed to survive on the savannah, not to trade derivatives on a smartphone.", start: 1443.35, end: 1448.23),
                ReadAlongSentence(text: "When you see a stock crash, your amygdala—the fear center—lights up exactly as if a tiger were chasing you.", start: 1448.77, end: 1455.07),
                ReadAlongSentence(text: "You panic and sell.", start: 1455.43, end: 1456.91),
                ReadAlongSentence(text: "When you see a stock soaring, your dopamine centers light up like you just found a fruit tree.", start: 1457.67, end: 1462.77),
                ReadAlongSentence(text: "You buy.", start: 1463.3, end: 1464.02),
                ReadAlongSentence(text: "The friction is that successful investing requires you to do the exact opposite of your survival instincts.", start: 1464.65, end: 1470.8),
                ReadAlongSentence(text: "You are biologically hardwired to buy high (greed) and sell low (fear).", start: 1471.34, end: 1475.5),
                ReadAlongSentence(text: "You are not a rational economic actor; you are an emotional ape with a bank account.", start: 1475.96, end: 1481.12),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Pain of the Loss", start: 1481.56, end: 1482.8),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author drags this psychological flaw into the light using Behavioral Finance.", start: 1483.72, end: 1488.64),
                ReadAlongSentence(text: "He explains a concept called Loss Aversion with a brutal truth: The pain of losing $1,000 is twice as intense as the pleasure of gaining $1,000.", start: 1489.08, end: 1497.96),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This imbalance causes a deadly mistake called the \"Disposition Effect.\"", start: 1499.3, end: 1503.5),
                ReadAlongSentence(text: "Investors tend to sell their winning stocks too early (to \"lock in\" the good feeling) and hold their losing stocks too long (to avoid the pain of admitting a mistake).", start: 1504.04, end: 1514.44),
                ReadAlongSentence(text: "He tells the story of the investor who refuses to sell a tanking stock, saying, \"I'll sell it when it gets back to even.\"", start: 1515.04, end: 1521.12),
                ReadAlongSentence(text: "It rarely does.", start: 1521.42, end: 1522.3),
                ReadAlongSentence(text: "By refusing to \"realize\" the loss, the investor turns a small scratch into a fatal wound, anchoring their ship to a sinking rock just to protect their ego.", start: 1523.04, end: 1532.62),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Dopamine dispenser", start: 1533.36, end: 1534.56),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The financial industry has weaponized your biology against you.", start: 1535.0, end: 1538.46),
                ReadAlongSentence(text: "Trading apps are no longer tools; they are video games.", start: 1539.14, end: 1542.68),
                ReadAlongSentence(text: "One famous app even used to drop confetti on the screen when you made your first trade.", start: 1542.97, end: 1548.35),
                ReadAlongSentence(text: "When you check your crypto portfolio, the numbers flash in bright green or red, specifically designed to trigger a dopamine loop.", start: 1548.84, end: 1556.66),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern \"Inner Ape\" falls for Confirmation Bias on steroids.", start: 1557.26, end: 1560.98),
                ReadAlongSentence(text: "If you buy a meme coin that crashes, you don't sell.", start: 1561.88, end: 1564.9),
                ReadAlongSentence(text: "Instead, you go to a Discord server or a Reddit thread full of other bag-holders who tell you to have \"Diamond Hands.\"", start: 1565.44, end: 1571.88),
                ReadAlongSentence(text: "They reinforce your delusion that the price must come back up.", start: 1572.37, end: 1575.62),
                ReadAlongSentence(text: "In the 1970s, you had to call a broker to make a mistake.", start: 1576.4, end: 1579.75),
                ReadAlongSentence(text: "Today, you can ruin your financial future with a single face-ID unlock while sitting on the toilet.", start: 1580.27, end: 1586.32),
            ]),
        ]
        cores[9] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Parasite in Your Portfolio", start: 1643.35, end: 1645.35),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the scandal of the century: The financial industry is the only industry on Earth where you get worse service the more you pay for it.", start: 1646.09, end: 1653.79),
                ReadAlongSentence(text: "If you hire a cheap lawyer, you go to jail.", start: 1654.55, end: 1657.01),
                ReadAlongSentence(text: "If you hire a cheap heart surgeon, you die.", start: 1657.75, end: 1660.47),
                ReadAlongSentence(text: "But if you hire an expensive fund manager, you go broke.", start: 1661.25, end: 1664.59),
                ReadAlongSentence(text: "The friction is that we are trained to believe \"You get what you pay for.\"", start: 1665.27, end: 1669.43),
                ReadAlongSentence(text: "In investing, you get what you don't pay for.", start: 1670.21, end: 1672.69),
                ReadAlongSentence(text: "Every dollar you pay in management fees, trading costs, and taxes is a dollar that isn't compounding for your future.", start: 1673.29, end: 1680.41),
                ReadAlongSentence(text: "You are feeding a system of parasites that produce nothing but excuses for why they failed to beat the average.", start: 1681.03, end: 1687.41),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Ultimate \"Cheat Code\"", start: 1688.11, end: 1689.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author presents the \"Index Fund\" not as a compromise, but as a mathematical weapon.", start: 1690.21, end: 1695.77),
                ReadAlongSentence(text: "He explains that the stock market is a \"positive-sum game\"—corporate profits grow, and everyone can win.", start: 1696.23, end: 1703.71),
                ReadAlongSentence(text: "But active trading is a \"zero-sum game\"—for every person who beats the market, someone else must lose.", start: 1704.45, end: 1711.5),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Once you add the fees of the \"croupiers\" (brokers and managers), it becomes a \"negative-sum game.\"", start: 1712.26, end: 1717.96),
                ReadAlongSentence(text: "The author champions the solution: Buy the haystack.", start: 1718.52, end: 1721.74),
                ReadAlongSentence(text: "Don't look for the needle.", start: 1722.16, end: 1723.28),
                ReadAlongSentence(text: "By buying a broad-based Index Fund (like the S&P 500), you own a tiny slice of every major business in America.", start: 1723.72, end: 1731.78),
                ReadAlongSentence(text: "You fire the expensive manager.", start: 1732.4, end: 1734.42),
                ReadAlongSentence(text: "You eliminate the risk of picking a loser.", start: 1734.84, end: 1737.06),
                ReadAlongSentence(text: "You guarantee that you will capture the entire return of the market, minus a tiny fee.", start: 1737.58, end: 1743.04),
                ReadAlongSentence(text: "He proves that over a 20-year period, this \"dumb\" strategy beats 90% of the \"smart\" money.", start: 1743.44, end: 1750.12),
                ReadAlongSentence(text: "It is the only free lunch on Wall Street.", start: 1750.72, end: 1753.2),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Self-Healing Beast", start: 1753.84, end: 1755.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, the Index Fund is even more powerful because of velocity.", start: 1755.94, end: 1760.92),
                ReadAlongSentence(text: "The modern S&P 500 is a ruthless, self-cleaning organism.", start: 1761.7, end: 1766.16),
                ReadAlongSentence(text: "When a company (like an old retail giant) starts to die, the Index automatically demotes it.", start: 1766.78, end: 1772.54),
                ReadAlongSentence(text: "When a new innovator (like an AI giant) rises, the Index automatically adds it.", start: 1773.36, end: 1778.76),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You don't need to predict if \"Quantum Computing\" will replace \"Generative AI.\"", start: 1779.44, end: 1784.14),
                ReadAlongSentence(text: "The Index will do it for you.", start: 1784.66, end: 1786.3),
                ReadAlongSentence(text: "If a new technology takes over the world, it will enter the Index, and you will own it automatically.", start: 1787.24, end: 1793.24),
                ReadAlongSentence(text: "The modern danger is \"Closet Indexing\"—paying high fees for a \"Tech ETF\" that just owns the same top 5 stocks as the S&P 500 anyway.", start: 1793.9, end: 1804.34),
                ReadAlongSentence(text: "The \"Wiser\" move is to accept that the Index is the ultimate trend-follower.", start: 1804.86, end: 1809.22),
                ReadAlongSentence(text: "It never sleeps, it never panics, and it costs almost nothing.", start: 1809.85, end: 1813.79),
            ]),
        ]
        cores[10] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Sleeping Bag Strategy", start: 1867.01, end: 1868.57),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the most expensive mistake smart people make: They treat investing like a static number.", start: 1869.16, end: 1874.93),
                ReadAlongSentence(text: "They ask, \"What is the best portfolio?\" as if the answer is the same for a 22-year-old software engineer and a 65-year-old retiree.", start: 1875.47, end: 1884.31),
                ReadAlongSentence(text: "It isn't.", start: 1885.03, end: 1885.49),
                ReadAlongSentence(text: "The friction is Risk Capacity.", start: 1886.05, end: 1888.31),
                ReadAlongSentence(text: "A young person can lose 50% of their money and laugh about it because they have 40 years of \"Human Capital\" (future earnings) left to replace it.", start: 1889.05, end: 1897.79),
                ReadAlongSentence(text: "A retiree who loses 50% faces a catastrophic decline in lifestyle.", start: 1898.51, end: 1903.89),
                ReadAlongSentence(text: "Most people fail because they are either too conservative when young (sleeping on a pile of cash that inflation is eating) or too aggressive when old (sleeping on a bed of crypto that might vanish overnight).", start: 1904.61, end: 1916.37),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Glide Path", start: 1916.91, end: 1918.05),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author solves this by introducing the \"Lifecycle Guide\"—a roadmap that shifts as you age.", start: 1918.65, end: 1924.99),
                ReadAlongSentence(text: "He doesn't just give you a pie chart; he gives you a movie script.", start: 1925.63, end: 1929.11),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In Act 1 (your 20s and 30s), you are aggressive.", start: 1929.73, end: 1933.31),
                ReadAlongSentence(text: "You own almost entirely stocks.", start: 1933.81, end: 1936.09),
                ReadAlongSentence(text: "You want volatility because you are a net buyer—when the market crashes, stocks are on sale for your future self.", start: 1936.81, end: 1943.79),
                ReadAlongSentence(text: "In Act 2 (your 40s and 50s), the plot thickens.", start: 1944.81, end: 1947.79),
                ReadAlongSentence(text: "You start adding bonds and real estate.", start: 1948.25, end: 1950.77),
                ReadAlongSentence(text: "You are no longer just growing wealth; you are protecting it.", start: 1951.43, end: 1954.91),
                ReadAlongSentence(text: "In Act 3 (your 60s and beyond), the climax arrives.", start: 1955.57, end: 1959.41),
                ReadAlongSentence(text: "You shift heavily into income-producing assets like bonds and dividend stocks.", start: 1960.07, end: 1965.15),
                ReadAlongSentence(text: "The goal is no longer \"more money\"; the goal is \"reliable money.\"", start: 1965.93, end: 1969.89),
                ReadAlongSentence(text: "The author warns that failing to follow this \"Glide Path\" is like trying to land a plane without lowering the landing gear—you might crash right at the end of a perfect flight.", start: 1970.43, end: 1980.49),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The 2026 Longevity Gamble", start: 1981.09, end: 1983.75),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 2026, the old \"100 minus your age\" rule for stock allocation is dangerous not because you will live to 100, but because you might.", start: 1984.13, end: 1995.57),
                ReadAlongSentence(text: "The greatest risk to a modern retirement isn't the market crashing; it is Longevity Risk—the mathematical probability that you survive longer than your savings do.", start: 1996.05, end: 2006.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Medical advances and lifestyle shifts mean your retirement could easily stretch for 30 or 40 years.", start: 2007.11, end: 2013.29),
                ReadAlongSentence(text: "If you shift entirely to \"safe\" bonds at age 65, inflation becomes your silent assassin.", start: 2013.99, end: 2020.65),
                ReadAlongSentence(text: "A 3% inflation rate cuts your purchasing power in half every 24 years.", start: 2021.33, end: 2026.79),
                ReadAlongSentence(text: "If you live to 90 but planned for 80, you spend your final decade broke.", start: 2027.75, end: 2033.01),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern \"Wiser\" strategy requires you to stay invested in growth assets (stocks) much later in life than your grandparents did.", start: 2033.69, end: 2041.95),
                ReadAlongSentence(text: "You need your portfolio to keep working because you might be retired for a third of your life.", start: 2042.51, end: 2047.55),
                ReadAlongSentence(text: "The goal isn't just to reach the finish line; it's to ensure the gas tank doesn't run dry while you are still driving.", start: 2048.39, end: 2057.17),
            ]),
        ]
        books[7] = cores
        // Book 8
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the friction: most investors treat the stock market like a casino and their shares like betting chips.", start: 8.7, end: 15.48),
                ReadAlongSentence(text: "They obsess over the flashing numbers (the price), completely detached from the reality of what those numbers represent.", start: 16.44, end: 23.9),
                ReadAlongSentence(text: "When the \"chip\" value drops, they panic and fold.", start: 24.74, end: 27.96),
                ReadAlongSentence(text: "This is the \"Renter’s Mentality\"—you are just renting a position on a chart, hoping to pass it to a greater fool for a profit.", start: 28.72, end: 36.76),
                ReadAlongSentence(text: "This detachment is the single greatest cause of wealth destruction.", start: 37.36, end: 41.52),
                ReadAlongSentence(text: "You cannot weather a storm if you don't even know what house you are living in.", start: 42.1, end: 46.37),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Silent Partner\" Letter", start: 46.51, end: 48.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buffett flips this dynamic by ignoring the stock market entirely.", start: 48.98, end: 53.51),
                ReadAlongSentence(text: "In his foundational Owner-Related Business Principles, he tells a simple but radical story: imagine Berkshire Hathaway isn't a publicly traded corporation, but a private family partnership.", start: 54.02, end: 67.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He posits that he is the managing partner, and you are the silent partner.", start: 67.77, end: 72.69),
                ReadAlongSentence(text: "You aren't a \"shareholder\"—a faceless source of capital to be exploited—you are a co-owner.", start: 73.35, end: 79.93),
                ReadAlongSentence(text: "Buffett famously says he writes to his investors as if he were writing to his own sisters.", start: 80.23, end: 86.03),
                ReadAlongSentence(text: "An owner of a private farm doesn't check the price of their land every day; they check the weather and the crop yield.", start: 86.52, end: 93.06),
                ReadAlongSentence(text: "Buffett teaches that if you aren't willing to own a stock for ten years, you shouldn't even think about owning it for ten minutes.", start: 93.24, end: 101.44),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Gamification Trap", start: 101.7, end: 103.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, \"Adopting the Owner's Mindset\" is harder—and more profitable—than ever.", start: 103.7, end: 109.58),
                ReadAlongSentence(text: "Financial apps have weaponized the \"Renter's Mentality\" through gamification.", start: 110.2, end: 115.36),
                ReadAlongSentence(text: "When you buy a stock because an alert flashed on your phone, or panic-sell because a crypto coin dropped 15% in an hour, you are falling into the trap Buffett warned against.", start: 115.84, end: 127.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Apply the \"Owner's Mindset\" to the AI boom.", start: 128.04, end: 131.32),
                ReadAlongSentence(text: "The \"Renter\" buys NVIDIA because the line is going up.", start: 132.2, end: 135.9),
                ReadAlongSentence(text: "The \"Owner\" buys it because they understand the moat of the CUDA software ecosystem and want to own a proportional share of that cash flow for the next decade.", start: 136.46, end: 146.7),
                ReadAlongSentence(text: "If you are stressing over quarterly earnings calls, you are likely speculating, not owning.", start: 147.42, end: 152.94),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Profit Mirage", start: 182.37, end: 183.71),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the dangerous secret about financial statements: \"Profit\" is an opinion, but \"Cash\" is a fact.", start: 184.47, end: 192.19),
                ReadAlongSentence(text: "Most aspiring investors glance at the bottom line of an Income Statement—Net Income—and assume that’s how much money the business actually made.", start: 192.79, end: 203.45),
                ReadAlongSentence(text: "They are wrong.", start: 203.81, end: 205.47),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "GAAP (Generally Accepted Accounting Principles) is a set of rules designed to make companies comparable, not necessarily truthful about their economic reality.", start: 206.07, end: 217.17),
                ReadAlongSentence(text: "You can follow every accounting rule perfectly and still go bankrupt while reporting a \"profit.\"", start: 217.71, end: 223.51),
                ReadAlongSentence(text: "If you are analyzing a business based solely on its Price-to-Earnings (P/E) ratio, you are effectively driving a car by looking only at the speedometer while ignoring the fuel gauge.", start: 224.25, end: 235.27),
                ReadAlongSentence(text: "You know how fast you're going, but not when the engine is about to die.", start: 235.81, end: 239.59),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Owner Earnings\" Revelation", start: 239.95, end: 242.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buffett solved this by inventing his own metric: \"Owner Earnings.\"", start: 243.31, end: 247.69),
                ReadAlongSentence(text: "In his letters, he describes a hypothetical business that reports massive profits but requires new machinery every year just to stay open.", start: 248.35, end: 257.61),
                ReadAlongSentence(text: "To the accountant, buying that machine is just capital expenditure (CapEx) that gets depreciated slowly over years.", start: 258.09, end: 265.91),
                ReadAlongSentence(text: "To the owner, that money is gone.", start: 266.41, end: 268.87),
                ReadAlongSentence(text: "It left the bank account.", start: 269.41, end: 270.85),
                ReadAlongSentence(text: "It cannot be used to pay dividends or expand.", start: 271.39, end: 274.69),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buffett’s formula is ruthless: Take reported earnings, add back depreciation (a non-cash charge), but then subtract the capital expenditures required to maintain the company's competitive position.", start: 275.33, end: 288.83),
                ReadAlongSentence(text: "This reveals the \"distributable cash\"—the actual money the owner can take out of the business without hurting it.", start: 289.48, end: 296.72),
                ReadAlongSentence(text: "He teaches us to look for companies that don't just report accounting profits, but generate \"free cash flow\"—businesses that don't require heavy reinvestment just to survive.", start: 297.4, end: 308.8),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Adjusted EBITDA\" Trap", start: 309.34, end: 311.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In today’s tech-dominated market, this distortion is even worse.", start: 312.1, end: 316.62),
                ReadAlongSentence(text: "We live in the era of \"Adjusted EBITDA\"—a metric Charlie Munger famously called \"bullshit earnings.\"", start: 317.26, end: 324.14),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Modern tech companies (SaaS, AI, Gig Economy) often report massive losses but claim they are profitable on an \"Adjusted\" basis.", start: 324.96, end: 334.86),
                ReadAlongSentence(text: "They do this by excluding things like Stock-Based Compensation (paying employees in stock instead of cash).", start: 335.4, end: 342.14),
                ReadAlongSentence(text: "They pretend this isn't a real expense.", start: 342.7, end: 345.2),
                ReadAlongSentence(text: "But if you are an owner, it is a real expense—it dilutes your ownership stake.", start: 345.9, end: 351.74),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the recent AI boom.", start: 352.12, end: 354.22),
                ReadAlongSentence(text: "A company might show high EBITDA, but if they have to spend billions every year on new GPU clusters just to keep their model relevant, their Owner Earnings might be negative.", start: 355.02, end: 366.26),
                ReadAlongSentence(text: "They are running on a treadmill, running faster and faster just to stay in the same place.", start: 366.76, end: 372.24),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Good Product\" Fallacy", start: 436.33, end: 438.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the friction: most investors think a \"good company\" is one with a great product or a fast-growing market.", start: 438.91, end: 446.55),
                ReadAlongSentence(text: "They see a revolutionary technology or a popular brand and assume the stock is a winner.", start: 447.21, end: 453.49),
                ReadAlongSentence(text: "This is the \"Good Product Fallacy.\"", start: 454.41, end: 456.79),
                ReadAlongSentence(text: "History is littered with companies that changed the world but went bankrupt because they couldn't protect their profits.", start: 457.55, end: 464.25),
                ReadAlongSentence(text: "If you are buying a stock just because \"everyone is using it,\" you are missing the most critical variable: durability.", start: 464.94, end: 472.94),
                ReadAlongSentence(text: "A castle with no moat is just a pile of gold waiting to be looted by competitors.", start: 473.5, end: 479.34),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Castle and the Knight", start: 479.78, end: 481.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buffett solves this with his most famous metaphor: the \"Economic Moat.\"", start: 482.28, end: 487.08),
                ReadAlongSentence(text: "He asks you to imagine a business as a magnificent castle.", start: 487.76, end: 491.4),
                ReadAlongSentence(text: "Inside the castle is the \"Gold\"—the high returns on invested capital.", start: 492.12, end: 497.02),
                ReadAlongSentence(text: "But every day, a thousand knights (competitors) ride up to the castle walls, trying to steal that gold.", start: 497.54, end: 504.24),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He distinguishes between two types of businesses: \"Franchises\" and \"Commodities.\"", start: 504.74, end: 510.1),
                ReadAlongSentence(text: "A Franchise is a castle with a wide, crocodile-filled moat.", start: 510.6, end: 515.24),
                ReadAlongSentence(text: "It has pricing power—it can raise prices, and customers still pay.", start: 515.82, end: 520.6),
                ReadAlongSentence(text: "Think of See's Candies, a company Buffett bought.", start: 521.42, end: 524.7),
                ReadAlongSentence(text: "They could raise the price of a box of chocolates every single year, and people would still buy it for Valentine's Day because no one wants to give their spouse \"discount\" chocolate.", start: 525.34, end: 537.12),
                ReadAlongSentence(text: "A Commodity business, on the other hand, has no moat.", start: 537.7, end: 540.92),
                ReadAlongSentence(text: "It must compete solely on price.", start: 541.4, end: 543.42),
                ReadAlongSentence(text: "If it raises prices by a penny, customers leave.", start: 543.94, end: 547.3),
                ReadAlongSentence(text: "Buffett teaches that it is far better to buy a wonderful business (Franchise) at a fair price than a fair business (Commodity) at a wonderful price.", start: 547.9, end: 556.76),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Network Effect\" Moat", start: 557.26, end: 559.24),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern economy, moats have evolved from physical brands to digital networks.", start: 559.74, end: 565.06),
                ReadAlongSentence(text: "The most powerful moat today is the \"Network Effect\"—where a product becomes more valuable as more people use it.", start: 565.6, end: 573.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the \"AI War.\"", start: 573.64, end: 575.5),
                ReadAlongSentence(text: "A standalone AI wrapper app has a weak moat; anyone can copy the code and undercut the price.", start: 576.28, end: 582.74),
                ReadAlongSentence(text: "But a platform like the Apple App Store or Microsoft's enterprise ecosystem has a massive moat.", start: 583.48, end: 590.21),
                ReadAlongSentence(text: "If you are a developer, you must be on the App Store because that's where the users are.", start: 590.73, end: 595.54),
                ReadAlongSentence(text: "If you are a user, you stay because that's where the apps are.", start: 596.18, end: 600.23),
                ReadAlongSentence(text: "This creates a \"Switching Cost\" so high that users are effectively locked in.", start: 600.77, end: 606.57),
                ReadAlongSentence(text: "In the age of remote work and digital subscriptions, looking for high \"Switching Costs\" is the modern equivalent of looking for a brand name.", start: 607.11, end: 616.29),
                ReadAlongSentence(text: "If it takes a company 12 months and $10 million to migrate away from a software provider, that provider has a moat of steel.", start: 616.81, end: 627.13),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Manic Neighbor", start: 682.43, end: 683.41),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You believe the market is an authority figure.", start: 683.91, end: 686.53),
                ReadAlongSentence(text: "When a stock price collapses by 10% in a single morning, your primal brain assumes the market \"knows\" something you don’t.", start: 686.95, end: 695.51),
                ReadAlongSentence(text: "You feel foolish, exposed, and desperate to stop the pain.", start: 696.15, end: 700.27),
                ReadAlongSentence(text: "You assume price equals truth.", start: 700.93, end: 703.48),
                ReadAlongSentence(text: "But in the short run, the market is not a weighing machine that measures value; it is a voting machine that measures popularity.", start: 704.15, end: 712.14),
                ReadAlongSentence(text: "If you let the daily ticker dictate your emotional state, you are letting a mob of strangers determine your self-worth.", start: 713.0, end: 719.9),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Legend of Mr. Market", start: 720.4, end: 723.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buffett didn’t invent the solution to this; he inherited it from his mentor, Ben Graham, in the form of a parable that changes everything.", start: 723.84, end: 732.06),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine you own a small business in partnership with a man named \"Mr. Market.\"", start: 732.33, end: 738.17),
                ReadAlongSentence(text: "Every single morning, without fail, Mr. Market knocks on your office door.", start: 738.17, end: 743.01),
                ReadAlongSentence(text: "He is a manic-depressive.", start: 743.23, end: 745.11),
                ReadAlongSentence(text: "Some days, he is euphoric, sees only sunshine, and offers to buy your share of the business for a ludicrously high price.", start: 745.57, end: 754.17),
                ReadAlongSentence(text: "Other days, he is despondent, sees only ruin, and offers to sell you his share for pennies on the dollar.", start: 755.09, end: 761.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author teaches us that Mr. Market is there to serve you, not to guide you.", start: 761.43, end: 766.86),
                ReadAlongSentence(text: "His wallet is open, but his wisdom is non-existent.", start: 767.09, end: 770.87),
                ReadAlongSentence(text: "You have three choices: you can ignore him, you can sell to him when he is manic, or you can buy from him when he is depressed.", start: 771.47, end: 779.45),
                ReadAlongSentence(text: "The one thing you must never do is fall under his influence.", start: 779.95, end: 783.97),
                ReadAlongSentence(text: "If you look at a dropping price and think, \"I must be wrong,\" you have allowed the crazy neighbor to run your house.", start: 784.43, end: 791.37),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Algorithm Is the New Mr. Market", start: 791.89, end: 796.65),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the 1950s, Mr. Market showed up once a day in the morning newspaper.", start: 797.0, end: 802.2),
                ReadAlongSentence(text: "Today, he lives in your pocket, screaming at you 24/7 through push notifications and red/green candlesticks.", start: 802.6, end: 810.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Modern apps have gamified this manic behavior.", start: 811.52, end: 814.58),
                ReadAlongSentence(text: "They use bright red colors and downward arrows to trigger a cortisol spike (fear) and bright green numbers to trigger dopamine (greed).", start: 815.11, end: 824.52),
                ReadAlongSentence(text: "In the world of Crypto and 24-hour trading, Mr. Market never sleeps; he is on a permanent bender.", start: 824.52, end: 831.8),
                ReadAlongSentence(text: "If you check your portfolio five times a day, you are inviting a manic-depressive into your brain five times a day to scream at you.", start: 831.95, end: 840.51),
                ReadAlongSentence(text: "The \"wiser\" investor realizes that volatility is not risk—it is the fee you pay for entrance.", start: 841.62, end: 849.14),
                ReadAlongSentence(text: "If you can decouple your mood from the color of the pixels on your screen, you have an insurmountable advantage over the algorithm-addicted masses.", start: 849.76, end: 859.02),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The CEO’s Secret Addiction", start: 865.78, end: 867.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the friction: You assume the CEO works for you.", start: 868.28, end: 872.18),
                ReadAlongSentence(text: "You assume their primary goal is to make your shares more valuable.", start: 872.72, end: 876.54),
                ReadAlongSentence(text: "In reality, most CEOs suffer from a \"growth addiction.\"", start: 877.2, end: 880.74),
                ReadAlongSentence(text: "Their salaries, prestige, and magazine covers are often tied to the size of the company (total revenue), not the value per share.", start: 881.32, end: 889.58),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This creates a conflict of interest.", start: 890.2, end: 892.48),
                ReadAlongSentence(text: "A CEO will often take the cash the business generates—your cash—and light it on fire by buying a mediocre competitor at a premium price, just to make the empire bigger.", start: 893.16, end: 905.04),
                ReadAlongSentence(text: "They call it \"strategic synergy.\"", start: 905.6, end: 907.86),
                ReadAlongSentence(text: "Usually, it’s just ego.", start: 908.6, end: 910.36),
                ReadAlongSentence(text: "If you don't watch how management spends the money in the bank, you are letting a teenager with a credit card run your household.", start: 911.04, end: 918.84),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"One Dollar\" Ultimatum", start: 919.3, end: 921.42),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buffett counters this with a ruthless rule known as the \"One Dollar Test.\"", start: 922.3, end: 927.14),
                ReadAlongSentence(text: "In his letters, he lays out a simple ultimatum for management: A company should only retain earnings if, for every dollar retained, it creates at least one dollar of market value over time.", start: 927.92, end: 940.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He tells the story of how easy it is for a CEO to \"buy\" growth.", start: 941.32, end: 945.71),
                ReadAlongSentence(text: "Anyone can grow sales by buying a bad business.", start: 946.3, end: 949.35),
                ReadAlongSentence(text: "But a true \"Capital Allocator\" (Buffett's highest praise) knows when to shrink.", start: 949.83, end: 955.38),
                ReadAlongSentence(text: "If the company cannot reinvest cash at a high rate of return, the CEO must have the humility to give it back to the shareholders—either through dividends (a direct check) or share buybacks (increasing your percentage of ownership).", start: 956.02, end: 972.23),
                ReadAlongSentence(text: "He views a share buyback not as a market signal, but as a way to buy out \"unhappy partners\" at a discount, instantly making the remaining partners richer without them lifting a finger.", start: 973.11, end: 985.13),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Buyback Masquerade", start: 985.65, end: 987.41),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern tech era, the \"Share Buyback\" has been corrupted.", start: 987.85, end: 991.69),
                ReadAlongSentence(text: "Many Silicon Valley giants announce massive, multi-billion dollar buyback programs to great fanfare.", start: 992.47, end: 1000.19),
                ReadAlongSentence(text: "It sounds like they are returning capital to you.", start: 1000.63, end: 1002.99),
                ReadAlongSentence(text: "Often, they are lying.", start: 1003.35, end: 1004.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "They are using those buybacks to offset \"Stock-Based Compensation\" (SBC).", start: 1005.41, end: 1010.53),
                ReadAlongSentence(text: "They pay their engineers in millions of new shares (diluting you), then use company cash to buy those shares back (undiluting you).", start: 1011.43, end: 1020.27),
                ReadAlongSentence(text: "The net result?", start: 1020.81, end: 1021.89),
                ReadAlongSentence(text: "The share count stays flat, but the cash is gone.", start: 1022.43, end: 1025.37),
                ReadAlongSentence(text: "This is running in place.", start: 1025.77, end: 1027.85),
                ReadAlongSentence(text: "A \"wiser\" analysis looks at the net change in share count.", start: 1028.27, end: 1032.53),
                ReadAlongSentence(text: "If a company spends $10 billion on buybacks but the share count doesn't drop, that wasn't a return of capital—it was a disguised employee salary expense.", start: 1033.29, end: 1045.59),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Boardroom Blind Spot", start: 1103.46, end: 1105.42),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "We treat CEOs like chess grandmasters.", start: 1106.14, end: 1108.98),
                ReadAlongSentence(text: "We assume that when a leader announces a massive acquisition or a pivot into a new technology, they have run thousands of simulations and found the optimal move.", start: 1109.78, end: 1120.9),
                ReadAlongSentence(text: "But inside the boardroom, a different, darker game is being played.", start: 1121.58, end: 1125.94),
                ReadAlongSentence(text: "It isn’t strategy; it’s survival.", start: 1126.48, end: 1128.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most corporate leadership is not driven by logic, but by a terrifying fear of being the \"odd one out.\"", start: 1129.58, end: 1136.66),
                ReadAlongSentence(text: "If Competitor A buys a blockchain startup, Competitor B feels a primal compulsion to buy one too, regardless of the price.", start: 1137.46, end: 1145.92),
                ReadAlongSentence(text: "If they don't, and blockchain succeeds, they look like fools.", start: 1146.34, end: 1149.88),
                ReadAlongSentence(text: "If they buy it and it fails, well, \"everyone else did it too.\"", start: 1150.44, end: 1154.34),
                ReadAlongSentence(text: "This herd mentality is the single greatest destroyer of shareholder capital, yet it parades itself as \"industry standard best practice.\"", start: 1154.88, end: 1163.48),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Institutional Imperative\"", start: 1163.86, end: 1165.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Buffett coined a specific term for this force: the \"Institutional Imperative.\"", start: 1166.16, end: 1171.33),
                ReadAlongSentence(text: "In his letters, he dissects how decent, intelligent managers turn into irrational copycats the moment they enter a corporate hierarchy.", start: 1171.94, end: 1180.91),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He once mocked copycat boardrooms for using a child's excuse: all the other kids have one.", start: 1181.18, end: 1187.82),
                ReadAlongSentence(text: "The Imperative dictates that if an investment banker proposes a deal, the CEO will find a way to justify it.", start: 1188.13, end: 1195.91),
                ReadAlongSentence(text: "If a competitor expands, the CEO will expand.", start: 1196.41, end: 1199.89),
                ReadAlongSentence(text: "Buffett wrote that clear thinking often wilts when this force comes into play.", start: 1200.13, end: 1205.66),
                ReadAlongSentence(text: "He teaches us that the rarest asset in business is not intelligence—it is the courage to say \"no\" when everyone else is shouting \"yes.\"", start: 1206.18, end: 1215.6),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The \"Pivot\" Pandemic", start: 1216.44, end: 1217.88),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the modern era, the Institutional Imperative has accelerated into a virus.", start: 1218.64, end: 1223.62),
                ReadAlongSentence(text: "We see it in the \"Pivot\" culture.", start: 1224.12, end: 1225.94),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "First, it was the \"Dot-com\" pivot.", start: 1226.3, end: 1228.72),
                ReadAlongSentence(text: "Then, the \"Blockchain\" pivot.", start: 1229.18, end: 1231.34),
                ReadAlongSentence(text: "Now, it is the \"AI\" pivot.", start: 1231.9, end: 1234.12),
                ReadAlongSentence(text: "Companies that sell pet food or furniture have no business declaring themselves \"AI-first\" organizations, yet they launch half-baked chatbots just to boost their stock price for a quarter.", start: 1234.64, end: 1246.62),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Consider the Metaverse hype cycle of 2021.", start: 1247.24, end: 1249.3),
                ReadAlongSentence(text: "Facebook changed its name to Meta, and suddenly, every Fortune 500 company felt the Imperative to buy virtual real estate.", start: 1251.26, end: 1260.38),
                ReadAlongSentence(text: "Billions of dollars of shareholder capital were incinerated in months because CEOs were terrified of missing out on a future they didn't even understand.", start: 1260.88, end: 1270.2),
                ReadAlongSentence(text: "A \"wiser\" investor spots these waves of hysteria.", start: 1270.62, end: 1273.87),
                ReadAlongSentence(text: "When a CEO uses the latest buzzword 50 times on an earnings call but cannot explain the unit economics, they are not innovating; they are succumbing to the Imperative.", start: 1274.83, end: 1285.73),
            ]),
        ]
        books[8] = cores
        // Book 9
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Listen closely.", start: 8.96, end: 9.72),
                ReadAlongSentence(text: "We are navigating an era of unprecedented financial chaos.", start: 10.08, end: 13.62),
                ReadAlongSentence(text: "Between inflation silently eating away your purchasing power and the manic volatility ripping through the markets, the average retail investor is wildly under-equipped.", start: 14.38, end: 23.2),
                ReadAlongSentence(text: "They are stepping onto a battlefield armed with a toy hammer.", start: 23.8, end: 27.06),
                ReadAlongSentence(text: "The prevailing myth—the grand illusion keeping the middle class stuck in mediocrity—is that the traditional financial industry exists to help you build wealth.", start: 27.48, end: 36.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "It doesn't.", start: 36.72, end: 37.54),
                ReadAlongSentence(text: "The system is a brilliantly engineered machine designed to siphon your capital.", start: 38.08, end: 42.62),
                ReadAlongSentence(text: "When you walk into a traditional brokerage, you aren't meeting a wealth-building partner.", start: 43.06, end: 47.18),
                ReadAlongSentence(text: "Your stockbroker is typically paid a fee simply to sell you an investment product.", start: 47.52, end: 51.92),
                ReadAlongSentence(text: "They do not get paid to actually make you money.", start: 52.42, end: 54.84),
                ReadAlongSentence(text: "And if you think you can hide in a standard mutual fund, the math is brutally unforgiving.", start: 55.45, end: 60.69),
                ReadAlongSentence(text: "After the management companies extract their exorbitant fees and expenses, the vast majority of mutual funds consistently fail to beat the market averages over time.", start: 61.12, end: 70.35),
                ReadAlongSentence(text: "You are paying premium prices for guaranteed mediocrity.", start: 71.05, end: 74.23),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Truth About the Tooth Fairy", start: 74.73, end: 76.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Joel Greenblatt strips away this glossy facade with one blunt, cynical truth: when it comes to Wall Street, there ain’t no tooth fairy.", start: 76.95, end: 84.75),
                ReadAlongSentence(text: "Once you leave the comfort of your home and step into the market, no one is going to tuck you in, no one is looking out for your best interests, and money is certainly not going to magically appear under your pillow.", start: 85.53, end: 95.63),
                ReadAlongSentence(text: "You are entirely on your own.", start: 96.27, end: 98.17),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "To survive this, you need an ironclad anchor.", start: 98.65, end: 101.33),
                ReadAlongSentence(text: "Greenblatt illustrates the ease of destroying capital by recounting a childhood mistake: taking his hard-earned savings and buying a 10-foot-tall weather balloon from a mail-order catalog.", start: 102.07, end: 112.45),
                ReadAlongSentence(text: "After managing to inflate it, the balloon immediately floated away and popped on a tree down the street.", start: 113.09, end: 118.77),
                ReadAlongSentence(text: "It is a perfect metaphor for what happens when you throw capital at flashy, useless assets instead of saving for the future.", start: 119.27, end: 125.87),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "To prevent your wealth from floating away, you must establish an absolute, non-negotiable baseline.", start: 126.53, end: 132.31),
                ReadAlongSentence(text: "That baseline is the 10-year U.S. government bond.", start: 132.81, end: 136.85),
                ReadAlongSentence(text: "If you lend your money to the U.S. government, they guarantee your interest rate and the return of your capital with essentially no risk.", start: 137.35, end: 145.39),
                ReadAlongSentence(text: "If that risk-free rate is 6%, then any other individual or business asking for your money must expect to pay you significantly more than 6%.", start: 145.91, end: 153.89),
                ReadAlongSentence(text: "If an investment cannot violently clear that risk-free hurdle, taking on the added risk is pointless; you are practically throwing money away.", start: 155.27, end: 163.27),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The AI Gold Rush and Dusty Garages", start: 163.91, end: 166.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Fast forward to today's market, and we are watching the exact same wealth-destruction play out, just with sleeker marketing.", start: 167.09, end: 173.57),
                ReadAlongSentence(text: "Instead of mail-order weather balloons, retail investors are being lured by TikTok gurus hawking the latest dog-themed meme coins, or they are sinking capital into unproven AI startups that are nothing more than dusty garages with a flashy \".ai\" domain name.", start: 174.07, end: 188.78),
                ReadAlongSentence(text: "The noise surrounding electric vehicles, remote-work infrastructure, and massive data center build-outs is deafening.", start: 189.32, end: 195.52),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But the math of the universe hasn't changed one bit.", start: 196.26, end: 199.2),
                ReadAlongSentence(text: "When you look at an overhyped tech ETF or a highly-leveraged crypto protocol, you have to ruthlessly apply the baseline.", start: 199.64, end: 206.62),
                ReadAlongSentence(text: "Does this asset definitively offer a return that crushes the risk-free rate of a government bond?", start: 206.92, end: 212.42),
                ReadAlongSentence(text: "If you are paying 2% management fees to a hedge fund that underperforms a basic Treasury bill, you are being robbed in broad daylight.", start: 213.02, end: 220.54),
                ReadAlongSentence(text: "The modern financial machine thrives on this complexity to hide the fact that they are feeding off your capital.", start: 221.12, end: 226.96),
                ReadAlongSentence(text: "The only way to find the gold beneath the gloss is to reject the noise entirely and demand a massive premium for your risk.", start: 227.48, end: 233.94),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In the realms of computer science and finance, we are trained to search for elegant algorithms and rational models to predict behavior.", start: 240.74, end: 247.8),
                ReadAlongSentence(text: "We desperately want to believe the financial system is a perfectly calibrated machine.", start: 248.22, end: 253.0),
                ReadAlongSentence(text: "It is a fatal miscalculation.", start: 253.48, end: 255.18),
                ReadAlongSentence(text: "The average retail investor stares at a screen, watches a ticker flash green and red, and assumes those numbers represent the absolute, fundamental truth of a company's worth in real-time.", start: 255.56, end: 266.14),
                ReadAlongSentence(text: "This is exactly why the herd gets slaughtered.", start: 266.48, end: 268.9),
                ReadAlongSentence(text: "When inflation surges or volatility rips through the system, they scramble, treating the stock market like a hyper-efficient calculator.", start: 269.38, end: 276.9),
                ReadAlongSentence(text: "They are chasing the manic highs and panicking during the chaotic lows, convinced the market knows something they don't.", start: 277.36, end: 283.36),
                ReadAlongSentence(text: "It doesn't.", start: 283.86, end: 284.5),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Meet Your Manic Partner", start: 284.92, end: 286.14),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Joel Greenblatt shatters this illusion using a brilliant concept originally conceived by Benjamin Graham: imagine you are a partner in a business with a deeply unstable, wildly emotional guy named Mr. Market.", start: 286.43, end: 299.21),
                ReadAlongSentence(text: "Every single day, Mr. Market knocks on your door and offers to acquire your half of the business, or part with his half, at a specific price.", start: 299.21, end: 307.27),
                ReadAlongSentence(text: "Some days, he is absolutely euphoric, convinced the business is invincible, and he names an absurdly high price.", start: 307.52, end: 314.08),
                ReadAlongSentence(text: "Other days, he is profoundly depressed, terrified of the future, and offers to part with his stake for pennies on the dollar.", start: 314.76, end: 321.18),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Greenblatt notes that in a single year, a massive company like General Motors might be valued at $30 billion one month, and $60 billion just a few months later.", start: 321.66, end: 330.62),
                ReadAlongSentence(text: "Did the intrinsic value of GM’s factories, inventory, and global operations magically double in 90 days?", start: 331.14, end: 337.5),
                ReadAlongSentence(text: "Absolutely not.", start: 337.84, end: 339.0),
                ReadAlongSentence(text: "The business didn't change; Mr. Market's mood changed.", start: 339.32, end: 342.82),
                ReadAlongSentence(text: "Your entire edge comes from exploiting these depressive panics to acquire pieces of a business with a massive \"margin of safety\"—securing your stake at a steep discount to true value.", start: 342.99, end: 352.74),
                ReadAlongSentence(text: "And while Mr. Market is an emotional basket case in the short term, over the long haul, facts and reality take over.", start: 353.06, end: 360.36),
                ReadAlongSentence(text: "Greenblatt promises that if you wait him out—usually within two to three years—Mr. Market will eventually sober up and pay a fair price for that value.", start: 360.36, end: 369.02),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: Bidding on Dusty Garages in the Digital Age", start: 369.32, end: 373.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let's look at the absolute circus happening today.", start: 373.74, end: 376.5),
                ReadAlongSentence(text: "The financial media and online forums are relentlessly hyping the inevitable future of EVTOL flying cars and speculative crypto protocols.", start: 377.06, end: 386.24),
                ReadAlongSentence(text: "Mr. Market hears this noise, gets swept up in the mania, and suddenly prices a fundamentally unprofitable electric vehicle startup—essentially a dusty garage with a sleek 3D rendering—as if it has already conquered the global auto industry.", start: 386.76, end: 401.86),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Conversely, when a minor supply chain glitch hits or trade war headlines spook the algorithmic trading bots, Mr. Market panics.", start: 401.86, end: 409.84),
                ReadAlongSentence(text: "He instantly slashes the valuations of cash-gushing, world-class clean energy infrastructure firms or established robotics leaders by 40%.", start: 409.93, end: 418.05),
                ReadAlongSentence(text: "The speed of the modern digital market only amplifies this manic-depression.", start: 419.47, end: 423.67),
                ReadAlongSentence(text: "Whether it's the 24/7 hype cycle of decentralized finance or the flood of capital into thematic remote-work ETFs, the herd is reacting strictly to mood swings, not to math.", start: 424.21, end: 435.61),
                ReadAlongSentence(text: "The secret isn't outsmarting the technology; it’s recognizing that the manic-depressive pricing engine hasn't changed a bit.", start: 436.17, end: 442.63),
                ReadAlongSentence(text: "You must wait patiently in the shadows for the inevitable panic, snatch up the gold beneath the gloss, and let time force the market back to reality.", start: 443.09, end: 451.33),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let me pull back the curtain on the greatest psychological trap in modern finance.", start: 490.81, end: 495.03),
                ReadAlongSentence(text: "In today’s hyper-connected, digital world, the financial industry has successfully gamified the accumulation of wealth.", start: 495.55, end: 502.13),
                ReadAlongSentence(text: "We swipe on glass screens, we tap glowing buttons, and our screens light up when a trade goes through.", start: 502.59, end: 508.79),
                ReadAlongSentence(text: "This frictionless environment has created a fatal, widespread delusion.", start: 508.97, end: 512.75),
                ReadAlongSentence(text: "People now treat stocks as nothing more than blinking ticker symbols or digital casino chips.", start: 513.35, end: 518.65),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "They bet on a ticker because a social media influencer promised it was the next revolutionary disruption, entirely disconnected from what that ticker actually represents in the physical world.", start: 519.43, end: 529.88),
                ReadAlongSentence(text: "They stare at the jagged lines on a chart, completely blind to the fact that they are looking at real companies with factories, supply chains, employees, and cash registers.", start: 530.27, end: 539.96),
                ReadAlongSentence(text: "This massive disconnect is why the herd is constantly slaughtered when the market shifts.", start: 540.76, end: 545.16),
                ReadAlongSentence(text: "They panic when the line goes down and chase blindly when the line goes up because they have forgotten the foundational truth of the entire system: a stock is not a magical lottery ticket.", start: 545.98, end: 556.04),
                ReadAlongSentence(text: "It is a legally binding ownership percentage in a living, breathing, cash-generating enterprise.", start: 556.6, end: 561.94),
                ReadAlongSentence(text: "Until you rewire your brain to see the factory behind the flashing red and green numbers, you will always be a victim of the casino.", start: 562.36, end: 569.36),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Math of the Schoolyard Hustle", start: 570.22, end: 571.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Joel Greenblatt cuts through Wall Street’s intentional complexity by ignoring complicated financial jargon and telling a simple story about a sixth-grade hustler named Jason.", start: 572.34, end: 581.38),
                ReadAlongSentence(text: "Jason runs a tight, highly profitable operation in his schoolyard.", start: 581.94, end: 585.8),
                ReadAlongSentence(text: "He buys packs of gum for 25 cents.", start: 586.26, end: 588.62),
                ReadAlongSentence(text: "With five sticks to a pack, Jason ruthlessly unloads individual sticks to his trapped classmates for 25 cents each.", start: 589.04, end: 596.44),
                ReadAlongSentence(text: "He pulls in $1.25 per pack, leaving him with $1 of pure, unadulterated profit every time he empties a wrapper.", start: 597.08, end: 603.92),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Now, imagine Jason grows up and scales this operation into a wildly successful corporate chain called \"Jason’s Gum Shops\".", start: 604.7, end: 611.92),
                ReadAlongSentence(text: "He eventually wants to raise capital for himself, so he decides to divide his business into 1 million equal shares.", start: 612.4, end: 618.94),
                ReadAlongSentence(text: "He offers these shares to you for $12 apiece, valuing the entire business at $12 million.", start: 619.54, end: 625.18),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "How do you know if $12 is a brilliant bargain or a massive rip-off?", start: 625.86, end: 629.82),
                ReadAlongSentence(text: "You ignore the stock price in isolation and look under the hood at the engine.", start: 630.26, end: 634.14),
                ReadAlongSentence(text: "Jason’s chain generated $10 million in sales last year.", start: 634.72, end: 638.28),
                ReadAlongSentence(text: "But sales aren't cash in your pocket.", start: 638.72, end: 640.5),
                ReadAlongSentence(text: "After paying $6 million for the actual gum, spending another $2 million on rent, employee wages, and electricity, and handing over 40% in taxes to the government, Jason’s Gum Shops produced exactly $1.2 million in cold, hard net income.", start: 640.88, end: 655.32),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Because Jason divided the business into 1 million shares, each individual share is entitled to exactly $1.20 of that profit.", start: 655.94, end: 663.36),
                ReadAlongSentence(text: "If you pay $12 for a share that earns $1.20, your return on that investment in the first year is exactly 10%.", start: 663.96, end: 670.16),
                ReadAlongSentence(text: "Greenblatt calls this the \"Earnings Yield\".", start: 671.54, end: 674.02),
                ReadAlongSentence(text: "It is the ultimate truth serum.", start: 674.68, end: 676.24),
                ReadAlongSentence(text: "You then compare this 10% yield against the 6% return you could get risk-free from a 10-year U.S. government bond to decide if the risk is worth your capital.", start: 676.82, end: 686.96),
                ReadAlongSentence(text: "You aren't guessing where a stock chart is headed; you are calculating exactly how much cash your specific slice of the business generates relative to the price tag.", start: 687.54, end: 696.38),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: Piercing the Silicon Mirage", start: 696.88, end: 700.06),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s drag this math out of the gum shop and into the modern arena.", start: 700.98, end: 704.4),
                ReadAlongSentence(text: "Right now, the market is absolutely obsessed with the infrastructure of tomorrow.", start: 704.92, end: 709.04),
                ReadAlongSentence(text: "We are witnessing massive waves of capital flowing into next-generation data centers, autonomous logistics networks, and clean energy conglomerates.", start: 709.5, end: 718.66),
                ReadAlongSentence(text: "The financial media will scream that a cloud-computing firm trading at $300 a share is a \"must-own\" asset simply because the digital revolution is inevitable.", start: 719.37, end: 729.13),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But as a disciplined insider, you must brutally strip away the narrative and interrogate the engine.", start: 729.57, end: 734.91),
                ReadAlongSentence(text: "Let’s say this highly-hyped data center company has divided itself into 100 million shares, and last year it generated $50 million in actual profit.", start: 735.31, end: 744.05),
                ReadAlongSentence(text: "That means each share earned exactly $0.50.", start: 744.61, end: 746.79),
                ReadAlongSentence(text: "If Mr. Market is asking you to pay $300 for one of those shares, your Earnings Yield is a microscopic 0.17%.", start: 748.22, end: 757.46),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Think about the sheer insanity of that math.", start: 757.71, end: 760.03),
                ReadAlongSentence(text: "You are taking on the massive, unpredictable risk of a highly competitive, capital-intensive technology sector to earn a fraction of a single percent in real cash generation.", start: 760.59, end: 771.11),
                ReadAlongSentence(text: "Meanwhile, a boring, guaranteed government bond is paying out significantly more.", start: 771.59, end: 776.09),
                ReadAlongSentence(text: "The crowd is so blinded by the story of remote work and cloud expansion that they are willingly stepping into a mathematical death trap.", start: 776.71, end: 783.89),
                ReadAlongSentence(text: "Mastering Earnings Yield gives you financial X-ray vision.", start: 784.43, end: 787.81),
                ReadAlongSentence(text: "It allows you to look at a hyped EV manufacturer, a new decentralized finance protocol, or a boring industrial supply company, and immediately calculate the actual cash reality underneath the gloss.", start: 788.49, end: 801.49),
                ReadAlongSentence(text: "It forces you to ask: \"Am I acquiring a cash-generating engine, or am I just overpaying for a cool story?\"", start: 802.25, end: 808.25),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Two people each hand you a business plan.", start: 868.43, end: 870.97),
                ReadAlongSentence(text: "Both need $400,000 to open one store.", start: 870.97, end: 874.59),
                ReadAlongSentence(text: "The first store will earn $200,000 a year.", start: 874.59, end: 878.18),
                ReadAlongSentence(text: "The second will earn $10,000 a year.", start: 878.18, end: 881.24),
                ReadAlongSentence(text: "Nobody needs a finance degree to choose between them.", start: 881.24, end: 884.34),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Yet in the stock market, people make the wrong choice every day.", start: 884.34, end: 888.28),
                ReadAlongSentence(text: "They look at the price chart, the headlines, or how fast sales are growing.", start: 888.28, end: 892.66),
                ReadAlongSentence(text: "They forget to ask the question that separates a great business from a poor one.", start: 892.66, end: 896.84),
                ReadAlongSentence(text: "How much money does this company have to put in, and how much does it get back?", start: 896.84, end: 901.74),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Shop That Pays for Itself", start: 901.74, end: 903.88),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Joel Greenblatt answers that question with the same gum seller you met in Core 3.", start: 903.88, end: 909.15),
                ReadAlongSentence(text: "Jason wants to open another gum shop.", start: 909.15, end: 912.05),
                ReadAlongSentence(text: "It costs him $400,000 to build the store, fill the shelves and open the doors.", start: 912.05, end: 917.71),
                ReadAlongSentence(text: "Every year, that one shop earns $200,000.", start: 917.71, end: 921.81),
                ReadAlongSentence(text: "So for each dollar Jason puts in, he gets 50 cents back, every single year.", start: 921.81, end: 927.07),
                ReadAlongSentence(text: "Greenblatt calls this the Return on Capital, and here it is 50%.", start: 927.07, end: 932.44),
                ReadAlongSentence(text: "In two years, the shop has paid for itself.", start: 932.44, end: 935.34),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Then Greenblatt introduces Jimbo.", start: 935.34, end: 938.37),
                ReadAlongSentence(text: "Jimbo's big idea is a store called Just Broccoli.", start: 938.37, end: 942.21),
                ReadAlongSentence(text: "It also costs $400,000 to open, and it earns $10,000 a year.", start: 942.21, end: 947.99),
                ReadAlongSentence(text: "That is a Return on Capital of 2.5%.", start: 947.99, end: 951.86),
                ReadAlongSentence(text: "Remember the 6% government bond from Core 1?", start: 951.86, end: 955.0),
                ReadAlongSentence(text: "Jimbo could have bought the bond, stayed in bed, and earned more than twice as much.", start: 955.0, end: 959.58),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The lesson is simple.", start: 959.58, end: 961.08),
                ReadAlongSentence(text: "A company that earns high returns on the money it puts to work is usually a good business.", start: 961.08, end: 966.74),
                ReadAlongSentence(text: "A company that earns low returns is usually a poor one, however exciting its story sounds.", start: 966.74, end: 972.52),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Why a Good Business Gets Better", start: 972.52, end: 975.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "High returns matter twice.", start: 975.1, end: 976.76),
                ReadAlongSentence(text: "They matter today, because the business makes more from what it already owns.", start: 976.76, end: 981.14),
                ReadAlongSentence(text: "And they matter tomorrow, because of what happens to the profit.", start: 981.14, end: 984.72),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Suppose Jason and Jimbo each have $400,000 of profit to invest.", start: 984.72, end: 989.86),
                ReadAlongSentence(text: "Jason opens one more gum shop and adds $200,000 a year to his earnings.", start: 989.86, end: 995.59),
                ReadAlongSentence(text: "Jimbo opens one more broccoli store and adds $10,000 a year.", start: 995.59, end: 1000.13),
                ReadAlongSentence(text: "They spent the same money and did the same amount of work.", start: 1000.13, end: 1003.35),
                ReadAlongSentence(text: "One of them grew twenty times faster.", start: 1003.35, end: 1006.37),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "That is what a great business can do that an ordinary one can't.", start: 1006.37, end: 1010.51),
                ReadAlongSentence(text: "It can take its own profit, put it back to work at a high rate, and do it again.", start: 1010.51, end: 1015.32),
                ReadAlongSentence(text: "Each new shop helps pay for the next one.", start: 1015.32, end: 1017.94),
                ReadAlongSentence(text: "Jimbo would serve his owners better by giving them the cash.", start: 1017.94, end: 1021.57),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But there is a catch.", start: 1021.57, end: 1023.35),
                ReadAlongSentence(text: "Jason can only keep growing like this while there are good places left to open another shop.", start: 1023.35, end: 1028.78),
                ReadAlongSentence(text: "When you look at any company, ask how much room it still has to grow.", start: 1028.78, end: 1033.15),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Crowd at the Door", start: 1033.15, end: 1034.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a second catch, and it is bigger.", start: 1034.73, end: 1037.19),
                ReadAlongSentence(text: "If Jason earns 50% a year selling gum, people will notice.", start: 1037.19, end: 1041.54),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Picture a rival opening across the street with the same gum at a lower price.", start: 1041.54, end: 1046.6),
                ReadAlongSentence(text: "Jason has to cut his prices too, so his 50% becomes 40%.", start: 1046.6, end: 1052.14),
                ReadAlongSentence(text: "A third shop opens, and it becomes 30%.", start: 1052.14, end: 1055.72),
                ReadAlongSentence(text: "Nothing stops this from going on until selling gum is no better than owning a bond.", start: 1055.72, end: 1061.26),
                ReadAlongSentence(text: "That is how a free market works.", start: 1061.26, end: 1063.52),
                ReadAlongSentence(text: "High profits are an invitation, and somebody always accepts it.", start: 1063.52, end: 1067.6),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "So when a company keeps earning high returns year after year, something must be holding the crowd back.", start: 1067.6, end: 1074.02),
                ReadAlongSentence(text: "Greenblatt points to a few things it might be.", start: 1074.02, end: 1076.79),
                ReadAlongSentence(text: "It could be a new idea that nobody has copied yet.", start: 1076.79, end: 1080.0),
                ReadAlongSentence(text: "It could be a product that is simply better.", start: 1080.0, end: 1082.58),
                ReadAlongSentence(text: "It could be a name people trust, so they pay a little more without thinking about it.", start: 1082.58, end: 1087.0),
                ReadAlongSentence(text: "Or it could be a position so strong that a newcomer can't catch up, like a marketplace where every buyer goes because every seller is already there.", start: 1087.0, end: 1095.7),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Investors often call that protection a moat, like the water around a castle.", start: 1095.7, end: 1100.76),
                ReadAlongSentence(text: "If Jason has one, his 50% can last.", start: 1100.76, end: 1103.82),
                ReadAlongSentence(text: "If he doesn't, you are looking at a very good year, not a very good business.", start: 1103.82, end: 1108.68),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: Growing Fast and Going Nowhere", start: 1108.68, end: 1112.62),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, growth gets all the attention.", start: 1112.62, end: 1115.08),
                ReadAlongSentence(text: "A company doubles its sales and the crowd cheers.", start: 1115.08, end: 1118.5),
                ReadAlongSentence(text: "But growth has a cost, and the cost is often hidden.", start: 1118.5, end: 1121.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine two companies that each grow profit by $100 million this year.", start: 1121.84, end: 1127.06),
                ReadAlongSentence(text: "The first spent $200 million to do it.", start: 1127.06, end: 1130.12),
                ReadAlongSentence(text: "The second spent $4 billion on giant data centers.", start: 1130.12, end: 1134.5),
                ReadAlongSentence(text: "The headlines will look the same.", start: 1134.5, end: 1136.59),
                ReadAlongSentence(text: "The businesses are not the same at all.", start: 1136.59, end: 1139.17),
                ReadAlongSentence(text: "The first one earned 50 cents on each new dollar, like the gum shop.", start: 1139.17, end: 1143.43),
                ReadAlongSentence(text: "The second earned two and a half cents, like the broccoli.", start: 1143.43, end: 1146.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This doesn't mean heavy spending is always a mistake.", start: 1146.73, end: 1149.87),
                ReadAlongSentence(text: "Sometimes the payoff takes years to arrive.", start: 1149.87, end: 1152.97),
                ReadAlongSentence(text: "But somebody has to ask when it arrives and how big it will be.", start: 1152.97, end: 1156.75),
                ReadAlongSentence(text: "A story about the future is not an answer.", start: 1156.75, end: 1159.63),
                ReadAlongSentence(text: "A number is.", start: 1159.63, end: 1160.85),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Picture a store with two shelves.", start: 1228.54, end: 1230.88),
                ReadAlongSentence(text: "One shelf holds beautiful things at outrageous prices.", start: 1230.88, end: 1234.66),
                ReadAlongSentence(text: "The other holds junk at a huge discount.", start: 1234.66, end: 1237.66),
                ReadAlongSentence(text: "Most investors spend their whole lives standing at one shelf or the other.", start: 1237.66, end: 1242.31),
                ReadAlongSentence(text: "The first crowd chases famous companies and never asks what they cost.", start: 1242.31, end: 1246.77),
                ReadAlongSentence(text: "The second crowd chases low prices and never asks why they are low.", start: 1246.77, end: 1251.23),
                ReadAlongSentence(text: "Both crowds are looking at half the picture.", start: 1251.23, end: 1253.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Joel Greenblatt's answer is almost embarrassingly simple: insist on both.", start: 1253.81, end: 1258.79),
                ReadAlongSentence(text: "A good company, and a good price.", start: 1258.79, end: 1261.25),
                ReadAlongSentence(text: "Then let two numbers do the choosing, so your moods don't have to.", start: 1261.25, end: 1266.07),
                ReadAlongSentence(text: "He calls it the Magic Formula, and there isn't a drop of magic in it.", start: 1266.07, end: 1270.61),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Number One: Is It Cheap", start: 1270.61, end: 1272.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You already know the first number.", start: 1272.79, end: 1275.11),
                ReadAlongSentence(text: "In Core 3, we met Earnings Yield: what a business earns, compared with the price you pay for it.", start: 1275.11, end: 1280.69),
                ReadAlongSentence(text: "Jason's Gum Shops earned $1.20 for every $12 share, which is a yield of 10%.", start: 1280.69, end: 1287.11),
                ReadAlongSentence(text: "The higher the yield, the more profit you get for your money.", start: 1287.11, end: 1290.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But a high yield on its own can be a trap.", start: 1290.81, end: 1293.62),
                ReadAlongSentence(text: "Sometimes a business looks cheap because it is falling apart, and last year's profit is never coming back.", start: 1293.62, end: 1299.92),
                ReadAlongSentence(text: "That is why you need the second number.", start: 1299.92, end: 1302.34),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Number Two: Is It Good", start: 1302.34, end: 1304.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The second number is Return on Capital, the one you met in Core 4.", start: 1304.48, end: 1309.29),
                ReadAlongSentence(text: "It asks how much a business earns each year on the money tied up in it.", start: 1309.29, end: 1314.03),
                ReadAlongSentence(text: "Jason's gum shop earned 50%.", start: 1314.03, end: 1316.89),
                ReadAlongSentence(text: "Jimbo's broccoli store earned 2.5%.", start: 1316.89, end: 1320.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "On its own, this number can fool you too.", start: 1320.55, end: 1323.41),
                ReadAlongSentence(text: "Everyone can see that the gum shop is the better business, so everyone wants to own it.", start: 1323.41, end: 1328.31),
                ReadAlongSentence(text: "Pay too much for a wonderful company and you can still end up with a poor investment.", start: 1328.31, end: 1333.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "So each number covers for the other.", start: 1333.45, end: 1335.75),
                ReadAlongSentence(text: "One keeps you from paying too much.", start: 1335.75, end: 1337.89),
                ReadAlongSentence(text: "The other keeps you from buying junk.", start: 1337.89, end: 1340.39),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Letting the Numbers Vote", start: 1340.39, end: 1342.21),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is how the formula works.", start: 1342.21, end: 1344.35),
                ReadAlongSentence(text: "Start with a long list of companies.", start: 1344.35, end: 1346.73),
                ReadAlongSentence(text: "Greenblatt used the 3,500 largest in the United States, and he left out banks, insurers and utilities, because these two numbers don't describe them well.", start: 1346.73, end: 1356.67),
                ReadAlongSentence(text: "Then rank the whole list twice: once from the highest Return on Capital to the lowest, and once from the highest Earnings Yield to the lowest.", start: 1356.67, end: 1365.29),
                ReadAlongSentence(text: "Add each company's two ranks together.", start: 1365.29, end: 1368.02),
                ReadAlongSentence(text: "The lowest total wins.", start: 1368.02, end: 1369.6),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Try it with a made-up list of 100 companies.", start: 1369.6, end: 1372.5),
                ReadAlongSentence(text: "The Star is the best business on the list, so it ranks 1st for quality.", start: 1372.5, end: 1377.0),
                ReadAlongSentence(text: "But it is so expensive that it ranks 90th for price, and its total is 91.", start: 1377.0, end: 1382.0),
                ReadAlongSentence(text: "The Wreck is the second cheapest, so it ranks 2nd for price.", start: 1382.0, end: 1385.86),
                ReadAlongSentence(text: "But it ranks 95th for quality, and its total is 97.", start: 1385.86, end: 1390.15),
                ReadAlongSentence(text: "Then there is Steady, a company nobody talks about.", start: 1390.15, end: 1393.45),
                ReadAlongSentence(text: "It ranks 12th for quality and 15th for price.", start: 1393.45, end: 1396.95),
                ReadAlongSentence(text: "Its total is 27, and it beats them both.", start: 1396.95, end: 1400.05),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Notice what won.", start: 1400.05, end: 1401.43),
                ReadAlongSentence(text: "Not the best company, and not the cheapest one.", start: 1401.43, end: 1404.05),
                ReadAlongSentence(text: "The winner was the best mix of the two.", start: 1404.05, end: 1406.68),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "One more detail matters.", start: 1406.68, end: 1408.54),
                ReadAlongSentence(text: "In the full version, both numbers use profit before interest and taxes, and the price includes the company's debt.", start: 1408.54, end: 1415.4),
                ReadAlongSentence(text: "That puts a company with heavy debt and a company with none on a level field.", start: 1415.4, end: 1420.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "And you never bet on a single winner.", start: 1420.45, end: 1422.71),
                ReadAlongSentence(text: "The book's plan is to own 20 to 30 of the top-ranked companies, adding a few at a time over the first year.", start: 1422.71, end: 1428.89),
                ReadAlongSentence(text: "Each one is held for about a year, and then the list is run again.", start: 1428.89, end: 1432.72),
                ReadAlongSentence(text: "Any single pick can go wrong, and many do.", start: 1432.72, end: 1435.8),
                ReadAlongSentence(text: "The formula only has to be right on average.", start: 1435.8, end: 1438.91),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Price of Being Patient", start: 1438.91, end: 1440.81),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In Greenblatt's own test, covering 1988 through 2004, a portfolio of about 30 top-ranked stocks returned roughly 30.8% a year.", start: 1440.81, end: 1450.83),
                ReadAlongSentence(text: "The S&P 500 returned about 12.4%.", start: 1450.83, end: 1455.21),
                ReadAlongSentence(text: "Read that number with care.", start: 1455.21, end: 1457.26),
                ReadAlongSentence(text: "It comes from running the rules on old data, not from money that people actually earned.", start: 1457.26, end: 1462.32),
                ReadAlongSentence(text: "Researchers who tested the idea later mostly found smaller gains, and in some stretches they found no advantage at all.", start: 1462.32, end: 1469.77),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Even in his winning test, the ride was rough.", start: 1469.77, end: 1472.7),
                ReadAlongSentence(text: "The formula fell behind the market in about five of every twelve months, and in about one of every four full years.", start: 1472.7, end: 1479.92),
                ReadAlongSentence(text: "At one point it trailed for three years in a row.", start: 1479.92, end: 1482.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Put yourself inside that.", start: 1482.78, end: 1484.76),
                ReadAlongSentence(text: "Year one, you are behind.", start: 1484.76, end: 1486.9),
                ReadAlongSentence(text: "Year two, your friends are bragging about the hot stock you refused to touch, and you are still behind.", start: 1486.9, end: 1492.68),
                ReadAlongSentence(text: "Most people quit right there.", start: 1492.68, end: 1494.54),
                ReadAlongSentence(text: "Greenblatt's argument is that this pain is exactly what protects the idea.", start: 1494.54, end: 1499.52),
                ReadAlongSentence(text: "If it worked every month, everyone would pile in and the bargains would disappear.", start: 1499.52, end: 1503.9),
                ReadAlongSentence(text: "He may be right, but no formula comes with a guarantee.", start: 1503.9, end: 1507.58),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: Excitement Is Not a Number", start: 1507.58, end: 1511.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today's market sorts companies by story.", start: 1511.08, end: 1513.74),
                ReadAlongSentence(text: "Giant data centers get the headlines, while a company that makes cardboard boxes gets a yawn.", start: 1513.74, end: 1519.68),
                ReadAlongSentence(text: "The formula doesn't care.", start: 1519.68, end: 1521.58),
                ReadAlongSentence(text: "It asks the data center company the same two questions it asks the box maker.", start: 1521.58, end: 1526.64),
                ReadAlongSentence(text: "How much do you earn on all the money you are spending?", start: 1526.64, end: 1529.9),
                ReadAlongSentence(text: "And how much am I paying for that profit?", start: 1529.9, end: 1532.6),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Sometimes the exciting company passes.", start: 1532.6, end: 1535.46),
                ReadAlongSentence(text: "Sometimes the boring one does.", start: 1535.46, end: 1537.76),
                ReadAlongSentence(text: "Neither gets extra credit for its story.", start: 1537.76, end: 1540.5),
            ]),
        ]
        books[9] = cores
        // Book 10
        cores = [:]
        cores[1] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the uncomfortable truth most retail investors never figure out: the market is a giant, ruthlessly efficient weighing machine of everyone else's opinions.", start: 8.22, end: 17.32),
                ReadAlongSentence(text: "You log on, read the morning headlines, and see a universally praised trend.", start: 17.82, end: 22.46),
                ReadAlongSentence(text: "It feels safe to agree.", start: 22.48, end: 23.98),
                ReadAlongSentence(text: "It feels logical.", start: 24.68, end: 26.1),
                ReadAlongSentence(text: "But here is the friction: if everyone already knows a piece of information, it is already baked into the price.", start: 26.78, end: 33.0),
                ReadAlongSentence(text: "You cannot gain an edge by knowing what everyone else knows and thinking how everyone else thinks.", start: 33.74, end: 38.14),
                ReadAlongSentence(text: "When you agree with the consensus, you are guaranteeing yourself average returns.", start: 38.64, end: 42.34),
                ReadAlongSentence(text: "And in the financial world, average returns—after taxes, fees, and inflation—equate to a slow, silent bleed of your wealth.", start: 42.84, end: 51.12),
                ReadAlongSentence(text: "To actually win, you have to be willing to be profoundly uncomfortable.", start: 51.76, end: 55.95),
                ReadAlongSentence(text: "You have to stand outside the crowded room.", start: 56.56, end: 58.73),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Second-Level Thinker", start: 59.34, end: 60.51),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In The Most Important Thing, Howard Marks illustrates this with a simple, devastating concept that separates the amateurs from the masters.", start: 61.33, end: 68.73),
                ReadAlongSentence(text: "He calls it \"Second-Level Thinking.\"", start: 69.41, end: 71.71),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine a widely celebrated tech company that just announced record profits.", start: 72.53, end: 76.65),
                ReadAlongSentence(text: "The first-level thinker looks at the news and says, \"This is a great company with massive growth; let's allocate capital.\"", start: 77.23, end: 83.45),
                ReadAlongSentence(text: "It is simple, reactive, and entirely wrong.", start: 84.05, end: 86.77),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Marks asks us to look deeper.", start: 87.55, end: 89.33),
                ReadAlongSentence(text: "The second-level thinker looks at the exact same company and says, \"It is a good company, but everyone thinks it is a great company, and it is priced as if it is a perfect company.", start: 89.93, end: 98.91),
                ReadAlongSentence(text: "Therefore, it is overpriced and mathematically dangerous.\"", start: 99.63, end: 102.91),
                ReadAlongSentence(text: "The story here isn't about finding a good business; it's about understanding the gap between perception and reality.", start: 103.77, end: 109.75),
                ReadAlongSentence(text: "First-level thinking relies on intuition; second-level thinking relies on complex, divergent logic.", start: 110.73, end: 117.33),
                ReadAlongSentence(text: "You have to constantly ask: Who doesn't know this yet?", start: 117.91, end: 121.07),
                ReadAlongSentence(text: "And what is the crowd getting wrong?", start: 121.75, end: 123.45),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The AI Echo Chamber", start: 124.15, end: 125.73),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s drag this into today's reality.", start: 126.23, end: 128.07),
                ReadAlongSentence(text: "Open any financial feed, and you will see alerts like \"Tech Stocks Rally on Strong AI Earnings\" screaming at you.", start: 129.11, end: 135.53),
                ReadAlongSentence(text: "First-level thinking looks at the massive cloud infrastructure providers or the leading GPU designers and assumes they are the only path to the future.", start: 136.33, end: 144.17),
                ReadAlongSentence(text: "The crowd is entirely obsessed with the obvious giants.", start: 144.87, end: 147.91),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But a second-level thinker realizes those obvious trades are already saturated by the masses.", start: 148.49, end: 154.21),
                ReadAlongSentence(text: "Instead of fighting for scraps at the top, they go deeper into the data.", start: 155.03, end: 158.39),
                ReadAlongSentence(text: "They might run a sophisticated cluster analysis algorithm across thousands of equities, deliberately searching for the hidden, undervalued companies that actually power the revolution—the obscure utility companies providing the massive energy required for those data centers, or the specialized manufacturers building server cooling systems.", start: 159.35, end: 177.96),
                ReadAlongSentence(text: "The crowd is staring directly at the shiny software; the second-level thinker is quietly mining the numbers to accumulate the unglamorous infrastructure the software desperately depends on.", start: 178.84, end: 189.06),
                ReadAlongSentence(text: "The edge isn't in predicting the obvious wave; the edge is finding the neglected assets the wave will eventually lift.", start: 189.68, end: 198.56),
            ]),
        ]
        cores[2] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most people walk into the financial markets believing a very dangerous academic lie: that the market is a perfectly calibrated machine.", start: 235.52, end: 243.06),
                ReadAlongSentence(text: "They assume that because millions of supercomputers, analysts, and institutional algorithms are constantly crunching data, the price you see on the screen is exactly what an asset is worth at that exact second.", start: 243.6, end: 254.76),
                ReadAlongSentence(text: "This creates a paralyzing friction.", start: 255.72, end: 257.62),
                ReadAlongSentence(text: "If the market is perfectly efficient, why bother analyzing anything at all?", start: 258.78, end: 262.72),
                ReadAlongSentence(text: "You might as well just index your money and walk away.", start: 263.42, end: 265.72),
                ReadAlongSentence(text: "Or worse, when a stock is plunging, retail investors assume the \"smart money\" must know some catastrophic secret, so they panic and follow the crowd out the door.", start: 266.5, end: 275.34),
                ReadAlongSentence(text: "They fail because they outsource their conviction to the current price tag, completely forgetting that the price tag is ultimately set by deeply flawed, highly emotional human beings.", start: 276.24, end: 285.61),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Ten-Dollar Bill on the Sidewalk", start: 286.15, end: 288.86),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In The Most Important Thing, Howard Marks destroys this myth of perfect efficiency with a classic industry joke.", start: 289.11, end: 295.55),
                ReadAlongSentence(text: "A strict academic finance professor and his student are walking down the street.", start: 296.23, end: 300.59),
                ReadAlongSentence(text: "The student looks down, points, and says, \"Look, a ten-dollar bill on the sidewalk!\"", start: 300.93, end: 306.67),
                ReadAlongSentence(text: "The professor doesn't even break his stride to look.", start: 307.04, end: 309.22),
                ReadAlongSentence(text: "\"Don't bother,\" he replies.", start: 309.78, end: 311.06),
                ReadAlongSentence(text: "\"If it were a real ten-dollar bill, someone else would have already picked it up.\"", start: 311.54, end: 315.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The professor is blinded by his own rigid theory.", start: 316.31, end: 319.07),
                ReadAlongSentence(text: "Marks uses this to illustrate a profound truth: the market is usually efficient, but it is not always efficient.", start: 319.89, end: 326.49),
                ReadAlongSentence(text: "Because it is driven by human fear and human greed, the pendulum of sentiment swings much too far in both directions.", start: 327.07, end: 333.79),
                ReadAlongSentence(text: "In moments of panic, investors indiscriminately dump brilliant businesses at bargain prices.", start: 334.53, end: 339.65),
                ReadAlongSentence(text: "In moments of euphoric mania, they pay absurd premiums for absolute garbage.", start: 340.43, end: 344.73),
                ReadAlongSentence(text: "Your entire job as a strategist is to wander the sidewalks during these rare moments of emotional extremism and calmly pick up the ten-dollar bills that everyone else is too terrified or too distracted to claim.", start: 345.2, end: 357.58),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Index Fund Avalanche", start: 357.8, end: 359.36),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s apply this to the madness of the modern tape.", start: 359.86, end: 362.38),
                ReadAlongSentence(text: "Today, massive market failures are happening in plain sight, entirely manufactured by the rise of passive ETFs and algorithmic trading.", start: 362.82, end: 370.8),
                ReadAlongSentence(text: "When a trillion dollars blindly flows into an S&P 500 index fund, that capital is forced to automatically allocate into the largest tech companies, regardless of their actual underlying valuation or fundamental reality.", start: 371.66, end: 384.5),
                ReadAlongSentence(text: "This creates a self-fulfilling momentum bubble at the very top.", start: 385.42, end: 388.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But here is the secret: this passive avalanche leaves the rest of the market completely starved of capital and attention.", start: 389.56, end: 397.12),
                ReadAlongSentence(text: "Boring, highly profitable mid-cap companies—perhaps a regional logistics firm or a niche industrial supplier—are completely ignored simply because they aren't part of the passive mega-trend.", start: 397.84, end: 408.42),
                ReadAlongSentence(text: "Add in the wild, narrative-driven swings of Crypto, where billions in market cap are shifted by a single late-night tweet, and you have a landscape absolutely ripe with inefficiency.", start: 409.14, end: 419.6),
                ReadAlongSentence(text: "The market routinely fails to price neglected assets correctly.", start: 420.52, end: 424.11),
                ReadAlongSentence(text: "That failure is your precise entry point.", start: 425.17, end: 427.81),
            ]),
        ]
        cores[3] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Most people conflate a great company with a great investment.", start: 485.84, end: 488.9),
                ReadAlongSentence(text: "It is the most expensive mistake in finance.", start: 489.73, end: 491.94),
                ReadAlongSentence(text: "You see a business with a brilliant CEO, flawless products, and massive revenue growth, and your brain instantly short-circuits to, \"I need to own a piece of this.\"", start: 492.32, end: 502.13),
                ReadAlongSentence(text: "But you are forgetting the invisible, unforgiving second variable.", start: 503.01, end: 506.35),
                ReadAlongSentence(text: "A world-class company can be a toxic, wealth-destroying asset if the price tag is wrong.", start: 507.11, end: 512.11),
                ReadAlongSentence(text: "This friction happens because we are biologically wired to seek out quality and safety, but we are rarely trained to calculate the mathematical relationship between cost and intrinsic worth.", start: 512.81, end: 523.21),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Nifty Fifty Mirage", start: 523.61, end: 526.15),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In The Most Important Thing, Howard Marks illustrates this trap by pointing back to the \"Nifty Fifty\" era of the late 1960s.", start: 526.66, end: 533.74),
                ReadAlongSentence(text: "The author tells the story of a time when institutional investors became blindly obsessed with fifty dominant, seemingly invincible corporations—companies like IBM, Xerox, and Kodak.", start: 534.62, end: 545.72),
                ReadAlongSentence(text: "The consensus was that these businesses were so exceptionally good, the price you paid for them simply didn't matter.", start: 546.46, end: 552.82),
                ReadAlongSentence(text: "They were \"one-decision\" assets: you acquire them and never let go.", start: 553.48, end: 557.02),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But Marks points out the catastrophic flaw in that logic.", start: 557.68, end: 560.66),
                ReadAlongSentence(text: "Because everyone universally agreed they were flawless, their prices were bid up to astronomical, euphoric multiples.", start: 561.26, end: 568.06),
                ReadAlongSentence(text: "When the reality of the 1970s market crash hit, those investors were decimated.", start: 568.68, end: 573.2),
                ReadAlongSentence(text: "The companies themselves mostly survived, and many continued to grow their underlying revenues, but the investors still lost fortunes.", start: 573.68, end: 581.16),
                ReadAlongSentence(text: "Why did that happen?", start: 581.49, end: 583.19),
                ReadAlongSentence(text: "Because, as Marks coldly reminds us, there is no such thing as a good asset regardless of price.", start: 583.39, end: 589.35),
                ReadAlongSentence(text: "Value is what the business generates in cash; price is what you surrender to get it.", start: 590.07, end: 595.07),
                ReadAlongSentence(text: "When price aggressively disconnects from value, the risk of permanent loss becomes absolute.", start: 595.79, end: 601.38),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Price of the AI Future", start: 601.75, end: 603.62),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Look out the window at today's landscape.", start: 604.41, end: 606.17),
                ReadAlongSentence(text: "We are living through an exact replica of this divergence with Artificial Intelligence and the massive build-out of data centers.", start: 606.7, end: 613.66),
                ReadAlongSentence(text: "You don't need a PhD to know that AI is fundamentally rewiring the global economy.", start: 614.24, end: 618.62),
                ReadAlongSentence(text: "The narrative is undeniable.", start: 619.3, end: 620.8),
                ReadAlongSentence(text: "But when an AI infrastructure stock is trading at eighty times its forward revenue, the market is pricing in a future that requires absolute, uninterrupted perfection for the next two decades.", start: 621.54, end: 631.62),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Even if that company radically succeeds and dominates the cloud sector, your personal return on investment might be zero or deeply negative because you already paid for all of that future success upfront.", start: 632.4, end: 643.68),
                ReadAlongSentence(text: "The modern trap is finding a genuinely disruptive, world-changing technology, but paying a price that mathematically guarantees a loss.", start: 644.48, end: 652.53),
            ]),
        ]
        cores[4] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The financial industry has brainwashed you with a mathematical lie.", start: 700.25, end: 704.75),
                ReadAlongSentence(text: "They desperately want you to believe that \"risk\" simply means a bouncy chart.", start: 704.75, end: 710.25),
                ReadAlongSentence(text: "If an asset's price swings wildly from day to day, they label it dangerous.", start: 710.25, end: 715.31),
                ReadAlongSentence(text: "If it moves in a slow, predictable, almost flat line, they label it safe.", start: 715.31, end: 720.13),
                ReadAlongSentence(text: "This is exactly why most retail investors fail: they are completely terrified of turbulence.", start: 720.13, end: 725.99),
                ReadAlongSentence(text: "When they hit an air pocket and their portfolio drops 20% in a week, they vomit up their positions in sheer panic.", start: 725.99, end: 732.53),
                ReadAlongSentence(text: "They believe they are strictly managing risk, but they are actually just converting temporary paper turbulence into a permanent, unrecoverable destruction of their own wealth.", start: 732.53, end: 741.97),
                ReadAlongSentence(text: "They survive the bumpy flight by jumping out of the plane.", start: 741.97, end: 746.07),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Mirage of the Sharpe Ratio", start: 746.07, end: 748.37),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In The Most Important Thing, Howard Marks completely dismantles this academic definition of risk.", start: 748.37, end: 754.39),
                ReadAlongSentence(text: "The author tells the story of how finance professors and Wall Street institutions fell deeply in love with \"volatility\" as a metric simply because it can be easily measured and plugged into an elegant spreadsheet.", start: 754.39, end: 766.33),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But Marks argues that true risk cannot be quantified by past price wiggles.", start: 766.33, end: 771.39),
                ReadAlongSentence(text: "There are many kinds of risk, but in the real world one matters most: the probability of a permanent loss of capital.", start: 771.39, end: 778.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine driving over two bridges.", start: 778.45, end: 781.11),
                ReadAlongSentence(text: "Bridge A is a shaky, wooden suspension bridge that sways violently in the wind, but its engineering is fundamentally sound and it will definitely get you across the gorge.", start: 781.11, end: 791.17),
                ReadAlongSentence(text: "Bridge B is a remarkably smooth, freshly paved concrete highway that abruptly ends in a sheer drop off a cliff.", start: 791.17, end: 798.16),
                ReadAlongSentence(text: "Academic finance tells you the wooden bridge is \"risky\" because it moves.", start: 798.16, end: 802.54),
                ReadAlongSentence(text: "Marks tells you the smooth highway is the ultimate danger because it leads to a permanent zero.", start: 802.54, end: 808.92),
                ReadAlongSentence(text: "Volatility is simply the emotional toll you pay to cross the bridge; permanent loss is failing to reach the other side.", start: 808.92, end: 815.78),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Surviving the Crypto Winter", start: 815.78, end: 818.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Look at the brutal reality of the modern cryptocurrency markets, specifically foundational assets like Bitcoin.", start: 818.08, end: 824.58),
                ReadAlongSentence(text: "If you measure risk purely by volatility, it appears to be one of the most terrifying assets in human history, routinely suffering 60% to 80% drawdowns.", start: 824.58, end: 835.64),
                ReadAlongSentence(text: "The first-level thinker screams that it is too dangerous to touch.", start: 835.64, end: 839.5),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But what about the traditional investor who acquired \"safe\" long-term government bonds in 2020?", start: 839.5, end: 845.84),
                ReadAlongSentence(text: "Almost nobody called those bonds dangerous, and the government never missed a payment.", start: 845.84, end: 851.06),
                ReadAlongSentence(text: "But thanks to explosive inflation and rapidly rising interest rates, their price fell by about half from its 2020 high in about three years.", start: 851.06, end: 860.96),
                ReadAlongSentence(text: "Anyone who had to sell locked in a catastrophic loss of real wealth.", start: 860.96, end: 865.26),
                ReadAlongSentence(text: "Today, the greatest danger isn't acquiring something that bounces violently; it's acquiring a structurally flawed asset—like a dying legacy tech company or an overpriced bond—that goes down slowly and simply never comes back.", start: 865.26, end: 879.88),
            ]),
        ]
        cores[5] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the silent trap most investors fall into: they treat risk like a binding contract.", start: 914.56, end: 919.59),
                ReadAlongSentence(text: "They look at a highly speculative asset and tell themselves, \"If I am just brave enough to stomach the danger, the market mathematically owes me a massive payout.\"", start: 920.14, end: 929.47),
                ReadAlongSentence(text: "They view risk as a tollbooth—you pay with your peace of mind, and in exchange, you get handed a higher return.", start: 930.39, end: 937.13),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But the market does not reward bravery, and it certainly does not owe you a premium just because you took a reckless gamble.", start: 937.87, end: 944.07),
                ReadAlongSentence(text: "If exposing your capital to a high probability of destruction actually guaranteed a higher return, it wouldn't be risky in the first place—it would just be a high-yield savings account.", start: 944.65, end: 954.25),
                ReadAlongSentence(text: "The friction here is that people conflate expected return with guaranteed outcome.", start: 954.95, end: 959.19),
                ReadAlongSentence(text: "They engineer their portfolios assuming the best-case scenario is a certainty, completely forgetting that risk isn't a volume knob you turn up to get richer.", start: 959.83, end: 967.77),
                ReadAlongSentence(text: "It is the very real, mathematical probability that your capital gets permanently wiped out.", start: 968.53, end: 973.67),
                ReadAlongSentence(text: "You do not get paid for taking risk.", start: 974.27, end: 976.53),
                ReadAlongSentence(text: "You only get paid if the risk happens to spare you.", start: 977.09, end: 979.49),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Widening Bell Curve", start: 980.29, end: 981.47),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Howard Marks aggressively corrects this fatal misunderstanding.", start: 982.19, end: 985.85),
                ReadAlongSentence(text: "He tells us to throw away the straight line and visualize risk as a bell curve of possible outcomes.", start: 986.67, end: 991.93),
                ReadAlongSentence(text: "As you take on more risk, the expected return might move slightly higher, but the bell curve dramatically flattens and widens.", start: 992.55, end: 999.19),
                ReadAlongSentence(text: "Most importantly, the left tail of that curve stretches deep into the territory of permanent, catastrophic loss.", start: 999.71, end: 1006.45),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author stresses that superior investors do not succeed by possessing a magical crystal ball that predicts the future.", start: 1007.37, end: 1014.55),
                ReadAlongSentence(text: "They succeed through absolute \"risk control.\"", start: 1015.33, end: 1017.85),
                ReadAlongSentence(text: "They actively construct portfolios that can survive scenarios they didn't see coming.", start: 1018.65, end: 1022.77),
                ReadAlongSentence(text: "Marks leverages the concept of alternative histories—the invisible timelines of what could have happened.", start: 1023.39, end: 1029.17),
                ReadAlongSentence(text: "Just because you drove a car blindfolded and didn't crash doesn't mean it was a brilliant strategy; it means you got lucky in this specific timeline.", start: 1029.57, end: 1037.43),
                ReadAlongSentence(text: "The master investor demands a massive \"risk premium\" upfront—acquiring an asset at a heavily discounted price—to insure against the inevitable moments when the worst possible alternative history suddenly becomes reality.", start: 1038.02, end: 1049.88),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Geopolitical Blind Spot", start: 1050.68, end: 1052.54),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Look at the current euphoria surrounding the Artificial Intelligence super-cycle.", start: 1053.22, end: 1056.82),
                ReadAlongSentence(text: "Retail capital is flooding into a handful of GPU manufacturers and cloud providers, pricing them for absolute perfection.", start: 1057.68, end: 1063.9),
                ReadAlongSentence(text: "The crowd assumes the only risk is temporary turbulence.", start: 1064.64, end: 1067.72),
                ReadAlongSentence(text: "But they are entirely blind to the catastrophic left tail of the curve.", start: 1068.08, end: 1071.54),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "What happens if a sudden geopolitical trade war blockades the specific semiconductor foundries that manufacture 90% of these advanced chips?", start: 1072.26, end: 1081.1),
                ReadAlongSentence(text: "What if a global regulatory framework instantly criminalizes the massive data scraping techniques required to train these language models?", start: 1081.8, end: 1089.3),
                ReadAlongSentence(text: "If your portfolio only survives if the perfect, uninterrupted AI future plays out, you haven't controlled your risk; you have simply closed your eyes.", start: 1090.08, end: 1099.12),
                ReadAlongSentence(text: "Insuring against the unknown means recognizing that black swans are entirely unpredictable by definition.", start: 1099.9, end: 1105.9),
                ReadAlongSentence(text: "You must structure your capital allocation so that a geopolitical shock or a sudden regulatory hammer in the tech sector doesn't permanently wipe you out.", start: 1106.56, end: 1115.4),
                ReadAlongSentence(text: "You don't build a storm bunker because you know exactly when the tornado is coming; you build it because you acknowledge you cannot control the weather.", start: 1116.14, end: 1123.21),
            ]),
        ]
        cores[6] = [
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Humans are desperately uncomfortable with uncertainty, which is why the financial industry makes billions selling the illusion of foresight.", start: 1158.22, end: 1165.72),
                ReadAlongSentence(text: "You turn on the television, and a very confident analyst in a tailored suit tells you exactly where the S&P 500 will be in six months, or precisely what month the Federal Reserve will pivot.", start: 1165.72, end: 1178.07),
                ReadAlongSentence(text: "The friction here is that macroeconomic forecasting is essentially a coin toss dressed up as science.", start: 1178.07, end: 1184.33),
                ReadAlongSentence(text: "Amateurs fail because they build their entire financial architecture on a rigid prediction of a future they cannot possibly know.", start: 1184.33, end: 1191.21),
                ReadAlongSentence(text: "When their prediction inevitably misses the mark, their portfolio shatters.", start: 1191.21, end: 1195.95),
                ReadAlongSentence(text: "They waste all their analytical energy trying to guess what will happen next, instead of doing the much harder work of figuring out what is happening right now.", start: 1195.95, end: 1203.72),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Temperature of the Room", start: 1203.72, end: 1205.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In The Most Important Thing, Howard Marks aggressively dismisses the value of macro-forecasting.", start: 1205.79, end: 1211.88),
                ReadAlongSentence(text: "He offers a liberating, ruthlessly pragmatic alternative: we never know where we are going, but we ought to know exactly where we are.", start: 1211.88, end: 1220.43),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine you are deciding how to dress for the day.", start: 1220.43, end: 1223.61),
                ReadAlongSentence(text: "You don't need a meteorologist to swear on their life that it will rain at exactly 2:15 PM next Tuesday.", start: 1223.61, end: 1229.83),
                ReadAlongSentence(text: "You just need the situational awareness to look out the window and check the thermometer today.", start: 1229.83, end: 1235.12),
                ReadAlongSentence(text: "If the sky is bruised and the air is heavy, you carry an umbrella.", start: 1235.12, end: 1239.14),
                ReadAlongSentence(text: "Marks uses the metaphor of the pendulum—a cycle that swings inevitably from extreme optimism and underpriced risk, to extreme pessimism and overpriced risk.", start: 1239.14, end: 1249.33),
                ReadAlongSentence(text: "You do not need to predict the exact day the pendulum will reverse course; you simply need to measure how far it has swung.", start: 1249.33, end: 1256.33),
                ReadAlongSentence(text: "When credit is cheap, deals are absurdly leveraged, and your neighbor is suddenly an expert on initial public offerings, the pendulum has swung to dangerous euphoria.", start: 1256.33, end: 1266.12),
                ReadAlongSentence(text: "You don't predict the crash; you simply acknowledge the temperature of the room and adjust your exposure because the environment is mathematically hostile.", start: 1266.12, end: 1274.3),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Zero-Interest Hangover", start: 1274.3, end: 1276.76),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Let’s map this reality onto the modern tape.", start: 1276.76, end: 1279.69),
                ReadAlongSentence(text: "For over a decade, we surfed a bizarre, artificial tide of zero-percent interest rates.", start: 1279.69, end: 1285.23),
                ReadAlongSentence(text: "Money was practically free.", start: 1285.23, end: 1287.38),
                ReadAlongSentence(text: "That specific macro tide lifted absolutely everything—from profitless tech startups to speculative NFTs.", start: 1287.38, end: 1294.91),
                ReadAlongSentence(text: "A whole generation of investors mistook a rising macro tide for their own financial genius.", start: 1294.91, end: 1300.93),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But then the pendulum violently swung.", start: 1300.93, end: 1303.99),
                ReadAlongSentence(text: "Central banks cranked rates at a historic pace to fight inflation, and the tide rapidly went out.", start: 1303.99, end: 1310.38),
                ReadAlongSentence(text: "The companies that relied entirely on cheap debt to survive were suddenly swimming naked.", start: 1310.38, end: 1315.76),
                ReadAlongSentence(text: "Today, we are surfing a new tide defined by the massive, capital-intensive infrastructure build-out for Artificial Intelligence and a shifting geopolitical supply chain.", start: 1315.76, end: 1326.54),
                ReadAlongSentence(text: "The first-level thinker is still sitting around trying to predict if the Fed will adjust rates by 25 basis points next quarter.", start: 1326.54, end: 1333.43),
                ReadAlongSentence(text: "The master strategist isn't guessing; they are simply observing that the cost of capital has fundamentally changed.", start: 1333.43, end: 1340.1),
                ReadAlongSentence(text: "They are quietly rotating away from legacy businesses dependent on cheap debt, favoring companies with fortified balance sheets that can self-fund their own data center expansions.", start: 1340.1, end: 1349.43),
            ]),
        ]
        cores[7] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Pull You Can't See", start: 1403.16, end: 1404.87),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Nobody decides to panic.", start: 1404.87, end: 1406.92),
                ReadAlongSentence(text: "Nobody wakes up and plans to be greedy.", start: 1406.92, end: 1409.87),
                ReadAlongSentence(text: "It happens slowly, the way a current moves a swimmer who never notices the beach sliding away.", start: 1409.87, end: 1415.05),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the friction.", start: 1415.05, end: 1416.87),
                ReadAlongSentence(text: "When prices rise for a long time, you feel smarter, calmer and braver.", start: 1416.87, end: 1422.12),
                ReadAlongSentence(text: "When they fall for a long time, you feel foolish, anxious and cautious.", start: 1422.12, end: 1427.01),
                ReadAlongSentence(text: "Those feelings arrive at exactly the wrong moments.", start: 1427.01, end: 1430.18),
                ReadAlongSentence(text: "You feel bravest when prices are high and the danger is greatest.", start: 1430.18, end: 1434.2),
                ReadAlongSentence(text: "You feel most afraid when prices are low and much of the danger is already in the price.", start: 1434.2, end: 1439.63),
                ReadAlongSentence(text: "Emotion in the market works like gravity.", start: 1439.63, end: 1442.34),
                ReadAlongSentence(text: "You can't switch it off.", start: 1442.34, end: 1444.12),
                ReadAlongSentence(text: "You can only learn which way it is pulling.", start: 1444.12, end: 1446.82),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Pendulum That Never Rests", start: 1446.82, end: 1449.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In Core 6, Howard Marks used a pendulum to show where the market stands.", start: 1449.12, end: 1454.1),
                ReadAlongSentence(text: "Now look at what moves it, which is how people feel.", start: 1454.1, end: 1457.63),
                ReadAlongSentence(text: "On one side sit excitement, greed and easy belief.", start: 1457.63, end: 1461.54),
                ReadAlongSentence(text: "On the other sit gloom, fear and doubt.", start: 1461.54, end: 1465.14),
                ReadAlongSentence(text: "The middle of the arc is where things make sense.", start: 1465.14, end: 1468.46),
                ReadAlongSentence(text: "If you averaged out every swing, you would land right there.", start: 1468.46, end: 1472.37),
                ReadAlongSentence(text: "But look up on any given day and you will rarely catch the pendulum in the middle.", start: 1472.37, end: 1477.14),
                ReadAlongSentence(text: "It is on its way out to one side, or on its way home from the other.", start: 1477.14, end: 1481.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Nobody can tell you where this swing will end, or which day it will turn.", start: 1481.53, end: 1485.51),
                ReadAlongSentence(text: "What you can know is that no extreme has lasted for good.", start: 1485.51, end: 1489.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "So how do you tell where it is?", start: 1489.48, end: 1491.79),
                ReadAlongSentence(text: "Marks passes along a lesson he learned early in his career.", start: 1491.79, end: 1495.01),
                ReadAlongSentence(text: "A bull market, which is a long stretch of rising prices, has three stages.", start: 1495.01, end: 1500.14),
                ReadAlongSentence(text: "In the first, the news is still bad, and only a handful of careful observers expect a recovery.", start: 1500.14, end: 1506.4),
                ReadAlongSentence(text: "In the second, the recovery is real and most people can see it.", start: 1506.4, end: 1510.98),
                ReadAlongSentence(text: "In the third, nobody can imagine the good times ending.", start: 1510.98, end: 1514.63),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Years later he wrote the mirror image.", start: 1514.63, end: 1517.34),
                ReadAlongSentence(text: "A bear market, a long stretch of falling prices, has three stages too.", start: 1517.34, end: 1521.91),
                ReadAlongSentence(text: "First, while the party is still loud, a handful of careful observers start to worry.", start: 1521.91, end: 1527.17),
                ReadAlongSentence(text: "Next, the trouble is real and most people can see it.", start: 1527.17, end: 1530.95),
                ReadAlongSentence(text: "Finally, nobody can imagine the bad times ending.", start: 1530.95, end: 1534.4),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Think about who pays what.", start: 1534.4, end: 1536.59),
                ReadAlongSentence(text: "In the first stage of a bull market, hope costs nothing, because nobody is paying for it.", start: 1536.59, end: 1542.12),
                ReadAlongSentence(text: "By the third stage, the price includes a perfect future.", start: 1542.12, end: 1546.22),
                ReadAlongSentence(text: "The business may be the same.", start: 1546.22, end: 1548.48),
                ReadAlongSentence(text: "The mood is what changed.", start: 1548.48, end: 1550.18),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Weaknesses the Pendulum Uses", start: 1550.18, end: 1552.48),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Marks argues that the biggest investing mistakes come from psychology, not from missing information.", start: 1552.48, end: 1558.55),
                ReadAlongSentence(text: "Plenty of people read the same facts and study them well.", start: 1558.55, end: 1561.69),
                ReadAlongSentence(text: "Then a feeling takes the wheel.", start: 1561.69, end: 1564.19),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He names the usual suspects.", start: 1564.19, end: 1566.02),
                ReadAlongSentence(text: "Greed turns a sensible plan into a reckless one.", start: 1566.02, end: 1569.67),
                ReadAlongSentence(text: "Fear grows into panic.", start: 1569.67, end: 1571.65),
                ReadAlongSentence(text: "We stop doubting stories that sound too good, because we want them to be true.", start: 1571.65, end: 1576.23),
                ReadAlongSentence(text: "We bend toward what the group thinks.", start: 1576.23, end: 1578.78),
                ReadAlongSentence(text: "We envy people who are making more money than we are, even when we are doing fine.", start: 1578.78, end: 1583.71),
                ReadAlongSentence(text: "Ego makes us take a chance to look brilliant.", start: 1583.71, end: 1586.41),
                ReadAlongSentence(text: "And last comes capitulation, the moment a careful person finally gives up and joins the crowd, usually near the very end of the swing.", start: 1586.41, end: 1594.19),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Read that list again and be honest.", start: 1594.19, end: 1596.78),
                ReadAlongSentence(text: "Most of us have one favorite.", start: 1596.78, end: 1599.08),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: A Pendulum in Your Pocket", start: 1599.08, end: 1602.57),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Not long ago, you met the market's mood once a day, in a newspaper.", start: 1602.57, end: 1607.14),
                ReadAlongSentence(text: "Now it buzzes in your pocket.", start: 1607.14, end: 1609.33),
                ReadAlongSentence(text: "Apps show you the biggest winners first.", start: 1609.33, end: 1611.98),
                ReadAlongSentence(text: "Friends post their gains and stay quiet about their losses.", start: 1611.98, end: 1615.37),
                ReadAlongSentence(text: "By lunchtime you can feel greedy, envious and afraid, all before you have learned one new fact about a business.", start: 1615.37, end: 1622.38),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "None of that tells you what a company is worth.", start: 1622.38, end: 1625.05),
                ReadAlongSentence(text: "It does tell you something useful, though: where the pendulum is.", start: 1625.05, end: 1628.42),
                ReadAlongSentence(text: "When a whole feed agrees that a group of stocks can't lose, you are probably hearing the third stage.", start: 1628.42, end: 1634.2),
                ReadAlongSentence(text: "Treat the noise as a reading of the crowd's temperature, not as advice.", start: 1634.2, end: 1638.59),
            ]),
        ]
        cores[8] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Comfort Tax", start: 1688.8, end: 1690.34),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In normal life, agreement is a good sign.", start: 1690.34, end: 1693.52),
                ReadAlongSentence(text: "If a thousand people love a restaurant, it is probably a good place to eat.", start: 1693.52, end: 1697.89),
                ReadAlongSentence(text: "The stock market plays by different rules, because the crowd's opinion is already in the price.", start: 1697.89, end: 1703.32),
                ReadAlongSentence(text: "By the time everyone agrees that a company is wonderful, everyone who wanted it has paid up for it.", start: 1703.32, end: 1708.86),
                ReadAlongSentence(text: "Agreement feels safe, but it comes with a hidden charge.", start: 1708.86, end: 1712.36),
                ReadAlongSentence(text: "Call it the comfort tax.", start: 1712.36, end: 1714.34),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the friction.", start: 1714.34, end: 1716.15),
                ReadAlongSentence(text: "If you do what everyone else does, you will get roughly what everyone else gets.", start: 1716.15, end: 1720.65),
                ReadAlongSentence(text: "At the extremes you may get much worse, because the crowd is most united just before it is wrong.", start: 1720.65, end: 1726.56),
                ReadAlongSentence(text: "Doing better means standing somewhere else, and standing alone feels awful.", start: 1726.56, end: 1731.41),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "When Nobody Believed Anything Good", start: 1731.41, end: 1734.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "October 2008 shows what that looks like.", start: 1734.23, end: 1737.41),
                ReadAlongSentence(text: "The world was in a financial crisis.", start: 1737.41, end: 1739.99),
                ReadAlongSentence(text: "A month earlier, Lehman Brothers, one of the biggest investment banks in America, had collapsed.", start: 1739.99, end: 1745.62),
                ReadAlongSentence(text: "For weeks, prices had been tumbling.", start: 1745.62, end: 1748.52),
                ReadAlongSentence(text: "In the middle of October, just after the first big bounce, Howard Marks wrote to his clients about something strange he had seen.", start: 1748.52, end: 1755.97),
                ReadAlongSentence(text: "A few years before, people had swallowed every cheerful story they were told.", start: 1755.97, end: 1760.71),
                ReadAlongSentence(text: "Now they were swallowing every terrible one.", start: 1760.71, end: 1763.65),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Marks had always told investors to be skeptics.", start: 1763.65, end: 1766.39),
                ReadAlongSentence(text: "Most people think that means being gloomy, and he realized that was only half right.", start: 1766.39, end: 1771.13),
                ReadAlongSentence(text: "Skepticism means not simply accepting what everyone believes.", start: 1771.13, end: 1775.39),
                ReadAlongSentence(text: "When the crowd is wildly hopeful, a skeptic asks what could go wrong.", start: 1775.39, end: 1779.89),
                ReadAlongSentence(text: "When the crowd is certain of disaster, the very same skeptic asks what could go right.", start: 1779.89, end: 1785.32),
                ReadAlongSentence(text: "In those weeks, people kept accepting every horror story without question.", start: 1785.32, end: 1789.58),
                ReadAlongSentence(text: "They thought they were being careful.", start: 1789.58, end: 1791.56),
                ReadAlongSentence(text: "They were following a crowd.", start: 1791.56, end: 1793.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "His reasoning was simple.", start: 1793.26, end: 1794.95),
                ReadAlongSentence(text: "The terrible story might turn out to be true, but prices already assumed it.", start: 1794.95, end: 1799.45),
                ReadAlongSentence(text: "If it turned out to be even a little too dark, there was a lot of room for prices to recover.", start: 1799.45, end: 1804.67),
                ReadAlongSentence(text: "He did not claim to know where the bottom was, and he was right not to.", start: 1804.67, end: 1808.78),
                ReadAlongSentence(text: "American stocks did not reach their low until the following March.", start: 1808.78, end: 1812.39),
                ReadAlongSentence(text: "He only said that the odds had shifted.", start: 1812.39, end: 1814.65),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Being Different Is Not Enough", start: 1814.65, end: 1817.32),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is where many would-be contrarians get hurt.", start: 1817.32, end: 1820.91),
                ReadAlongSentence(text: "Doing the opposite of the crowd is easy, and it isn't a strategy.", start: 1820.91, end: 1824.41),
                ReadAlongSentence(text: "Sometimes the crowd runs out of a building because the building is on fire.", start: 1824.41, end: 1828.43),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Marks asks for two things.", start: 1828.43, end: 1830.62),
                ReadAlongSentence(text: "First, know what the crowd believes.", start: 1830.62, end: 1833.44),
                ReadAlongSentence(text: "Second, know why it is wrong, with reasons and numbers behind you.", start: 1833.44, end: 1838.51),
                ReadAlongSentence(text: "If you can't explain the mistake, you don't have an insight.", start: 1838.51, end: 1841.96),
                ReadAlongSentence(text: "You just have an attitude.", start: 1841.96, end: 1843.66),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Then comes the hardest part, which is timing.", start: 1843.66, end: 1846.48),
                ReadAlongSentence(text: "A stock that costs too much can go on rising for years.", start: 1846.48, end: 1850.7),
                ReadAlongSentence(text: "A cheap one can keep getting cheaper.", start: 1850.7, end: 1852.96),
                ReadAlongSentence(text: "Being too early can look exactly like being wrong, and it can feel that way for a long time.", start: 1852.96, end: 1858.17),
                ReadAlongSentence(text: "There is an old warning: never try to catch a falling knife.", start: 1858.17, end: 1861.76),
                ReadAlongSentence(text: "The knife is a stock whose price is still dropping.", start: 1861.76, end: 1864.86),
                ReadAlongSentence(text: "Marks answers that catching falling knives, with care and skill, is the contrarian's job.", start: 1864.86, end: 1870.95),
                ReadAlongSentence(text: "The low price exists because people are frightened, so by the time the fear is gone, the low price is usually gone too.", start: 1870.95, end: 1877.89),
                ReadAlongSentence(text: "But notice the words care and skill.", start: 1877.89, end: 1881.47),
                ReadAlongSentence(text: "They mean doing the homework first, and never betting so much that being early can ruin you.", start: 1881.47, end: 1886.65),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The Echo in Your Feed", start: 1886.65, end: 1890.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Disagreeing is harder now, because your phone quietly builds a crowd around you.", start: 1890.12, end: 1894.94),
                ReadAlongSentence(text: "Tap on two hopeful videos about a stock and you will be shown ten more.", start: 1894.94, end: 1898.96),
                ReadAlongSentence(text: "After a week it seems as if the whole world agrees.", start: 1898.96, end: 1902.14),
                ReadAlongSentence(text: "The whole world doesn't.", start: 1902.14, end: 1903.96),
                ReadAlongSentence(text: "You are sitting in a room full of people who were picked because they agree with you.", start: 1903.96, end: 1908.79),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "It works in both directions.", start: 1908.79, end: 1910.85),
                ReadAlongSentence(text: "After a bad month, the same feed fills with disaster.", start: 1910.85, end: 1914.35),
                ReadAlongSentence(text: "A good contrarian doesn't automatically bet against either one.", start: 1914.35, end: 1918.2),
                ReadAlongSentence(text: "They notice how one-sided the room has become, and they go looking for the people who were never let in.", start: 1918.2, end: 1923.79),
            ]),
        ]
        cores[9] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Beauty Contest", start: 1980.12, end: 1981.82),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Ask a room full of people to name a great investment and they will name great companies.", start: 1981.82, end: 1987.27),
                ReadAlongSentence(text: "The famous ones.", start: 1987.27, end: 1988.72),
                ReadAlongSentence(text: "The ones with beautiful products and proud owners.", start: 1988.72, end: 1991.94),
                ReadAlongSentence(text: "It is a natural answer, and it skips the most important question.", start: 1991.94, end: 1996.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the friction.", start: 1996.2, end: 1998.03),
                ReadAlongSentence(text: "A bargain is not the same as a great company.", start: 1998.03, end: 2000.72),
                ReadAlongSentence(text: "A bargain is anything that costs less than it is worth.", start: 2000.72, end: 2004.35),
                ReadAlongSentence(text: "Something that everybody admires rarely sells for less than it is worth, because admiration pushes the price up.", start: 2004.35, end: 2011.2),
                ReadAlongSentence(text: "So if you only search among the things everyone loves, you are searching in the one room where bargains are least likely to be.", start: 2011.2, end: 2018.94),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "One Question That Changed a Career", start: 2018.94, end: 2022.05),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 1978, Howard Marks was asked to work with what we now call high-yield bonds.", start: 2022.05, end: 2027.83),
                ReadAlongSentence(text: "Most people called them junk.", start: 2027.83, end: 2029.81),
                ReadAlongSentence(text: "These were loans to weaker companies.", start: 2029.81, end: 2032.07),
                ReadAlongSentence(text: "Many respectable investors wouldn't touch them, and many others couldn't, because their own rules didn't allow it.", start: 2032.07, end: 2038.33),
                ReadAlongSentence(text: "Even the rating agencies, the firms that grade how safe a loan is, warned people off.", start: 2038.33, end: 2044.59),
                ReadAlongSentence(text: "One of them said, in effect, that a whole class of these bonds did not make a desirable investment.", start: 2044.59, end: 2050.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Marks had a simple question: at what price?", start: 2050.64, end: 2054.12),
                ReadAlongSentence(text: "How can anyone call something a bad investment without first asking what it costs?", start: 2054.12, end: 2059.3),
                ReadAlongSentence(text: "If the interest is high enough to pay for the companies that fail, and still leave a good return, then a collection of shaky loans can be a sensible investment.", start: 2059.3, end: 2067.97),
                ReadAlongSentence(text: "And if the price is too high, the safest company in the world can be a terrible investment.", start: 2067.97, end: 2073.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "He built a career on that question.", start: 2073.2, end: 2075.41),
                ReadAlongSentence(text: "Pay too much, and even the finest company will disappoint you.", start: 2075.41, end: 2079.43),
                ReadAlongSentence(text: "Pay little enough, and a surprising number of plain ones can work out well.", start: 2079.43, end: 2083.72),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Where Bargains Hide", start: 2083.72, end: 2085.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "So where do you look?", start: 2085.55, end: 2087.32),
                ReadAlongSentence(text: "Bargains tend to live where people don't want to go, or aren't allowed to go.", start: 2087.32, end: 2091.7),
                ReadAlongSentence(text: "Something about them makes investors uncomfortable.", start: 2091.7, end: 2094.86),
                ReadAlongSentence(text: "The business may be little known or hard to understand.", start: 2094.86, end: 2098.16),
                ReadAlongSentence(text: "It may be boring.", start: 2098.16, end: 2099.61),
                ReadAlongSentence(text: "It may have an ugly recent record, a real problem, or a bad reputation.", start: 2099.61, end: 2104.16),
                ReadAlongSentence(text: "It may be something a careful professional would be embarrassed to explain to a client.", start: 2104.16, end: 2108.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Notice what most of these have in common.", start: 2108.53, end: 2110.8),
                ReadAlongSentence(text: "They describe how people feel, not what the business is worth.", start: 2110.8, end: 2114.3),
                ReadAlongSentence(text: "A bargain appears when the feeling is worse than the facts.", start: 2114.3, end: 2117.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "But be careful, because most things that look ugly really are ugly.", start: 2117.64, end: 2121.89),
                ReadAlongSentence(text: "A falling price is a clue, not a verdict.", start: 2121.89, end: 2125.32),
                ReadAlongSentence(text: "That is why Marks treats the search as patient work.", start: 2125.32, end: 2128.53),
                ReadAlongSentence(text: "You need a list of candidates.", start: 2128.53, end: 2130.59),
                ReadAlongSentence(text: "You need an honest estimate of what each one is worth.", start: 2130.59, end: 2134.03),
                ReadAlongSentence(text: "You need to compare that value with the price.", start: 2134.03, end: 2136.78),
                ReadAlongSentence(text: "And you need to understand what could go wrong.", start: 2136.78, end: 2139.68),
                ReadAlongSentence(text: "Then you pick the few best deals and leave the rest alone.", start: 2139.68, end: 2143.57),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The Other Side of the Spotlight", start: 2143.57, end: 2147.26),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Attention is the most crowded thing in today's market.", start: 2147.26, end: 2150.64),
                ReadAlongSentence(text: "A handful of exciting themes soak up the headlines, the videos and the arguments.", start: 2150.64, end: 2155.99),
                ReadAlongSentence(text: "Everything else sits in the dark: the company that makes industrial pumps, the regional trucking firm, the old brand that had one bad year.", start: 2155.99, end: 2164.24),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Being ignored does not make a company cheap, and it certainly does not make it good.", start: 2164.24, end: 2169.22),
                ReadAlongSentence(text: "It only means fewer people have checked.", start: 2169.22, end: 2171.45),
                ReadAlongSentence(text: "That is an opening for anyone willing to read a dull annual report on a Tuesday night.", start: 2171.45, end: 2177.18),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a trap here too.", start: 2177.18, end: 2178.95),
                ReadAlongSentence(text: "Some businesses are unloved because their world is disappearing.", start: 2178.95, end: 2182.57),
                ReadAlongSentence(text: "The question that separates a bargain from a trap is whether the problem is temporary or permanent.", start: 2182.57, end: 2188.57),
            ]),
        ]
        cores[10] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Myth of the Hustle", start: 2246.47, end: 2247.7),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a toxic lie baked into our culture that dictates how we measure success: we worship the \"hustle.\"", start: 2248.41, end: 2254.37),
                ReadAlongSentence(text: "From the moment you enter the workforce, you are trained that activity equals progress.", start: 2255.21, end: 2259.65),
                ReadAlongSentence(text: "If you want to get promoted, you work longer hours.", start: 2260.17, end: 2262.97),
                ReadAlongSentence(text: "If you want to grow a business, you launch more products.", start: 2263.47, end: 2266.11),
                ReadAlongSentence(text: "We are conditioned to believe that motion is the only antidote to failure.", start: 2266.73, end: 2270.71),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "When you bring this \"hustle\" mentality into the financial markets, it becomes a weapon of mass wealth destruction.", start: 2271.15, end: 2277.21),
                ReadAlongSentence(text: "The friction here is that your brain equates \"doing nothing\" with laziness and negligence.", start: 2277.91, end: 2283.85),
                ReadAlongSentence(text: "When the market opens, you feel an overwhelming compulsion to scour the news, run screeners, and execute trades.", start: 2284.51, end: 2291.45),
                ReadAlongSentence(text: "You feel like you must have an opinion on every macroeconomic event, every earnings report, and every geopolitical crisis.", start: 2292.15, end: 2299.51),
                ReadAlongSentence(text: "Most people fail at investing because they treat it like a 9-to-5 job where they are paid piecework.", start: 2300.57, end: 2305.91),
                ReadAlongSentence(text: "They believe that if they are not actively managing, tweaking, and reacting, they are falling behind.", start: 2306.47, end: 2312.31),
                ReadAlongSentence(text: "The hardest insider secret to accept is that the stock market is the only domain on earth where extreme, bordering-on-lazy inactivity is the ultimate competitive advantage.", start: 2312.95, end: 2322.77),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Umpire Without a Whistle", start: 2323.37, end: 2324.75),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author addresses this psychological trap by borrowing a masterclass concept from Warren Buffett, who in turn borrowed it from the greatest baseball hitter of all time, Ted Williams.", start: 2325.31, end: 2335.59),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In his book The Science of Hitting, Ted Williams carved the strike zone into 77 distinct cells.", start: 2336.39, end: 2342.59),
                ReadAlongSentence(text: "He calculated that if he only swung at pitches in his absolute \"sweet spot\" (the center cells), he would bat .400.", start: 2343.31, end: 2349.11),
                ReadAlongSentence(text: "If he reached for pitches on the lower outside corner, his average would plummet to .230.", start: 2350.35, end: 2354.23),
                ReadAlongSentence(text: "His secret was not a faster swing; it was the ruthless discipline of inaction.", start: 2355.79, end: 2359.99),
                ReadAlongSentence(text: "He aggressively waited for the \"fat pitch.\"", start: 2360.63, end: 2362.61),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The author translates this to the financial world with one massive, beautiful advantage: In the stock market, there are no \"called strikes.\"", start: 2363.27, end: 2371.19),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Imagine standing at home plate.", start: 2371.83, end: 2373.79),
                ReadAlongSentence(text: "The pitcher is Wall Street.", start: 2374.49, end: 2376.05),
                ReadAlongSentence(text: "He throws a pitch called \"Brazilian Tech Startups.\"", start: 2376.73, end: 2379.43),
                ReadAlongSentence(text: "It zips by.", start: 2379.93, end: 2380.59),
                ReadAlongSentence(text: "You don't understand it.", start: 2381.21, end: 2382.17),
                ReadAlongSentence(text: "In baseball, the umpire yells \"Strike one!\"", start: 2382.87, end: 2386.47),
                ReadAlongSentence(text: "But in the stock market, the umpire is silent.", start: 2387.49, end: 2390.87),
                ReadAlongSentence(text: "The pitcher throws \"European Bank Mergers.\"", start: 2391.55, end: 2393.64),
                ReadAlongSentence(text: "You let it pass.", start: 2394.09, end: 2394.86),
                ReadAlongSentence(text: "No penalty.", start: 2395.36, end: 2395.82),
                ReadAlongSentence(text: "You can stand at the plate for five years, bat resting comfortably on your shoulder, watching tens of thousands of pitches sail by.", start: 2396.59, end: 2403.88),
                ReadAlongSentence(text: "You only lose the game when your ego forces you to swing at a pitch you don't understand just because the crowd is cheering.", start: 2404.64, end: 2410.64),
                ReadAlongSentence(text: "The true master acknowledges exactly what they don't know, builds a tiny circle of competence, and practices \"patient opportunism\"—waiting years, if necessary, for the single, undeniable fat pitch where the odds are overwhelmingly in their favor.", start: 2411.36, end: 2425.56),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The 24/7 Pitching Machine", start: 2426.3, end: 2429.46),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the discipline of inaction is exponentially harder because you are no longer standing in a quiet baseball stadium; you are trapped inside a neon-lit, 24/7 pitching machine that never unplugs.", start: 2430.1, end: 2442.06),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The pitches are coming at 100 miles per hour, directly to your lock screen.", start: 2442.74, end: 2446.14),
                ReadAlongSentence(text: "A new Crypto protocol launches, and your feed explodes with stories of teenagers becoming millionaires overnight.", start: 2446.64, end: 2452.9),
                ReadAlongSentence(text: "The machine throws a \"Generative AI\" pitch.", start: 2453.64, end: 2456.0),
                ReadAlongSentence(text: "Then a \"Space Exploration\" pitch.", start: 2456.52, end: 2458.42),
                ReadAlongSentence(text: "Then a \"Work-from-Home\" disruptor pitch.", start: 2459.28, end: 2461.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The gamification of modern finance is designed to make you feel stupid for keeping your bat on your shoulder.", start: 2462.66, end: 2467.58),
                ReadAlongSentence(text: "When a meme stock surges 400% in a week, the algorithmic echo chamber mocks your discipline.", start: 2468.14, end: 2473.74),
                ReadAlongSentence(text: "The modern trap is the belief that because you have access to every global market, you must participate in every global market.", start: 2474.26, end: 2481.46),
                ReadAlongSentence(text: "But think about the recent wreckage of the \"Metaverse\" trend or the SPAC boom.", start: 2482.12, end: 2486.04),
                ReadAlongSentence(text: "The investors who felt the compulsion to swing at those pitches—because they couldn't bear the FOMO—crushed their portfolios.", start: 2486.8, end: 2493.44),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern superpower is looking at a wildly lucrative trend, admitting, \"I have absolutely no idea how this technology makes money,\" and going back to your things.", start: 2494.0, end: 2502.88),
                ReadAlongSentence(text: "You do not have to conquer every sector.", start: 2503.62, end: 2505.62),
                ReadAlongSentence(text: "You do not have to have an opinion on the Trade War's impact on microchips.", start: 2506.34, end: 2509.74),
                ReadAlongSentence(text: "Your edge is letting 99% of the modern noise fly right past you, saving your capital for the rare, boring, undeniable pitch that lands perfectly in your tiny zone of understanding.", start: 2510.6, end: 2521.28),
            ]),
        ]
        cores[11] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Genius Delusion", start: 2565.79, end: 2567.23),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a psychological trap in the financial world that quietly bankrupts the smartest people in the room: the asymmetry of ego.", start: 2567.75, end: 2575.05),
                ReadAlongSentence(text: "When we lose money, we immediately blame external forces—a sudden market crash, a corrupt CEO, or just bad luck.", start: 2575.81, end: 2583.39),
                ReadAlongSentence(text: "But when we make money, we look in the mirror and see a financial genius.", start: 2583.91, end: 2587.47),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The friction here is that our brains are desperate to find cause and effect where there is only randomness.", start: 2588.34, end: 2593.22),
                ReadAlongSentence(text: "We fail at investing because we confuse a good outcome with a good process.", start: 2593.95, end: 2598.22),
                ReadAlongSentence(text: "You can make a brilliant, mathematically sound decision and still lose your shirt because of a freak geopolitical event.", start: 2598.94, end: 2605.16),
                ReadAlongSentence(text: "Conversely, you can make a brain-dead, reckless gamble and become a millionaire because you happened to be in the right place at the right time.", start: 2605.88, end: 2613.68),
                ReadAlongSentence(text: "The secret that Wall Street tries to bury is that a terrifying percentage of success is dictated by pure, unadulterated luck.", start: 2614.28, end: 2622.38),
                ReadAlongSentence(text: "If you cannot separate your skill from your luck, arrogance will eventually convince you to bet the house on a coin toss you are mathematically guaranteed to lose.", start: 2623.08, end: 2631.46),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The National Coin-Flipping Tournament", start: 2632.06, end: 2634.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "To illustrate the absurdity of confusing luck with skill, imagine a national coin-flipping tournament.", start: 2635.58, end: 2641.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Every single day, 330 million Americans wake up and flip a quarter.", start: 2641.74, end: 2647.0),
                ReadAlongSentence(text: "If you guess heads or tails correctly, you advance to the next round.", start: 2647.98, end: 2651.36),
                ReadAlongSentence(text: "If you guess wrong, you are eliminated.", start: 2651.94, end: 2654.38),
                ReadAlongSentence(text: "By the law of probability, after about 20 days, there will be roughly 315 people who have guessed correctly 20 times in a row.", start: 2655.0, end: 2663.9),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is where the delusion kicks in.", start: 2664.7, end: 2666.54),
                ReadAlongSentence(text: "Those 315 people will genuinely believe they have a \"gift.\"", start: 2667.28, end: 2671.02),
                ReadAlongSentence(text: "They will start writing books titled The Art of the Toss.", start: 2671.68, end: 2674.72),
                ReadAlongSentence(text: "They will sell premium newsletter subscriptions detailing their proprietary \"wrist-flick algorithms\" and atmospheric pressure analyses.", start: 2675.52, end: 2682.68),
                ReadAlongSentence(text: "They will wear tailored suits and go on financial news networks to explain their genius.", start: 2683.42, end: 2688.16),
                ReadAlongSentence(text: "But the brutal math dictates that someone had to win.", start: 2689.0, end: 2691.92),
                ReadAlongSentence(text: "It wasn't skill; it was a statistical inevitability.", start: 2692.72, end: 2696.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The lesson is to acknowledge \"alternative histories.\"", start: 2696.84, end: 2699.08),
                ReadAlongSentence(text: "For every wildly successful investor you see, there are a thousand invisible alternative realities where that exact same strategy wiped them out due to a single bad break.", start: 2699.72, end: 2709.34),
                ReadAlongSentence(text: "To survive the coin toss, you don't need a better wrist flick.", start: 2709.9, end: 2712.76),
                ReadAlongSentence(text: "You need a \"margin of safety\"—a structural defense in your portfolio that ensures when you inevitably guess wrong, you don't get permanently eliminated from the game.", start: 2713.34, end: 2721.28),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The Algorithm's Blind Spot", start: 2721.8, end: 2724.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today, the delusion of skill has been amplified by the sheer processing power we have at our fingertips.", start: 2725.34, end: 2731.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You can feed ten years of pristine market data into a deep learning architecture, carefully tuning an LSTM or training an XGBoost model to find the perfect predictive pattern.", start: 2731.61, end: 2742.83),
                ReadAlongSentence(text: "The backtesting looks flawless.", start: 2743.35, end: 2744.99),
                ReadAlongSentence(text: "The precision and recall metrics suggest you have solved the market.", start: 2745.51, end: 2748.81),
                ReadAlongSentence(text: "But here is the fatal flaw: models only train on the history that happened.", start: 2749.35, end: 2753.97),
                ReadAlongSentence(text: "They cannot train on the history that almost happened.", start: 2754.53, end: 2757.29),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Your model cannot predict a sudden supply chain embargo on microchips, an overnight Trade War tariff, or a global pandemic that freezes the economy.", start: 2757.73, end: 2765.29),
                ReadAlongSentence(text: "When a highly leveraged bet on a Clean Energy ETF skyrockets, the investor praises their flawless algorithmic strategy.", start: 2766.31, end: 2773.43),
                ReadAlongSentence(text: "They completely ignore the alternative history where a single political vote swung the other way and bankrupted the sector.", start: 2774.21, end: 2780.15),
                ReadAlongSentence(text: "In modern finance, we build incredibly complex tools to predict the future, forgetting that the future is heavily dictated by random, unquantifiable variables.", start: 2780.79, end: 2790.55),
                ReadAlongSentence(text: "If your strategy relies on absolute precision rather than a massive margin of safety, you are just a coin flipper with a supercomputer.", start: 2791.29, end: 2798.66),
            ]),
        ]
        cores[12] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Highlight Reel", start: 2840.34, end: 2841.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Everybody remembers the great shot.", start: 2841.64, end: 2843.9),
                ReadAlongSentence(text: "We replay the winning goal, the last-second basket, the investor who spotted a giant when it was tiny.", start: 2843.9, end: 2849.88),
                ReadAlongSentence(text: "Nobody makes a highlight reel of mistakes that didn't happen.", start: 2849.88, end: 2853.17),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the friction.", start: 2853.17, end: 2854.99),
                ReadAlongSentence(text: "Your attention goes to the winners, but your results depend just as much on the losers.", start: 2854.99, end: 2859.53),
                ReadAlongSentence(text: "Lose 20% and you need a gain of 25% to get back to where you started.", start: 2859.53, end: 2865.54),
                ReadAlongSentence(text: "Lose 50% and you need 100%, because $50 has to double to become $100 again.", start: 2865.54, end: 2873.72),
                ReadAlongSentence(text: "The deeper the hole, the steeper the climb.", start: 2873.72, end: 2876.38),
                ReadAlongSentence(text: "Avoiding a disaster isn't exciting, but it is worth more than it looks.", start: 2876.38, end: 2880.88),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Two Games With the Same Name", start: 2880.88, end: 2883.14),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Howard Marks borrows a lesson from tennis.", start: 2883.14, end: 2886.62),
                ReadAlongSentence(text: "A scientist named Simon Ramo studied how the game is played and decided that it is really two different games.", start: 2886.62, end: 2893.16),
                ReadAlongSentence(text: "Professionals win points.", start: 2893.16, end: 2895.7),
                ReadAlongSentence(text: "They hit shots their opponents can't reach.", start: 2895.7, end: 2898.04),
                ReadAlongSentence(text: "Ordinary players mostly lose points.", start: 2898.04, end: 2900.34),
                ReadAlongSentence(text: "They hit the ball into the net, or out of the court, when nobody made them miss.", start: 2900.34, end: 2904.88),
                ReadAlongSentence(text: "Those are called unforced errors.", start: 2904.88, end: 2907.78),
                ReadAlongSentence(text: "The other person wins by simply keeping the ball in play.", start: 2907.78, end: 2911.25),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In 1975 a consultant to investment firms named Charles Ellis took that idea to the stock market.", start: 2911.25, end: 2918.11),
                ReadAlongSentence(text: "He called investing a loser's game.", start: 2918.11, end: 2920.33),
                ReadAlongSentence(text: "So many skilled people are competing that brilliant shots rarely work, and the result is often decided by who makes fewer mistakes.", start: 2920.33, end: 2928.67),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Marks agrees with a lot of this, and it shaped how he invests.", start: 2928.67, end: 2932.57),
                ReadAlongSentence(text: "The motto of his firm, Oaktree, says that if you avoid the losers, the winners will take care of themselves.", start: 2932.57, end: 2938.35),
                ReadAlongSentence(text: "But he adds a picture of his own.", start: 2938.35, end: 2940.53),
                ReadAlongSentence(text: "Investing, he says, is not like American football, where one squad comes on to attack and another comes on to defend.", start: 2940.53, end: 2948.07),
                ReadAlongSentence(text: "It is more like soccer, where nearly the same players handle both jobs from start to finish.", start: 2948.07, end: 2953.93),
                ReadAlongSentence(text: "They have to attack and defend without ever knowing exactly when they will need each one.", start: 2953.93, end: 2959.23),
                ReadAlongSentence(text: "So every investor has to choose a balance of offense and defense before the game starts, because nobody will call a time-out to let you switch.", start: 2959.23, end: 2968.84),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "What Defense Looks Like", start: 2968.84, end: 2970.78),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Defense does not mean hiding your money under a mattress.", start: 2970.78, end: 2973.96),
                ReadAlongSentence(text: "It has two parts.", start: 2973.96, end: 2975.42),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The first is keeping losers out.", start: 2975.42, end: 2977.84),
                ReadAlongSentence(text: "That means doing the homework, setting a high standard and insisting on a fair price.", start: 2977.84, end: 2983.02),
                ReadAlongSentence(text: "It means turning down investments that only work if everything goes right.", start: 2983.02, end: 2987.12),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The second is being ready for a terrible year.", start: 2987.12, end: 2990.3),
                ReadAlongSentence(text: "That means spreading your money across different kinds of businesses, and staying away from borrowed money that could force you out at the worst moment.", start: 2990.3, end: 2998.27),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Both parts come down to one idea: margin for error.", start: 2998.27, end: 3001.41),
                ReadAlongSentence(text: "It is the same cushion that Core 11 called a margin of safety.", start: 3001.41, end: 3005.27),
                ReadAlongSentence(text: "Warren Buffett has a well-known picture for it.", start: 3005.27, end: 3008.17),
                ReadAlongSentence(text: "If the trucks crossing your bridge weigh 10 tons, build the bridge to hold 30.", start: 3008.17, end: 3013.23),
                ReadAlongSentence(text: "The extra strength looks like a waste on every normal day.", start: 3013.23, end: 3016.57),
                ReadAlongSentence(text: "You only find out what it was for on the day something unexpected drives across.", start: 3016.57, end: 3021.11),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Margin for error has a cost.", start: 3021.11, end: 3023.37),
                ReadAlongSentence(text: "In a roaring market, a defensive investor will often trail the bold ones, and will have to listen to them talk about it.", start: 3023.37, end: 3030.11),
                ReadAlongSentence(text: "Marks is also clear that too much defense fails in its own way.", start: 3030.11, end: 3034.4),
                ReadAlongSentence(text: "If you never take any risk, you will never earn much of a return.", start: 3034.4, end: 3038.38),
                ReadAlongSentence(text: "The goal is not to avoid risk.", start: 3038.38, end: 3040.64),
                ReadAlongSentence(text: "It is to avoid the kind that can knock you out of the game.", start: 3040.64, end: 3044.06),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: The One-Tap Mistake", start: 3044.06, end: 3047.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Making an unforced error used to take some effort.", start: 3047.53, end: 3050.91),
                ReadAlongSentence(text: "You had to call a broker and say the order out loud.", start: 3050.91, end: 3054.01),
                ReadAlongSentence(text: "Today it takes one tap, at midnight, while you are annoyed.", start: 3054.01, end: 3058.55),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The modern errors look familiar.", start: 3058.55, end: 3060.65),
                ReadAlongSentence(text: "Too much money in one exciting idea.", start: 3060.65, end: 3063.87),
                ReadAlongSentence(text: "Borrowing to make a bet bigger.", start: 3063.87, end: 3066.12),
                ReadAlongSentence(text: "Trading because you are bored.", start: 3066.12, end: 3067.94),
                ReadAlongSentence(text: "Jumping into something because a stranger sounded sure.", start: 3067.94, end: 3071.32),
                ReadAlongSentence(text: "None of these are failures of intelligence.", start: 3071.32, end: 3074.02),
                ReadAlongSentence(text: "They are balls hit into the net.", start: 3074.02, end: 3076.68),
            ]),
        ]
        cores[13] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "When Everyone Wins", start: 3136.87, end: 3138.85),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "In a strong market, almost everyone looks talented.", start: 3138.85, end: 3142.27),
                ReadAlongSentence(text: "Your portfolio goes up, your friend's portfolio goes up, and so does the portfolio of the person who picks stocks by the color of the logo.", start: 3142.27, end: 3150.17),
                ReadAlongSentence(text: "It is very easy to mistake a good market for a good investor.", start: 3150.17, end: 3153.91),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Here is the friction.", start: 3153.91, end: 3155.73),
                ReadAlongSentence(text: "Earning more than the market in a good year proves very little.", start: 3155.73, end: 3159.29),
                ReadAlongSentence(text: "Maybe you were skillful.", start: 3159.29, end: 3160.99),
                ReadAlongSentence(text: "Or maybe you just took more risk, and risk happened to pay that year.", start: 3160.99, end: 3164.85),
                ReadAlongSentence(text: "The bill for that risk arrives in the bad years.", start: 3164.85, end: 3168.35),
                ReadAlongSentence(text: "You can't judge an investor, including yourself, until you have seen both.", start: 3168.35, end: 3172.85),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Skill and Volume", start: 3172.85, end: 3174.75),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Howard Marks separates two things that get mixed up all the time.", start: 3174.75, end: 3178.9),
                ReadAlongSentence(text: "Investors use two Greek letters for them, and you don't need any Greek to follow along.", start: 3178.9, end: 3184.04),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The first is called beta.", start: 3184.04, end: 3186.02),
                ReadAlongSentence(text: "Think of it as a volume knob.", start: 3186.02, end: 3187.8),
                ReadAlongSentence(text: "Core 5 warned that you can't turn up the risk just to get richer, and this is why: the knob makes the losses louder along with the gains.", start: 3187.8, end: 3195.78),
                ReadAlongSentence(text: "Beta tells you how strongly your portfolio moves when the market moves.", start: 3195.78, end: 3199.76),
                ReadAlongSentence(text: "Turn it up and you get bigger gains and bigger losses.", start: 3199.76, end: 3203.54),
                ReadAlongSentence(text: "Turn it down and both get smaller.", start: 3203.54, end: 3205.8),
                ReadAlongSentence(text: "Turning a knob is not a skill.", start: 3205.8, end: 3208.24),
                ReadAlongSentence(text: "Anyone can do it.", start: 3208.24, end: 3209.82),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "The second is called alpha.", start: 3209.82, end: 3212.36),
                ReadAlongSentence(text: "That is skill: the part of your result that came from judgment, and not from the market or the knob.", start: 3212.36, end: 3219.18),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Now here is the test.", start: 3219.18, end: 3221.64),
                ReadAlongSentence(text: "An aggressive investor with no skill makes more in good markets and loses more in bad ones.", start: 3221.64, end: 3227.42),
                ReadAlongSentence(text: "A cautious investor with no skill loses less in bad markets and makes less in good ones.", start: 3227.42, end: 3233.12),
                ReadAlongSentence(text: "In both cases the good years and the bad years match.", start: 3233.12, end: 3237.42),
                ReadAlongSentence(text: "Big gains come with big losses, and small losses come with small gains.", start: 3237.42, end: 3242.6),
                ReadAlongSentence(text: "Nothing has been added.", start: 3242.6, end: 3244.3),
                ReadAlongSentence(text: "Skill shows up only when the two sides stop matching, when an investor keeps most of the gains and takes a smaller share of the losses.", start: 3244.3, end: 3251.56),
                ReadAlongSentence(text: "That uneven shape has a name.", start: 3251.56, end: 3254.22),
                ReadAlongSentence(text: "It is called asymmetry.", start: 3254.22, end: 3256.04),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Quiet Arithmetic", start: 3256.04, end: 3257.7),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Watch what a little asymmetry can do.", start: 3257.7, end: 3260.04),
                ReadAlongSentence(text: "Imagine ten years that take turns, good then bad.", start: 3260.04, end: 3264.47),
                ReadAlongSentence(text: "In every good year the market gains 10%.", start: 3264.47, end: 3267.65),
                ReadAlongSentence(text: "In every bad year it loses 10%.", start: 3267.65, end: 3270.47),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Someone who simply matches the market and starts with $100 ends with about $95.", start: 3270.47, end: 3276.65),
                ReadAlongSentence(text: "The losses bite a little harder than the gains, because each one comes off a bigger pile.", start: 3276.65, end: 3282.3),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Now imagine a careful investor who always trails in the good years, gaining just 9%.", start: 3282.3, end: 3288.36),
                ReadAlongSentence(text: "In the bad years, she loses only 5%.", start: 3288.36, end: 3291.54),
                ReadAlongSentence(text: "She never once has an exciting year.", start: 3291.54, end: 3294.44),
                ReadAlongSentence(text: "After the same ten years, her $100 is worth about $119.", start: 3294.44, end: 3299.98),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "She didn't win by flying higher.", start: 3299.98, end: 3302.32),
                ReadAlongSentence(text: "She won by falling less.", start: 3302.32, end: 3304.38),
                ReadAlongSentence(text: "These are made-up numbers, and real markets are never this tidy, but the arithmetic is real.", start: 3304.38, end: 3309.6),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "This is the goal Marks describes: stay close to the market when things are good, and do better than the market when things are bad.", start: 3309.6, end: 3317.62),
                ReadAlongSentence(text: "It sounds modest, and it is very hard to do.", start: 3317.62, end: 3321.12),
                ReadAlongSentence(text: "It takes careful judgment about what things are worth, a price that leaves room for mistakes, and the patience to look ordinary for long stretches.", start: 3321.12, end: 3329.3),
                ReadAlongSentence(text: "Most people who try don't manage it, and plenty of professionals fall short too.", start: 3329.3, end: 3333.88),
                ReadAlongSentence(text: "Honest investors keep asking whether their own results come from skill or from the knob.", start: 3333.88, end: 3339.1),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: Everyone's a Genius on the Way Up", start: 3339.1, end: 3342.84),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Social media is full of results from good years.", start: 3342.84, end: 3346.06),
                ReadAlongSentence(text: "A screenshot of a huge gain never tells you how big the bet was, what was borrowed, or what happened next.", start: 3346.06, end: 3352.68),
                ReadAlongSentence(text: "It shows you the height of the jump and leaves out the landing.", start: 3352.68, end: 3356.1),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Today's products make the volume knob easy to turn without noticing.", start: 3356.1, end: 3360.12),
                ReadAlongSentence(text: "Some funds are built to move two or three times as much as the market each day.", start: 3360.12, end: 3364.85),
                ReadAlongSentence(text: "Options and borrowed money can do the same.", start: 3364.85, end: 3367.67),
                ReadAlongSentence(text: "In a good month that looks like talent.", start: 3367.67, end: 3370.05),
                ReadAlongSentence(text: "It is only volume.", start: 3370.05, end: 3371.75),
            ]),
        ]
        cores[14] = [
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Mistake You Haven't Met Yet", start: 3429.23, end: 3431.33),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You have made it to the last core.", start: 3431.33, end: 3434.03),
                ReadAlongSentence(text: "You know about second-level thinking, price and value, risk, cycles and the pendulum.", start: 3434.03, end: 3439.77),
                ReadAlongSentence(text: "So here is an uncomfortable thought to finish on.", start: 3439.77, end: 3443.35),
                ReadAlongSentence(text: "Knowing all of it will not stop you from making mistakes.", start: 3443.35, end: 3447.33),
                ReadAlongSentence(text: "It can only make them smaller, rarer and easier to spot.", start: 3447.33, end: 3450.99),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "That is the final friction.", start: 3450.99, end: 3453.09),
                ReadAlongSentence(text: "People expect wisdom to feel like certainty.", start: 3453.09, end: 3455.79),
                ReadAlongSentence(text: "Howard Marks suggests that it feels more like staying alert.", start: 3455.79, end: 3459.73),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Two Kinds of Error", start: 3459.73, end: 3462.03),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Marks sorts investing mistakes into two groups.", start: 3462.03, end: 3465.93),
                ReadAlongSentence(text: "The first kind is analytical.", start: 3465.93, end: 3468.47),
                ReadAlongSentence(text: "You had too little information, or you got the numbers wrong, or you misread the business.", start: 3468.47, end: 3474.21),
                ReadAlongSentence(text: "The second kind is psychological.", start: 3474.21, end: 3476.59),
                ReadAlongSentence(text: "You had what you needed, and then greed, fear, envy or ego made the decision for you.", start: 3476.59, end: 3482.42),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is one error he treats as special: a failure of imagination.", start: 3482.42, end: 3486.92),
                ReadAlongSentence(text: "Most of us picture the future as a slightly different version of today.", start: 3486.92, end: 3490.7),
                ReadAlongSentence(text: "We plan for the things that usually happen.", start: 3490.7, end: 3493.42),
                ReadAlongSentence(text: "Then something happens that almost never does, and it turns out that our plan had no room for it.", start: 3493.42, end: 3498.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is an old line about a six-foot man who drowned crossing a stream that was five feet deep on average.", start: 3498.64, end: 3504.9),
                ReadAlongSentence(text: "The average was correct.", start: 3504.9, end: 3506.72),
                ReadAlongSentence(text: "It just wasn't the part of the stream that mattered.", start: 3506.72, end: 3509.42),
                ReadAlongSentence(text: "Investors drown the same way.", start: 3509.42, end: 3511.72),
                ReadAlongSentence(text: "The average year is fine.", start: 3511.72, end: 3513.62),
                ReadAlongSentence(text: "The trouble comes from the deep spot that nobody imagined.", start: 3513.62, end: 3517.44),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "There is a second half to this that people often miss.", start: 3517.44, end: 3520.9),
                ReadAlongSentence(text: "Things you think are separate can fall at the same time.", start: 3520.9, end: 3524.12),
                ReadAlongSentence(text: "In the crisis of 2007 and 2008, investors owned many different investments and felt safely spread out.", start: 3524.12, end: 3531.13),
                ReadAlongSentence(text: "When trouble came, a great many of them dropped together.", start: 3531.13, end: 3534.27),
                ReadAlongSentence(text: "The same worried people owned them all, often with borrowed money, and they had to sell everything at the same time.", start: 3534.27, end: 3540.89),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Not every mistake is a loss, either.", start: 3540.89, end: 3543.15),
                ReadAlongSentence(text: "Sitting out when things are truly cheap is also an error.", start: 3543.15, end: 3547.07),
                ReadAlongSentence(text: "It just never shows up on a statement.", start: 3547.07, end: 3549.25),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Board in Front of You", start: 3549.25, end: 3550.75),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "A chess player doesn't win with one brilliant move.", start: 3550.75, end: 3553.77),
                ReadAlongSentence(text: "They win by checking the same things on every turn, even when they are tired, and even when they are ahead.", start: 3553.77, end: 3560.14),
                ReadAlongSentence(text: "Here is the whole course as that kind of check.", start: 3560.14, end: 3563.08),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Start with value.", start: 3563.08, end: 3565.26),
                ReadAlongSentence(text: "Form your own view of what the business is worth, because everything else hangs on it.", start: 3565.26, end: 3570.57),
                ReadAlongSentence(text: "Then look at the price.", start: 3570.57, end: 3573.11),
                ReadAlongSentence(text: "A good company can be a bad investment, and an ugly one can be a good investment.", start: 3573.11, end: 3578.53),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Ask what everyone else believes, and whether you see something they don't.", start: 3578.53, end: 3582.39),
                ReadAlongSentence(text: "Ask what could cause a loss you would never recover from.", start: 3582.39, end: 3586.01),
                ReadAlongSentence(text: "Ask where the pendulum seems to be, without pretending to know where it goes next.", start: 3586.01, end: 3590.39),
                ReadAlongSentence(text: "Leave room for being wrong.", start: 3590.39, end: 3592.65),
                ReadAlongSentence(text: "Be patient when nothing is on sale, and accept that luck will sometimes make a bad decision look good and a good one look bad.", start: 3592.65, end: 3600.09),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "None of these steps will tell you what happens tomorrow.", start: 3600.09, end: 3603.43),
                ReadAlongSentence(text: "Together, they put the odds a little more on your side.", start: 3603.43, end: 3607.17),
                ReadAlongSentence(text: "That is all anyone can honestly offer.", start: 3607.17, end: 3610.07),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "The Modern Context: More Answers, Same Questions", start: 3610.07, end: 3613.97),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "You have tools that professionals could only dream about a generation ago.", start: 3613.97, end: 3618.23),
                ReadAlongSentence(text: "You can read a company's filings on the bus.", start: 3618.23, end: 3620.97),
                ReadAlongSentence(text: "You can ask an AI to explain a balance sheet in plain words.", start: 3620.97, end: 3624.67),
                ReadAlongSentence(text: "That is a real advantage, and it comes with a new version of an old danger.", start: 3624.67, end: 3629.64),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Fast answers feel like certainty.", start: 3629.64, end: 3632.34),
                ReadAlongSentence(text: "A clean chart, a confident summary or a precise-looking score can make you stop asking questions too soon.", start: 3632.34, end: 3640.06),
                ReadAlongSentence(text: "Use the tools to ask better questions, and to find the facts that disagree with you.", start: 3640.06, end: 3644.56),
                ReadAlongSentence(text: "The judgment is still your job.", start: 3644.56, end: 3646.9),
            ]),
            ReadAlongBlock(isHeading: true, sentences: [
                ReadAlongSentence(text: "Final Words", start: 3646.9, end: 3648.6),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "Marks named his book The Most Important Thing, and then he filled it with one most important thing after another.", start: 3648.6, end: 3654.46),
                ReadAlongSentence(text: "That is the joke, and it is also the lesson.", start: 3654.46, end: 3657.96),
                ReadAlongSentence(text: "There is no single secret.", start: 3657.96, end: 3659.94),
                ReadAlongSentence(text: "Value matters, and so do price, risk, patience and humility, and you have to keep all of them in your head at once.", start: 3659.94, end: 3667.2),
            ]),
            ReadAlongBlock(isHeading: false, sentences: [
                ReadAlongSentence(text: "It shouldn't feel easy.", start: 3667.2, end: 3669.06),
                ReadAlongSentence(text: "If it ever does, look around and check where the pendulum is.", start: 3669.06, end: 3673.16),
                ReadAlongSentence(text: "Think a level deeper than the crowd.", start: 3673.16, end: 3675.5),
                ReadAlongSentence(text: "Respect what you don't know.", start: 3675.5, end: 3677.48),
                ReadAlongSentence(text: "And make sure that whatever comes next, you are still at the board to play it.", start: 3677.48, end: 3682.02),
            ]),
        ]
        books[10] = cores
        return books
    }
}
