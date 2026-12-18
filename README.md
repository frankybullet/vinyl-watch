# Vinyl Watch — Montreal

> **New (v2): the map.** Every morning a GitHub Actions job reads each store once,
> matches your Discogs wantlist, and publishes a map page to Cloudflare Pages that
> works on your phone. Setup is in **"The map online"** at the end of this file.
> The instructions below are for the older version that runs on your computer.

Shows which records from your Discogs wantlist (`francois19987`) are in stock
at Montreal record stores, in a web page on your own computer.

## Run it on your computer (start here)

### 1. Install Python (one time)
Download Python 3 from **python.org/downloads** and install it.
On Windows, tick **"Add python.exe to PATH"** during the install.

### 2. Get a Discogs token (one time)
On discogs.com, go to **Settings → Developers → Generate new token** and copy it.

### 3. Start the app
Unzip the folder somewhere permanent (e.g. Documents), then double-click:
- **Mac:** `Start Vinyl Watch (Mac).command`. The first time, macOS may say it
  can't be opened: right-click the file → **Open** → **Open**.
- **Windows:** `Start Vinyl Watch (Windows).bat`. If Windows shows
  "Windows protected your PC", click **More info → Run anyway**.

The first start takes a minute to install things. Then your browser opens on
**http://localhost:5050**. Leave the black terminal window open while you use
the app; closing it stops the app.

### 4. First check
Click **Settings**, paste your Discogs token, and click **Save**. Then click
**Check now**. The first check takes a few minutes, mostly because Discogs
limits how fast its inventory can be read.

### Using the page
- Each card is a wantlist record in stock, with price, store and a **View**
  link. **NEW** marks what appeared since the previous check.
- Match types: **Exact pressing** (the release on your wantlist),
  **Other pressing** (same album, different release, on Discogs), and
  **Title match** (found on a store's website by artist and title, so check
  the pressing).
- The **Stores** panel shows which stores were read on the last check. Red
  means a store couldn't be read; hover over it to see why. Use the switches
  to skip stores.
- In **Settings** you can have it check automatically (every hour up to once a
  day) while the app is open. Your browser can also show a desktop
  notification when a check finds something new; allow it when asked.

Your token is saved only in `settings.json` in this folder.

## Run it on an Android phone

1. Install **Termux** from F-Droid (f-droid.org) or from its GitHub releases page.
   The Google Play version is outdated and often fails to install packages.
2. Download `vinyl-watch.zip` to the phone (it lands in **Downloads**).
3. Open Termux and type these lines, pressing Enter after each:
   ```
   termux-setup-storage
   cd ~ && unzip -o ~/storage/downloads/vinyl-watch.zip
   bash ~/vinyl-watch/start-android.sh
   ```
   Tap **Allow** when asked for file access. The first start installs Python
   and takes a few minutes.
4. Chrome opens on **http://localhost:5050** (or open that address yourself).
   Add your Discogs token in **Settings**, as on the computer.

Next time, just open Termux and run `bash ~/vinyl-watch/start-android.sh`.
Keep Termux running in the background while a check runs; for automatic
checks, tell Android not to restrict Termux's battery use.

## What it watches

| Store | How it's read | Match quality |
|---|---|---|
| Beatnick, Sonorama, La Fin du Vinyle, La Rama | Discogs Marketplace inventory | **Exact pressing** by release ID, plus other pressings of the same album |
| Le Vacarme, Aux 33 Tours, J4G, Freeson Rock, Victor Victor Victor, Phonopolis, Le Backstore | Shopify product feed | Artist + title (check the pressing yourself) |
| Atom Heart | Auto-detected (Shopify or WooCommerce) | Artist + title |
| L'Oblique, 180g, Cheap Thrills | Not possible (no online stock) | — |

**Shopify stores:** Shopify turns away requests that don't look like they come
from a web browser. If those stores stay orange, turn on **Read store
websites the way a web browser does** in Settings. (For the GitHub version,
add a repository *variable*, not a secret, named `BROWSER_MODE` with the value `1`.)

**Big Discogs shops:** Discogs only shows outsiders 10,000 listings of a shop
at a time, so shops bigger than that (like Beatnick) are read newest-first and
then oldest-first, which covers up to 20,000 listings. That takes a few minutes.

## Later: run it in the cloud with phone alerts (optional)

Once you're happy with the results, the same checker can run on GitHub
twice a day, even with your computer off, and alert your phone.

### A. Set up phone alerts
1. Install the **ntfy** app (iOS or Android, free).
2. Tap **+** and subscribe to a topic with a long, hard-to-guess name, such as
   `francois-vinyl-7k2p9x`. Anyone who knows the name can read it, so don't
   use something obvious.

### B. Set up email alerts (optional)
With Gmail, you need an *app password*, not your normal password:
1. Turn on 2-step verification on your Google account.
2. Go to **myaccount.google.com/apppasswords**, create one named "Vinyl Watch",
   and copy the 16-character code.

### C. Put the code on GitHub
1. Create a free GitHub account if you don't have one.
2. Create a new **private** repository named `vinyl-watch`.
3. Upload all the files from this folder (except `settings.json` and `.venv`), **including the hidden
   `.github/workflows/vinyl-watch.yml`**. The easiest way is **Add file →
   Upload files** and dragging the whole unzipped folder in.

### D. Add your secrets
In the repo, go to **Settings → Secrets and variables → Actions → New
repository secret** and add:

| Name | Value |
|---|---|
| `DISCOGS_USERNAME` | `francois19987` |
| `DISCOGS_TOKEN` | your Discogs token |
| `NTFY_TOPIC` | your ntfy topic name |
| `SMTP_USER` | your Gmail address (optional) |
| `SMTP_PASSWORD` | the Gmail app password (optional) |
| `EMAIL_TO` | where to send alerts, if not the same Gmail (optional) |

### E. Do a first run
1. Open the **Actions** tab and click **Vinyl Watch → Run workflow**.
2. When it finishes (a few minutes; longer if the Discogs sellers have large
   inventories), click the run and open **Check stores** to read the log.

**Expect a big first alert.** The first run reports everything currently in
stock. After that, you only hear about new arrivals.

From then on, it runs by itself at about 8 AM and 4 PM.

## Day-to-day

- **Adding to your wantlist** on Discogs is all you need to do. The next run
  picks it up.
- **To add or remove a store**, edit `stores.yaml` on GitHub.
- **Too many "other pressing" alerts?** Set `match_other_pressings: false` in
  `stores.yaml`. The Discogs stores will then only alert for the exact
  pressing on your wantlist.
- **To change the schedule**, edit the `cron` line in
  `.github/workflows/vinyl-watch.yml`. Times are in UTC; Montreal is UTC−5 in
  winter and UTC−4 in summer.
- **If a record sells and comes back**, you'll be alerted again.

## Limits to know

- Matches from store websites are by text, so they can occasionally be the
  wrong edition, or miss a listing whose title is spelled differently from
  Discogs.
- If a store changes its website, that store shows up under "could not be
  read" in the email and the log; the others keep working.
- A private repo gets 2,000 free GitHub Actions minutes per month, which is
  far more than this uses.

## The map online (v2)

The **Daily crawl** workflow (`.github/workflows/crawl.yml`) runs every morning:
it copies the members' wantlists from Discogs, reads each store once,
matches, sends your ntfy/email alert for new records (if set up), and publishes
the map to Cloudflare Pages. The old twice-daily checker no longer runs by itself.

**One-time setup**
1. Create a free account at **dash.cloudflare.com** (no credit card needed).
2. **Account ID:** on the Cloudflare dashboard home, open the **⋯** menu next to
   your account name and choose **Copy account ID** (it's also shown on the
   Workers & Pages overview).
3. **API token:** click the profile icon (top right) → **My Profile → API Tokens →
   Create Token → Create Custom Token**. Name it "Vinyl Watch", and under
   *Permissions* choose **Account → Cloudflare Pages → Edit**. Continue → Create,
   then copy the token (it's shown only once).
4. On GitHub: **Settings → Secrets and variables → Actions → New repository
   secret**. Add `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`. Check that
   `DISCOGS_TOKEN` and `DISCOGS_USERNAME` are there too.
5. **Actions → Daily crawl → Run workflow.** The first run takes about 40 minutes.
   When it's done, your map is at **https://vinyl-watch.pages.dev** (Cloudflare
   shows the exact address under Workers & Pages → vinyl-watch).

On your phone, open the address and use **Add to Home Screen** to get an app icon.

**Members and privacy.** Add the GitHub secret `VW_SECRET` (a long random
value): it encrypts the database saved on GitHub and gives you your private
sign-in link (`https://vinyl-watch.pages.dev/#key=…&user=…`, open it once on
your phone). Nobody else can see anyone's records.

**Friends:** they open the map, go to **Options**, enter their Discogs username
(their wantlist must be public) and tap **Ask to join**. You get a notification;
tap it and choose **Accept** or **Decline** (also under Options → Requests to
join). Once accepted they're in automatically, and their records show up within
the hour.

**Notifications on your phone (from the Vinyl Watch app)**
1. Add the GitHub secret `VAPID_PRIVATE_KEY` (the private notification key).
2. On iPhone (iOS 16.4 or later), open the map in Safari → **Share → Add to Home
   Screen**. Open **Vinyl Watch from the home screen**, go to **Options →
   Turn on notifications**, and allow them.
3. To check it works: **Actions → Daily crawl → Run workflow**, tick
   **"Also send a test notification"**, and run.

After that, each morning's run sends a notification when new records from your
wantlist are in stock. Turn it off in the same place in Options, or in the
iPhone's Settings → Notifications → Vinyl Watch.

**Find record stores in a new place (e.g. when travelling)**

One-time setup: create a fine-grained GitHub token that may only run this
repository's workflows (Repository access: only vinyl-watch; Permissions →
Actions: Read and write), add it as the GitHub secret `AREA_GITHUB_TOKEN`, then
run the workflow once.

Then, in the app: put the search circle on the place (search an address, or press
and hold the map there for a second) and tap **Look for record stores in this circle**
(in the results, or in Options). A banner at the top of the results shows the
progress; about 15–40 minutes later the new stores are on the map, with a notification if notifications are on. Only usernames on this Vinyl
Watch can ask, 10 searches a day in all; an area is watched for 30 days after
the last request.
