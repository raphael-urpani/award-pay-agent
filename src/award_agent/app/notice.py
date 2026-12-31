"""The notice (docs/design/app.md 3.3), shown before every upload and with
every result. Approved by the user on 2026-12-26, with two additions; the
hosting sentence (HOST) added for Community Cloud (decision 54). The last
paragraph is the decision 48 attribution, also shown in the footer."""

ATTRIBUTION = (
    "**Rates:** Fair Work Commission, [Modern Awards Pay Database]"
    "(https://www.fwc.gov.au/work-conditions/awards/modern-awards-pay-database), "
    "through the MAPD API, CC BY 4.0. The award prevails over this data if they "
    "differ. The Commission says the data is not guaranteed to be accurate, "
    "reliable, current or complete, and must be read with the award. The "
    "Commission doesn't endorse this app."
)

SCOPE = (
    "**This is a checking aid, not legal advice.** Version 1 covers adult "
    "employees only. It doesn't check junior, apprentice or trainee rates, "
    "overtime or allowances, so don't rely on it for those. It checks pay under the "
    "Restaurant Industry Award 2020 [MA000119] for shifts from 1 July 2026 to "
    "30 June 2027, in Victoria, for weekly and fortnightly pay periods. Some "
    "things it can't check, and it will say so."
)

AI = (
    "An AI model reads your documents; the pay calculations are done by code, "
    "not the AI. Check the figures before you act on them."
)

HOST = (
    "The app runs on Streamlit Community Cloud, in the United States, so "
    "your documents pass through servers there."
)  # decision 54

USAGE_STATS = (
    "Streamlit, which hosts the app, also collects its own usage statistics "
    "about visits."
)  # Community Cloud forces browser.gatherUsageStats on (decision 54)

DOCUMENTS = (
    "**Your documents.** This app doesn't store your payslip or roster. They "
    "are held in memory while your check runs and dropped when it ends, or 15 "
    f"minutes after your last step. {HOST} {USAGE_STATS} To read them, the app sends them to "
    "Anthropic's Claude API. Anthropic says: \"For Anthropic API users, we "
    "automatically delete inputs and outputs on our backend within 30 days of "
    'receipt or generation", except where it needs to keep them longer to '
    'enforce its Usage Policy or by law; and "By default, we will not use '
    "your inputs or outputs from our commercial products … to train our "
    'models." ([How long Anthropic stores data]'
    "(https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data), "
    "[Is my data used for training]"
    "(https://privacy.claude.com/en/articles/7996868-is-my-data-used-for-model-training).) "
    "Please don't upload documents you aren't comfortable sending."
)

OFFICIAL = (
    "**Get an official answer.** Use the Fair Work Ombudsman's [Pay and "
    "Conditions Tool](https://calculate.fairwork.gov.au) and [pay guides]"
    "(https://www.fairwork.gov.au/pay-and-wages/minimum-wages/pay-guides), or "
    "contact the Fair Work Ombudsman."
)

NOTICE = f"{SCOPE}\n\n{AI}\n\n{DOCUMENTS}\n\n{OFFICIAL}\n\n{ATTRIBUTION}"
