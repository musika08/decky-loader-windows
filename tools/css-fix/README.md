# CSS Loader class-name fix

For Steam client 1797451042, whose new class names are missing from DeckThemes' translation file.
Tried on one Windows PC only. Matching is incomplete and some matches were judged by hand.
Not part of any release.

    python remap.py            add the new class names, then reload CSS Loader
    python remap.py --undo     restore the official file
    python remap.py --check    unlock once the official file covers this build

`remap.py` leaves `~/homebrew/themes/css_translations.json` read-only so CSS Loader cannot
overwrite it. To unlock automatically, schedule `pythonw remap.py --check` in Task Scheduler
under the name "CSSLoader translation check"; the script removes that task when it unlocks.

`extra.json` holds matches that apply to this Steam build only.
