# Many Paths meeting data

A daily copy of the public recovery-meeting lists that [Many Paths](https://manypathsmeetings.com) shows on iPhone,
Android and the web. It reads more than 300 lists: AA intergroups and areas, Al-Anon and Nar-Anon areas, NA (from the BMLT
aggregator's daily export), Cocaine Anonymous, Crystal Meth Anonymous, Overeaters Anonymous, CoDA, S.L.A.A., Recovery
Dharma, Refuge Recovery and other Buddhist recovery groups, plus a few hand-entered local groups.

**Run a meeting list?** [For meeting-list owners](https://manypathsmeetings.com/for-list-owners/) explains what Many Paths
does with your list, and how to share a key, send corrections or be removed. Or email hello@manypathsmeetings.com.

**Status page:** https://benyahmanlunndev.github.io/many-paths-data/

## Why a daily copy
- **Faster for phones:** the app downloads one trimmed file per list from one place, instead of contacting hundreds of volunteer-run websites.
- **Lighter on those websites:** each one is read once a day by this job, not by every phone.
- **Keys stay off phones:** when a group gives Many Paths a sharing key, the key lives here as a hidden GitHub secret, never in the app. That's the same approach AA's Meeting Guide app uses.

## What it does and doesn't copy
- It copies lists their owners publish openly (the 12 Step Meeting List feed with sharing set to "open", or a public NA server), and a few groups' public Google Sheets and calendars.
- **A restricted feed is never read** without the group's permission (a sharing key in the `SOURCE_KEYS` secret).
- Many AA lists are "restricted" only because that's the 12 Step Meeting List plugin's default. For those, the group's **public meetings page** (what any visitor sees) is copied about once a week, each list on its own weekday, if the site's robots.txt allows it. The apps show these as "copied from their website on <date>" with a link back, and a copy is replaced by the group's own feed if it shares a key, or removed if the group asks. See `sources/copy_sources.json`.
- Sites that block automated requests aren't worked around; the app reads them directly instead.
- **A group that asks not to be listed is taken off, and that's said openly.** Its domain goes in
  `sources/do_not_list.json` (nothing from it is read or copied after that), and its entry in `sources/sources.json`
  becomes a plain link with `"askedNotToList": "<date>"`. In that area the apps then say the group asked not to be
  listed and link to its own list, so nobody thinks it was overlooked. The
  [What's new page](https://manypathsmeetings.com/changes/#not-listed) lists every such request with its date. A group
  that declines to share its list is handled the same way.
- Each record is trimmed to the fields the app uses. Contact names, emails and phones, edit links, authors, payment handles
  and feedback emails are dropped. Youth meetings from family groups (Alateen, Narateen) are never listed, and Al-Anon
  and Nar-Anon online passcodes are taken out of links and notes.
- If a site is down, yesterday's copy is kept and marked as such on the status page.

Every list belongs to the group that publishes it. Corrections belong on the group's own site, and they show up here the next day.

## Layout
| Path | What |
|---|---|
| `sources/` | Which lists to read (`sources.json` hand-kept, `aa_sources.json` generated from aa.org's directory, `copy_sources.json` public-page copies, `extra_sources.json` sheets, calendars, directories and lists an organization sent us, like `lifering_meetings.json`), hand-entered groups, phone lines, known addresses |
| `tools/` | `find_public_pages.py` (which restricted lists have a readable public page) and `make_copy_sources.py` (writes `copy_sources.json` and looks up its addresses from a home connection) |
| `builder/build.py` | The daily build (Python standard library only) |
| `.github/workflows/daily.yml` | Runs the build at about 4 AM Pacific and publishes to GitHub Pages |
| `status/latest.json` | Small daily summary, committed so GitHub keeps the schedule running |

Published files (on Pages, not in git):

| File | What |
|---|---|
| `v1/feeds/<id>.json` | One list each |
| `v1/manifest.json` | Status of every list |
| `v1/sources.json`, `v1/places.json` | Every list the apps know, and a town/ZIP index for the web version |
| `v1/curated_meetings.json`, `v1/helplines.json`, `v1/aa_helplines.json` | Hand-entered groups and phone lines |

## Adding a sharing key
When a group gives Many Paths a key: go to Settings → Secrets and variables → Actions, and create or edit `SOURCE_KEYS` as `aa-eviaa=THEKEY` (separate several with `;`). Then run the workflow from the Actions tab.

## Run it locally
```bash
python -m unittest discover -s tests
python builder/build.py --out site --only refuge,dharma
```

## License
GPL-3.0 for the code. The meeting information belongs to the groups that publish it.
