# Kindle Reading for Home Assistant

Kindle reading progress in Home Assistant, automatically. No manual logging.

Every Kindle syncs your place in each book to Amazon (Whispersync). This
integration reads that position from the same private endpoints the
[Kindle Cloud Reader](https://read.amazon.co.uk) uses, so it works across
every Kindle on your account. Whichever one you picked up last, Home
Assistant sees the same up-to-date progress.

> **Unofficial.** Amazon has no public Kindle API. This uses your own
> sign-in cookies against private endpoints. It is read-only (no book
> content, no purchases, no changes) and polls gently, but it may break
> when Amazon changes the Cloud Reader, and it is outside Amazon's terms.
> Use at your own risk.

## Sensors

| Entity | What it shows |
| --- | --- |
| `sensor.kindle_current_book` | Title of the book you read most recently (cover as picture; author, progress, last device and your last 5 books as attributes) |
| `sensor.kindle_current_book_progress` | % read in that book |
| `sensor.kindle_last_read` | When your position last synced |
| `sensor.kindle_last_read_on` | Which Kindle it synced from |
| `sensor.kindle_reading_time_today` | **Estimated** minutes read today, from how far you moved through your books |
| `sensor.kindle_progress_today` | % of a book read today (summed across books) |
| `sensor.kindle_books_finished_this_year` | Books that passed 90% this year (end notes and acknowledgements mean you rarely hit 100%) (list in attributes) |

Notes:

- A Kindle only syncs with Wi-Fi on. Progress shows up at the next poll
  (every 30 minutes by default) after the Kindle syncs.
- Reading time is an estimate: Kindle positions are roughly characters of
  text, divided by a reading speed (default 1,500 a minute). Tune it in
  the options if it runs high or low.
- Each poll checks your 5 most recent books. Until your 25 most recent
  are known (to find ones finished this year), it also checks 5 older
  ones per poll, so setup stays quick.

## Install (HACS)

1. HACS → ⋮ → **Custom repositories** → add
   `https://github.com/silvercj/ha-kindle-reading` as **Integration**.
2. Download **Kindle Reading** and restart Home Assistant.
3. Settings → Devices & services → **Add integration** → Kindle Reading
   (see *Signing in* below).

## Signing in

Settings → Devices & services → **Add integration** → Kindle Reading, pick
your Amazon store, then choose how to sign in.

### Sign in with Amazon (recommended)

1. Home Assistant shows a **Sign in to Amazon** link. Open it in any
   browser and sign in (with your 2FA code if asked). Your password never
   passes through Home Assistant.
2. Amazon ends on a blank or "page not found" page. That's expected. Copy
   that page's whole address (it contains `openid.oa2.authorization_code`)
   and paste it into Home Assistant within a few minutes.

This registers Home Assistant as a device on your Amazon account, the same
way the Audible and Alexa apps (and Alexa Media Player) stay signed in.
Amazon lists it under *Manage Your Content and Devices* as an **Audible
for iPhone** app, because the integration uses that app's device profile.
The integration then mints fresh website cookies from the device every 5
days, and straight away if Amazon signs the cookies out early, so you
shouldn't need to sign in again. Removing the device on Amazon signs Home
Assistant out; deleting the integration removes the device for you.

Already set up with pasted cookies? Open the integration's ⋮ menu →
**Reconfigure** → *Sign in with Amazon*.

### Paste cookies (fallback)

Amazon website cookies last about **two weeks**, so this needs redoing
regularly.

1. In Chrome or Edge on a computer, open a private window, sign in at
   your store's reader (for example **https://read.amazon.co.uk**) and
   open any book. Check the address still shows your store (for example
   `.co.uk`): cookies from another store won't work.
2. Press **F12** (Mac: ⌥⌘I), open the **Network** tab and reload the page.
3. Click the first request (the page itself, named like `?asin=...`).
   Under **Headers → Request Headers**, find **cookie**, right-click it and
   copy the value.
4. Paste it into Home Assistant. Leave **Device token** empty. Close the
   private window **without signing out** (signing out kills the cookies).

When the sign-in stops working, Home Assistant shows a **Reconnect**
prompt.

## Credits

Device sign-in details learned from
[mkb79/Audible](https://github.com/mkb79/Audible) and
[alexapy](https://gitlab.com/keatontaylor/alexapy). Endpoint details learned from
[transitive-bullshit/kindle-api](https://github.com/transitive-bullshit/kindle-api),
[Xetera/kindle-api](https://github.com/Xetera/kindle-api) and
[meeluh1/KindleTracker](https://github.com/meeluh1/KindleTracker).

MIT licence.
