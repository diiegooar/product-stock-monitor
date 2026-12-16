# Security

## Reporting a vulnerability

If you find a security problem, please **don't open a public issue**. Report it privately
through this repository's **Security** tab > **Report a vulnerability**, so it can be fixed
before it's widely known.

## What the monitor does to stay safe

The monitor downloads pages from websites it doesn't control, and with `use_browser` it even
runs their JavaScript. Every page is treated as potentially hostile.

| Risk | Protection |
|---|---|
| A hostile page attacks the browser | Chromium's sandbox is always **on**. The page runs isolated from your files and other programs. |
| One site reads another site's data | Every page opens in a **brand-new, empty browser**: no cookies, logins or history are kept or shared. |
| A page installs something or saves files | Downloads, service workers and browser permissions (camera, location, notifications...) are refused. Pop-up windows are closed. |
| A page attacks devices on your home network (router, printer) | Requests to `localhost`, private IP ranges (`192.168.x.x`, `10.x.x.x`...) and local names (`.local`, `.lan`) are blocked, **including through redirects**, in both normal downloads and the browser. |
| A fake website pretends to be the shop | HTTPS certificates are always checked. Invalid or expired certificates are refused. |
| A huge or endless page fills the computer's memory | Pages larger than 5 MB are refused while downloading. Redirect chains are limited to 5 steps. Every download has a time limit. |
| Text from outside pings everyone in your Discord server | Messages are sent with mentions disabled (`allowed_mentions`). `@everyone` is shown as plain text. |
| The Discord webhook link leaks | It's kept in `.env`, which git ignores, and it's never written to the logs, even in error messages. |
| A library used by the monitor has a known security hole | All versions are pinned in `requirements.txt`. **pip-audit** checks them against public vulnerability databases on every push and every Monday. **Dependabot** proposes updates weekly. |
| A compromised GitHub Action | Actions are pinned to exact commit IDs. Workflows only get read access to the repository and don't keep credentials. |
| A page's code runs inside the monitor itself | Nothing from a page is ever executed by the Python program. It only reads the finished HTML as text. |
| A page's product data (automatic mode) is built to crash the monitor | It's read as plain data with `json.loads`, never executed. Broken blocks are skipped, and data nested deeper than 25 levels is ignored instead of exhausting memory. |
| A `variant` changes what a selector means | A `variant` is pasted into CSS selectors, so it may only contain letters, numbers, spaces, `-` and `_`. Quotes and brackets, which could change the selector, are refused. |

## What you should do

- **Keep `.env` private.** If your webhook link ever leaks, delete the webhook in Discord
  (channel settings > Integrations > Webhooks) and create a new one.
- **Run the monitor as a normal user**, never as administrator.
- **Merge security updates** (Dependabot pull requests, red "Security audit" runs) promptly.
  After updating Playwright, run `python -m playwright install --only-shell chromium` again
  to get the patched browser.
- **Only monitor websites you trust and that allow it.**

## Known limitations

- **DNS tricks**: the local network check looks at the address written in the URL. A public
  name that a hostile DNS server points at a private IP address (called *DNS rebinding*) is
  not detected. Chromium has its own protections against requests from public pages to
  private addresses, which reduce this risk.
- **Pinned versions without hashes**: `requirements.txt` pins exact versions but not file
  hashes, so `pip` trusts PyPI to serve the right files.
- **Webhook links can't be restricted**: anyone who has the link can post in that channel.
  Use a channel meant only for the monitor.
