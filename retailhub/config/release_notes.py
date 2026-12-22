"""Public workbench changes, newest first. Use the release date and a same-day sequence if needed."""
from django.utils.translation import gettext_lazy as _

# The version doubles as the read marker. Do not change it for spelling corrections.
RELEASES = (
    {
        "version": "2026.12.18",
        "title": _("POP previews and template colours"),
        "changes": [
            ("improved", _("Find your previews when you return"), _("Reopen POP Generator for the same period to see matching previews. When the original image is missing, eligible pages show a labelled illustration based on current content. Existing files are unchanged.")),
            ("fixed", _("Keep the template text colours"), _("Fixed incorrect theme text colours in some previews. Newly generated PPTs retain the template colour mapping.")),
        ],
    },
    {
        "version": "2026.12.17.2",
        "title": _("Offer copy feedback and rule history"),
        "changes": [
            ("added", _("Explain an edit in Offer Overview"),
             _("Open “Reason for this edit” to select a category or add a note. You can still save without filling it in.")),
            ("added", _("Review how copy changed"),
             _("Authorised users can review new AI drafts, wording corrections and saved edits in the admin area. Earlier offers are not rewritten.")),
            ("added", _("Compare rules and review feedback"),
             _("The admin area brings together copy rules, examples and feedback. Accepting a suggestion does not change live rules automatically.")),
        ],
    },
    {
        "version": "2026.12.17",
        "title": _("POP logo sizing and recent offer copy fixes"),
        "changes": [
            ("improved", _("Automatic logo sizing"),
             _("When you generate a POP, the logo scales to fit the space left by the copy and keeps its proportions.")),
            ("added", _("Resize a logo on one page"),
             _("In Edit POP, use the slider to resize the logo from 50% to 200%. Choose Reset to auto to return to 100%. Save and regenerate the PPT to apply the change to this store, period and template only.")),
            ("fixed", _("Earlier fix: AI-standardised copy"),
             _("New AI copy uses “SELECTED ITEMS” for “精选款” and writes out collection years in full, such as “2026” instead of “26” for an autumn/winter collection. Previously saved copy stays unchanged.")),
            ("fixed", _("Earlier fix: the editor closes after saving"),
             _("In Offer Overview, the editor closes and the list refreshes after you save successfully. If saving fails, your draft stays open so you can try again.")),
            ("added", _("See what changed"),
             _("Select the megaphone in the top right to read current and past updates. An orange dot marks an unread release.")),
        ],
    },
    {
        "version": "2026.12.11",
        "title": _("Business weeks and clearer copy feedback"),
        "changes": [
            ("added", _("Business weeks in the calendar"),
             _("When choosing an offer period, look beside each week for the business year and week number.")),
            ("improved", _("Check offer conditions before printing"),
             _("If a change to the Chinese copy appears to omit a spending condition or exclusion, you can review the reminder after saving.")),
            ("fixed", _("Save and return to the list"),
             _("After a successful save, the editor closes and the list refreshes. If saving fails, your draft stays open.")),
        ],
    },
    {
        "version": "2026.11.25.2",
        "title": _("More flexible POP templates and logos"),
        "changes": [
            ("added", _("Automatic logo colour"),
             _("Choose Auto to match the logo to the background, or choose black or white for a specific brand.")),
            ("improved", _("Template activation"),
             _("Once the copy area is editable, you can save it and enable the template without waiting for the preview.")),
        ],
    },
    {
        "version": "2026.11.25.1",
        "title": _("Faster brand search in Strength Review"),
        "changes": [
            ("fixed", _("Search as you type"),
             _("Pause after typing a brand or press Enter to see matching offers. Clear the search to see all brands again.")),
        ],
    },
    {
        "version": "2026.11.23.2",
        "title": _("Compare past offers by period"),
        "changes": [
            ("added", _("Historical offers in Strength Review"),
             _("Choose a past campaign on the left to see its dates and copy. Select another period on the right to compare offers.")),
        ],
    },
    {
        "version": "2026.11.23.1",
        "title": _("Look up past campaigns"),
        "changes": [
            ("added", _("Historical offers in the overview"),
             _("Choose an imported period to find previous offers by village or brand. Historical records are read-only.")),
        ],
    },
    {
        "version": "2026.11.19",
        "title": _("Retail Hub launches"),
        "changes": [
            ("added", _("From store submissions to printed offers"),
             _("Review bilingual copy, compare offers across periods and prepare POP files for your stores.")),
        ],
    },
)
