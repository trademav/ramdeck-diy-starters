# Build Breadcrumbs — RAMDeck Living Encyclopedia

Verified end-to-end engineering notes so any RAMDeck owner can replicate, customize or fork this starter.

## Design Choices Verified Against Live APIs
1. **Zero Backend Proxy Needed:** All 8 built-in open research endpoints (`api.openalex.org`, `api.github.com`, `openlibrary.org`, `api.artic.edu`, `eutils.ncbi.nlm.nih.gov`, `clinicaltrials.gov/api/v2`, `en.wikipedia.org`, `api.crossref.org`) return `Access-Control-Allow-Origin: *`, allowing pure browser execution from `http://localhost:8778`.
2. **Customizable Domain Presets:** Built-in presets (`Any Topic`, `Engineering & Tech`, `Medicine & Bio`, `Art & Humanities`) provide starter topics, adapt the 4 chapter titles and choose matching primary APIs. You can type any subject you care about into the topic box or toggle any combination of sources.
3. **Compact Context Budgeting:** Each chapter compaction and Q&A turn caps source context to stay reliably under `2048`-token Hub windows so both large MoE models and compact local models answer cleanly at `HTTP 200`.
4. **Model-Independent Persistence:** Chapters and verified citations live in BOTH your Hub Knowledge Vault (`POST /api/v1/kb/note` with deterministic `living-enc-<slug>-<chapter>` note IDs) AND browser `localStorage`, surviving page reloads and Hub model swaps seamlessly.
5. **Zero Hallucinated Citations:** Citation badges (`[PMID:...]`, `[NCT...]`, `[DOI]`, `[OA:W...]`, `[GH:owner/repo]`, `[ART:...]`, `[OL:...]`, `[CS:...]`) are regex-linked exclusively from bracketed IDs matching real fetched records, while raw HTML is strictly escaped before rendering.
6. **Responsive Mobile Polish:** `.topbar { position: relative; z-index: 40; }` keeps the optional Access Key popover stacked cleanly above cards with `0px` horizontal overflow on `390×844`.

## Adding & Testing Your Own Public Source Links (Open-Data Guidelines)

Open the **Custom Sources** tab right inside the app to add, test and save your own public HTTPS sources — no code editing required.

1. **Searchable APIs (`{query}` template):** Include `{query}` anywhere in a public HTTPS endpoint URL to pass your active topic dynamically:
   - `https://hn.algolia.com/api/v1/search?query={query}&hitsPerPage=4` (Hacker News Algolia API)
   - `https://api.spaceflightnewsapi.net/v4/articles/?search={query}&limit=4` (Spaceflight News API)
   - `https://images-api.nasa.gov/search?q={query}&media_type=image&page_size=4` (NASA Open Library)
2. **Public RSS/Atom Feeds:** Paste any CORS-enabled public RSS or Atom feed URL without `{query}`. The starter filters feed items locally by your topic keywords.
3. **Click `Test Source` Before Saving:** Verifies live HTTPS access, browser CORS headers, response format (`JSON`, `RSS/Atom XML` or `Plain Text`), item count and a clickable sample preview before saving to `localStorage`.
4. **Responsible Open-Data Rules:**
   - Only use official public open APIs, open-access repositories or CORS-enabled RSS/Atom feeds.
   - Respect provider rate limits and site Terms of Service.
   - Never scrape behind logins, paywalls, CAPTCHAs or anti-bot protections.
   - Built-in validation enforces `https://` only and blocks local, LAN and private network URLs.

## Ask Anytime, Anywhere & Team Access (Tailscale)

Because every compacted chapter and delta update is saved straight to your Hub's Knowledge Vault (`POST /api/v1/kb/note`), you do not need to keep this starter page open after building:

- **Mobile & Remote Dashboard:** Open the **RAMDeck mobile app** (iOS/Android) or your **RAMDeck Dashboard** over **Tailscale** to ask your living expert questions from anywhere.
- **Share With Your Team or Family:** Invite teammates, lab partners or family members to your private Hub over Tailscale so everyone queries the same self-updating Knowledge Vault with zero per-seat cloud bills.

## Replicating Locally
```bash
git clone https://github.com/trademav/ramdeck-diy-starters.git
cd ramdeck-diy-starters/diy-living-encyclopedia
python3 -m http.server 8778
```
Then visit `http://localhost:8778` (or `http://localhost:8778/?hub=http://ramdeck.local:8420`).

— The TradeMAV Team
